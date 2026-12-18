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
from unittest.mock import MagicMock, patch

from django.utils import timezone

from larpmanager.cache.config import get_member_config, save_single_config
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.base import Feature
from larpmanager.models.member import Member
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.auth.adapter import MySocialAccountAdapter
from larpmanager.utils.services.easyverein import EasyvereinError, save_easyverein_token
from larpmanager.utils.services.easyverein_member import (
    build_residence_address,
    get_easyverein_claims,
    get_easyverein_groups,
    is_easyverein_association_member,
    is_easyverein_department_member,
    is_easyverein_linked,
    profile_from_claims,
    sync_easyverein_members,
    sync_member_from_login,
)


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
        self.member = self.get_member()
        # The login loads the member from the API: unreachable unless a test says otherwise
        patcher = patch(
            "larpmanager.utils.services.easyverein_member.EasyvereinClient.get",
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
        """A login updates profile fields, link, groups and portrait."""
        mock_get.return_value.headers = {"Content-Type": "image/png"}
        mock_get.return_value.raw.read.return_value = b"\x89PNG"
        Member.objects.filter(pk=self.member.pk).update(profile="")
        self.member.refresh_from_db()

        sync_member_from_login(self.member, {"userinfo": _claims()})

        self.member.refresh_from_db()
        assert (self.member.name, self.member.surname, self.member.nickname) == ("Erika", "Muster", "Eri")
        assert self.member.nationality == "DE"
        assert str(self.member.phone_contact) == "+41791234567"
        assert self.member.residence_address == "CH|CH-BE|Bern|3000|Musterweg|12a"
        assert is_easyverein_linked(self.member.id)
        assert get_member_config(self.member.id, "easyverein_member_id") == "77"
        assert get_member_config(self.member.id, "easyverein_contact_id") == "1001"
        assert "Hauptverein" in get_easyverein_groups(self.member.id)
        assert self.member.profile
        # Pictures are served only with the API token, not with the login token of the member
        assert mock_get.call_args.kwargs["headers"] == {"Authorization": "Bearer token"}

    @patch("requests.sessions.Session.get")
    def test_picture_rules(self, mock_get: MagicMock) -> None:
        """Pictures on other hosts are ignored, and own portraits are never replaced."""
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="https://evil.example.com/a.png")})
        mock_get.assert_not_called()

        Member.objects.filter(pk=self.member.pk).update(profile="member/own.png")
        self.member.refresh_from_db()
        sync_member_from_login(self.member, {"userinfo": _claims()})
        mock_get.assert_not_called()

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
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")})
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
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")})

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
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="", resignation_date="2000-01-01")})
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
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")})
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

    def test_login_without_api_uses_claims(self) -> None:
        """Without the API, the group names of the claims count without dates."""
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")})
        assert get_easyverein_groups(self.member.id) == ["Abteilung A", "Hauptverein", "Orga - Abteilung A"]

    def test_adapter_only_for_easyverein(self) -> None:
        """The adapter synchronizes only EasyVerein logins."""
        sociallogin = MagicMock()
        sociallogin.account.provider = "google"
        sociallogin.account.extra_data = {"userinfo": _claims()}
        MySocialAccountAdapter.sync_easyverein(self.member.user, sociallogin)
        assert not is_easyverein_linked(self.member.id)

        sociallogin.account.provider = "easyverein"
        sociallogin.account.extra_data = {"userinfo": _claims(profile_picture="")}
        MySocialAccountAdapter.sync_easyverein(self.member.user, sociallogin)
        assert is_easyverein_linked(self.member.id)

    def test_adapter_never_blocks_login(self) -> None:
        """Errors during the sync are logged and swallowed."""
        sociallogin = MagicMock()
        sociallogin.account.provider = "easyverein"
        with patch("larpmanager.utils.auth.adapter.sync_member_from_login", side_effect=RuntimeError("boom")):
            MySocialAccountAdapter.sync_easyverein(self.member.user, sociallogin)

    def test_periodic_sync(self) -> None:
        """The periodic sync refreshes groups and marks members missing in EasyVerein as resigned."""
        sync_member_from_login(self.member, {"userinfo": _claims(profile_picture="")})
        other = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        save_single_config(other, "easyverein_member_id", "2002")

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
                "larpmanager.utils.services.easyverein_member.EasyvereinClient.get_all", return_value=[api_member]
            ) as mock_get_all,
            patch("requests.sessions.Session.get") as mock_picture,
        ):
            mock_picture.return_value.headers = {"Content-Type": "image/png"}
            mock_picture.return_value.raw.read.return_value = b"\x89PNG"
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
