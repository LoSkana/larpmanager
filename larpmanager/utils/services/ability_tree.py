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
"""Ability tree: abilities as a graph of prerequisites, with the state of each ability for a character."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from django.db.models import Prefetch, Q

from larpmanager.cache.config import get_event_config
from larpmanager.cache.experience import get_event_exp_exclusives
from larpmanager.models.experience import AbilityExp
from larpmanager.models.form import WritingOption
from larpmanager.models.writing import get_event_elements
from larpmanager.utils.core.sanitize import _sanitize_html
from larpmanager.utils.services.experience import (
    _apply_modifier_cost,
    check_available_ability_exp,
    get_exclusive_blocked_abilities,
    is_creation_closed,
)

STATE_OWNED = "owned"
STATE_AVAILABLE = "available"
STATE_REACHABLE = "reachable"
STATE_LOCKED = "locked"

LOCK_COST = "cost"
LOCK_EXCLUSIVE = "exclusive"
LOCK_UNAVAILABLE = "unavailable"

# Abilities costing at least this much are considered blocked by the organizers, and never shown
BLOCKED_COST = 999


def _abilities_queryset(event_id: int) -> Any:
    """Return the event abilities with type, system, template, prerequisites and requirements loaded."""
    return (
        get_event_elements(event_id, AbilityExp)
        .select_related("typ", "system", "template")
        .prefetch_related(
            Prefetch("prerequisites", queryset=AbilityExp.objects.only("id")),
            Prefetch("requirements", queryset=WritingOption.objects.only("id", "question_id", "name")),
        )
        .order_by("typ__order", "order", "name")
    )


def _requirements_met(ability: AbilityExp, choice_ids: set[int]) -> bool:
    """Return whether the character options satisfy the ability requirements (AND between questions, OR within)."""
    by_question: dict[int, set[int]] = defaultdict(set)
    for option in ability.requirements.all():
        by_question[option.question_id].add(option.id)
    return all(option_ids & choice_ids for option_ids in by_question.values())


def _find_cycle_ids(prereqs_by_id: dict[int, set[int]]) -> set[int]:
    """Return the ids of the abilities that are part of a prerequisite cycle, that is that require themselves."""
    cycle_ids: set[int] = set()
    for ability_id, prereq_ids in prereqs_by_id.items():
        visited: set[int] = set()
        to_visit = list(prereq_ids)
        while to_visit:
            current = to_visit.pop()
            if current == ability_id:
                cycle_ids.add(ability_id)
                break
            if current in visited:
                continue
            visited.add(current)
            to_visit.extend(prereqs_by_id.get(current, ()))
    return cycle_ids


def _missing_closure(ability_id: int, prereqs_by_id: dict[int, set[int]], owned_ids: set[int]) -> set[int]:
    """Return the ability plus all its prerequisites not owned yet, following them transitively."""
    needed: set[int] = set()
    to_visit = [ability_id]
    while to_visit:
        current = to_visit.pop()
        if current in needed or current in owned_ids:
            continue
        needed.add(current)
        to_visit.extend(prereqs_by_id.get(current, ()))
    return needed


def build_character_ability_tree(
    char: Any,
    exp_context: tuple[set[int], set[int], dict[int, list[tuple]], set[int]],
    px_avail_by_system: dict[int, int],
) -> dict[str, Any]:
    """Build the ability tree of a character, with the state of each ability.

    An ability is owned, available (can be bought now), reachable (it can be bought together
    with all its missing prerequisites with the experience available) or locked. Abilities that can
    never be acquired are left out, together with the abilities requiring them: requirements on
    character options not met, creation only once creation is closed, blocked by a filled exclusive
    group, or cost of at least BLOCKED_COST. Costs are computed on the current character state,
    so modifiers may change them after a purchase.

    Returns:
        Dict with the list of nodes and the list of edges, as (prerequisite uuid, ability uuid).

    """
    owned_ids, choice_ids, modifiers_by_ability, faction_ids = exp_context
    creation_closed = is_creation_closed(char)
    exclusive_blocked = get_exclusive_blocked_abilities(char.event_id, owned_ids)
    exclusives = get_event_exp_exclusives(char.event_id) if get_event_config(char.event_id, "exp_exclusives") else []

    abilities = {
        ability.id: ability
        for ability in _abilities_queryset(char.event_id)
        .filter(Q(visible=True) | Q(visible_characters=char) | Q(pk__in=owned_ids), system__hidden=False)
        .distinct()
    }
    prereqs_by_id = {
        ability_id: {p.id for p in ability.prerequisites.all()} for ability_id, ability in abilities.items()
    }
    cycle_ids = _find_cycle_ids(prereqs_by_id)

    for ability in abilities.values():
        _apply_modifier_cost(ability, modifiers_by_ability, owned_ids, choice_ids, faction_ids)

    # Leave out the abilities that can never be acquired, directly or through a prerequisite
    excluded = {
        ability_id
        for ability_id, ability in abilities.items()
        if ability_id not in owned_ids
        and (
            not _requirements_met(ability, choice_ids)
            or (creation_closed and ability.creation_only)
            or ability_id in exclusive_blocked
            or ability.cost >= BLOCKED_COST
        )
    }
    changed = True
    while changed:
        changed = False
        for ability_id, prereq_ids in prereqs_by_id.items():
            if ability_id in excluded or ability_id in owned_ids:
                continue
            if any(prereq_id in excluded for prereq_id in prereq_ids):
                excluded.add(ability_id)
                changed = True
    shown_ids = set(abilities) - excluded

    nodes = []
    for ability_id in shown_ids:
        ability = abilities[ability_id]
        node = _ability_node(ability)
        node["state"], node["reason"], path_ids = _character_ability_state(
            ability,
            abilities,
            prereqs_by_id,
            owned_ids,
            choice_ids,
            px_avail_by_system,
            {"cycle": cycle_ids, "exclusives": exclusives},
        )
        node["path_cost"] = _path_cost(path_ids, abilities)
        node["missing"] = sorted(abilities[pid].name for pid in path_ids if pid != ability_id and pid in shown_ids)
        nodes.append(node)

    edges = [
        [str(abilities[prereq_id].uuid), str(abilities[ability_id].uuid)]
        for ability_id in shown_ids
        for prereq_id in prereqs_by_id[ability_id]
        if prereq_id in shown_ids
    ]
    return {"nodes": nodes, "edges": edges}


def _character_ability_state(
    ability: AbilityExp,
    abilities: dict[int, AbilityExp],
    prereqs_by_id: dict[int, set[int]],
    owned_ids: set[int],
    choice_ids: set[int],
    px_avail_by_system: dict[int, int],
    limits: dict[str, Any],
) -> tuple[str, str, set[int]]:
    """Return the state of an ability for the character, the lock reason, and the abilities to buy to reach it."""
    if ability.id in owned_ids:
        return STATE_OWNED, "", set()

    path_ids = _missing_closure(ability.id, prereqs_by_id, owned_ids)
    lock_reason = _lock_reason(path_ids, abilities, owned_ids, px_avail_by_system, limits)
    if lock_reason:
        return STATE_LOCKED, lock_reason, path_ids

    if path_ids == {ability.id} and check_available_ability_exp(ability, owned_ids, choice_ids):
        return STATE_AVAILABLE, "", path_ids
    return STATE_REACHABLE, "", path_ids


def _lock_reason(
    path_ids: set[int],
    abilities: dict[int, AbilityExp],
    owned_ids: set[int],
    px_avail_by_system: dict[int, int],
    limits: dict[str, Any],
) -> str:
    """Return why the abilities to buy cannot all be obtained, or an empty string if they can."""
    reason = ""
    # A hidden prerequisite, a cycle or an ability without type (not purchasable) makes the ability unreachable
    if any(pid not in abilities or pid in limits["cycle"] or abilities[pid].typ_id is None for pid in path_ids):
        reason = LOCK_UNAVAILABLE
    elif any(
        len(exclusive["abilities"] & (owned_ids | path_ids)) > exclusive["max"] for exclusive in limits["exclusives"]
    ):
        reason = LOCK_EXCLUSIVE
    else:
        cost_by_system: dict[int, int] = defaultdict(int)
        for pid in path_ids:
            cost_by_system[abilities[pid].system_id] += abilities[pid].cost
        if any(cost > px_avail_by_system.get(system_id, 0) for system_id, cost in cost_by_system.items()):
            reason = LOCK_COST
    return reason


def _path_cost(path_ids: set[int], abilities: dict[int, AbilityExp]) -> list[list]:
    """Return the total cost of the abilities to buy, as (system name, cost) pairs, one per system."""
    names_by_system: dict[int, str] = {}
    cost_by_system: dict[int, int] = defaultdict(int)
    for pid in path_ids:
        if pid in abilities:
            names_by_system[abilities[pid].system_id] = abilities[pid].system.name
            cost_by_system[abilities[pid].system_id] += abilities[pid].cost
    return [[names_by_system[system_id], cost] for system_id, cost in cost_by_system.items()]


def _ability_node(ability: AbilityExp) -> dict[str, Any]:
    """Return the data of an ability shared by every tree."""
    return {
        "uuid": str(ability.uuid),
        "name": ability.name,
        "type": str(ability.typ.uuid) if ability.typ else "",
        "type_name": ability.typ.name if ability.typ else "",
        "system": ability.system.name,
        "cost": ability.cost,
        "descr": _sanitize_html(ability.get_description or "", embeds=True),
        "creation_only": ability.creation_only,
    }


def build_event_ability_tree(event_id: int) -> dict[str, Any]:
    """Build the ability tree of an event for organizers, flagging prerequisite cycles.

    Returns:
        Dict with the list of nodes and the list of edges, as (prerequisite uuid, ability uuid).

    """
    abilities = {ability.id: ability for ability in _abilities_queryset(event_id)}
    prereqs_by_id = {
        ability_id: {p.id for p in ability.prerequisites.all()} for ability_id, ability in abilities.items()
    }
    cycle_ids = _find_cycle_ids(prereqs_by_id)

    nodes = []
    for ability_id, ability in abilities.items():
        node = _ability_node(ability)
        node["visible"] = ability.visible
        node["requirements"] = [option.name for option in ability.requirements.all()]
        node["cycle"] = ability_id in cycle_ids
        nodes.append(node)

    edges = [
        [str(abilities[prereq_id].uuid), str(abilities[ability_id].uuid)]
        for ability_id, prereq_ids in prereqs_by_id.items()
        for prereq_id in prereq_ids
        if prereq_id in abilities
    ]
    return {"nodes": nodes, "edges": edges}
