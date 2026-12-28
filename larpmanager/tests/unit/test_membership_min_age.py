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

"""Tests of the minimum age required to members by the organization."""

from datetime import date
from unittest.mock import patch

from larpmanager.cache.config import save_single_config
from larpmanager.forms.member import ProfileForm
from larpmanager.models.member import Membership
from larpmanager.tests.unit.base import BaseTestCase

TODAY = date(2026, 6, 15)


class TestMembershipMinAge(BaseTestCase):
    """The profile form rejects the birth dates under the minimum age."""

    def _is_rejected(
        self, birth_date: date, *, min_age: str = "18", features: tuple[str, ...] = ("membership",)
    ) -> bool:
        """Return whether the profile form reports an error on the birth date."""
        association = self.get_association()
        save_single_config(association, "membership_age", min_age)

        member = self.get_member()
        context = {
            "association_id": association.id,
            "members_fields": ["birth_date"],
            "features": features,
            "membership": Membership.objects.filter(member=member).first(),
        }
        form = ProfileForm(instance=member, context=context, data={"birth_date": birth_date.isoformat()})
        with patch("larpmanager.forms.member.timezone.localdate", return_value=TODAY):
            form.is_valid()
        return "birth_date" in form.errors

    def test_underage_rejected(self) -> None:
        """A member turning 18 tomorrow is rejected."""
        assert self._is_rejected(date(2008, 6, 16))

    def test_of_age_accepted(self) -> None:
        """A member is accepted from the day of the 18th birthday."""
        assert not self._is_rejected(date(2008, 6, 15))
        assert not self._is_rejected(date(1990, 1, 1))

    def test_no_minimum_age(self) -> None:
        """Any age is accepted without a minimum age, or without the membership feature."""
        assert not self._is_rejected(date(2020, 1, 1), min_age="")
        assert not self._is_rejected(date(2020, 1, 1), features=())
