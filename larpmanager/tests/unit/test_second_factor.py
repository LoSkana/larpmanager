# LarpManager - https://larpmanager.com
# Copyright (C) 2025 Scanagatta Mauro
#
# This file is part of LarpManager and is dual-licensed:
#
# 1. Under the terms of the GNU Affero General Public License (AGPL) version 3,
#    as published by the Free Software Foundation. You may use, modify, and
#    distribute this file under those terms.
#
# 2. Under a commercial license, allowing use in closed-source or proprietary
#    environments without the obligations of the AGPL.
#
# If you have obtained this file under the AGPL, and you make it available over
# a network, you must also make the complete source code available under the same license.
#
# For more information or to purchase a commercial license, contact:
# commercial@larpmanager.com
#
# SPDX-License-Identifier: AGPL-3.0-or-later OR Proprietary
"""Tests for the enforcement of the second login factor on every login method."""

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from allauth.account.models import EmailAddress
from allauth.account.signals import user_logged_in as allauth_user_logged_in
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialAccount, SocialLogin
from allauth.socialaccount.signals import pre_social_login
from axes.models import AccessAttempt
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.hashers import PBKDF2PasswordHasher
from django.contrib.auth.models import User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.cache import cache
from django.shortcuts import resolve_url
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice

from larpmanager.cache.feature import reset_association_features
from larpmanager.models.base import Feature
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.tests.unit.test_delegated_switch import PRODUCTION_BACKENDS
from larpmanager.utils.auth.adapter import MySocialAccountAdapter
from larpmanager.utils.auth.admin import is_lm_admin
from larpmanager.utils.auth.second_factor import (
    MAIN_ACCOUNT_SESSION_KEY,
    OTP_NEXT_URL_SESSION_KEY,
    OTP_PENDING_MAX_AGE,
    OTP_PENDING_USER_SESSION_KEY,
    SECOND_FACTOR_SESSION_KEY,
    has_otp_device,
    otp_device_key,
)
from larpmanager.utils.auth.sso import LOGIN_BINDING_COOKIE, PENDING_AUTH_NEXT_URL_SESSION_KEY, issue_session_token

PASSWORD = "Str0ng-pass"  # noqa: S105  # test credential


