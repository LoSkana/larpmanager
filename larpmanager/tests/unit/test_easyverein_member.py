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

"""Tests for the synchronization of member data from EasyVerein."""

from datetime import date, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import urllib3
from allauth.account.models import EmailAddress
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialLogin
from allauth.socialaccount.providers.base import AuthProcess
from allauth.socialaccount.providers.openid_connect.provider import OpenIDConnectProvider
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import DatabaseError
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from larpmanager.cache.config import get_member_config, save_single_config
from larpmanager.cache.feature import reset_association_features
from larpmanager.forms.social import SocialSignupForm
from larpmanager.models.association import Association, AssociationSkin
from larpmanager.models.base import Feature
from larpmanager.models.member import Member
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.auth.adapter import MySocialAccountAdapter
from larpmanager.utils.services.easyverein.client import (
    EasyvereinClient,
    EasyvereinError,
    encrypt_easyverein_token,
    save_easyverein_token,
)
from larpmanager.utils.services.easyverein.login import EASYVEREIN_OIDC_SESSION_KEY, build_easyverein_app
from larpmanager.utils.services.easyverein.member import (
    _sync_org_members,
    apply_easyverein_profile,
    build_residence_address,
    contact_config_name,
    get_easyverein_claims,
    get_easyverein_groups,
    get_easyverein_managed_fields,
    is_easyverein_active_member,
    is_easyverein_association_member,
    is_easyverein_department_member,
    is_easyverein_linked,
    profile_from_claims,
    sync_easyverein_members,
    sync_member_from_login,
)

ORG = "2143"


def _api_member(groups: tuple[str, ...] = ("Hauptverein", "Abteilung A"), resignation: str | None = None) -> dict:
    """Build an EasyVerein API member with fictitious data, joined long ago."""
    return {
        "id": 77,
        "joinDate": "2012-05-01",
        "resignationDate": resignation,
        "memberGroups": [{"start": "2012-05-01", "end": None, "memberGroup": {"name": name}} for name in groups],
        "contactDetails": {},
    }


def _png() -> bytes:
    """Return the content of a small valid picture."""
    buffer = BytesIO()
    Image.new("RGBA", (4, 4), (200, 10, 10, 128)).save(buffer, format="PNG")
    return buffer.getvalue()


def _request(association_id: int) -> object:
    """Build a request of the login page of an organization, with session and messages."""
    request = RequestFactory().get("/accounts/oidc/easyverein/login/")
    request.association = {"id": association_id}
    request.session = {}
    request._messages = FallbackStorage(request)  # noqa: SLF001
    return request


def _claims(**myself: object) -> dict:
    """Build EasyVerein claims with fictitious data."""
    data = {
        "id": 1001,
        "first_name": "Erika",
        "family_name": "Muster",
        "date_of_birth": "1990-05-17",
        "street": "Musterweg 12a",
        "address_suffix": "",
        "zip": "3000",
        "city": "Bern",
        "state": "Bern",
        "country": "Schweiz",
        "member_groups": ["Hauptverein", "Abteilung A", "Orga - Abteilung A"],
        "resignation_date": None,
        "profile_picture": "https://easyverein.com/app/image/1.png",
        "mobile_phone": "+41 79 123 45 67",
        "private_phone": "+49 30 1234567",
    }
    data.setdefault("org", ORG)
    data.update(myself)
    return {
        "sub": "77",
        "email": "erika@example.com",
        "custom": {"nickname": "Eri", "Nationalit\u00e4t": "Deutsch"},
        "myself": data,
    }


