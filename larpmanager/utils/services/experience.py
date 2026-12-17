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
from __future__ import annotations

import html
import json
import re
from collections import defaultdict
from decimal import Decimal, Overflow, localcontext
from typing import Any

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils.html import escape, strip_tags

from larpmanager.cache.config import get_event_config, save_all_element_configs, save_single_config
from larpmanager.cache.experience import get_event_exp_calls, get_event_exp_exclusives, get_event_exp_systems
from larpmanager.cache.feature import get_event_features
from larpmanager.cache.rels import get_character_faction_ids_cached
from larpmanager.models.event import Event
from larpmanager.models.experience import (
    AbilityExp,
    CriterionExp,
    DeliveryExp,
    ModifierExp,
    Operation,
    RuleExp,
)
from larpmanager.models.form import (
    QuestionApplicable,
    WritingAnswer,
    WritingChoice,
    WritingOption,
    WritingQuestion,
    WritingQuestionType,
    parse_quantity,
)
from larpmanager.models.writing import (
    Character,
    CharacterConfig,
    CharacterStatus,
    Faction,
    get_event_class_parent,
    get_event_elements,
)
from larpmanager.utils.core.guard import experience_recalc_deferred, is_experience_recalc_deferred
from larpmanager.utils.larpmanager.tasks import background_auto

_CRITERION_OPERATIONS = {
    Operation.ADDITION: lambda tot, amt: int(tot + amt),
    Operation.SUBTRACTION: lambda tot, amt: int(tot - amt),
    Operation.MULTIPLICATION: lambda tot, amt: int(tot * amt),
    Operation.DIVISION: lambda tot, amt: int(tot / amt) if amt != 0 else tot,
}


def _get_character_faction_ids(character: Any) -> set[int]:
    """Return the set of faction IDs the character belongs to."""
    return get_character_faction_ids_cached(character)


def build_exp_context(
    character: Any,
) -> tuple[set[int], set[int], dict[int, list[tuple[int, set[int], set[int], set[int]]]], set[int]]:
    """Build context for character experience point calculations.

    Gathers character abilities, choices, modifiers and factions with optimized queries
    to create the foundation for EXP cost and availability calculations.

    Args:
        character: Character instance for which to build the EXP context.

    Returns:
        A tuple containing:
        - Set of ability IDs already learned by the character
        - Set of option IDs selected for the character
        - Dictionary mapping ability IDs to lists of modifier tuples (cost, prerequisites, requirements, factions)
        - Set of faction IDs the character belongs to

    """
    # Get all abilities already learned by the character
    current_character_abilities = set(character.exp_ability_list.values_list("pk", flat=True))

    # Get the options selected for the character from writing choices
    current_character_choices = set(
        WritingChoice.objects.filter(
            element_id=character.id,
            question__applicable=QuestionApplicable.CHARACTER,
        ).values_list("option_id", flat=True),
    )

    # Check if modifiers are enabled for this event; return empty if disabled
    if not get_event_config(character.event_id, "exp_modifiers"):
        return current_character_abilities, current_character_choices, {}, set()

    character_faction_ids = _get_character_faction_ids(character)

    # Cache modifiers_by_ability on the character instance so within the same request
    # don't re-run the modifier prefetch queries.
    modifiers_by_ability = getattr(character, "_exp_modifiers_by_ability_cache", None)
    if modifiers_by_ability is None:
        # Get all modifiers
        all_modifiers = (
            get_event_elements(character.event_id, ModifierExp)
            .only("id", "order", "cost")
            .order_by("order")
            .prefetch_related(
                Prefetch("abilities", queryset=AbilityExp.objects.only("id")),
                Prefetch("prerequisites", queryset=AbilityExp.objects.only("id")),
                Prefetch("requirements", queryset=WritingOption.objects.only("id", "question_id")),
                Prefetch("factions", queryset=Faction.objects.only("id")),
            )
        )

        # Build mapping for cost, prerequisites, requirements, and factions by ability
        modifiers_by_ability = defaultdict(list)
        for modifier in all_modifiers:
            ability_ids = [ability.id for ability in modifier.abilities.all()]
            prerequisite_ids = {ability.id for ability in modifier.prerequisites.all()}
            faction_ids = {faction.id for faction in modifier.factions.all()}

            # Group requirements by question: AND between questions, OR within each question
            requirements_by_question: dict[int, set[int]] = defaultdict(set)
            for option in modifier.requirements.all():
                requirements_by_question[option.question_id].add(option.id)

            # Map each ability to its applicable modifiers
            payload = (modifier.cost, prerequisite_ids, dict(requirements_by_question), faction_ids)
            for ability_id in ability_ids:
                modifiers_by_ability[ability_id].append(payload)

        setattr(character, "_exp_modifiers_by_ability_cache", modifiers_by_ability)  # noqa: B010

    return current_character_abilities, current_character_choices, modifiers_by_ability, character_faction_ids


