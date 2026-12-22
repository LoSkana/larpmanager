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
"""Tests for the relationship cache sections: relations are changed, then the cache is read."""

from collections.abc import Callable
from typing import Any

from django.core.cache import cache
from django.test import override_settings

# Import signals module to register signal handlers
import larpmanager.models.signals  # noqa: F401
from larpmanager.cache.experience import get_event_exp_cache
from larpmanager.cache.rels import get_event_rels_cache
from larpmanager.models.base import Feature, FeatureModule
from larpmanager.models.event import Event
from larpmanager.models.experience import AbilityExp, CriterionExp, DeliveryExp, ModifierExp, RuleExp
from larpmanager.models.form import WritingOption, WritingQuestion
from larpmanager.models.writing import Faction, Plot, Prologue, SpeedLarp
from larpmanager.tests.unit.base import BaseTestCase


class TestRelationshipCacheSections(BaseTestCase):
    """Every change of a cached relation, from either side, must be visible on the next read."""

    def setUp(self) -> None:
        """Create the objects at both ends of each cached relation."""
        super().setUp()
        cache.clear()
        self.event = self.get_event()
        self.system = self.get_system_exp(self.event)
        self.hero = self.character(event=self.event)
        self.base_ability = self.create_ability("Base")
        self.faction = Faction.objects.create(name="Faction", event=self.event, number=1)
        self.question = WritingQuestion.objects.create(event=self.event, name="Question", description="Test")
        self.option = WritingOption.objects.create(event=self.event, question=self.question, name="Option")

    def create_ability(self, name: str, event: Event | None = None) -> AbilityExp:
        """Create an ability, by default in the test event."""
        return AbilityExp.objects.create(name=name, cost=1, event=event or self.event, system=self.system)

    def enable_writing_features(self) -> None:
        """Activate the features of the writing elements cached with their characters."""
        module, _created = FeatureModule.objects.get_or_create(name="Test writing", defaults={"order": 1})
        for slug in ("character", "faction", "plot", "speedlarp", "prologue"):
            feature, _created = Feature.objects.get_or_create(
                slug=slug, defaults={"name": slug, "module": module, "order": 1, "overall": False}
            )
            self.event.features.add(feature)
        cache.clear()

    def get_exp_relations(self) -> list[tuple[str, Any, str, str, Any]]:
        """Return section, item, field, cached key and related object of the experience relations."""
        ability = self.create_ability("Ability")
        delivery = DeliveryExp.objects.create(name="Delivery", amount=1, event=self.event, system=self.system)
        modifier = ModifierExp.objects.create(name="Modifier", cost=1, event=self.event)
        rule = RuleExp.objects.create(name="Rule", event=self.event, field=self.question)
        criterion = CriterionExp.objects.create(name="Criterion", event=self.event, system=self.system)
        return [
            ("abilities", ability, "characters", "character_rels", self.hero),
            ("abilities", ability, "prerequisites", "prerequisite_rels", self.base_ability),
            ("abilities", ability, "requirements", "requirement_rels", self.option),
            ("deliveries", delivery, "characters", "character_rels", self.hero),
            ("modifiers", modifier, "abilities", "ability_rels", self.base_ability),
            ("modifiers", modifier, "prerequisites", "prerequisite_rels", self.base_ability),
            ("modifiers", modifier, "requirements", "requirement_rels", self.option),
            ("modifiers", modifier, "factions", "faction_rels", self.faction),
            ("rules", rule, "abilities", "ability_rels", self.base_ability),
            ("criterions", criterion, "prerequisites", "prerequisite_rels", self.base_ability),
            ("criterions", criterion, "requirements", "requirement_rels", self.option),
            ("criterions", criterion, "factions", "faction_rels", self.faction),
        ]

    def check_changes(self, item: Any, field: str, related: Any, check: Callable[[bool], None]) -> None:
        """Apply every kind of change to a relation from both sides, checking the cache after each."""
        forward = getattr(item, field)
        backward = getattr(related, item._meta.get_field(field).remote_field.get_accessor_name())  # noqa: SLF001
        # Drop what was cached before the item was created
        cache.clear()
        check(False)
        for manager, other in ((forward, related), (backward, item)):
            manager.add(other)
            check(True)
            manager.remove(other)
            check(False)
            manager.add(other)
            check(True)
            manager.clear()
            check(False)

    def check_exp_relations(self) -> None:
        """Check the changes of all experience relations."""
        for section, item, field, key, related in self.get_exp_relations():

            def check(
                linked: bool, section: str = section, item: Any = item, key: str = key, related: Any = related
            ) -> None:
                rels = get_event_exp_cache(self.event.id)[section][item.id][key]
                self.assertEqual(rels["list"], [(related.uuid, related.name)] if linked else [])

            with self.subTest(section=section, field=field):
                self.check_changes(item, field, related, check)

    def test_exp_relations_refreshed_by_task(self) -> None:
        """Experience relations are refreshed by the background task."""
        self.check_exp_relations()

    @override_settings(AUTO_BACKGROUND_TASKS=False)
    def test_exp_relations_resolved_on_read(self) -> None:
        """Experience relations are up to date even before the background task runs."""
        self.check_exp_relations()

    def check_writing_relations(self) -> None:
        """Check the changes of all writing relations, on both the element and the character."""
        self.enable_writing_features()
        for section, model, key in (
            ("factions", Faction, "faction_rels"),
            ("plots", Plot, "plot_rels"),
            ("speedlarps", SpeedLarp, "speedlarp_rels"),
            ("prologues", Prologue, "prologue_rels"),
        ):
            extra = {"typ": 1, "station": 1} if model is SpeedLarp else {}
            item = model.objects.create(name=section, event=self.event, number=10, **extra)

            def check(linked: bool, section: str = section, item: Any = item, key: str = key) -> None:
                cached = get_event_rels_cache(self.event.id)
                self.assertEqual(cached[section][item.id]["character_rels"]["count"], int(linked))
                self.assertEqual(cached["characters"][self.hero.id][key]["count"], int(linked))

            with self.subTest(section=section):
                self.check_changes(item, "characters", self.hero, check)

    def test_writing_relations_refreshed_by_task(self) -> None:
        """Writing relations are refreshed by the background task."""
        self.check_writing_relations()

    @override_settings(AUTO_BACKGROUND_TASKS=False)
    def test_writing_relations_resolved_on_read(self) -> None:
        """Writing relations are up to date even before the background task runs."""
        self.check_writing_relations()

    @override_settings(AUTO_BACKGROUND_TASKS=False)
    def test_change_from_character_of_child_event(self) -> None:
        """A character of a campaign event refreshes the abilities inherited from the parent event."""
        child = self.create_event(name="Child", slug="child-event", parent=self.event)
        character = self.character(event=child, name="Child hero")
        ability = self.create_ability("Inherited")
        cache.clear()
        get_event_exp_cache(child.id)

        character.exp_ability_list.add(ability)

        rels = get_event_exp_cache(child.id)["abilities"][ability.id]["character_rels"]
        self.assertEqual(rels["list"], [(character.uuid, character.name)])