class TestEasyvereinMember(BaseTestCase):
    """Test claims parsing, member update, membership status and periodic sync."""

    def setUp(self) -> None:
        """Enable the integration on the test organization."""
        super().setUp()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)
        save_easyverein_token(self.association.id, "token")
        save_single_config(self.association, "easyverein_orgs", ORG)
        self.member = self.get_member()
        # The login loads the member from the API: unreachable unless a test says otherwise
        patcher = patch(
            "larpmanager.utils.services.easyverein.member.EasyvereinClient.get",
            side_effect=EasyvereinError("offline"),
        )
        self.api_get = patcher.start()
        self.addCleanup(patcher.stop)

    def test_claims_merge_keeps_id_token_values(self) -> None:
        """Empty UserInfo values do not override filled ID token claims."""
        extra_data = {"id_token": {"sub": "1", "custom": {"spitzname": "Eri"}}, "userinfo": {"sub": "1", "custom": ""}}
        assert get_easyverein_claims(extra_data)["custom"] == {"spitzname": "Eri"}

    def test_residence_address(self) -> None:
        """German country and state names become ISO codes, the street is split from the number."""
        assert build_residence_address(_claims()["myself"]) == "CH|CH-BE|Bern|3000|Musterweg|12a"
        assert build_residence_address(_claims(street="Musterweg 12", address_suffix="12")["myself"]) == (
            "CH|CH-BE|Bern|3000|Musterweg|12"
        )
        # Incomplete addresses are not used, as the profile form would reject them
        assert build_residence_address(_claims(zip="")["myself"]) == ""
        assert build_residence_address(_claims(country="Atlantis")["myself"]) == ""

    def test_profile_from_claims(self) -> None:
        """The claims are normalized into profile data."""
        profile = profile_from_claims(_claims())
        assert (profile["member_id"], profile["contact_id"]) == ("77", "1001")
        assert profile["nickname"] == "Eri"
        assert profile["birth_date"] == date(1990, 5, 17)
        assert profile["groups"] == ["Abteilung A", "Hauptverein", "Orga - Abteilung A"]
        assert not profile["resigned"]
        assert profile_from_claims(_claims(resignation_date="2000-01-01"))["resigned"]

    @patch("requests.sessions.Session.get")
    def test_sync_from_login(self, mock_get: MagicMock) -> None:
        """A login updates profile fields, link, organization, groups (from the API) and portrait."""
        self.api_get.side_effect = None
        self.api_get.return_value = _api_member()
        mock_get.return_value.headers = {"Content-Type": "image/png"}
        mock_get.return_value.raw.read.return_value = _png()
        Member.objects.filter(pk=self.member.pk).update(profile="")
        self.member.refresh_from_db()

        sync_member_from_login(self.member, {"userinfo": _claims()}, self.association.id)

        self.member.refresh_from_db()
        assert (self.member.name, self.member.surname, self.member.nickname) == ("Erika", "Muster", "Eri")
        assert self.member.nationality == "DE"
        assert str(self.member.phone_contact) == "+41791234567"
        assert self.member.residence_address == "CH|CH-BE|Bern|3000|Musterweg|12a"
        assert is_easyverein_linked(self.member.id)
        assert get_member_config(self.member.id, "easyverein_member_id") == "77"
        assert get_member_config(self.member.id, "easyverein_org") == ORG
        assert get_member_config(self.member.id, f"easyverein_contact_id_{ORG}") == "1001"
        assert "Hauptverein" in get_easyverein_groups(self.member.id)
        assert self.member.profile
        # Pictures are served only with the API token, not with the login token of the member
        assert mock_get.call_args.kwargs["headers"] == {"Authorization": "Bearer token"}

    @patch("requests.sessions.Session.get")
    def test_picture_rules(self, mock_get: MagicMock) -> None:
        """Pictures on other hosts are ignored, and own portraits are never replaced."""
        sync_member_from_login(
            self.member, {"userinfo": _claims(profile_picture="https://evil.example.com/a.png")}, self.association.id
        )
        mock_get.assert_not_called()

        Member.objects.filter(pk=self.member.pk).update(profile="member/own.png")
        self.member.refresh_from_db()
        sync_member_from_login(self.member, {"userinfo": _claims()}, self.association.id)
        mock_get.assert_not_called()

    @patch("requests.sessions.Session.get")
    def test_interrupted_picture_download(self, mock_get: MagicMock) -> None:
        """A picture whose download breaks while reading is skipped, without failing the sync."""
        self.api_get.side_effect = None
        self.api_get.return_value = _api_member()
        mock_get.return_value.headers = {"Content-Type": "image/png"}
        mock_get.return_value.raw.read.side_effect = urllib3.exceptions.ProtocolError("broken")
        Member.objects.filter(pk=self.member.pk).update(profile="")
        self.member.refresh_from_db()
        sync_member_from_login(self.member, {"userinfo": _claims()}, self.association.id)
        assert is_easyverein_linked(self.member.id)
        assert not get_member_config(self.member.id, "easyverein_picture")

    @patch("requests.sessions.Session.get")
    def test_picture_normalized(self, mock_get: MagicMock) -> None:
        """Pictures are stored as JPEG; files that are not valid images are skipped."""
        self.api_get.side_effect = None
        self.api_get.return_value = _api_member()
        Member.objects.filter(pk=self.member.pk).update(profile="")
        self.member.refresh_from_db()
        for content_type, content in (("image/svg+xml", b"<svg></svg>"), ("image/png", _png()[:40])):
            mock_get.return_value.headers = {"Content-Type": content_type}
            mock_get.return_value.raw.read.return_value = content
            sync_member_from_login(self.member, {"userinfo": _claims()}, self.association.id)
            self.member.refresh_from_db()
            assert not self.member.profile
            assert not get_member_config(self.member.id, "easyverein_picture")

        mock_get.return_value.raw.read.return_value = _png()
        sync_member_from_login(self.member, {"userinfo": _claims()}, self.association.id)
        self.member.refresh_from_db()
        with Image.open(self.member.profile) as image:
            assert image.format == "JPEG"

    def test_managed_fields(self) -> None:
        """Only the fields provided by EasyVerein are managed; a source without a field leaves it as it was."""
        claims = _claims(profile_picture="", street="")
        claims["custom"] = {"nickname": "Eri"}
        sync_member_from_login(self.member, {"userinfo": claims}, self.association.id)
        fields = get_easyverein_managed_fields(self.member.id)
        assert {"name", "surname", "nickname"} <= set(fields)
        assert not {"residence_address", "nationality"} & set(fields)

        apply_easyverein_profile(self.member, {"name": "Erika", "surname": ""})
        fields = get_easyverein_managed_fields(self.member.id)
        assert "nickname" in fields
        assert "surname" not in fields

    def test_member_of_another_organization(self) -> None:
        """A member linked through another EasyVerein organization is no member of this association."""
        self.api_get.side_effect = None
        self.api_get.return_value = _api_member()
        save_single_config(self.association, "easyverein_department_groups", "Abteilung A")
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)
        assert is_easyverein_association_member(self.member.id, self.association.id)
        assert is_easyverein_department_member(self.member.id, self.association.id)
        save_single_config(self.member, "easyverein_org", "999")
        assert not is_easyverein_association_member(self.member.id, self.association.id)
        assert not is_easyverein_department_member(self.member.id, self.association.id)

    def test_phone_and_nickname(self) -> None:
        """Mobile phone first, then landline; invalid or already used numbers are skipped; legacy nickname claim."""
        assert profile_from_claims(_claims())["phone_contact"] == "+41791234567"
        assert profile_from_claims(_claims(mobile_phone=""))["phone_contact"] == "+49301234567"
        assert profile_from_claims(_claims(mobile_phone="123", private_phone=""))["phone_contact"] == ""
        claims = _claims()
        claims["custom"] = {"spitzname": "Old"}
        assert profile_from_claims(claims)["nickname"] == "Old"

        other = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        Member.objects.filter(pk=other.pk).update(phone_contact="+41791234567")
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)
        self.member.refresh_from_db()
        assert str(self.member.phone_contact or "") != "+41791234567"

    def test_nationality(self) -> None:
        """The nationality custom field accepts country codes, names and nationality adjectives."""
        for value, code in [
            ("DE", "DE"),
            ("Deutschland", "DE"),
            ("deutsche", "DE"),
            ("Schweizer", "CH"),
            ("schweizerisch", "CH"),
            ("\u00d6sterreich", "AT"),
            ("\u00f6sterreichische", "AT"),
            ("Italy", "IT"),
            ("Swiss", "CH"),
            ("Mars", ""),
            ("", ""),
        ]:
            claims = _claims()
            claims["custom"] = {"Staatsangeh\u00f6rigkeit": value}
            assert profile_from_claims(claims)["nationality"] == code, value

    def test_membership_status(self) -> None:
        """Association and department membership follow the configured groups."""
        self.api_get.side_effect = None
        self.api_get.return_value = _api_member()
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)

        # Without configured groups, every linked member is an association member
        assert is_easyverein_association_member(self.member.id, self.association.id)
        assert not is_easyverein_department_member(self.member.id, self.association.id)

        save_single_config(self.association, "easyverein_member_groups", "Hauptverein")
        save_single_config(self.association, "easyverein_department_groups", "abteilung a, Abteilung B")
        assert is_easyverein_association_member(self.member.id, self.association.id)
        assert is_easyverein_department_member(self.member.id, self.association.id)

        save_single_config(self.association, "easyverein_department_groups", "Abteilung B")
        assert not is_easyverein_department_member(self.member.id, self.association.id)

        # Resigned members lose every status
        self.api_get.return_value = _api_member(resignation="2000-01-01")
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)
        assert not is_easyverein_association_member(self.member.id, self.association.id)

    def test_dated_groups_and_membership(self) -> None:
        """Groups and membership count from their start (included) until their end (excluded)."""
        today = timezone.localdate()
        yesterday, tomorrow = (today - timedelta(days=1)).isoformat(), (today + timedelta(days=1)).isoformat()
        self.api_get.side_effect = None
        self.api_get.return_value = {
            "id": 77,
            "joinDate": "2012-05-01",
            "resignationDate": None,
            "memberGroups": [
                {"start": "2012-05-01", "end": None, "memberGroup": {"name": "Hauptverein"}},
                {"start": today.isoformat(), "end": None, "memberGroup": {"name": "Abteilung A"}},
                {"start": tomorrow, "end": None, "memberGroup": {"name": "Abteilung B"}},
                {"start": "2012-05-01", "end": today.isoformat(), "memberGroup": {"name": "Abteilung C"}},
                {"start": "2012-05-01", "end": tomorrow, "memberGroup": {"name": "Abteilung D"}},
            ],
            "contactDetails": {},
        }
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)
        assert self.api_get.call_args.args[0] == "member/77/"
        assert get_easyverein_groups(self.member.id) == ["Abteilung A", "Abteilung D", "Hauptverein"]

        save_single_config(self.association, "easyverein_member_groups", "Hauptverein")
        save_single_config(self.association, "easyverein_department_groups", "Abteilung B")
        assert is_easyverein_association_member(self.member.id, self.association.id)
        assert not is_easyverein_department_member(self.member.id, self.association.id)

        # Stored dates are checked when used: a group starting later counts from its start day
        with patch("django.utils.timezone.localdate", return_value=today + timedelta(days=1)):
            assert "Abteilung B" in get_easyverein_groups(self.member.id)
            assert "Abteilung D" not in get_easyverein_groups(self.member.id)
            assert is_easyverein_department_member(self.member.id, self.association.id)

        # Membership: join date reached, resignation date still ahead
        for join, resignation, active in [
            (today.isoformat(), "", True),
            (tomorrow, "", False),
            (yesterday, today.isoformat(), False),
            (yesterday, tomorrow, True),
        ]:
            save_single_config(self.member, "easyverein_join_date", join)
            save_single_config(self.member, "easyverein_resignation_date", resignation)
            assert is_easyverein_association_member(self.member.id, self.association.id) is active, (join, resignation)

    def test_login_without_api_trusts_no_claim_groups(self) -> None:
        """Without the API, groups and membership dates of the claims are not stored, the earlier ones are kept."""
        sync_member_from_login(
            self.member, {"userinfo": _claims(profile_picture="", join_date="2000-01-01")}, self.association.id
        )
        assert is_easyverein_linked(self.member.id)
        assert get_easyverein_groups(self.member.id) == []
        assert not get_member_config(self.member.id, "easyverein_join_date")
        assert not is_easyverein_association_member(self.member.id, self.association.id)

        self.api_get.side_effect = None
        self.api_get.return_value = _api_member()
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)
        self.api_get.side_effect = EasyvereinError("offline")
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)
        assert get_easyverein_groups(self.member.id) == ["Abteilung A", "Hauptverein"]

    def test_login_of_unreached_org_not_read_with_other_token(self) -> None:
        """A member of an organization no token reaches is not looked up with the token of another one."""
        self.api_get.side_effect = None
        self.api_get.return_value = _api_member()
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="", org="999")}, self.association.id)
        self.api_get.assert_not_called()
        assert get_easyverein_groups(self.member.id) == []

    def test_login_does_not_wait_for_the_api(self) -> None:
        """The login uses a client that does not wait; the groups it could not read are read in the background."""
        module = "larpmanager.utils.services.easyverein.member"
        data = {"userinfo": _claims(profile_picture="")}
        with (
            patch(f"{module}.EasyvereinClient", wraps=EasyvereinClient) as login_client,
            patch.object(EasyvereinClient, "get_all", autospec=True, return_value=[_api_member()]) as mock_all,
        ):
            sync_member_from_login(self.member, data, self.association.id)
        login_client.assert_called_once_with(self.association.id, interactive=True)
        assert not mock_all.call_args.args[0].interactive
        assert is_easyverein_association_member(self.member.id, self.association.id)

    def test_adapter_only_for_easyverein(self) -> None:
        """The adapter synchronizes only EasyVerein logins."""
        sociallogin = MagicMock()
        sociallogin.account.provider = "google"
        sociallogin.account.extra_data = {"userinfo": _claims()}
        request = _request(self.association.id)
        MySocialAccountAdapter.sync_easyverein(request, self.member.user, sociallogin)
        assert not is_easyverein_linked(self.member.id)

        sociallogin.account.provider = "easyverein"
        sociallogin.account.extra_data = {"userinfo": _claims(profile_picture="")}
        MySocialAccountAdapter.sync_easyverein(request, self.member.user, sociallogin)
        assert is_easyverein_linked(self.member.id)

    def test_adapter_never_blocks_login(self) -> None:
        """Errors during the sync are logged and swallowed."""
        sociallogin = MagicMock()
        sociallogin.account.provider = "easyverein"
        with patch("larpmanager.utils.auth.adapter.sync_member_from_login", side_effect=RuntimeError("boom")):
            MySocialAccountAdapter.sync_easyverein(_request(self.association.id), self.member.user, sociallogin)

    def test_periodic_sync(self) -> None:
        """The periodic sync refreshes groups and marks members missing in EasyVerein as resigned."""
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)
        other = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        save_single_config(other, "easyverein_member_id", "2002")
        save_single_config(other, "easyverein_org", ORG)

        api_member = {
            "id": 77,
            "resignationDate": None,
            "memberGroups": [{"memberGroup": {"name": "Hauptverein"}}],
            "_profilePicture": "https://easyverein.com/app/image/2.png",
            "contactDetails": {
                "firstName": "Erika",
                "familyName": "Neu",
                "dateOfBirth": "1990-05-17",
                "mobilePhone": "",
                "privatePhone": "+49 30 7654321",
            },
        }
        Member.objects.filter(pk=self.member.pk).update(profile="")
        with (
            patch(
                "larpmanager.utils.services.easyverein.member.EasyvereinClient.get_all", return_value=[api_member]
            ) as mock_get_all,
            patch("requests.sessions.Session.get") as mock_picture,
        ):
            mock_picture.return_value.headers = {"Content-Type": "image/png"}
            mock_picture.return_value.raw.read.return_value = _png()
            assert sync_easyverein_members() == 1

        assert mock_get_all.call_args.args[1]["id__in"] == "2002,77"
        self.member.refresh_from_db()
        assert self.member.surname == "Neu"
        assert str(self.member.phone_contact) == "+49307654321"
        assert self.member.profile
        assert mock_picture.call_args.args[0] == "https://easyverein.com/app/image/2.png"
        assert get_easyverein_groups(self.member.id) == ["Hauptverein"]
        assert get_member_config(other.id, "easyverein_resigned")
        assert not get_member_config(self.member.id, "easyverein_resigned")

    def test_periodic_sync_continues_after_a_failing_member(self) -> None:
        """Data that cannot be saved as it is, or a failing member, do not stop the sync of the others."""
        deleted = self.create_member(user=self.create_user(username="old", email="old@example.com"))
        Member.objects.filter(pk=deleted.pk).update(phone_contact="+49307654321", deleted=timezone.now())
        members = [self.member]
        for name in ("broken", "last"):
            members.append(self.create_member(user=self.create_user(username=name, email=f"{name}@example.com")))
        api_members = []
        for number, member in enumerate(members, start=1):
            save_single_config(member, "easyverein_member_id", str(number))
            save_single_config(member, "easyverein_org", ORG)
            contact = {"firstName": "N" * 150, "familyName": f"New{number}", "privatePhone": "+49 30 7654321"}
            api_members.append({"id": number, "contactDetails": contact})

        def save_profile(member: Member, profile: dict) -> None:
            if member.pk == members[1].pk:
                msg = "broken"
                raise DatabaseError(msg)
            apply_easyverein_profile(member, profile)

        module = "larpmanager.utils.services.easyverein.member"
        with (
            patch(f"{module}.EasyvereinClient.get_all", return_value=api_members),
            patch(f"{module}.apply_easyverein_profile", side_effect=save_profile),
        ):
            assert sync_easyverein_members() == 2
        for member in (members[0], members[2]):
            member.refresh_from_db()
            assert member.name == "N" * 100
            assert member.surname.startswith("New")
            assert str(member.phone_contact or "") != "+49307654321"

    def test_periodic_sync_of_accounts_with_the_same_member(self) -> None:
        """All the accounts linked to the same EasyVerein member are refreshed, also once it is gone."""
        other = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        for member in (self.member, other):
            save_single_config(member, "easyverein_member_id", "77")
            save_single_config(member, "easyverein_org", ORG)
        get_all = "larpmanager.utils.services.easyverein.member.EasyvereinClient.get_all"
        with patch(get_all, return_value=[_api_member()]):
            assert sync_easyverein_members() == 2
        assert get_easyverein_groups(self.member.id) == get_easyverein_groups(other.id) != []
        with patch(get_all, return_value=[]):
            sync_easyverein_members()
        assert get_member_config(self.member.id, "easyverein_resigned")
        assert get_member_config(other.id, "easyverein_resigned")

    def test_periodic_sync_by_organization(self) -> None:
        """Members are read with a token of their organization; without organization or token they are left alone."""
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")}, self.association.id)
        unknown = self.create_member(user=self.create_user(username="unknown", email="unknown@example.com"))
        save_single_config(unknown, "easyverein_member_id", "3003")
        foreign = self.create_member(user=self.create_user(username="foreign", email="foreign@example.com"))
        save_single_config(foreign, "easyverein_member_id", "4004")
        save_single_config(foreign, "easyverein_org", "999")

        with patch(
            "larpmanager.utils.services.easyverein.member.EasyvereinClient.get_all", return_value=[]
        ) as mock_get_all:
            assert sync_easyverein_members() == 0

        assert [call.args[1]["id__in"] for call in mock_get_all.call_args_list] == ["77"]
        assert get_member_config(self.member.id, "easyverein_resigned")
        assert not get_member_config(unknown.id, "easyverein_resigned")
        assert not get_member_config(foreign.id, "easyverein_resigned")


