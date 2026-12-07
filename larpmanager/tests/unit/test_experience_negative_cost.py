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

"""Tests for abilities with negative cost, that grant experience points."""

from typing import Any
from unittest.mock import patch

import pytest
from django.test import RequestFactory

from larpmanager.models.base import Feature
from larpmanager.models.experience import AbilityExp
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.experience import calculate_character_experience_points, compute_exp_avail_by_system
from larpmanager.views.user.character import character_abilities_del


@pytest.mark.django_db(transaction=True)
class TestExperienceNegativeCost(BaseTestCase):
    """Test cases for negative cost abilities."""

    def setUp(self) -> None:
        """Create an event with the experience feature and a character."""
        self.event = self.get_event()
        feature, _created = Feature.objects.get_or_create(
            slug="experience", defaults={"name": "experience", "overall": False}
        )
        self.event.features.add(feature)
        self.system = self.get_system_exp(self.event)
        self.run = self.get_run()
        self.character = self.character(event=self.event)

    def _ability(self, name: str, cost: int) -> AbilityExp:
        number = AbilityExp.objects.filter(event=self.event).count() + 1
        return AbilityExp.objects.create(event=self.event, name=name, number=number, system=self.system, cost=cost)

    def _undo(self, ability: AbilityExp) -> Any:
        """Call the player undo view for the given ability, inside its undo window."""
        context = {"event": self.event, "run": self.run, "character": self.character}
        request = RequestFactory().get("/")
        request.user = self.get_member().user
        with (
            patch("larpmanager.views.user.character.check_char_abilities", return_value=context),
            patch("larpmanager.views.user.character.get_undo_abilities", return_value=[ability.uuid]),
            patch("larpmanager.views.user.character.messages") as mock_messages,
        ):
            character_abilities_del(request, self.run.get_slug(), str(self.character.uuid), str(ability.uuid))
        return mock_messages

    def test_negative_cost_grants_experience(self) -> None:
        """A negative cost ability increases the available experience points."""
        flaw = self._ability("Derangement", -3)
        self.character.exp_ability_list.add(flaw)
        self.assertEqual(compute_exp_avail_by_system(self.character)[self.system.id], 3)

    def test_negative_cost_not_free(self) -> None:
        """Only abilities with cost exactly 0 are automatically assigned."""
        self._ability("Derangement", -3)
        free = self._ability("Common sense", 0)
        calculate_character_experience_points(self.character)
        self.assertEqual(set(self.character.exp_ability_list.all()), {free})

    def test_undo_blocked_when_granted_experience_spent(self) -> None:
        """Removing a negative cost ability is refused if its experience points were spent."""
        flaw = self._ability("Derangement", -3)
        sword = self._ability("Swordplay", 3)
        self.character.exp_ability_list.add(flaw, sword)

        mock_messages = self._undo(flaw)

        mock_messages.error.assert_called_once()
        mock_messages.success.assert_not_called()
        self.assertEqual(set(self.character.exp_ability_list.all()), {flaw, sword})

    def test_undo_allowed_when_granted_experience_unspent(self) -> None:
        """Removing a negative cost ability is allowed if its experience points are still available."""
        flaw = self._ability("Derangement", -3)
        self.character.exp_ability_list.add(flaw)

        mock_messages = self._undo(flaw)

        mock_messages.success.assert_called_once()
        self.assertFalse(self.character.exp_ability_list.exists())
