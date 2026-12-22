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

import logging
from functools import partial
from typing import TYPE_CHECKING, Any

from django.conf import settings as conf_settings
from django.core.cache import cache
from django.db.models import Prefetch

from larpmanager.cache.basic import _get_event_parent_id
from larpmanager.cache.dirty import get_has_dirty_key, refresh_if_dirty
from larpmanager.cache.sections import CacheSection, RelationshipCache
from larpmanager.models.event import Event
from larpmanager.models.experience import (
    AbilityExp,
    CallExp,
    CriterionExp,
    DeliveryExp,
    ExclusiveExp,
    ModifierExp,
    RuleExp,
    SystemExp,
)
from larpmanager.models.writing import get_event_class_parent, get_event_elements
from larpmanager.utils.core.common import _validate_and_fetch_objects
from larpmanager.utils.larpmanager.tasks import background_auto

if TYPE_CHECKING:
    from larpmanager.models.form import WritingOption

logger = logging.getLogger(__name__)

_EXP_NS = "exp"
_get_exp_has_dirty_key = partial(get_has_dirty_key, _EXP_NS)
_refresh_exp_if_dirty = partial(refresh_if_dirty, _EXP_NS)


def get_event_exp_systems_key(event_id: int) -> str:
    """Generate cache key for event experience systems list."""
    return f"event__exp_systems__{event_id}"


def get_event_exp_systems(event_id: int) -> list[SystemExp]:
    """Get ordered SystemExp list for an event, using cache.

    Args:
        event_id: Event ID (handles parent inheritance via get_event_elements).

    Returns:
        Ordered list of SystemExp instances for the effective event.

    """
    effective_event_id = get_event_class_parent(event_id, SystemExp)
    cache_key = get_event_exp_systems_key(effective_event_id)
    systems = cache.get(cache_key)
    if systems is None:
        systems = list(get_event_elements(event_id, SystemExp).order_by("order"))
        cache.set(cache_key, systems, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)
    return systems


def has_multiple_exp_systems(event_id: int) -> bool:
    """Return whether the event has more than one experience system configured."""
    return len(get_event_exp_systems(event_id)) > 1


def clear_event_exp_systems_cache(event_id: int) -> None:
    """Clear cached experience systems list for the given event ID."""
    cache.delete(get_event_exp_systems_key(event_id))


def get_event_exp_calls_key(event_id: int) -> str:
    """Generate cache key for event experience calls list."""
    return f"event__exp_calls__{event_id}"


def get_event_exp_calls(event_id: int) -> list[dict[str, str]]:
    """Get the ordered calls of an event as dicts with uppercase name and description, using cache."""
    effective_event_id = get_event_class_parent(event_id, CallExp)
    cache_key = get_event_exp_calls_key(effective_event_id)
    calls = cache.get(cache_key)
    if calls is None:
        calls = [
            {"name": name.strip().upper(), "descr": descr or ""}
            for name, descr in get_event_elements(event_id, CallExp).order_by("order").values_list("name", "descr")
            if name.strip()
        ]
        cache.set(cache_key, calls, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)
    return calls


def clear_event_exp_calls_cache(event_id: int) -> None:
    """Clear cached experience calls list for the event the calls are inherited from."""
    cache.delete(get_event_exp_calls_key(get_event_class_parent(event_id, CallExp)))


def get_event_exp_exclusives_key(event_id: int) -> str:
    """Generate cache key for event experience exclusive groups list."""
    return f"event__exp_exclusives__{event_id}"


def get_event_exp_exclusives(event_id: int) -> list[dict[str, Any]]:
    """Get the exclusive groups of an event as dicts with name, max and ability ids set, using cache."""
    effective_event_id = get_event_class_parent(event_id, ExclusiveExp)
    cache_key = get_event_exp_exclusives_key(effective_event_id)
    exclusives = cache.get(cache_key)
    if exclusives is None:
        exclusives = [
            {
                "name": exclusive.name,
                "max": exclusive.max_count,
                "abilities": {ability.id for ability in exclusive.abilities.all()},
            }
            for exclusive in get_event_elements(event_id, ExclusiveExp)
            .order_by("order")
            .prefetch_related(Prefetch("abilities", queryset=AbilityExp.objects.only("id")))
        ]
        cache.set(cache_key, exclusives, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)
    return exclusives


