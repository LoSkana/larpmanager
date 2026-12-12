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

"""Tests of the legal gender choices of members, which depend on the country"""

from typing import Any

import pytest
from django.core.exceptions import ValidationError

from larpmanager.forms.member import ProfileForm
from larpmanager.models.member import GenderChoices, Membership
from larpmanager.tests.unit.base import BaseTestCase


@pytest.mark.django_db
class TestLegalGender(BaseTestCase):
    """Legal gender offers the entries of the official documents of the member's country"""

    def _form(self, *, nationality: str | None, association_country: str, with_nationality: bool = True, **kwargs: Any):
        """Profile form of a member with the given nationality, in an organization of the given country"""
        association = self.get_association()
        association.nationality = association_country
        association.mandatory_fields = ""
        association.optional_fields = ""
        association.save()

        member = self.get_member()
        member.nationality = nationality
        member.save()

        fields = ["gender", "nationality"] if with_nationality else ["gender"]
        context = {
            "association_id": association.id,
            "members_fields": fields,
            "features": [],
            "membership": Membership.objects.filter(member=member).first(),
        }
        return ProfileForm(instance=member, context=context, **kwargs)

    @staticmethod
    def _offered(form: ProfileForm) -> list[str]:
        return [value for value, _label in form.fields["gender"].choices if value]

    def test_choices(self) -> None:
        """Every legal gender can be stored"""
        assert [value for value, _label in GenderChoices.choices] == ["m", "f", "d", "i", "u", "x"]

    def test_member_accepts_all_choices(self) -> None:
        """Every choice is valid for a member, other values are rejected"""
        member = self.get_member()
        field = member._meta.get_field("gender")  # noqa: SLF001  # Django model metadata
        for value in ("m", "f", "d", "i", "u", "x"):
            member.gender = field.clean(value, member)
            member.save()
            member.refresh_from_db()
            assert member.gender == value

        # "o" was the former "Other", so it must not be reused
        for value in ("o", "z"):
            with pytest.raises(ValidationError):
                field.clean(value, member)

    def test_choices_by_nationality(self) -> None:
        """The member's nationality decides the choices, whatever the organization's country"""
        assert self._offered(self._form(nationality="IT", association_country="de")) == ["m", "f"]
        assert self._offered(self._form(nationality="DE", association_country="it")) == ["m", "f", "d", "x"]
        assert self._offered(self._form(nationality="AT", association_country="it")) == ["m", "f", "d", "i", "u", "x"]
        assert self._offered(self._form(nationality="CH", association_country="de")) == ["m", "f"]
        assert self._offered(self._form(nationality="FR", association_country="de")) == ["m", "f"]

    def test_organization_country_fallback(self) -> None:
        """Without nationality, the organization's country decides"""
        assert self._offered(self._form(nationality=None, association_country="de")) == ["m", "f", "d", "x"]
        assert self._offered(self._form(nationality=None, association_country="it")) == ["m", "f"]
        assert self._offered(self._form(nationality=None, association_country="")) == ["m", "f"]
        form = self._form(nationality="DE", association_country="it", with_nationality=False)
        assert self._offered(form) == ["m", "f", "d", "x"]

    def test_posted_nationality(self) -> None:
        """A nationality changed in the same form decides which values are accepted"""
        form = self._form(nationality="IT", association_country="it", data={"gender": "d", "nationality": "DE"})
        form.is_valid()
        assert "gender" not in form.errors

        form = self._form(nationality="DE", association_country="de", data={"gender": "d", "nationality": "IT"})
        form.is_valid()
        assert "gender" in form.errors

    def test_saved_value_kept(self) -> None:
        """The saved value stays offered when the nationality no longer lists it"""
        member = self.get_member()
        member.gender = GenderChoices.DIVERSE
        member.save()
        assert self._offered(self._form(nationality="IT", association_country="it")) == ["m", "f", "d"]
