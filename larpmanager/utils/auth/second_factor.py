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
"""Enforcement of the second login factor for users with an OTP device.

A session satisfies it when the OTP code was verified, or when it was opened by a
login that needs no code (see OTP_EXEMPT_PROVIDERS). The latter is recorded in the
session bound to the user id, so it can never apply to another account.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.providers.base import AuthProcess
from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout
from django.core.cache import cache
from django.shortcuts import redirect
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _
from django_otp import user_has_device

from larpmanager.utils.services.easyverein.login import EASYVEREIN_PROVIDER

if TYPE_CHECKING:
    from allauth.socialaccount.models import SocialLogin
    from django.contrib.auth.models import User
    from django.http import HttpRequest, HttpResponse

# Social login providers trusted to handle the second factor on their own
OTP_EXEMPT_PROVIDERS = ("google", EASYVEREIN_PROVIDER)

# Exempt providers that do not verify email addresses: superusers are still asked the code
UNVERIFIED_EMAIL_PROVIDERS = (EASYVEREIN_PROVIDER,)

# Session key holding the id of the user whose session passed the second factor
SECOND_FACTOR_SESSION_KEY = "second_factor_user_id"

# Session key holding the main account this session was switched from to a delegated account
MAIN_ACCOUNT_SESSION_KEY = "main_account"

# User id, session auth hash (it changes with the password), second factor passed
MainAccount = list[int | str | bool]

# Session keys of a login waiting for the OTP code: the first holds the user id, the session
# auth hash (it changes with the password) and the time the wait started
OTP_PENDING_USER_SESSION_KEY = "otp_pending_user"
OTP_NEXT_URL_SESSION_KEY = "otp_next_url"

# Session key telling that the challenge interrupted a form submission
OTP_DATA_LOST_SESSION_KEY = "otp_data_lost"

# Session key holding the url of the interrupted form, opened once the code is verified
OTP_RESUMED_URL_SESSION_KEY = "otp_resumed_url"

# Seconds a login can wait for the OTP code
OTP_PENDING_MAX_AGE = 600

# Short, as it bounds how long a stale value could delay the enforcement
OTP_DEVICE_CACHE_TIMEOUT = 300


def otp_device_key(user_id: int) -> str:
    """Return the cache key telling whether the user has a confirmed OTP device."""
    return f"user_has_otp_device_{user_id}"


def has_otp_device(user: User) -> bool:
    """Check, from cache, if the user has a confirmed OTP device."""
    key = otp_device_key(user.pk)
    result = cache.get(key)
    if result is None:
        result = user_has_device(user)
        # Never replace a value written meanwhile by refresh_otp_device_cache, as it is more recent
        cache.add(key, result, timeout=OTP_DEVICE_CACHE_TIMEOUT)
    return result


def refresh_otp_device_cache(user_id: int) -> None:
    """Update the cached OTP device presence of the user."""
    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        cache.delete(otp_device_key(user_id))
        return
    cache.set(otp_device_key(user_id), user_has_device(user), timeout=OTP_DEVICE_CACHE_TIMEOUT)


def mark_second_factor_passed(request: HttpRequest, user: User) -> None:
    """Record that the user, just logged in, needs no OTP code in this session."""
    request.session[SECOND_FACTOR_SESSION_KEY] = user.pk


def has_passed_second_factor(request: HttpRequest) -> bool:
    """Check if the logged in user verified an OTP code, or logged in without needing one."""
    if request.user.is_verified():
        return True
    return request.session.get(SECOND_FACTOR_SESSION_KEY) == request.user.pk


def is_second_factor_missing(request: HttpRequest) -> bool:
    """Check if the logged in user has an OTP device but did not pass the second factor."""
    return not has_passed_second_factor(request) and has_otp_device(request.user)


def restore_login_state(
    request: HttpRequest, user: User, *, second_factor: bool, main_account: MainAccount | None
) -> None:
    """Give to the session just opened for the user the login state of the one it continues."""
    if second_factor:
        mark_second_factor_passed(request, user)
    if main_account:
        request.session[MAIN_ACCOUNT_SESSION_KEY] = main_account


def login_switched_account(request: HttpRequest, target_user: User, backend: str) -> bool:
    """Log in a main account as one of its delegated accounts, or the other way around.

    The second factor of the main account covers its delegated accounts. The one of a
    delegated account never covers the main one, that must have passed its own before.

    Returns False, closing the session, if it comes from a main account whose password
    changed in the meantime.
    """
    # Read before the login, as it replaces the session
    second_factor = has_passed_second_factor(request)
    main_account = None
    if request.user.member.parent_id == target_user.member.pk:
        main_id, main_hash, main_second_factor = request.session.get(MAIN_ACCOUNT_SESSION_KEY) or (None, "", False)
        if main_id == target_user.pk and not constant_time_compare(main_hash, target_user.get_session_auth_hash()):
            logout(request)
            return False
        second_factor = main_id == target_user.pk and main_second_factor
    else:
        main_account = [request.user.pk, request.user.get_session_auth_hash(), second_factor]

    login(request, target_user, backend=backend)
    restore_login_state(request, target_user, second_factor=second_factor, main_account=main_account)
    return True


def start_otp_challenge(
    request: HttpRequest, user: User, next_url: str | None, *, data_lost: bool = False
) -> HttpResponse:
    """Ask the OTP code to a user whose first factor was verified, then go to next_url.

    data_lost tells the user that the form they submitted was not saved.
    """
    request.session[OTP_DATA_LOST_SESSION_KEY] = data_lost
    request.session[OTP_PENDING_USER_SESSION_KEY] = [user.pk, user.get_session_auth_hash(), time.time()]
    request.session[OTP_NEXT_URL_SESSION_KEY] = next_url
    return redirect("otp_verify")


def get_otp_pending_user(request: HttpRequest) -> User | None:
    """Return the user waiting to give the OTP code, None if too late or if their first factor is no longer valid."""
    try:
        user_id, auth_hash, started_at = request.session.get(OTP_PENDING_USER_SESSION_KEY)
    except (TypeError, ValueError):
        return None
    if time.time() - started_at > OTP_PENDING_MAX_AGE:
        return None
    user = get_user_model().objects.filter(pk=user_id, is_active=True).first()
    if user is None or not constant_time_compare(auth_hash, user.get_session_auth_hash()):
        return None
    return user


def end_otp_challenge(request: HttpRequest) -> tuple[str | None, bool]:
    """Forget the login waiting for the OTP code, returning its next url and if it interrupted a form."""
    request.session.pop(OTP_PENDING_USER_SESSION_KEY, None)
    data_lost = bool(request.session.pop(OTP_DATA_LOST_SESSION_KEY, None))
    return request.session.pop(OTP_NEXT_URL_SESSION_KEY, None), data_lost


def _reaches_superuser(user: User) -> bool:
    """Check if the user is a superuser, or can switch to one as its delegated or main account."""
    if user.is_superuser:
        return True
    member = getattr(user, "member", None)
    if not member:
        return False
    if member.parent and member.parent.user.is_superuser:
        return True
    return get_user_model().objects.filter(member__parent=member, is_superuser=True).exists()


def on_social_login(request: HttpRequest, user: User, sociallogin: SocialLogin | None = None, **_kwargs: Any) -> None:
    """Exempt from the OTP code a session opened through a trusted social provider."""
    provider = sociallogin.account.provider if sociallogin else None
    if provider not in OTP_EXEMPT_PROVIDERS:
        return
    if provider in UNVERIFIED_EMAIL_PROVIDERS and _reaches_superuser(user):
        return
    mark_second_factor_passed(request, user)


def refuse_social_connect(request: HttpRequest, sociallogin: SocialLogin, **_kwargs: Any) -> None:
    """Refuse to connect a social account to a user with an OTP device.

    An open session would be enough to add a login method that is not asked the code.
    """
    if sociallogin.state.get("process") != AuthProcess.CONNECT or not user_has_device(request.user):
        return
    messages.error(request, _("Remove your authenticator device before connecting another account"))
    raise ImmediateHttpResponse(redirect("security"))