def clear_event_exp_exclusives_cache(event_id: int) -> None:
    """Clear cached exclusive groups list for the event the groups are inherited from."""
    cache.delete(get_event_exp_exclusives_key(get_event_class_parent(event_id, ExclusiveExp)))


def on_exclusive_abilities_m2m_changed(
    sender: type,  # noqa: ARG001
    instance: Any,
    action: str,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    """Clear exclusive groups cache when the abilities of a group change."""
    if action in ("post_add", "post_remove", "post_clear"):
        # Instance is the group or, on reverse changes, the ability: both belong to the same event
        clear_event_exp_exclusives_cache(instance.event_id)


def get_event_exp_key(event_id: int) -> str:
    """Generate cache key for event EXP relationships."""
    return f"event__exp__{event_id}"


def get_exp_effective_event_id(event_id: int) -> int:
    """Return the event ID to use as EXP cache key."""
    return get_event_class_parent(event_id, "abilitypx")


def clear_event_exp_cache(event_id: int) -> None:
    """Reset event EXP cache for given event ID."""
    # Clear cache for the main event
    cache_key = get_event_exp_key(event_id)
    cache.delete(cache_key)
    logger.debug("Reset EXP cache for event %s", event_id)


def build_relationship_dict(relationship_items: list) -> dict[str, Any]:
    """Build relationship dictionary with list and count."""
    return {"list": relationship_items, "count": len(relationship_items)}


def get_ability_rels(ability: AbilityExp) -> dict[str, Any]:
    """Get ability relationships (characters, prerequisites, and requirements).

    Args:
        ability: The AbilityExp instance to get relationships for

    Returns:
        Dictionary containing relationship data with the structure:
            {
                'character_rels': {
                    'list': [(char_id, char_name), ...],
                    'count': int
                },
                'prerequisite_rels': {
                    'list': [(ability_id, ability_name), ...],
                    'count': int
                },
                'requirement_rels': {
                    'list': [(option_id, option_name), ...],
                    'count': int
                }
            }

    """
    relationships = {}

    try:
        # Get all characters that have this ability
        ability_characters = ability.characters.all()
        character_list = [(character.uuid, character.name) for character in ability_characters]
        relationships["character_rels"] = build_relationship_dict(character_list)

        # Get all prerequisite abilities
        prerequisites = ability.prerequisites.all()
        prerequisite_list = [(prereq.uuid, prereq.name) for prereq in prerequisites]
        relationships["prerequisite_rels"] = build_relationship_dict(prerequisite_list)

        # Get all requirement options
        requirements = ability.requirements.all()
        requirement_list = [(req.uuid, req.name) for req in requirements]
        relationships["requirement_rels"] = build_relationship_dict(requirement_list)

    except Exception:
        logger.exception("Error getting relationships for ability %s", ability.id)
        relationships = {}

    return relationships


def get_delivery_rels(delivery: DeliveryExp) -> dict[str, Any]:
    """Get delivery relationships (characters).

    Args:
        delivery: The DeliveryExp instance to get relationships for

    Returns:
        Dictionary containing relationship data with the structure:
            {
                'character_rels': {
                    'list': [(char_id, char_name), ...],
                    'count': int
                }
            }

    """
    relationships = {}

    try:
        # Get all characters associated with this delivery
        delivery_characters = delivery.characters.all()
        character_list = [(character.uuid, character.name) for character in delivery_characters]
        relationships["character_rels"] = build_relationship_dict(character_list)

    except Exception:
        logger.exception("Error getting relationships for award %s", delivery.id)
        relationships = {}

    return relationships


def get_modifier_rels(modifier: ModifierExp) -> dict[str, Any]:
    """Get modifier relationships (abilities, prerequisites, and requirements).

    Args:
        modifier: The ModifierExp instance to get relationships for

    Returns:
        Dictionary containing relationship data with the structure:
            {
                'ability_rels': {
                    'list': [(ability_id, ability_name), ...],
                    'count': int
                },
                'prerequisite_rels': {
                    'list': [(ability_id, ability_name), ...],
                    'count': int
                },
                'requirement_rels': {
                    'list': [(option_id, option_name), ...],
                    'count': int
                }
            }

    """
    relationships = {}

    try:
        # Get all abilities this modifier applies to
        modifier_abilities = modifier.abilities.all()
        ability_list = [(ability.uuid, ability.name) for ability in modifier_abilities]
        relationships["ability_rels"] = build_relationship_dict(ability_list)

        # Get all prerequisite abilities
        prerequisites = modifier.prerequisites.all()
        prerequisite_list = [(prereq.uuid, prereq.name) for prereq in prerequisites]
        relationships["prerequisite_rels"] = build_relationship_dict(prerequisite_list)

        # Get all requirement options
        requirements = modifier.requirements.all()
        requirement_list = [(req.uuid, req.name) for req in requirements]
        relationships["requirement_rels"] = build_relationship_dict(requirement_list)

        # Get all applicable factions
        factions = modifier.factions.all()
        faction_list = [(faction.uuid, faction.name) for faction in factions]
        relationships["faction_rels"] = build_relationship_dict(faction_list)

    except Exception:
        logger.exception("Error getting relationships for modifier %s", modifier.id)
        relationships = {}

    return relationships


def get_rule_rels(rule: RuleExp) -> dict[str, Any]:
    """Get rule relationships (abilities).

    Args:
        rule: The RuleExp instance to get relationships for

    Returns:
        Dictionary containing relationship data with the structure:
            {
                'ability_rels': {
                    'list': [(ability_id, ability_name), ...],
                    'count': int
                }
            }

    """
    relationships = {}

    try:
        # Get all abilities this rule applies to
        rule_abilities = rule.abilities.all()
        ability_list = [(ability.uuid, ability.name) for ability in rule_abilities]
        relationships["ability_rels"] = build_relationship_dict(ability_list)

    except Exception:
        logger.exception("Error getting relationships for rule %s", rule.id)
        relationships = {}

    return relationships


def get_criterion_rels(criterion: CriterionExp) -> dict[str, Any]:
    """Get criterion relationships (prerequisites, requirements)."""
    relationships = {}

    try:
        prerequisites = criterion.prerequisites.all()
        prerequisite_list = [(prereq.uuid, prereq.name) for prereq in prerequisites]
        relationships["prerequisite_rels"] = build_relationship_dict(prerequisite_list)

        requirements = criterion.requirements.all()
        requirement_list = [(req.uuid, req.name) for req in requirements]
        relationships["requirement_rels"] = build_relationship_dict(requirement_list)

        factions = criterion.factions.all()
        faction_list = [(faction.uuid, faction.name) for faction in factions]
        relationships["faction_rels"] = build_relationship_dict(faction_list)

    except Exception:
        logger.exception("Error getting relationships for criterion %s", criterion.id)
        relationships = {}

    return relationships


def init_event_exp_all(event_id: int) -> dict[str, dict[int, dict[str, Any]]]:
    """Initialize all EXP relationships for an event and cache the result.

    Builds a complete relationship cache for all EXP elements in the event,
    including abilities, deliveries, modifiers, and rules.

    Args:
        event_id: The Event ID to initialize EXP relationships for

    Returns:
        Dictionary with relationship data structure organized by element type:
        {
            'abilities': {
                ability_id: {
                    'character_rels': {...},
                    'prerequisite_rels': {...},
                    'requirement_rels': {...}
                }
            },
            'deliveries': {
                delivery_id: relationship_data
            },
            'modifiers': {
                modifier_id: relationship_data
            },
            'rules': {
                rule_id: relationship_data
            }
        }

    """
    px_cache: dict[str, dict[int, dict[str, Any]]] = {}

    try:
        for section in EXP_RELATIONSHIPS.sections.values():
            # Initialize the cache section for this type
            px_cache[section.name] = {}

            # Get all elements of this type associated with the event
            elements = get_event_elements(event_id, section.model)

            # Build relationships for each element
            for element in elements:
                px_cache[section.name][element.id] = section.builder(element)

            logger.debug("Initialized %s %s for event %s", len(elements), section.name, event_id)

        # Cache the complete relationship data structure
        cache_key = get_event_exp_key(event_id)
        cache.set(cache_key, px_cache, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)
        logger.debug("Cached EXP relationships for event %s", event_id)

    except Exception:
        # Log the error with full traceback and return empty result
        logger.exception("Error initializing EXP relationships for event %s", event_id)
        px_cache = {}

    return px_cache


def get_event_exp_cache(event_id: int) -> dict[str, Any]:
    """Get event EXP relationships from cache, initializing if not present.

    Retrieves cached EXP relationship data for the specified event. If no cached
    data exists, initializes the cache with fresh relationship data.

    Args:
        event_id: The Event ID to get EXP relationships for

    Returns:
        Dictionary containing cached EXP relationship data

    """
    effective_event_id = _get_event_parent_id(event_id) or event_id
    cache_key = get_event_exp_key(effective_event_id)

    # Attempt to retrieve cached relationships
    cached_relationships = cache.get(cache_key)

    # Initialize cache if no data found
    if cached_relationships is None:
        logger.debug("EXP cache miss for event %s (effective %s), initializing", event_id, effective_event_id)
        return init_event_exp_all(effective_event_id)

    # Resolve any items still marked as dirty (not yet cleaned by background job)
    has_dirty = cache.get(_get_exp_has_dirty_key(effective_event_id))
    if has_dirty and EXP_RELATIONSHIPS.resolve_dirty(effective_event_id, cached_relationships):
        cache.set(
            get_event_exp_key(effective_event_id), cached_relationships, timeout=conf_settings.CACHE_TIMEOUT_1_DAY
        )

    return cached_relationships


def update_cache_section(event_id: int, section_name: str, section_id: int, data: dict[str, Any]) -> None:
    """Update a specific section in the event EXP cache.

    Args:
        event_id: The event ID
        section_name: Name of the cache section (e.g., 'abilities', 'deliveries')
        section_id: ID of the item within the section
        data: Data to store for this item

    """
    try:
        event_id = _get_event_parent_id(event_id) or event_id
        cache_key = get_event_exp_key(event_id)
        cached_event_data = cache.get(cache_key)

        if cached_event_data is None:
            logger.debug("Cache miss during %s update for event %s, reinitializing", section_name, event_id)
            if not Event.objects.filter(id=event_id).exists():
                logger.warning("Event %s not found, skipping cache reinitialization", event_id)
                return
            init_event_exp_all(event_id)
            return

        if section_name not in cached_event_data:
            cached_event_data[section_name] = {}

        cached_event_data[section_name][section_id] = data
        cache.set(cache_key, cached_event_data, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)
        logger.debug("Updated %s %s EXP relationships in cache", section_name, section_id)

    except Exception:
        logger.exception("Error updating %s %s EXP relationships", section_name, section_id)
        clear_event_exp_cache(event_id)


def refresh_ability_relationships(ability: AbilityExp) -> None:
    """Update ability relationships in cache."""
    ability_relationship_data = get_ability_rels(ability)
    update_cache_section(ability.event_id, "abilities", ability.id, ability_relationship_data)


def refresh_delivery_relationships(delivery: DeliveryExp) -> None:
    """Update delivery relationships in cache."""
    delivery_relationship_data = get_delivery_rels(delivery)
    update_cache_section(delivery.event_id, "deliveries", delivery.id, delivery_relationship_data)


def refresh_modifier_relationships(modifier: ModifierExp) -> None:
    """Update modifier relationships in cache."""
    modifier_relationship_data = get_modifier_rels(modifier)
    update_cache_section(modifier.event_id, "modifiers", modifier.id, modifier_relationship_data)


def refresh_rule_relationships(rule: RuleExp) -> None:
    """Update rule relationships in cache."""
    rule_relationship_data = get_rule_rels(rule)
    update_cache_section(rule.event_id, "rules", rule.id, rule_relationship_data)


def refresh_criterion_relationships(criterion: CriterionExp) -> None:
    """Update criterion relationships in cache."""
    update_cache_section(criterion.event_id, "criterions", criterion.id, get_criterion_rels(criterion))


# Background tasks for cache updates


@background_auto(queue="cache-experience", skip_duplicates=True)
def refresh_ability_character_rels_background(ability_ids: int | list[int]) -> None:
    """Update ability relationships in cache (dirty-aware background task)."""
    abilities = _validate_and_fetch_objects(AbilityExp, ability_ids, "AbilityExp")
    _refresh_exp_if_dirty("abilities", abilities, refresh_ability_relationships)


@background_auto(queue="cache-experience", skip_duplicates=True)
def refresh_delivery_rels_dirty_background(delivery_ids: int | list[int]) -> None:
    """Update delivery relationships in cache (dirty-aware background task)."""
    deliveries = _validate_and_fetch_objects(DeliveryExp, delivery_ids, "DeliveryExp")
    _refresh_exp_if_dirty("deliveries", deliveries, refresh_delivery_relationships)


@background_auto(queue="cache-experience", skip_duplicates=True)
def refresh_modifier_rels_dirty_background(modifier_ids: int | list[int]) -> None:
    """Update modifier relationships in cache (dirty-aware background task)."""
    modifiers = _validate_and_fetch_objects(ModifierExp, modifier_ids, "ModifierExp")
    _refresh_exp_if_dirty("modifiers", modifiers, refresh_modifier_relationships)


@background_auto(queue="cache-experience", skip_duplicates=True)
def refresh_rule_rels_dirty_background(rule_ids: int | list[int]) -> None:
    """Update rule relationships in cache (dirty-aware background task)."""
    rules = _validate_and_fetch_objects(RuleExp, rule_ids, "RuleExp")
    _refresh_exp_if_dirty("rules", rules, refresh_rule_relationships)


@background_auto(queue="cache-experience", skip_duplicates=True)
def refresh_criterion_rels_dirty_background(criterion_ids: int | list[int]) -> None:
    """Update criterion relationships in cache (dirty-aware background task)."""
    criterions = _validate_and_fetch_objects(CriterionExp, criterion_ids, "CriterionExp")
    _refresh_exp_if_dirty("criterions", criterions, refresh_criterion_relationships)


EXP_RELATIONSHIPS = RelationshipCache(
    _EXP_NS,
    [
        CacheSection(
            name="abilities",
            model=AbilityExp,
            builder=get_ability_rels,
            relations=("characters", "prerequisites", "requirements"),
            refresh_task=refresh_ability_character_rels_background,
        ),
        CacheSection(
            name="deliveries",
            model=DeliveryExp,
            builder=get_delivery_rels,
            relations=("characters",),
            refresh_task=refresh_delivery_rels_dirty_background,
        ),
        CacheSection(
            name="modifiers",
            model=ModifierExp,
            builder=get_modifier_rels,
            relations=("abilities", "prerequisites", "requirements", "factions"),
            refresh_task=refresh_modifier_rels_dirty_background,
        ),
        CacheSection(
            name="rules",
            model=RuleExp,
            builder=get_rule_rels,
            relations=("abilities",),
            refresh_task=refresh_rule_rels_dirty_background,
        ),
        CacheSection(
            name="criterions",
            model=CriterionExp,
            builder=get_criterion_rels,
            relations=("prerequisites", "requirements", "factions"),
            refresh_task=refresh_criterion_rels_dirty_background,
        ),
    ],
)


def on_ability_saved(ability: AbilityExp) -> None:
    """Refresh rels for an ability and all abilities that list it as a prerequisite.

    Called from post_save signal so that renaming or updating an ability propagates
    to every ability whose prerequisite_rels cache references this one.
    """
    ability_ids = [ability.id]
    ability_ids += list(ability.exp_ability_unlock.values_list("id", flat=True))
    EXP_RELATIONSHIPS.refresh("abilities", ability_ids, ability.event_id)


def on_character_saved(character_id: int, event_id: int) -> None:
    """Refresh ability caches that list this character in their character_rels.

    Called from post_save signal on Character so that renaming a character propagates
    to the cached_rels of every ability that has this character assigned.
    """
    ability_ids = list(AbilityExp.objects.filter(characters__id=character_id).values_list("id", flat=True))
    EXP_RELATIONSHIPS.refresh("abilities", ability_ids, event_id)


def on_writing_option_saved(option: WritingOption, event_id: int) -> None:
    """Refresh ability, modifier, and criterion caches that list this option as a requirement.

    Called from post_save signal on WritingOption so that renaming an option propagates
    to the cached_rels of every ability, modifier, and criterion that requires it.
    """
    for section in EXP_RELATIONSHIPS.sections.values():
        if "requirements" in section.relations:
            item_ids = list(section.model.objects.filter(requirements=option).values_list("id", flat=True))
            EXP_RELATIONSHIPS.refresh(section.name, item_ids, event_id)
