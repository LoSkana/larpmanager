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

"""Tests of the legal gender choices of members"""

import pytest
from django.core.exceptions import ValidationError

from larpmanager.models.member import GenderChoices
from larpmanager.tests.unit.base import BaseTestCase


@pytest.mark.django_db
class TestLegalGender(BaseTestCase):
    """Legal gender accepts every entry possible on official documents"""

    def test_choices(self) -> None:
        """Male, female, diverse and no gender entry are offered"""
        assert [value for value, _label in GenderChoices.choices] == ["m", "f", "d", "x"]

    def test_member_accepts_all_choices(self) -> None:
        """Every choice is valid for a member, other values are rejected"""
        member = self.get_member()
        field = member._meta.get_field("gender")  # noqa: SLF001  # Django model metadata
        for value in ("m", "f", "d", "x"):
            member.gender = field.clean(value, member)
            member.save()
            member.refresh_from_db()
            assert member.gender == value

        with pytest.raises(ValidationError):
            field.clean("o", member)