def _apply_modifier_cost(
    ability: Any,
    modifiers_by_ability_id: dict[int, list[tuple]],
    character_ability_ids: set[int],
    character_choice_ids: set[int],
    character_faction_ids: set[int] | None = None,
) -> None:
    """Apply the first matching modifier cost to an ability.

    Iterates through modifiers for the given ability and applies the cost from
    the first modifier whose prerequisites, requirements and factions are satisfied.

    Args:
        ability: Ability object to modify.
        modifiers_by_ability_id: Mapping of ability IDs to lists of (cost, prereq_ids, req_ids, faction_ids) tuples.
        character_ability_ids: Set of ability IDs the character currently has.
        character_choice_ids: Set of choice IDs the character currently has.
        character_faction_ids: Set of faction IDs the character currently belongs to.

    """
    character_faction_ids = character_faction_ids or set()
    # Look only at modifiers for this specific ability
    for cost, prerequisite_ability_ids, required_choice_ids, required_faction_ids in modifiers_by_ability_id.get(
        ability.id, ()
    ):
        # Check if ability prerequisites are met
        if prerequisite_ability_ids and not prerequisite_ability_ids.issubset(character_ability_ids):
            continue
        # Check if choice requirements are met (AND between questions, OR within each question)
        if required_choice_ids and not all(
            bool(option_ids & character_choice_ids) for option_ids in required_choice_ids.values()
        ):
            continue
        # Check if character is in all required factions (empty = applies to all)
        if required_faction_ids and not required_faction_ids.issubset(character_faction_ids):
            continue
        # Apply the cost from the first valid modifier
        ability.cost = cost
        break  # First valid wins


def _get_current_abilities(
    character: Any,
    current_character_abilities: set[int],
    current_character_choices: set[int],
    modifiers_by_ability: dict[int, list[tuple]],
    character_faction_ids: set[int],
) -> list:
    """Get current abilities with modified costs.

    Args:
        character: Character instance.
        current_character_abilities: Set of ability IDs the character currently has.
        current_character_choices: Set of choice IDs the character currently has.
        modifiers_by_ability: Mapping of ability IDs to modifier tuples.
        character_faction_ids: Set of faction IDs the character belongs to.

    Returns:
        List of abilities with modified costs applied.

    """
    abilities_queryset = (
        character.exp_ability_list.select_related("system", "typ", "template")
        .only(
            "id",
            "name",
            "typ__name",
            "typ__uuid",
            "cost",
            "system_id",
            "system__name",
            "uuid",
            "descr",
            "template__descr",
        )
        .order_by("typ__order", "order", "name")
    )
    abilities_with_modified_costs = []
    for ability in abilities_queryset:
        _apply_modifier_cost(
            ability,
            modifiers_by_ability,
            current_character_abilities,
            current_character_choices,
            character_faction_ids,
        )
        abilities_with_modified_costs.append(ability)
    return abilities_with_modified_costs


def _get_available_abilities(
    char: Any,
    current_character_abilities: set[int],
    current_character_choices: set[int],
    modifiers_by_ability: dict[int, list[tuple]],
    px_avail_by_system: dict[int, int],
    character_faction_ids: set[int],
    *,
    visible_only: bool = True,
) -> list:
    """Get available abilities for purchase.

    Args:
        char: Character instance.
        current_character_abilities: Set of ability IDs the character currently has.
        current_character_choices: Set of choice IDs the character currently has.
        modifiers_by_ability: Mapping of ability IDs to modifier tuples.
        px_avail_by_system: Mapping of system_id to available EXP points for that system.
        character_faction_ids: Set of faction IDs the character belongs to.
        visible_only: If True, only return abilities visible to the character.

    Returns:
        List of AbilityExp instances the character can purchase.

    """
    qs = get_event_elements(char.event_id, AbilityExp).exclude(pk__in=current_character_abilities)
    if visible_only:
        qs = qs.filter(Q(visible=True) | Q(visible_characters=char), system__hidden=False).distinct()
    if is_creation_closed(char):
        qs = qs.exclude(creation_only=True)
    exclusive_blocked = get_exclusive_blocked_abilities(char.event_id, current_character_abilities)
    if exclusive_blocked:
        qs = qs.exclude(pk__in=exclusive_blocked)
    all_abilities = (
        qs.select_related("typ", "system")
        .order_by("name")
        .prefetch_related(
            Prefetch("prerequisites", queryset=AbilityExp.objects.only("id")),
            Prefetch("requirements", queryset=WritingOption.objects.only("id", "question_id")),
        )
    )

    available_abilities = []
    for ability in all_abilities:
        if not check_available_ability_exp(ability, current_character_abilities, current_character_choices):
            continue
        _apply_modifier_cost(
            ability,
            modifiers_by_ability,
            current_character_abilities,
            current_character_choices,
            character_faction_ids,
        )
        if ability.cost > px_avail_by_system.get(ability.system_id, 0):
            continue
        available_abilities.append(ability)

    return available_abilities


def is_creation_closed(character: Character) -> bool:
    """Return whether creation-only abilities are closed for a character, approved under the review process."""
    if character.status != CharacterStatus.APPROVED:
        return False
    if "user_character" not in get_event_features(character.event_id):
        return False
    return bool(get_event_config(character.event_id, "user_character_approval"))