@override_settings(AUTHENTICATION_BACKENDS=PRODUCTION_BACKENDS)
class TestSecondFactor(BaseTestCase):
    """A user with an OTP device is never served before passing the second factor."""

    def setUp(self) -> None:
        """Create a superuser with an OTP device."""
        super().setUp()
        self.user = User.objects.create_superuser(
            username="otp@example.com", email="otp@example.com", password=PASSWORD
        )
        self.device = TOTPDevice.objects.create(user=self.user, name="phone", confirmed=True)
        self.page = reverse("security")

    def _force_login(self, user: User) -> None:
        self.client.force_login(user, backend=PRODUCTION_BACKENDS[1])
        session = self.client.session
        session["debug_slug"] = self.get_association().slug
        session.save()

    def _post_delegated(self, data: dict | None = None) -> None:
        """Switch account, staying in the organization with the delegated accounts."""
        assert self.client.post(reverse("delegated"), data or {}).status_code == 302
        session = self.client.session
        session["debug_slug"] = self.get_association().slug
        session.save()

    def _assert_logged_in(self, user: User) -> None:
        response = self.client.get(self.page)
        assert response.status_code == 200
        assert response.wsgi_request.user == user

    def _assert_challenged(self) -> None:
        response = self.client.get(self.page)
        self.assertRedirects(response, reverse("otp_verify"), fetch_redirect_response=False)
        assert SESSION_KEY not in self.client.session

    def _social_login(self, provider: str, user: User | None = None) -> None:
        """Open a session as allauth does once the provider confirmed the user."""
        user = user or self.user
        self._force_login(user)
        session = self.client.session
        request = RequestFactory().get("/")
        request.session = session
        sociallogin = SimpleNamespace(account=SimpleNamespace(provider=provider))
        allauth_user_logged_in.send(sender=User, request=request, user=user, sociallogin=sociallogin)
        session.save()

    def test_alternative_login_is_the_login_page(self) -> None:
        """The credential login under /accounts/ only leads to the login page, keeping the destination."""
        data = {"username": self.user.username, "password": PASSWORD, "login": self.user.username}
        response = self.client.post("/accounts/login/?next=/manage/", data)
        self.assertRedirects(response, reverse("login") + "?next=/manage/", fetch_redirect_response=False)
        assert SESSION_KEY not in self.client.session

    def test_session_without_code_is_challenged(self) -> None:
        """A session opened by the password only is closed, and resumes once the code is given."""
        self._force_login(self.user)
        self._assert_challenged()

        token = str(totp(self.device.bin_key)).zfill(6)
        response = self.client.post(reverse("otp_verify"), {"token": token})
        self.assertRedirects(response, self.page, fetch_redirect_response=False)
        self._assert_logged_in(self.user)

    def test_user_without_device(self) -> None:
        """A user without a device is not asked any code, until a device is confirmed."""
        with self.captureOnCommitCallbacks(execute=True):
            self.device.delete()
        self._force_login(self.user)
        self._assert_logged_in(self.user)

        with self.captureOnCommitCallbacks(execute=True):
            TOTPDevice.objects.create(user=self.user, name="new", confirmed=True)
        self._assert_challenged()

    def test_trusted_social_login_is_exempt(self) -> None:
        """A login through Google or EasyVerein is not asked the code."""
        User.objects.filter(pk=self.user.pk).update(is_superuser=False)
        self.user.refresh_from_db()
        for provider in ("google", "easyverein"):
            with self.subTest(provider=provider):
                self.client.logout()
                self._social_login(provider)
                self._assert_logged_in(self.user)

    def test_superuser_exempt_only_with_google(self) -> None:
        """A superuser is asked the code when logging in through EasyVerein, not through Google."""
        self._social_login("easyverein")
        self._assert_challenged()
        self._social_login("google")
        self._assert_logged_in(self.user)

    def test_easyverein_delegated_does_not_skip_superuser_code(self) -> None:
        """An EasyVerein login as a delegated account does not open its superuser without the code."""
        self._social_login("easyverein", self._enable_delegated())
        self._post_delegated()
        self._assert_challenged()

    def test_other_social_login_is_challenged(self) -> None:
        """A login through any other provider is asked the code."""
        self._social_login("other")
        self._assert_challenged()

    def test_exemption_is_bound_to_user(self) -> None:
        """The exemption of another user does not apply."""
        self._force_login(self.user)
        session = self.client.session
        session[SECOND_FACTOR_SESSION_KEY] = self.user.pk + 1
        session.save()
        self._assert_challenged()

    def test_subdomain_token_carries_second_factor(self) -> None:
        """A cross-subdomain login passes the second factor only if the issuing session did."""
        for second_factor in (True, False):
            with self.subTest(second_factor=second_factor):
                self.client.logout()
                token, binding = issue_session_token(self.user.pk, second_factor=second_factor)
                self.client.cookies[LOGIN_BINDING_COOKIE] = binding
                self.client.get(self.page, {"token": token})
                if second_factor:
                    self._assert_logged_in(self.user)
                else:
                    self._assert_challenged()

    def test_subdomain_token_confirmed_carries_second_factor(self) -> None:
        """A cross-subdomain login confirmed by the visitor keeps the second factor of the issuing session."""
        token = issue_session_token(self.user.pk, second_factor=True)[0]
        self.client.get(self.page, {"token": token})
        self.client.post(reverse("login_token_confirm"))
        self._assert_logged_in(self.user)

    def _enable_delegated(self) -> User:
        association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="delegated_members", defaults={"overall": True})
        association.features.add(feature)
        reset_association_features(association.id)
        child = User.objects.create_user(username="child", email="child@example.com", password=PASSWORD)
        child.member.parent = self.user.member
        child.member.save()
        return child

    def test_delegated_switch_keeps_second_factor(self) -> None:
        """Switching to a delegated account and back does not ask the code again."""
        child = self._enable_delegated()
        self._social_login("google")
        self._post_delegated({"account": str(child.member.uuid)})
        self._assert_logged_in(child)
        self._post_delegated()
        self._assert_logged_in(self.user)

    def test_delegated_login_does_not_skip_parent_code(self) -> None:
        """Logging in directly as a delegated account does not open the main one without its code."""
        self._force_login(self._enable_delegated())
        self._post_delegated()
        self._assert_challenged()

    def test_delegated_own_device_does_not_skip_parent_code(self) -> None:
        """The code of a device of the delegated account does not open the main one."""
        child = self._enable_delegated()
        self._force_login(child)
        self.client.get(self.page)
        pending = TOTPDevice.objects.get(user=child, confirmed=False)
        token = str(totp(pending.bin_key)).zfill(6)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.page, {"action": "confirm", "token": token})
        assert TOTPDevice.objects.filter(user=child, confirmed=True).exists()
        self._assert_logged_in(child)

        self._post_delegated()
        self._assert_challenged()

    def test_device_cache_cleared_on_commit(self) -> None:
        """A device presence cached before the commit does not outlive it."""
        user = User.objects.create_user(username="new", email="new@example.com", password=PASSWORD)
        with self.captureOnCommitCallbacks(execute=True):
            TOTPDevice.objects.create(user=user, name="phone", confirmed=True)
            cache.set(otp_device_key(user.pk), False)
        assert has_otp_device(user)

    def test_password_login_ignores_device_cache(self) -> None:
        """The password login asks the code even with a stale device presence in cache."""
        cache.set(otp_device_key(self.user.pk), False)
        self.addCleanup(cache.delete, otp_device_key(self.user.pk))
        response = self.client.post(reverse("login"), {"username": self.user.username, "password": PASSWORD})
        self.assertRedirects(response, reverse("otp_verify"), fetch_redirect_response=False)
        assert SESSION_KEY not in self.client.session

    def test_background_request_gets_error(self) -> None:
        """A background request gets an error, leaving the challenge to the next page opened."""
        self._force_login(self.user)
        for headers in ({"X-Requested-With": "XMLHttpRequest"}, {"Sec-Fetch-Dest": "empty"}):
            with self.subTest(headers=headers):
                assert self.client.post(self.page, headers=headers).status_code == 401
        self._assert_challenged()

    def test_interrupted_form(self) -> None:
        """A user whose form was not saved is told so, and goes back to its page after the code."""
        self._force_login(self.user)
        response = self.client.post(self.page, {"action": "none"})
        self.assertRedirects(response, reverse("otp_verify"), fetch_redirect_response=False)
        assert self.client.get(reverse("otp_verify")).context["data_lost"]

        token = str(totp(self.device.bin_key)).zfill(6)
        response = self.client.post(reverse("otp_verify"), {"token": token})
        self.assertRedirects(response, self.page, fetch_redirect_response=False)

    def test_interrupted_post_only_url(self) -> None:
        """A url that cannot be opened as a page leads to the home after the code, not to an error."""
        url = reverse("sidebar_pin")
        self._force_login(self.user)
        self.client.post(url)
        response = self.client.post(reverse("otp_verify"), {"token": str(totp(self.device.bin_key)).zfill(6)})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(url), resolve_url(settings.LOGIN_REDIRECT_URL), fetch_redirect_response=False
        )
        assert self.client.get(url).status_code == 405

    def test_interrupted_way_to_organization(self) -> None:
        """A challenge raised on the way to an organization still leads there after the code."""
        self._force_login(self.user)
        url = reverse("after_login", args=["org"]) + "?next=/event/x/"
        self.client.get(url)
        assert self.client.session[OTP_NEXT_URL_SESSION_KEY] == url

    def test_first_password_not_set_with_device(self) -> None:
        """A user with a device and no password cannot set one, as it would allow to remove the device."""
        url = "/accounts/password/set/"
        data = {"password1": "N3w-pass-98765x", "password2": "N3w-pass-98765x"}
        user = User.objects.create_user(username="social", email="social@example.com")
        device = TOTPDevice.objects.create(user=user, name="phone", confirmed=True)
        self._social_login("google", user)
        self.assertRedirects(self.client.post(url, data), self.page, fetch_redirect_response=False)
        user.refresh_from_db()
        assert not user.has_usable_password()

        device.delete()
        self.client.post(url, data)
        user.refresh_from_db()
        assert user.check_password(data["password1"])

    def test_failed_removal_does_not_record_password(self) -> None:
        """The text given to remove a device is masked in the recorded attempts."""
        self._social_login("google")
        self._remove_device(self.device, "almost-my-password")
        attempt = AccessAttempt.objects.get(username=self.user.username)
        assert "password=***" in attempt.post_data
        assert "almost-my-password" not in attempt.post_data

    def test_easyverein_main_account_of_superuser_is_challenged(self) -> None:
        """An EasyVerein login as the main account of a superuser is not exempt from the code."""
        child = self._enable_delegated()
        User.objects.filter(pk=self.user.pk).update(is_superuser=False)
        User.objects.filter(pk=child.pk).update(is_superuser=True)
        self.user.refresh_from_db()
        self._social_login("easyverein")
        self._assert_challenged()

    def _switch_to_delegated(self) -> User:
        child = self._enable_delegated()
        self._social_login("google")
        self._post_delegated({"account": str(child.member.uuid)})
        self._assert_logged_in(child)
        return child

    def test_main_password_change_ends_switched_session(self) -> None:
        """A session switched to a delegated account cannot go back once the main password changed."""
        self._switch_to_delegated()
        self.user.set_password("An0ther-pass")
        self.user.save()
        response = self.client.post(reverse("delegated"))
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        assert SESSION_KEY not in self.client.session

    def test_subdomain_token_carries_main_account(self) -> None:
        """A cross-subdomain login keeps track of the main account the session was switched from."""
        child = self._enable_delegated()
        main_account = [self.user.pk, "old-hash", True]
        token, binding = issue_session_token(child.pk, main_account=main_account)
        self.client.cookies[LOGIN_BINDING_COOKIE] = binding
        self.client.get(self.page, {"token": token})
        assert self.client.session[MAIN_ACCOUNT_SESSION_KEY] == main_account

    def test_device_setup_requires_password(self) -> None:
        """A device is enrolled only by giving the password again."""
        self.device.delete()
        self._force_login(self.user)
        self.client.get(self.page)
        pending = TOTPDevice.objects.get(user=self.user, confirmed=False)
        data = {"action": "confirm", "token": str(totp(pending.bin_key)).zfill(6)}
        for password, confirmed in (("", False), ("wrong", False), (PASSWORD, True)):
            with self.subTest(password=password):
                self.client.post(self.page, {**data, "password": password})
                pending.refresh_from_db()
                assert pending.confirmed == confirmed

    def test_stale_read_does_not_replace_device_cache(self) -> None:
        """A device presence read before an enrolment does not replace the one written after it."""
        user = User.objects.create_user(username="new", email="new@example.com", password=PASSWORD)

        def enrolled_meanwhile(_user: User) -> bool:
            cache.set(otp_device_key(user.pk), True)
            return False

        with patch("larpmanager.utils.auth.second_factor.user_has_device", enrolled_meanwhile):
            has_otp_device(user)
        assert has_otp_device(user)

    def test_interrupted_login_page(self) -> None:
        """A challenge raised by a login page keeps the destination it was opened for, on this host only."""
        target = "/after_login/org/?next=/event/x/"
        cases = (
            (f"http://testserver{target}", target),
            ("/event/x/", "/event/x/"),
            ("https://evil.example/", None),
        )
        for path in ("/accounts/google/login/", reverse("login")):
            for next_url, expected in cases:
                with self.subTest(path=path, next_url=next_url):
                    self._force_login(self.user)
                    self.client.get(path, {"next": next_url})
                    assert self.client.session[OTP_NEXT_URL_SESSION_KEY] == expected

    def test_pending_code_expires(self) -> None:
        """A login waiting for the code ends when too old, or once the user changed or was disabled."""

        def expire() -> None:
            session = self.client.session
            user_id, auth_hash, started_at = session[OTP_PENDING_USER_SESSION_KEY]
            session[OTP_PENDING_USER_SESSION_KEY] = [user_id, auth_hash, started_at - OTP_PENDING_MAX_AGE - 1]
            session.save()

        def change_password() -> None:
            self.user.set_password("An0ther-pass")
            self.user.save()

        def disable() -> None:
            User.objects.filter(pk=self.user.pk).update(is_active=False)

        for change in (expire, change_password, disable):
            with self.subTest(change=change.__name__):
                self._force_login(self.user)
                self.client.get(self.page)
                change()
                response = self.client.post(reverse("otp_verify"), {"token": str(totp(self.device.bin_key)).zfill(6)})
                self.assertRedirects(response, f"{reverse('login')}?next={self.page}", fetch_redirect_response=False)
                assert SESSION_KEY not in self.client.session
                assert OTP_PENDING_USER_SESSION_KEY not in self.client.session

    def test_email_addresses_not_managed_with_device(self) -> None:
        """A user with a device cannot add an email address, others can."""
        url = "/accounts/email/"
        data = {"action_add": "", "email": "added@example.com"}
        self._social_login("google")
        self.assertRedirects(self.client.post(url, data), self.page, fetch_redirect_response=False)
        assert not EmailAddress.objects.filter(email="added@example.com").exists()

        self.device.delete()
        self.client.post(url, data)
        assert EmailAddress.objects.filter(email="added@example.com").exists()

    def test_social_account_not_connected_with_device(self) -> None:
        """A user with a device cannot connect a social account, while logins and other users are not affected."""

        def complete(process: str) -> None:
            request = RequestFactory().get("/")
            request.user = self.user
            request.session = self.client.session
            request._messages = FallbackStorage(request)  # noqa: SLF001
            sociallogin = SimpleNamespace(state={"process": process})
            pre_social_login.send(sender=User, request=request, sociallogin=sociallogin)

        with self.assertRaises(ImmediateHttpResponse) as error:
            complete("connect")
        assert error.exception.response.url == self.page
        complete("login")

        self.device.delete()
        complete("connect")

    def test_background_request_is_no_login_attempt(self) -> None:
        """Only opening the login page remembers where to go after the login, not a redirected script."""
        url = reverse("login")
        self.client.get(url, {"next": "/scan/"}, headers={"Sec-Fetch-Dest": "empty"})
        assert PENDING_AUTH_NEXT_URL_SESSION_KEY not in self.client.session
        self.client.get(url, {"next": "/page/"}, headers={"Sec-Fetch-Dest": "document"})
        assert self.client.session[PENDING_AUTH_NEXT_URL_SESSION_KEY][0] == "/page/"

    def test_social_account_with_same_email_not_connected_with_device(self) -> None:
        """A refused social account is not connected by the match on its email either."""
        request = RequestFactory().get("/")
        request.user = self.user
        request.session = self.client.session
        request._messages = FallbackStorage(request)  # noqa: SLF001
        account = SocialAccount(provider="google", uid="1", extra_data={"email_verified": True})
        sociallogin = SocialLogin(user=User(email=self.user.email), account=account)
        sociallogin.state = {"process": "connect"}
        with self.assertRaises(ImmediateHttpResponse):
            MySocialAccountAdapter().pre_social_login(request, sociallogin)
        assert not SocialAccount.objects.filter(user=self.user).exists()

    @override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.PBKDF2PasswordHasher"])
    def test_password_with_old_hash_keeps_session(self) -> None:
        """Giving a password stored with outdated hash settings does not log out."""
        self.device.delete()
        self.user.password = PBKDF2PasswordHasher().encode(PASSWORD, "s" * 22, iterations=1)
        self.user.save()
        self._force_login(self.user)
        self.client.get(self.page)
        pending = TOTPDevice.objects.get(user=self.user, confirmed=False)
        token = str(totp(pending.bin_key)).zfill(6)
        self.client.post(self.page, {"action": "confirm", "password": PASSWORD, "token": token})
        pending.refresh_from_db()
        assert pending.confirmed
        self._assert_logged_in(self.user)

        assert not self._remove_device(pending, PASSWORD, "")
        self._assert_logged_in(self.user)

    def test_data_of_other_account_refused(self) -> None:
        """The data of a page opened with another account is refused, except to log out."""
        self._social_login("google")
        for page_member, status in ((str(uuid4()), 409), (str(self.user.member.uuid), 200), ("", 200)):
            with self.subTest(status=status):
                data = {"action": "none", "page_member": page_member}
                assert self.client.post(self.page, data).status_code == status
                headers = {"X-Page-Member": page_member, "X-Requested-With": "XMLHttpRequest"}
                assert self.client.post(self.page, {"action": "none"}, headers=headers).status_code == status

        self.client.post(reverse("logout"), {"page_member": str(uuid4())})
        assert SESSION_KEY not in self.client.session

    def test_interrupted_logout(self) -> None:
        """A challenge raised by the logout does not log out again after the code."""
        self._force_login(self.user)
        self.client.post(reverse("logout"))
        assert self.client.session[OTP_NEXT_URL_SESSION_KEY] is None

    def test_alternative_signup_is_the_register_page(self) -> None:
        """The signup under /accounts/ creates no user, and leads to the register page keeping the destination."""
        data = {"email": "x@example.com", "password1": PASSWORD, "password2": PASSWORD}
        url = "/accounts/signup/?next=/manage/"
        for response in (self.client.get(url), self.client.post(url, data)):
            self.assertRedirects(response, "/register/?next=/manage/", fetch_redirect_response=False)
        assert not User.objects.filter(email="x@example.com").exists()

    def _remove_device(self, device: TOTPDevice, password: str, token: str | None = None) -> bool:
        """Ask to remove the device, telling if it was. The right code is given by default."""
        TOTPDevice.objects.filter(pk=device.pk).update(throttling_failure_timestamp=None)
        token = str(totp(device.bin_key)).zfill(6) if token is None else token
        data = {"action": "delete", "device_id": device.pk, "password": password, "token": token}
        self.client.post(self.page, data)
        return not TOTPDevice.objects.filter(pk=device.pk).exists()

    def test_device_removal_requires_password_and_code(self) -> None:
        """A device is removed only by giving both the password and the code again."""
        self._social_login("google")
        assert not self._remove_device(self.device, "")
        assert not self._remove_device(self.device, "wrong")
        assert not self._remove_device(self.device, PASSWORD, "")
        assert self._remove_device(self.device, PASSWORD)

    def test_device_removal_without_known_password(self) -> None:
        """A user without a password, or with a delegated account, gives only the OTP code."""
        social = User.objects.create_user(username="social", email="social@example.com")
        for user in (social, self._enable_delegated()):
            with self.subTest(user=user.username):
                device = TOTPDevice.objects.create(user=user, name="phone", confirmed=True)
                self._social_login("google", user)
                assert not self._remove_device(device, PASSWORD, "")
                assert self._remove_device(device, "")

    def test_lm_admin_requires_second_factor(self) -> None:
        """A superuser is an admin only once passed the second factor of their device."""
        request = RequestFactory().get("/")
        request.session = {}
        request.user = self.user
        self.user.is_verified = lambda: False
        assert not is_lm_admin(request)

        request.session = {SECOND_FACTOR_SESSION_KEY: self.user.pk}
        assert is_lm_admin(request)

        request.session = {}
        self.user.is_verified = lambda: True
        assert is_lm_admin(request)

        self.user.is_verified = lambda: False
        with self.captureOnCommitCallbacks(execute=True):
            self.device.delete()
        assert is_lm_admin(request)

    def test_password_reset_pages(self) -> None:
        """The final pages of the password reset are still served."""
        for name in ("password_reset_done", "password_reset_complete"):
            assert self.client.get(reverse(name)).status_code == 200