class TestEasyvereinLoginLinking(BaseTestCase):
    """Test that EasyVerein logins link existing accounts only when safe."""

    def setUp(self) -> None:
        """Enable the integration and prepare an existing account with the email of the login."""
        super().setUp()
        AssociationSkin.objects.get_or_create(pk=1, defaults={"name": "Test", "domain": "example.com"})
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)
        save_easyverein_token(self.association.id, "token")
        save_single_config(self.association, "easyverein_orgs", ORG)
        self.existing = self.create_user(username="erika", email="erika@example.com")
        patcher = patch("larpmanager.utils.auth.adapter.sync_member_from_login")
        self.sync = patcher.start()
        self.addCleanup(patcher.stop)

    def _sociallogin(self, org: str = ORG) -> MagicMock:
        """Build a new EasyVerein login with the email of the existing account."""
        sociallogin = MagicMock()
        sociallogin.account.provider = "easyverein"
        sociallogin.account.extra_data = {"userinfo": _claims(org=org)}
        sociallogin.user.id = None
        sociallogin.user.email = "erika@example.com"
        return sociallogin

    def test_untrusted_org_does_not_link_by_email(self) -> None:
        """EasyVerein does not verify emails: without trust no existing account is linked."""
        sociallogin = self._sociallogin()
        MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        sociallogin.connect.assert_not_called()

    def test_trusted_org_links_by_email(self) -> None:
        """A login of a trusted organization is linked to the account with the same email."""
        sociallogin = self._sociallogin()
        request = _request(self.association.id)
        with override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]):
            MySocialAccountAdapter().pre_social_login(request, sociallogin)
        sociallogin.connect.assert_called_once_with(request, self.existing)

    def test_trusted_org_links_the_existing_account_in_allauth(self) -> None:
        """A trusted login creates the social link without creating a second user."""
        request = _request(self.association.id)
        provider = OpenIDConnectProvider(
            request, app=SocialApp(provider="openid_connect", provider_id="easyverein", name="EasyVerein")
        )
        sociallogin = provider.sociallogin_from_response(request, {"userinfo": _claims()})
        sociallogin.lookup()
        with (
            override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]),
            patch.object(SocialAccount, "get_provider", return_value=MagicMock()),
            patch.object(MySocialAccountAdapter, "send_notification_mail"),
        ):
            MySocialAccountAdapter().pre_social_login(request, sociallogin)
        assert sociallogin.user.pk == self.existing.pk
        assert SocialAccount.objects.filter(user=self.existing, provider="easyverein", uid="77").exists()
        assert User.objects.filter(email__iexact="erika@example.com").count() == 1

    def test_other_org_refused(self) -> None:
        """A login from an EasyVerein organization the token of the organization does not reach is refused."""
        sociallogin = self._sociallogin(org="999")
        with override_settings(EASYVEREIN_TRUSTED_ORGS=["999"]), pytest.raises(ImmediateHttpResponse):
            MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        sociallogin.connect.assert_not_called()

    def test_existing_link_of_other_org_refused(self) -> None:
        """Also an account already linked cannot log in through the login of another organization."""
        sociallogin = self._sociallogin(org="999")
        sociallogin.user.id = self.existing.id
        with pytest.raises(ImmediateHttpResponse):
            MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        self.sync.assert_not_called()

    def test_existing_account_linked_to_another_easyverein_org_is_refused(self) -> None:
        """A trusted login cannot replace an existing link to a different EasyVerein organization."""
        self._link_existing(uid="78", org="999")
        sociallogin = self._sociallogin()
        with override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]), pytest.raises(ImmediateHttpResponse):
            MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        sociallogin.connect.assert_not_called()
        self.sync.assert_not_called()

    def test_existing_account_linked_to_same_easyverein_identity_is_allowed(self) -> None:
        """A returning user can still log in when both the organization and member match."""
        save_single_config(self.existing.member, "easyverein_member_id", "77")
        save_single_config(self.existing.member, "easyverein_org", ORG)
        SocialAccount.objects.create(
            user=self.existing, provider="easyverein", uid="77", extra_data={"userinfo": _claims()}
        )
        sociallogin = self._sociallogin()
        sociallogin.user = self.existing
        MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        self.sync.assert_called_once()

    def test_returning_user_can_keep_their_own_old_email_as_username(self) -> None:
        """A user's old username is not a collision with another account."""
        self.existing.username = "erika@example.com"
        self.existing.email = "new-address@example.com"
        self.existing.save(update_fields=["username", "email"])
        save_single_config(self.existing.member, "easyverein_member_id", "77")
        save_single_config(self.existing.member, "easyverein_org", ORG)
        SocialAccount.objects.create(
            user=self.existing, provider="easyverein", uid="77", extra_data={"userinfo": _claims()}
        )
        sociallogin = self._sociallogin()
        sociallogin.user = self.existing
        MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        self.sync.assert_called_once()

    def _callback_login(self, email: str = "erika@example.com", org: str = ORG, **state: str) -> tuple:
        """Run the steps of the login callback up to the adapter checks; return the request and the login."""
        request = _request(self.association.id)
        request.user = self.existing if state else AnonymousUser()
        provider = OpenIDConnectProvider(
            request, app=SocialApp(provider="openid_connect", provider_id="easyverein", name="EasyVerein")
        )
        with override_settings(SOCIALACCOUNT_ADAPTER="larpmanager.utils.auth.adapter.MySocialAccountAdapter"):
            claims = {**_claims(org=org), "email": email}
            sociallogin = provider.sociallogin_from_response(request, {"userinfo": claims})
            sociallogin.state.update(state)
            sociallogin.lookup()
            MySocialAccountAdapter().pre_social_login(request, sociallogin)
        return request, sociallogin

    def _link_existing(self, uid: str = "77", org: str = ORG) -> SocialAccount:
        """Link the existing account to an EasyVerein member, without a saved identity."""
        claims = {**_claims(org=org), "sub": uid}
        return SocialAccount.objects.create(
            user=self.existing, provider="easyverein", uid=uid, extra_data={"userinfo": claims}
        )

    def _save_identity(self, **configs: str) -> None:
        """Save the configs of a synchronized member, linked to the member 77 unless told otherwise."""
        values = {"member_id": "77", "org": ORG, "groups": '["Hauptverein"]', **configs}
        for name, value in values.items():
            save_single_config(self.existing.member, f"easyverein_{name}", value)

    def _connect(self, email: str = "erika@example.com") -> None:
        """Connect the EasyVerein account from the open session of the existing user."""
        request, sociallogin = self._callback_login(email=email, process=AuthProcess.CONNECT)
        with (
            patch.object(SocialAccount, "get_provider", return_value=MagicMock()),
            patch.object(MySocialAccountAdapter, "send_notification_mail"),
        ):
            sociallogin.connect(request, self.existing)

    def test_connected_account_is_synchronized_and_can_log_in(self) -> None:
        """An account connected from an open session is synchronized at once, also if that fails it can log in."""
        self.sync.side_effect = RuntimeError("offline")
        self._connect()
        self.sync.assert_called_once()
        _unused, sociallogin = self._callback_login()
        assert sociallogin.user.pk == self.existing.pk
        assert self.sync.call_count == 2

    def test_connected_again_is_synchronized(self) -> None:
        """Connecting again an account already connected synchronizes the member."""
        self._link_existing()
        self._callback_login(process=AuthProcess.CONNECT)
        self.sync.assert_called_once()

    def test_connect_with_email_of_another_account(self) -> None:
        """The open session identifies the user: the EasyVerein email may belong to somebody else."""
        self.create_user(username="shared@example.com", email="shared@example.com")
        self._connect(email="shared@example.com")
        assert SocialAccount.objects.get(uid="77").user_id == self.existing.pk

    def test_removed_account_forgets_the_member(self) -> None:
        """Removing the social account, also from the admin, clears the data of the EasyVerein member."""
        contact = contact_config_name(ORG)
        save_single_config(self.existing.member, contact, "1001")
        self._save_identity()
        member_id = self.existing.member.id
        assert is_easyverein_active_member(member_id)
        self._link_existing().delete()
        for name in ("easyverein_member_id", "easyverein_org", "easyverein_groups", contact):
            assert get_member_config(member_id, name) == ""
        assert not is_easyverein_active_member(member_id)

    def test_removed_account_keeps_the_picture_url(self) -> None:
        """The portrait is still known to come from EasyVerein, so the next account can replace it."""
        self._save_identity(picture="https://easyverein.com/app/image/1.png")
        self._link_existing().delete()
        assert (
            get_member_config(self.existing.member.id, "easyverein_picture") == "https://easyverein.com/app/image/1.png"
        )

    def test_removed_account_links_the_remaining_one(self) -> None:
        """Without the account synchronized last, the member is linked to the other one of the user."""
        self._link_existing()
        self._save_identity(member_id="78", org="999")
        account = self._link_existing(uid="78", org="999")
        member_id = self.existing.member.id
        with (
            patch("larpmanager.utils.services.easyverein.member.sync_easyverein_member") as sync,
            self.captureOnCommitCallbacks(execute=True),
        ):
            account.delete()
        assert get_member_config(member_id, "easyverein_member_id") == "77"
        assert get_member_config(member_id, "easyverein_org") == ORG
        assert get_member_config(member_id, "easyverein_groups") == ""
        sync.assert_called_once_with(member_id)

    def test_failed_profile_keeps_the_previous_link(self) -> None:
        """If the profile of another member cannot be saved, the data of the previous one is kept."""
        self._save_identity()
        member = self.existing.member
        profile = {"member_id": "78", "org": ORG, "name": "Other"}
        with patch.object(Member, "save", side_effect=DatabaseError), pytest.raises(DatabaseError):
            apply_easyverein_profile(member, profile)
        assert get_member_config(member.id, "easyverein_member_id") == "77"
        assert is_easyverein_active_member(member.id)

    def test_link_by_email_does_not_overwrite_synchronized_data(self) -> None:
        """The member is saved by the login before being synchronized, not after."""
        calls = MagicMock()
        sociallogin = self._sociallogin()
        sociallogin.connect = calls.connect
        with (
            override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]),
            patch.object(MySocialAccountAdapter, "update_member", calls.update_member),
        ):
            MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        assert [call[0] for call in calls.mock_calls] == ["update_member", "connect"]

    def test_removed_account_keeps_the_data_of_another_one(self) -> None:
        """Removing an account does not clear the data written by another one."""
        self._save_identity(member_id="78")
        self._link_existing().delete()
        assert get_member_config(self.existing.member.id, "easyverein_member_id") == "78"

    def test_user_with_linked_account_can_be_deleted(self) -> None:
        """Deleting the user removes the social account without errors."""
        self._save_identity()
        self._link_existing()
        user_id = self.existing.pk
        self.existing.delete()
        assert not SocialAccount.objects.filter(user_id=user_id).exists()

    def test_saved_identity_without_account_is_ignored(self) -> None:
        """A user who disconnected an account before its data was cleared can connect another one."""
        self._save_identity(member_id="78", org="999")
        self._connect()
        assert SocialAccount.objects.filter(user=self.existing, uid="77").exists()

    def test_user_with_two_accounts_can_use_both(self) -> None:
        """A returning login is not compared with the other EasyVerein accounts of the user."""
        self._link_existing()
        self._link_existing(uid="78", org="999")
        self._save_identity(member_id="78", org="999")
        _unused, sociallogin = self._callback_login()
        assert sociallogin.user.pk == self.existing.pk
        self.sync.assert_called_once()

    def test_profile_of_another_member_replaces_the_previous_data(self) -> None:
        """Groups of the member linked before are not kept when the API gives none for the new one."""
        self._save_identity()
        apply_easyverein_profile(self.existing.member, {"member_id": "78", "org": ORG})
        assert get_member_config(self.existing.member.id, "easyverein_member_id") == "78"
        assert get_member_config(self.existing.member.id, "easyverein_groups") == ""

    def test_sync_does_not_restore_a_removed_link(self) -> None:
        """A member disconnected while EasyVerein replies is neither linked again nor marked as resigned."""
        for found in (True, False):
            self._save_identity()
            account = self._link_existing()

            def reply(*_args: object, _account: SocialAccount = account, _found: bool = found) -> list:
                _account.delete()
                return [{"id": 77}] if _found else []

            client = MagicMock()
            client.get_all.side_effect = reply
            member_id = self.existing.member.id
            assert _sync_org_members(client, ORG, ["77"], {"77": [member_id]}) == 0
            assert get_member_config(member_id, "easyverein_member_id") == ""
            assert not get_member_config(member_id, "easyverein_resigned")

    def test_stored_claims_without_org(self) -> None:
        """Claims stored without organization are accepted only if the member has the same one saved."""
        SocialAccount.objects.create(
            user=self.existing, provider="easyverein", uid="77", extra_data={"userinfo": _claims(org="")}
        )
        with pytest.raises(ImmediateHttpResponse):
            self._callback_login()
        self._save_identity()
        self._callback_login()
        self.sync.assert_called_once()

    def test_unverified_secondary_email_is_ignored(self) -> None:
        """An address added by another user and never verified does not block its real owner."""
        EmailAddress.objects.create(user=self.existing, email="victim@example.com", verified=False)
        with override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]):
            request, sociallogin = self._callback_login(email="victim@example.com")
        assert sociallogin.user.id is None
        assert self._signup_form(sociallogin, "victim@example.com").is_valid()
        user = MySocialAccountAdapter().save_user(request, sociallogin)
        assert user.username == "victim@example.com"

    def test_untrusted_org_with_taken_email_gets_the_signup_form(self) -> None:
        """Without trust a taken email is not refused: the signup form asks for another one."""
        self.create_user(username="other", email="ERIKA@example.com")
        self.create_user(username="old@example.com", email="new@example.com")
        for email in ("erika@example.com", "old@example.com"):
            request, sociallogin = self._callback_login(email=email)
            assert sociallogin.user.id is None
            assert not MySocialAccountAdapter().is_auto_signup_allowed(request, sociallogin)
        request, sociallogin = self._callback_login(email="free@example.com")
        assert MySocialAccountAdapter().is_auto_signup_allowed(request, sociallogin)

    @staticmethod
    def _signup_form(sociallogin: SocialLogin, email: str) -> SocialSignupForm:
        """Build the signup form of a social login, filled with an email."""
        return SocialSignupForm({"email": email}, sociallogin=sociallogin)

    def test_signup_form_reports_taken_emails(self) -> None:
        """An email or username of another user is a field error, any letter case."""
        self.create_user(username="old@example.com", email="Upper@example.com")
        _unused, sociallogin = self._callback_login(email="free@example.com")
        for email in ("old@example.com", "upper@example.com"):
            assert "email" in self._signup_form(sociallogin, email).errors
        assert self._signup_form(sociallogin, "free@example.com").is_valid()

    @override_settings(SOCIALACCOUNT_ADAPTER="larpmanager.utils.auth.adapter.MySocialAccountAdapter")
    def test_signup_page_of_the_second_organization(self) -> None:
        """The signup page uses the app of the organization of the login, and stores only the email entered."""
        second = Association.objects.create(name="Second", slug="second", skin_id=1)
        second.features.add(Feature.objects.get(slug="easyverein"))
        reset_association_features(second.id)
        for association, client_id in ((self.association, "c-first"), (second, "c-second")):
            save_single_config(association, "easyverein_oidc_client_id", client_id)
            save_single_config(
                association, "easyverein_oidc_secret", encrypt_easyverein_token(association.id, "secret")
            )
        save_easyverein_token(second.id, "token")
        save_single_config(second, "easyverein_orgs", ORG)

        request = _request(second.id)
        app = build_easyverein_app(second.id)
        sociallogin = OpenIDConnectProvider(request, app=app).sociallogin_from_response(
            request, {"userinfo": _claims()}
        )
        session = self.client.session
        session["socialaccount_sociallogin"] = sociallogin.serialize()
        session[EASYVEREIN_OIDC_SESSION_KEY] = second.id
        session.save()

        url = reverse("socialaccount_signup")
        assert self.client.get(url).status_code == 200
        # A taken email is an error of the form, that can be sent again
        response = self.client.post(url, {"email": "erika@example.com"})
        assert response.status_code == 200
        assert "email" in response.context["form"].errors
        assert self.client.post(url, {"email": "mine@example.com"}).status_code == 302
        user = User.objects.get(username="mine@example.com")
        assert user.email == "mine@example.com"
        assert list(EmailAddress.objects.filter(user=user).values_list("email", flat=True)) == ["mine@example.com"]
        assert self.sync.call_args.args[2] == second.id

    def test_login_after_failed_first_sync(self) -> None:
        """A failed synchronization at signup is repeated at the next login."""
        self.sync.side_effect = RuntimeError("offline")
        request, sociallogin = self._callback_login(email="new@example.com")
        user = MySocialAccountAdapter().save_user(request, sociallogin)
        self.sync.side_effect = None
        _unused, sociallogin = self._callback_login(email="new@example.com")
        assert sociallogin.user.pk == user.pk
        assert self.sync.call_count == 2

    def test_login_with_member_id_without_org(self) -> None:
        """A member linked before the organization was saved can log in."""
        self._link_existing()
        save_single_config(self.existing.member, "easyverein_member_id", "77")
        self._callback_login()
        self.sync.assert_called_once()

    def test_unsynced_account_of_other_org_is_refused(self) -> None:
        """Without a saved identity the stored claims still tell the organization."""
        self._link_existing()
        save_single_config(self.association, "easyverein_orgs", f"{ORG},999")
        with pytest.raises(ImmediateHttpResponse):
            self._callback_login(org="999")
        self.sync.assert_not_called()

    def test_returning_user_with_email_of_another_account(self) -> None:
        """A linked user can log in also when their EasyVerein email belongs to other accounts."""
        self._link_existing()
        self.create_user(username="other", email="shared@example.com")
        self.create_user(username="third", email="SHARED@example.com")
        _unused, sociallogin = self._callback_login(email="shared@example.com")
        assert sociallogin.user.pk == self.existing.pk
        self.sync.assert_called_once()

    def test_connect_without_session_is_left_to_allauth(self) -> None:
        """A connection whose session ended does not fail nor link anything."""
        request = _request(self.association.id)
        request.user = AnonymousUser()
        sociallogin = self._sociallogin()
        sociallogin.state = {"process": AuthProcess.CONNECT}
        with override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]):
            MySocialAccountAdapter().pre_social_login(request, sociallogin)
        sociallogin.connect.assert_not_called()
        self.sync.assert_not_called()

    def test_same_org_different_member_is_refused(self) -> None:
        """A different EasyVerein member cannot replace an existing link in the same organization."""
        self._link_existing(uid="78")
        sociallogin = self._sociallogin()
        with override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]), pytest.raises(ImmediateHttpResponse):
            MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        sociallogin.connect.assert_not_called()

    def test_conflicting_org_is_refused_before_allauth_replaces_stored_claims(self) -> None:
        """A UID reused by another organization cannot overwrite the existing social account's claims."""
        save_single_config(self.existing.member, "easyverein_member_id", "77")
        save_single_config(self.existing.member, "easyverein_org", "999")
        account = SocialAccount.objects.create(
            user=self.existing, provider="easyverein", uid="77", extra_data={"userinfo": _claims(org="999")}
        )
        sociallogin = SocialLogin(
            user=User(),
            account=SocialAccount(provider="easyverein", uid="77", extra_data={"userinfo": _claims()}),
        )
        with pytest.raises(ImmediateHttpResponse):
            MySocialAccountAdapter().populate_user(_request(self.association.id), sociallogin, {})
        account.refresh_from_db()
        assert account.extra_data["userinfo"]["myself"]["org"] == "999"

    @override_settings(SOCIALACCOUNT_ADAPTER="larpmanager.utils.auth.adapter.MySocialAccountAdapter")
    def test_easyverein_email_lookup_waits_for_organization_checks(self) -> None:
        """Allauth must not connect an account by email before checking its EasyVerein organization."""
        sociallogin = SocialLogin(
            user=User(email="erika@example.com"),
            account=SocialAccount(provider="easyverein", uid="new", extra_data={"userinfo": _claims()}),
            email_addresses=[EmailAddress(email="erika@example.com", verified=True)],
            provider=OpenIDConnectProvider(
                _request(self.association.id),
                app=SocialApp(
                    provider="openid_connect",
                    provider_id="easyverein",
                    name="EasyVerein",
                    settings={"email_authentication": True},
                ),
            ),
        )
        with override_settings(SOCIALACCOUNT_ADAPTER="allauth.socialaccount.adapter.DefaultSocialAccountAdapter"):
            sociallogin.lookup()
        assert sociallogin.user.pk == self.existing.pk
        sociallogin.user = User(email="erika@example.com")
        sociallogin.lookup()
        assert sociallogin.user.id is None

    def test_duplicate_email_requires_admin(self) -> None:
        """Ambiguous existing accounts are not automatically merged."""
        self.create_user(username="other", email="ERIKA@example.com")
        sociallogin = self._sociallogin()
        with override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]), pytest.raises(ImmediateHttpResponse):
            MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        sociallogin.connect.assert_not_called()

    def test_email_used_as_another_users_username_requires_admin(self) -> None:
        """An email matching only a different user's username must not link either account."""
        self.create_user(username="erika@example.com", email="someone.else@example.com")
        sociallogin = self._sociallogin()
        with override_settings(EASYVEREIN_TRUSTED_ORGS=[ORG]), pytest.raises(ImmediateHttpResponse):
            MySocialAccountAdapter().pre_social_login(_request(self.association.id), sociallogin)
        sociallogin.connect.assert_not_called()

    def test_new_users_with_same_first_name_use_their_email_as_username(self) -> None:
        """Two people with the same first name get distinct email-based usernames."""
        adapter = MySocialAccountAdapter()
        request = _request(self.association.id)
        provider = OpenIDConnectProvider(
            request, app=SocialApp(provider="openid_connect", provider_id="easyverein", name="EasyVerein")
        )
        for index in (1, 2):
            email = f"robert{index}@example.com"
            claims = {**_claims(), "sub": f"new-{index}", "given_name": "Robert", "email": email}
            sociallogin = provider.sociallogin_from_response(request, {"userinfo": claims})
            sociallogin.lookup()
            adapter.pre_social_login(request, sociallogin)
            user = adapter.save_user(request, sociallogin)
            assert user.username == email
            assert User.objects.get(pk=user.pk).username == email

    def test_email_entered_in_social_signup_form_is_username(self) -> None:
        """An email collected by allauth's signup form is used as the new username too."""
        email = "form@example.com"
        sociallogin = SocialLogin(
            user=User(first_name="Robert"),
            account=SocialAccount(provider="easyverein", uid="form", extra_data={}),
        )
        form = SimpleNamespace(cleaned_data={"email": email})
        user = MySocialAccountAdapter().save_user(_request(self.association.id), sociallogin, form)
        assert user.username == email

    def test_new_user_with_unavailable_email_username_is_refused(self) -> None:
        """Do not generate an ambiguous username when an email is already another user's username."""
        User.objects.create_user(username="taken@example.com", email="different@example.com")
        sociallogin = SocialLogin(
            user=User(first_name="Robert", email="taken@example.com"),
            account=SocialAccount(provider="easyverein", uid="taken", extra_data={}),
        )
        with pytest.raises(ImmediateHttpResponse):
            MySocialAccountAdapter().save_user(_request(self.association.id), sociallogin)
        assert not User.objects.filter(email="taken@example.com").exists()

    def test_new_user_with_invalid_email_username_gets_a_derived_one(self) -> None:
        """An email valid as an address but not as a username gives a unique username derived from it."""
        User.objects.create_user(username="obrien", email="different@example.com")
        sociallogin = SocialLogin(
            user=User(first_name="Robert", email="o'brien@example.com"),
            account=SocialAccount(provider="easyverein", uid="invalid", extra_data={}),
        )
        user = MySocialAccountAdapter().save_user(_request(self.association.id), sociallogin)
        assert user.email == "o'brien@example.com"
        assert user.username.startswith("obrien")
        assert user.username != "obrien"