def get_exclusive_blocked_abilities(event_id: int, character_ability_ids: set[int]) -> set[int]:
    """Return the ids of abilities blocked because their exclusive group already reached its maximum."""
    if not get_event_config(event_id, "exp_exclusives"):
        return set()

    blocked_ids: set[int] = set()
    for exclusive in get_event_exp_exclusives(event_id):
        if len(exclusive["abilities"] & character_ability_ids) >= exclusive["max"]:
            blocked_ids |= exclusive["abilities"] - character_ability_ids
    return blocked_ids


def get_ability_exclusive_labels(event_id: int, character_ability_ids: set[int]) -> dict[int, list[str]]:
    """Return, for each ability in an exclusive group, the group labels with owned and maximum count."""
    if not get_event_config(event_id, "exp_exclusives"):
        return {}

    labels: dict[int, list[str]] = defaultdict(list)
    for exclusive in get_event_exp_exclusives(event_id):
        owned_count = len(exclusive["abilities"] & character_ability_ids)
        label = f"{exclusive['name']} ({owned_count}/{exclusive['max']})"
        for ability_id in exclusive["abilities"]:
            labels[ability_id].append(label)
    return labels


def get_free_abilities(char: Character) -> list:
    """Return the list of free abilities for a character."""
    config_name = _free_abilities_cache_key()
    config_value = char.get_config(config_name)
    return json.loads(config_value)


def _free_abilities_cache_key() -> str:
    """Return cache key for free abilities."""
    return "free_abilities"


def set_free_abilities(char: Character, frees: list[int]) -> None:
    """Save free abilities for a character."""
    config_name = _free_abilities_cache_key()
    save_single_config(char, config_name, json.dumps(frees))


def _auto_buy_abilities(
    character: Any,
    current_character_abilities: set[int],
    current_character_choices: set[int],
    modifiers_by_ability: dict[int, list[tuple]],
    px_avail_by_system: dict[int, int],
    character_faction_ids: set[int],
) -> set[int]:
    """Automatically buy the most expensive available ability in a loop.

    Repeatedly selects and assigns the most expensive ability the character can
    afford, until no affordable non-free abilities remain.

    Args:
        character: Character instance to assign abilities to.
        current_character_abilities: Set of ability IDs the character currently has.
        current_character_choices: Set of choice IDs the character currently has.
        modifiers_by_ability: Mapping of ability IDs to modifier tuples.
        px_avail_by_system: Mapping of system_id to available EXP points for that system.
        character_faction_ids: Set of faction IDs the character belongs to.

    Returns:
        Updated set of ability IDs the character now has.

    """
    while True:
        available = _get_available_abilities(
            character,
            current_character_abilities,
            current_character_choices,
            modifiers_by_ability,
            px_avail_by_system,
            character_faction_ids,
        )
        # Only consider abilities with a cost > 0 (free ones are handled separately)
        affordable = [a for a in available if a.cost > 0]
        if not affordable:
            break
        most_expensive = max(affordable, key=lambda a: a.cost)
        character.exp_ability_list.add(most_expensive)
        current_character_abilities = current_character_abilities | {most_expensive.id}
        px_avail_by_system[most_expensive.system_id] = (
            px_avail_by_system.get(most_expensive.system_id, 0) - most_expensive.cost
        )

    return current_character_abilities


def _fetch_criterions(character: Any) -> list:
    """Fetch and materialise CriterionExp queryset for a character's event."""
    return list(
        get_event_elements(character.event_id, CriterionExp)
        .select_related("system")
        .order_by("order")
        .prefetch_related(
            Prefetch("prerequisites", queryset=AbilityExp.objects.only("id")),
            Prefetch("requirements", queryset=WritingOption.objects.only("id", "question_id")),
            Prefetch("factions", queryset=Faction.objects.only("id")),
        )
    )


def _apply_criterion_exp(
    character: Any,
    deliveries_by_system: dict[int, int],
    current_character_abilities: set[int] | None = None,
    current_character_choices: set[int] | None = None,
    criterions: list | None = None,
) -> None:
    """Apply all matching CriterionExp rules to deliveries_by_system in order."""
    if not get_event_config(character.event_id, "exp_criterions"):
        return

    if criterions is None:
        criterions = _fetch_criterions(character)

    ability_ids = current_character_abilities or set()
    choice_ids = current_character_choices or set()
    faction_ids = _get_character_faction_ids(character)
    quantities = _get_character_quantities(character, criterions)

    for criterion in criterions:
        required_faction_ids = {faction.id for faction in criterion.factions.all()}
        if not check_available_ability_exp(criterion, ability_ids, choice_ids, faction_ids, required_faction_ids):
            continue

        # A per unit criterion applies its operation once for each unit entered in its quantity field
        amount = criterion.amount
        if criterion.per_unit_id:
            units = quantities.get(criterion.per_unit_id, 0)
            if not units:
                continue
            amount = _per_unit_amount(amount, criterion.operation, units)

        system_id = criterion.system_id
        current_total = deliveries_by_system.get(system_id, 0)
        op_func = _CRITERION_OPERATIONS.get(criterion.operation)
        if op_func:
            deliveries_by_system[system_id] = op_func(current_total, amount)


