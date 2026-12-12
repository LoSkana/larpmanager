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

"""Tests for the ability tree of characters and events"""

from typing import Any

import pytest

from larpmanager.models.base import Feature
from larpmanager.models.event import EventConfig
from larpmanager.models.experience import AbilityExp, AbilityTypeExp, ExclusiveExp, SystemExp
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    WritingChoice,
    WritingOption,
    WritingQuestion,
)
from larpmanager.models.writing import CharacterStatus
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.ability_tree import (
    BLOCKED_COST,
    build_character_ability_tree,
    build_event_ability_tree,
)
from larpmanager.utils.services.experience import build_exp_context, get_available_ability_exp


@pytest.mark.django_db(transaction=True)
class TestAbilityTree(BaseTestCase):
    """Test cases for the states, path costs and edges of the ability tree"""

    def setUp(self) -> None:
        self.event = self.get_event()
        self.event.features.add(self._feature("experience"))
        self.system = self.get_system_exp(self.event)
        self.typ = AbilityTypeExp.objects.create(event=self.event, number=1, name="Skills")
        self.character_obj = self.character(event=self.event)

    @staticmethod
    def _feature(slug: str) -> Feature:
        feature, _created = Feature.objects.get_or_create(slug=slug, defaults={"name": slug, "overall": False})
        return feature

    def _config(self, name: str, value: str = "True") -> None:
        EventConfig.objects.update_or_create(event=self.event, name=name, defaults={"value": value})

    def _ability(self, name: str, cost: int = 1, prereqs: tuple = (), **kwargs: Any) -> AbilityExp:
        number = AbilityExp.objects.filter(event=self.event).count() + 1
        kwargs.setdefault("system", self.system)
        kwargs.setdefault("typ", self.typ)
        ability = AbilityExp.objects.create(event=self.event, name=name, number=number, cost=cost, **kwargs)
        ability.prerequisites.set(prereqs)
        return ability

    def _tree(self, avail: int | dict[int, int]) -> dict[str, dict]:
        px_avail = avail if isinstance(avail, dict) else {self.system.id: avail}
        tree = build_character_ability_tree(self.character_obj, build_exp_context(self.character_obj), px_avail)
        self.edges = {tuple(edge) for edge in tree["edges"]}
        return {node["name"]: node for node in tree["nodes"]}

    def _diamond(self) -> dict[str, AbilityExp]:
        base = self._ability("Medicine", 2)
        advanced = self._ability("Advanced Medicine", 3, prereqs=(base,))
        magic = self._ability("Magic (journeyman)", 4, prereqs=(base,))
        gallstones = self._ability("Summon Gallstones", 5, prereqs=(advanced, magic))
        return {"base": base, "advanced": advanced, "magic": magic, "gallstones": gallstones}

    def test_diamond_counts_shared_prerequisite_once(self) -> None:
        """The path cost includes every missing prerequisite once, even when shared"""
        self._diamond()
        nodes = self._tree(14)

        self.assertEqual(nodes["Medicine"]["state"], "available")
        self.assertEqual(nodes["Advanced Medicine"]["state"], "reachable")
        self.assertEqual(nodes["Advanced Medicine"]["path_cost"], [["XP", 5]])
        gallstones = nodes["Summon Gallstones"]
        self.assertEqual(gallstones["state"], "reachable")
        self.assertEqual(gallstones["path_cost"], [["XP", 14]])
        self.assertEqual(gallstones["missing"], ["Advanced Medicine", "Magic (journeyman)", "Medicine"])

    def test_ability_without_type_is_locked(self) -> None:
        """An ability without type cannot be bought, so it and the abilities requiring it are locked"""
        base = self._ability("Untyped", 1, typ=None)
        self._ability("Follow up", 1, prereqs=(base,))
        nodes = self._tree(10)

        self.assertEqual(nodes["Untyped"]["state"], "locked")
        self.assertEqual(nodes["Untyped"]["reason"], "unavailable")
        self.assertEqual(nodes["Follow up"]["state"], "locked")
        self.assertEqual(nodes["Follow up"]["reason"], "unavailable")

    def test_path_too_expensive_is_locked(self) -> None:
        """An ability whose path costs more than the available experience is locked"""
        self._diamond()
        nodes = self._tree(13)

        self.assertEqual(nodes["Summon Gallstones"]["state"], "locked")
        self.assertEqual(nodes["Summon Gallstones"]["reason"], "cost")
        self.assertEqual(nodes["Magic (journeyman)"]["state"], "reachable")

    def test_owned_prerequisites_and_edges(self) -> None:
        """Owned abilities are marked, and abilities whose prerequisites are owned become available"""
        abilities = self._diamond()
        self.character_obj.exp_ability_list.add(abilities["base"], abilities["advanced"])
        nodes = self._tree(9)

        self.assertEqual(nodes["Medicine"]["state"], "owned")
        self.assertEqual(nodes["Advanced Medicine"]["state"], "owned")
        self.assertEqual(nodes["Magic (journeyman)"]["state"], "available")
        self.assertEqual(nodes["Summon Gallstones"]["state"], "reachable")
        self.assertEqual(nodes["Summon Gallstones"]["missing"], ["Magic (journeyman)"])
        self.assertIn((str(abilities["advanced"].uuid), str(abilities["gallstones"].uuid)), self.edges)
        self.assertIn((str(abilities["base"].uuid), str(abilities["magic"].uuid)), self.edges)
        self.assertEqual(len(self.edges), 4)

    def test_available_matches_purchase_list(self) -> None:
        """The available state matches the abilities the character can buy"""
        self._diamond()
        self._ability("Expensive", 50)
        nodes = self._tree(10)

        available = {a.name for a in get_available_ability_exp(self.character_obj, {self.system.id: 10})}
        self.assertEqual({name for name, node in nodes.items() if node["state"] == "available"}, available)

    def test_cost_checked_per_system(self) -> None:
        """Path costs are summed and checked separately for each experience system"""
        karma = SystemExp.objects.create(event=self.event, number=2, name="Karma")
        base = self._ability("Meditation", 3)
        blessing = self._ability("Blessing", 4, prereqs=(base,), system=karma)

        nodes = self._tree({self.system.id: 3, karma.id: 4})
        self.assertEqual(nodes["Blessing"]["state"], "reachable")
        self.assertCountEqual(nodes["Blessing"]["path_cost"], [["XP", 3], ["Karma", 4]])

        nodes = self._tree({self.system.id: 2, karma.id: 10})
        self.assertEqual(nodes["Blessing"]["state"], "locked")
        self.assertEqual(blessing.system_id, karma.id)

    def test_unmet_requirements_hidden_with_dependents(self) -> None:
        """Abilities whose requirements are not met are left out, with the abilities that need them"""
        question = WritingQuestion.objects.create(
            event=self.event, name="race", applicable=QuestionApplicable.CHARACTER, typ=BaseQuestionType.SINGLE
        )
        elf = WritingOption.objects.create(event=self.event, question=question, name="Elf")
        dwarf = WritingOption.objects.create(event=self.event, question=question, name="Dwarf")
        WritingChoice.objects.create(element_id=self.character_obj.id, question=question, option=dwarf)

        elven_magic = self._ability("Elven magic", 1)
        elven_magic.requirements.set([elf])
        self._ability("High elven magic", 1, prereqs=(elven_magic,))
        stonecraft = self._ability("Stonecraft", 1)
        stonecraft.requirements.set([dwarf])

        nodes = self._tree(10)
        self.assertNotIn("Elven magic", nodes)
        self.assertNotIn("High elven magic", nodes)
        self.assertEqual(nodes["Stonecraft"]["state"], "available")

    def test_hidden_prerequisite_locks(self) -> None:
        """An ability needing a prerequisite not visible to the character is locked"""
        secret = self._ability("Secret art", 1, visible=False)
        self._ability("Master of secrets", 1, prereqs=(secret,))

        nodes = self._tree(10)
        self.assertNotIn("Secret art", nodes)
        self.assertEqual(nodes["Master of secrets"]["state"], "locked")
        self.assertEqual(nodes["Master of secrets"]["reason"], "unavailable")
        self.assertEqual(self.edges, set())

    def test_cycle_locks_and_is_flagged(self) -> None:
        """Abilities in a prerequisite cycle are locked for characters and flagged for organizers"""
        first = self._ability("Chicken", 1)
        second = self._ability("Egg", 1, prereqs=(first,))
        first.prerequisites.set([second])
        self._ability("Omelette", 1, prereqs=(second,))

        nodes = self._tree(10)
        for name in ("Chicken", "Egg", "Omelette"):
            self.assertEqual(nodes[name]["state"], "locked", name)
            self.assertEqual(nodes[name]["reason"], "unavailable", name)

        orga_nodes = {node["name"]: node for node in build_event_ability_tree(self.event.id)["nodes"]}
        self.assertTrue(orga_nodes["Chicken"]["cycle"])
        self.assertTrue(orga_nodes["Egg"]["cycle"])
        self.assertFalse(orga_nodes["Omelette"]["cycle"])

    def test_exclusive_group_on_path(self) -> None:
        """A path that would exceed an exclusive group maximum is locked, a filled group hides the others"""
        self._config("exp_exclusives")
        fire = self._ability("Fire school", 1)
        water = self._ability("Water school", 1)
        self._ability("Steam", 1, prereqs=(fire, water))
        exclusive = ExclusiveExp.objects.create(event=self.event, name="Schools", number=1, max_count=1)
        exclusive.abilities.set([fire, water])

        nodes = self._tree(10)
        self.assertEqual(nodes["Fire school"]["state"], "available")
        self.assertEqual(nodes["Steam"]["state"], "locked")
        self.assertEqual(nodes["Steam"]["reason"], "exclusive")

        self.character_obj.exp_ability_list.add(fire)
        nodes = self._tree(10)
        self.assertEqual(nodes["Fire school"]["state"], "owned")
        self.assertNotIn("Water school", nodes)
        self.assertNotIn("Steam", nodes)

    def test_creation_only_after_approval(self) -> None:
        """Creation only abilities not owned are hidden with their dependents once the character is approved"""
        self.event.features.add(self._feature("user_character"))
        self._config("user_character_approval")
        noble = self._ability("Noble birth", 1, creation_only=True)
        self._ability("Court intrigue", 1, prereqs=(noble,))
        heritage = self._ability("Heritage", 1, creation_only=True)
        self._ability("Ancestral call", 1, prereqs=(heritage,))

        nodes = self._tree(10)
        self.assertEqual(nodes["Noble birth"]["state"], "available")
        self.assertEqual(nodes["Court intrigue"]["state"], "reachable")

        self.character_obj.exp_ability_list.add(heritage)
        self.character_obj.status = CharacterStatus.APPROVED
        self.character_obj.save()

        nodes = self._tree(10)
        self.assertNotIn("Noble birth", nodes)
        self.assertNotIn("Court intrigue", nodes)
        self.assertEqual(nodes["Heritage"]["state"], "owned")
        self.assertEqual(nodes["Ancestral call"]["state"], "available")

    def test_blocked_cost_hidden_with_dependents(self) -> None:
        """Abilities with the blocked cost are hidden with their dependents"""
        forbidden = self._ability("Forbidden lore", BLOCKED_COST)
        self._ability("Dark ritual", 1, prereqs=(forbidden,))
        self._ability("Rare art", BLOCKED_COST - 1)

        nodes = self._tree(10)
        self.assertNotIn("Forbidden lore", nodes)
        self.assertNotIn("Dark ritual", nodes)
        self.assertEqual(nodes["Rare art"]["state"], "locked")
        self.assertEqual(nodes["Rare art"]["reason"], "cost")

    def test_event_tree_lists_every_ability(self) -> None:
        """The organizer tree lists hidden abilities too, with requirements and edges"""
        abilities = self._diamond()
        self._ability("Secret art", 1, visible=False)

        tree = build_event_ability_tree(self.event.id)
        nodes = {node["name"]: node for node in tree["nodes"]}
        self.assertEqual(len(nodes), 5)
        self.assertFalse(nodes["Secret art"]["visible"])
        self.assertEqual(len(tree["edges"]), 4)
        self.assertIn([str(abilities["magic"].uuid), str(abilities["gallstones"].uuid)], tree["edges"])