# Bound of the amount of a per unit rule or criterion, as the units entered by players may be unlimited
_MAX_PER_UNIT_AMOUNT = Decimal(10**8)


def _per_unit_amount(amount: Decimal, operation: str, units: int) -> Decimal:
    """Return the amount equal to applying the operation once for each unit, bounded in magnitude.

    A multiplicative amount is kept between 1 / bound and bound, an additive one below bound.
    """
    amount = Decimal(amount)
    with localcontext() as context:
        context.traps[Overflow] = False
        if operation not in (Operation.MULTIPLICATION, Operation.DIVISION):
            return max(min(amount * units, _MAX_PER_UNIT_AMOUNT), -_MAX_PER_UNIT_AMOUNT)
        factor = amount**units
    if not factor:
        return factor
    magnitude = max(min(abs(factor), _MAX_PER_UNIT_AMOUNT), 1 / _MAX_PER_UNIT_AMOUNT)
    return magnitude.copy_sign(factor)


def _get_character_quantities(character: Any, elements: list) -> dict[int, int]:
    """Return question id -> quantity entered by the character, for the quantity fields used by criterions or rules."""
    question_ids = {element.per_unit_id for element in elements if element.per_unit_id}
    if not question_ids:
        return {}
    answers = WritingAnswer.objects.filter(
        element_id=character.id, question_id__in=question_ids, question__deleted__isnull=True
    )
    return {question_id: parse_quantity(text) for question_id, text in answers.values_list("question_id", "text")}


def _build_deliveries_by_system(
    character: Any,
    systems: list,
    starting_experience_points: int,
    current_character_abilities: set[int] | None = None,
    current_character_choices: set[int] | None = None,
    criterions: list | None = None,
) -> dict[int, int]:
    """Fetch deliveries, apply starting XP and criteria. Returns system->total dict."""
    deliveries_by_system: dict[int, int] = {}
    for delivery in character.exp_delivery_list.select_related("system").all():
        deliveries_by_system[delivery.system_id] = deliveries_by_system.get(delivery.system_id, 0) + delivery.amount
    if systems:
        first_system_id = systems[0].id
        deliveries_by_system[first_system_id] = deliveries_by_system.get(first_system_id, 0) + int(
            starting_experience_points
        )
    _apply_criterion_exp(
        character, deliveries_by_system, current_character_abilities, current_character_choices, criterions
    )
    return deliveries_by_system


def _build_px_avail_by_system(
    character: Any,
    current_abilities: list,
    starting_experience_points: int,
    current_character_abilities: set[int] | None = None,
    current_character_choices: set[int] | None = None,
    criterions: list | None = None,
) -> dict[int, int]:
    """Build a mapping of system_id -> available EXP points.

    Args:
        character: Character instance.
        current_abilities: List of current abilities with costs (must have .system_id).
        starting_experience_points: Global starting EXP added to the first system found.
        current_character_abilities: Set of ability IDs the character currently has.
        current_character_choices: Set of choice IDs the character currently has.
        criterions: Pre-fetched CriterionExp list; fetched from DB if None.

    Returns:
        Dict mapping system_id to available EXP points.

    """
    systems = get_event_exp_systems(character.event_id)
    if not systems:
        return {}

    deliveries_by_system = _build_deliveries_by_system(
        character,
        systems,
        starting_experience_points,
        current_character_abilities,
        current_character_choices,
        criterions,
    )

    used_by_system: dict[int, int] = {}
    for ability in current_abilities:
        used_by_system[ability.system_id] = used_by_system.get(ability.system_id, 0) + ability.cost

    px_avail_by_system: dict[int, int] = {}
    for system in systems:
        tot = deliveries_by_system.get(system.id, 0)
        used = used_by_system.get(system.id, 0)
        px_avail_by_system[system.id] = tot - used

    return px_avail_by_system


def _build_experience_data(
    character: Any,
    current_abilities: list,
    starting_experience_points: int,
    current_character_abilities: set[int] | None = None,
    current_character_choices: set[int] | None = None,
    criterions: list | None = None,
) -> dict:
    """Build experience data dict with global and per-system values.

    Args:
        character: Character instance.
        current_abilities: List of current abilities with costs.
        starting_experience_points: Global starting EXP.
        current_character_abilities: Set of ability IDs the character currently has.
        current_character_choices: Set of choice IDs the character currently has.
        criterions: Pre-fetched CriterionExp list; fetched from DB if None.

    Returns:
        Dict with exp_tot/exp_used/exp_avail and per-system keys.

    """
    systems = get_event_exp_systems(character.event_id)

    deliveries_by_system = _build_deliveries_by_system(
        character,
        systems,
        starting_experience_points,
        current_character_abilities,
        current_character_choices,
        criterions,
    )

    used_by_system: dict[int, int] = {}
    for ability in current_abilities:
        used_by_system[ability.system_id] = used_by_system.get(ability.system_id, 0) + ability.cost

    experience_data: dict = {}
    total_tot = 0
    total_used = 0
    for system in systems:
        tot = deliveries_by_system.get(system.id, 0)
        used = used_by_system.get(system.id, 0)
        avail = tot - used
        total_tot += tot
        total_used += used
        sys_uuid = str(system.uuid)
        experience_data[f"exp_tot_{sys_uuid}"] = tot
        experience_data[f"exp_used_{sys_uuid}"] = used
        experience_data[f"exp_avail_{sys_uuid}"] = avail

    # Global aggregates for backward compatibility
    experience_data["exp_tot"] = total_tot
    experience_data["exp_used"] = total_used
    experience_data["exp_avail"] = total_tot - total_used

    return experience_data


def calculate_character_experience_points(character: Any) -> None:
    """Update character experience points and apply ability calculations."""
    if "experience" not in get_event_features(character.event_id):
        return

    # Free-ability / auto-buy ability m2m changes below would otherwise re-trigger
    # this same recompute via the m2m_changed signal, duplicating all its queries.
    with experience_recalc_deferred():
        starting_experience_points = get_event_config(character.event_id, "exp_start")

        # Automatically obtain abilities with cost 0
        (
            current_character_abilities,
            current_character_choices,
            modifiers_by_ability,
            character_faction_ids,
            current_abilities,
        ) = _handle_free_abilities(character)

        # Get current abilities, with updated cost (need system_id for per-system grouping)
        # _handle_free_abilities already computed this list unless abilities were removed after
        if current_abilities is None:
            current_abilities = _get_current_abilities(
                character,
                current_character_abilities,
                current_character_choices,
                modifiers_by_ability,
                character_faction_ids,
            )

        # Pre-fetch criterions once so the auto-buy loop and final data build share the same list.
        criterions: list | None = None
        if get_event_config(character.event_id, "exp_criterions"):
            criterions = _fetch_criterions(character)

        # Auto-buy abilities if configured; loop until convergence so that criterion
        # bonuses unlocked by auto-bought abilities are reflected in subsequent iterations.
        if get_event_config(character.event_id, "exp_auto_buy"):
            while True:
                px_avail_by_system = _build_px_avail_by_system(
                    character,
                    current_abilities,
                    starting_experience_points,
                    current_character_abilities,
                    current_character_choices,
                    criterions,
                )
                new_abilities = _auto_buy_abilities(
                    character,
                    current_character_abilities,
                    current_character_choices,
                    modifiers_by_ability,
                    px_avail_by_system,
                    character_faction_ids,
                )
                if new_abilities == current_character_abilities:
                    break
                current_character_abilities = new_abilities
                current_abilities = _get_current_abilities(
                    character,
                    current_character_abilities,
                    current_character_choices,
                    modifiers_by_ability,
                    character_faction_ids,
                )

        experience_data = _build_experience_data(
            character,
            current_abilities,
            starting_experience_points,
            current_character_abilities,
            current_character_choices,
            criterions,
        )

        save_all_element_configs(character, experience_data)

        apply_rules_computed(character, current_character_abilities)


def _handle_free_abilities(
    character: Any,
) -> tuple[set[int], set[int], dict[int, list[tuple]], set[int], list | None]:
    """Handle free abilities that characters should automatically receive.

    Args:
        character: Character instance to process.

    Returns:
        Same tuple as before, plus a fifth element: the current-abilities list
        (with modified costs) matching the returned ability set, or None if the
        caller must rebuild it because abilities were removed after it was computed.

    """
    free_ability_ids = get_free_abilities(character)

    # Build EXP context
    current_character_abilities, current_character_choices, modifiers_by_ability, character_faction_ids = (
        build_exp_context(character)
    )

    # if the automatic acquisition of cost 0 abilities is disabled, keep what already assigned
    if get_event_config(character.event_id, "exp_no_free"):
        return current_character_abilities, current_character_choices, modifiers_by_ability, character_faction_ids, None

    # look for available ability with cost 0, and not already in the free list: get them!
    # Use a dict with 0 for all systems (we only want cost=0 abilities here)
    zero_avail: dict[int, int] = defaultdict(int)
    newly_added_ids: set[int] = set()
    visible_to_character_ids = set(character.exp_ability_visible.values_list("pk", flat=True))
    for ability in _get_available_abilities(
        character,
        current_character_abilities,
        current_character_choices,
        modifiers_by_ability,
        zero_avail,
        character_faction_ids,
        visible_only=False,
    ):
        if (
            ability.cost == 0
            and ability.id not in free_ability_ids
            and (ability.visible or ability.system.hidden or ability.id in visible_to_character_ids)
        ):
            # Abilities granted in this same loop may have filled an exclusive group
            if newly_added_ids and ability.id in get_exclusive_blocked_abilities(
                character.event_id, current_character_abilities | newly_added_ids
            ):
                continue
            character.exp_ability_list.add(ability)
            free_ability_ids.append(ability.id)
            newly_added_ids.add(ability.id)

    # Update context with newly added abilities
    updated_character_abilities = current_character_abilities | newly_added_ids

    # look for current abilities with cost non 0, yet got in the past as free: remove them!
    all_removed_ids: set[int] = set()
    current_abilities_list = _get_current_abilities(
        character, updated_character_abilities, current_character_choices, modifiers_by_ability, character_faction_ids
    )
    for ability in current_abilities_list:
        if ability.cost > 0 and ability.id in free_ability_ids:
            removed_ability_ids = remove_char_ability(character, ability.id)
            free_ability_ids = list(set(free_ability_ids) - set(removed_ability_ids))
            all_removed_ids |= removed_ability_ids

    set_free_abilities(character, free_ability_ids)

    final_character_abilities = updated_character_abilities - all_removed_ids
    # if abilities were removed, current_abilities_list is stale; caller must rebuild it
    if all_removed_ids:
        current_abilities_list = None
    return (
        final_character_abilities,
        current_character_choices,
        modifiers_by_ability,
        character_faction_ids,
        current_abilities_list,
    )


def get_current_ability_exp(
    character: Character,
    exp_context: tuple[set[int], set[int], dict[int, list[tuple]], set[int]] | None = None,
) -> list[AbilityExp]:
    """Get current abilities with modified costs for a character.

    Retrieves character abilities and applies cost modifications based on
    character context including current abilities, choices, and modifiers.

    Args:
        character: The character to get abilities for
        exp_context: Optional pre-built result of `build_exp_context(character)`,
         to avoid rebuilding the modifiers/factions queries twice.

    Returns:
        List of abilities with modified costs applied

    """
    if exp_context is None:
        exp_context = build_exp_context(character)
    current_character_abilities, current_character_choices, modifiers_by_ability, character_faction_ids = exp_context
    return _get_current_abilities(
        character, current_character_abilities, current_character_choices, modifiers_by_ability, character_faction_ids
    )


def check_available_ability_exp(
    ability: Any,
    current_char_abilities: Any,
    current_char_choices: Any,
    current_char_factions: set[int] | None = None,
    required_faction_ids: set[int] | None = None,
) -> bool:
    """Check if an ability is available based on prerequisites, requirements and factions.

    Prerequisites: all must be met (AND).
    Requirements: grouped by writing question field - all fields must be satisfied (AND between fields),
    but within each field at least one option must be selected (OR within field).
    Factions: if required_faction_ids is provided and not empty, the character must be in all
    of those factions (AND); empty or not provided means it applies to all factions.
    """
    # Check prerequisites: all must be in current abilities (AND)
    prerequisite_ids = {a.id for a in ability.prerequisites.all()}
    if not prerequisite_ids.issubset(current_char_abilities):
        return False

    # Group requirements by question (AND between questions, OR within each question)
    requirements_by_question: dict[int, set[int]] = defaultdict(set)
    for option in ability.requirements.all():
        requirements_by_question[option.question_id].add(option.id)

    if not all(bool(option_ids & current_char_choices) for option_ids in requirements_by_question.values()):
        return False

    # Check factions, if the caller supplied any to check against
    return not required_faction_ids or required_faction_ids.issubset(current_char_factions or set())


def get_available_ability_exp(
    char: Any,
    px_avail_by_system: dict[int, int] | None = None,
    exp_context: tuple[set[int], set[int], dict[int, list[tuple]], set[int]] | None = None,
    *,
    refresh_abilities: bool = False,
) -> list:
    """Get list of abilities available for purchase with character's EXP.

    Retrieves all abilities visible to the character that the character can purchase,
    based on its available EXP points, prerequisites, and requirements. Applies cost modifiers
    and filters out unaffordable abilities.

    Args:
        char: Character instance to check abilities for
        px_avail_by_system: Mapping of system_id to available EXP. If None,
            built from character's additional data.
        exp_context: Optional pre-built result of `build_exp_context(char)`,
         to avoid rebuilding the modifiers/factions queries twice.
        refresh_abilities: If True and exp_context is provided, re-read the
         character's current ability IDs instead of trusting the ones baked
         into exp_context (use after acquiring a lock on the character, to
         check availability against up-to-date state without re-running the
         modifiers/choices/factions queries).

    Returns:
        List of AbilityExp instances that the character can purchase with their
        current EXP and that meet all prerequisites and requirements

    """
    if exp_context is None:
        exp_context = build_exp_context(char)
    current_character_abilities, current_character_choices, modifiers_by_ability, character_faction_ids = exp_context
    if refresh_abilities:
        current_character_abilities = set(char.exp_ability_list.values_list("pk", flat=True))

    if px_avail_by_system is None:
        add_char_addit(char)
        px_avail_by_system = build_exp_avail_by_system_from_addit(char)

    return _get_available_abilities(
        char,
        current_character_abilities,
        current_character_choices,
        modifiers_by_ability,
        px_avail_by_system,
        character_faction_ids,
    )


def build_exp_avail_by_system_from_addit(char: Any) -> dict[int, int]:
    """Build px_avail_by_system dict from character addit data.

    Args:
        char: Character instance with populated addit dict.

    Returns:
        Dict mapping system_id to available EXP points.

    """
    systems = get_event_exp_systems(char.event_id)
    px_avail_by_system: dict[int, int] = {}
    for system in systems:
        avail_key = f"exp_avail_{system.uuid}"
        px_avail_by_system[system.id] = int(char.addit.get(avail_key, 0))
    return px_avail_by_system


def compute_exp_avail_by_system(char: Any) -> dict[int, int]:
    """Compute available EXP per system from the character's abilities as stored now, without saving it."""
    exp_context = build_exp_context(char)
    current_character_abilities, current_character_choices, _modifiers, _factions = exp_context
    return _build_px_avail_by_system(
        char,
        get_current_ability_exp(char, exp_context),
        get_event_config(char.event_id, "exp_start"),
        current_character_abilities,
        current_character_choices,
    )


def on_experience_characters_m2m_changed(
    sender: Any,  # noqa: ARG001
    instance: DeliveryExp | None,
    action: str,
    pk_set: set | None,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    """Handle m2m changes for experience-character relationships."""
    # Only process relevant m2m actions
    if action not in {"post_add", "post_remove", "post_clear"}:
        return

    # A deferred caller (e.g. CharacterForm.save()) will trigger its own recompute
    # once all related data is in place; skip scheduling a redundant one here.
    if is_experience_recalc_deferred():
        return

    # Handle direct Character instance updates
    if isinstance(instance, Character):
        calculate_character_experience_points_bgk(instance.id)
    else:
        # Get character IDs from pk_set or instance relationship
        char_ids = list(pk_set) if pk_set else list(instance.characters.values_list("id", flat=True))
        calculate_character_experience_points_bgk(char_ids)


def on_ability_visible_characters_m2m_changed(
    sender: Any,  # noqa: ARG001
    instance: AbilityExp | Character,
    action: str,
    pk_set: set | None,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    """Recalculate experience for characters whose visible abilities changed."""
    if action not in {"post_add", "post_remove", "pre_clear"}:
        return

    if is_experience_recalc_deferred():
        return

    if isinstance(instance, Character):
        calculate_character_experience_points_bgk(instance.id)
    elif action == "pre_clear":
        char_ids = list(instance.visible_characters.values_list("id", flat=True))
        if char_ids:
            calculate_character_experience_points_bgk(char_ids)
    elif pk_set:
        calculate_character_experience_points_bgk(list(pk_set))


def on_rule_abilities_m2m_changed(
    sender: type,  # noqa: ARG001
    instance: RuleExp,
    action: str,
    pk_set: set[int] | None,  # noqa: ARG001
    **kwargs: Any,  # noqa: ARG001
) -> None:
    """Handle changes to rule abilities many-to-many relationships.

    Recalculates experience points for all characters in the event when
    rule abilities are added, removed, or cleared.
    """
    # Only process meaningful m2m changes
    if action not in {"post_add", "post_remove", "post_clear"}:
        return

    _recalcuate_characters_experience_points(instance)


def on_modifier_abilities_m2m_changed(
    sender: type,  # noqa: ARG001
    instance: ModifierExp,
    action: str,
    pk_set: set[int] | None,  # noqa: ARG001
    **kwargs: Any,  # noqa: ARG001
) -> None:
    """Handle modifier abilities m2m changes by recalculating character experience."""
    # Only process relevant m2m actions
    if action not in {"post_add", "post_remove", "post_clear"}:
        return

    _recalcuate_characters_experience_points(instance)


def apply_rules_computed(char: Any, character_ability_ids: set[int] | None = None) -> None:
    """Apply computed field rules to calculate character statistics.

    This function processes all computed writing questions for a character's event,
    applies mathematical rules based on the character's abilities, and saves the
    calculated values as writing answers.

    Args:
        char: Character instance to apply rules to. Must have an associated event
              and ability list.
        character_ability_ids: Optional set of character ability IDs already fetched
    Returns:
        None: Function modifies character data in-place by creating/updating
              WritingAnswer objects.

    Note:
        Division operations are safe-guarded against division by zero.
        Computed values are formatted to remove trailing zeros and decimal points.

    """
    # Initialize computed question values for the character's event
    computed_questions = get_event_elements(char.event_id, WritingQuestion).filter(typ=WritingQuestionType.COMPUTED)
    computed_field_values = {question.id: Decimal(0) for question in computed_questions}

    # Retrieve character's ability IDs for rule filtering
    if character_ability_ids is None:
        character_ability_ids = char.exp_ability_list.values_list("pk", flat=True)

    # Get applicable rules: either global rules or rules matching character's abilities
    applicable_rules = (
        get_event_elements(char.event_id, RuleExp)
        .filter(Q(abilities__isnull=True) | Q(abilities__in=character_ability_ids))
        .distinct()
        .order_by("order")
    )

    # Define mathematical operations with division-by-zero protection
    operations = {
        Operation.ADDITION: lambda current_value, rule_amount: current_value + rule_amount,
        Operation.SUBTRACTION: lambda current_value, rule_amount: current_value - rule_amount,
        Operation.MULTIPLICATION: lambda current_value, rule_amount: current_value * rule_amount,
        Operation.DIVISION: lambda current_value, rule_amount: (
            current_value / rule_amount if rule_amount != 0 else current_value
        ),
    }

    # Apply each rule to update the corresponding computed field value; a per unit rule applies its operation
    # once for each unit entered in its quantity field, and is skipped without units
    applicable_rules = list(applicable_rules)
    quantities = _get_character_quantities(char, applicable_rules)
    for rule in applicable_rules:
        amount = rule.amount
        if rule.per_unit_id:
            units = quantities.get(rule.per_unit_id, 0)
            if not units:
                continue
            amount = _per_unit_amount(amount, rule.operation, units)
        field_id = rule.field.id
        computed_field_values[field_id] = operations.get(
            rule.operation,
            lambda current_value, _rule_amount: current_value,
        )(computed_field_values[field_id], amount)

    # Save computed values as WritingAnswer objects with clean formatting
    for question_id, computed_value in computed_field_values.items():
        (writing_answer, _created) = WritingAnswer.objects.get_or_create(question_id=question_id, element_id=char.id)
        # Format decimal value and remove trailing zeros/decimal point
        writing_answer.text = format(computed_value, "f").rstrip("0").rstrip(".")
        writing_answer.save()


def add_char_addit(character: Any) -> None:
    """Add additional configuration data to character object (especially experience points data)."""
    character.addit = {}
    character_configs = list(CharacterConfig.objects.filter(character__id=character.id))
    if not character_configs:
        calculate_character_experience_points(character)
        character_configs = CharacterConfig.objects.filter(character__id=character.id)

    for character_config in character_configs:
        character.addit[character_config.name] = character_config.value


def remove_char_ability(char: Any, ability_id: Any) -> set:
    """Remove character ability and all dependent abilities."""
    ability_ids_to_remove = {ability_id}

    while True:
        dependent_abilities_queryset = (
            char.exp_ability_list.filter(prerequisites__in=ability_ids_to_remove)
            .values_list("id", flat=True)
            .distinct()
        )
        newly_found_dependent_ids = set(dependent_abilities_queryset) - ability_ids_to_remove
        if not newly_found_dependent_ids:
            break
        ability_ids_to_remove |= newly_found_dependent_ids

    # atomic removal
    with transaction.atomic():
        char.exp_ability_list.remove(*ability_ids_to_remove)

    return ability_ids_to_remove


@background_auto(queue="experience", skip_duplicates=True)
def calculate_character_experience_points_bgk(character_ids: int | list) -> None:
    """Update experience points for a character."""
    if not isinstance(character_ids, list):
        character_ids = [character_ids]

    for character_id in character_ids:
        try:
            character = Character.objects.get(pk=character_id)
            calculate_character_experience_points(character)
        except ObjectDoesNotExist:
            # Character was deleted, nothing to do
            pass


@background_auto(queue="experience", skip_duplicates=True)
def calculate_event_experience_points_bgk(event_id: int) -> None:
    """Update experience points for all event characters."""
    if not Event.objects.filter(pk=event_id).exists():
        # Event was deleted, nothing to do
        return

    for character in get_event_elements(event_id, Character).all():
        calculate_character_experience_points(character)


def _recalcuate_characters_experience_points(instance: Any) -> None:
    """Handle recomputing experience points of characters."""
    calculate_event_experience_points_bgk(get_event_class_parent(instance.event_id, instance.__class__))


def get_event_calls(event_id: int) -> list[dict[str, str]]:
    """Return the cached event calls (uppercase name and description), empty if calls are disabled."""
    if not get_event_config(event_id, "exp_calls"):
        return []
    return get_event_exp_calls(event_id)


def get_character_calls(event_id: int, abilities: list[AbilityExp]) -> list[dict[str, str]]:
    """Return the event calls whose name appears as a standalone uppercase word in the abilities descriptions."""
    if not abilities:
        return []

    calls = get_event_calls(event_id)
    if not calls:
        return []

    text = " ".join(html.unescape(strip_tags(ability.get_description or "")) for ability in abilities)
    found = set(_calls_pattern([call["name"] for call in calls]).findall(text))
    return [call for call in calls if call["name"] in found]


_HTML_TAG_SPLIT = re.compile(r"(<[^>]*>)")


def _calls_pattern(names: list[str]) -> re.Pattern:
    """Build the regex matching the calls names as whole words, longest first so a call containing another wins."""
    names = sorted(names, key=len, reverse=True)
    return re.compile(rf"(?<![\w&])({'|'.join(re.escape(name) for name in names)})(?!\w)")


def add_calls_tooltips(text: str, calls: list[dict[str, str]]) -> str:
    """Wrap the calls names found in the HTML text nodes with a hover tooltip showing their description."""
    descr_by_name = {call["name"]: call["descr"] for call in calls or [] if call["descr"]}
    if not text or not descr_by_name:
        return text

    pattern = _calls_pattern(list(descr_by_name))

    def _wrap(match: re.Match) -> str:
        return (
            f"<span class='exp-call' data-call-descr='{escape(descr_by_name[match.group(1)])}'>{match.group(1)}</span>"
        )

    # Odd parts are tags: replace only in the text between them, never inside attributes
    parts = _HTML_TAG_SPLIT.split(text)
    return "".join(part if index % 2 else pattern.sub(_wrap, part) for index, part in enumerate(parts))
