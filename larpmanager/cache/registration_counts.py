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
"""Registration spots: which registrations occupy them, and the cached counts.

`count_occupied_spots` is the only definition of who occupies a spot: the cached counts and the check made
under lock when saving a registration (larpmanager.utils.registrations.capacity) are both built from it.

Split out of larpmanager.cache.registration: larpmanager.utils.registrations.signals
needs to invalidate this cache, while larpmanager.cache.registration itself needs a
function from signals.py, so keeping both in one module would create an import cycle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.cache import cache
from django.db.models import Count

from larpmanager.accounting.base import is_registration_provisional
from larpmanager.cache.feature import get_event_features
from larpmanager.cache.registration_lookup import get_active_registrations
from larpmanager.models.form import BaseQuestionType, QuestionApplicable, RegistrationChoice, WritingChoice
from larpmanager.models.registration import RegistrationCharacterRel, TicketTier

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db.models import QuerySet

    from larpmanager.models.registration import Registration

# Counter of the ticket tiers that do not take the player spots of the event
_NON_PLAYER_TIER_COUNTERS = {
    TicketTier.STAFF: "count_staff",
    TicketTier.WAITING: "count_wait",
    TicketTier.FILLER: "count_fill",
    TicketTier.SELLER: "count_seller",
    TicketTier.AUDIENCE: "count_audience",
    TicketTier.LOTTERY: "count_lottery",
    TicketTier.NPC: "count_npc",
    TicketTier.COLLABORATOR: "count_collaborator",
}


def cache_registration_counts_key(run_id: int) -> str:
    """Generate cache key for registration counts."""
    return f"registration_counts_{run_id}"


def clear_registration_counts_cache(run_id: int) -> None:
    """Clear cached registration counts for a run."""
    cache.delete(cache_registration_counts_key(run_id))


def get_registration_counts(run_id: int, event_id: int, *, reset_cache: bool = False) -> dict:
    """Get registration counts for a run, with caching support.

    Args:
        run_id: The run id to get counts for
        event_id: The event id the run belongs to
        reset_cache: If True, force cache refresh

    Returns:
        Dictionary containing registration count data

    """
    # Generate cache key for this run
    cache_key = cache_registration_counts_key(run_id)

    # Check if we should bypass cache
    cached_counts = None if reset_cache else cache.get(cache_key)

    # Update and cache if not found
    if cached_counts is None:
        cached_counts = update_registration_counts(run_id, event_id)
        cache.set(cache_key, cached_counts, timeout=60 * 5)

    return cached_counts


def ticket_count_key(ticket_id: int) -> str:
    """Return the key of the spots taken for a ticket."""
    return f"tk_{ticket_id}"


def option_count_key(option_id: int) -> str:
    """Return the key of the spots taken for a registration option."""
    return f"option_{option_id}"


def character_option_count_key(option_id: int) -> str:
    """Return the key of the spots taken for a character option."""
    return f"option_char_{option_id}"


def get_registration_spots(registration: Registration) -> int:
    """Return the spots taken by a registration: its own, plus one for each additional ticket."""
    return 1 + registration.additionals


def get_option_choices(registrations: Iterable[Registration]) -> QuerySet[RegistrationChoice]:
    """Return the choices of the registrations that take option spots: one each, whatever the additional tickets."""
    return RegistrationChoice.objects.filter(
        registration__in=registrations,
        question__typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE],
    )


def count_occupied_spots(run_id: int, *, exclude_id: int | None = None) -> dict[str, int]:
    """Count from the database the spots taken by the active registrations of the run.

    Args:
        run_id: Run id to count the spots of
        exclude_id: Optional id of a registration to leave out

    Returns:
        Dictionary with the spots taken by ticket tier, by ticket and by registration option

    """
    registrations = get_active_registrations(run_id)
    if exclude_id:
        registrations = registrations.exclude(pk=exclude_id)
    return _count_spots(registrations, registrations.select_related("ticket"))


def _count_spots(query: QuerySet[Registration], registrations: Iterable[Registration]) -> dict[str, int]:
    """Count the spots of the registrations, given both as query and as instances with their ticket."""
    counts = {"count_reg": 0, "count_wait": 0, "count_staff": 0, "count_fill": 0}

    for registration in registrations:
        spots = get_registration_spots(registration)
        add_count(counts, "count_reg", spots)

        if not registration.ticket:
            add_count(counts, "count_unknown", spots)
            continue

        add_count(counts, _NON_PLAYER_TIER_COUNTERS.get(registration.ticket.tier, "count_player"), spots)
        add_count(counts, ticket_count_key(registration.ticket_id), spots)

    for choice_data in get_option_choices(query).values("option_id").annotate(total=Count("option_id")):
        counts[option_count_key(choice_data["option_id"])] = choice_data["total"]

    return counts


def get_run_assigned_character_ids(run_id: int) -> QuerySet[int]:
    """Return a queryset of ids of characters assigned to active registrations of the run, of any ticket."""
    return RegistrationCharacterRel.objects.filter(
        registration__in=get_active_registrations(run_id),
    ).values_list("character_id", flat=True)


def add_count(counter_dict: dict, parameter_name: str, increment_value: int = 1) -> None:
    """Add or increment a counter value in a dictionary."""
    # Initialize parameter if not present
    if parameter_name not in counter_dict:
        counter_dict[parameter_name] = increment_value
        return

    # Increment existing value
    counter_dict[parameter_name] += increment_value


def update_registration_counts(run_id: int, event_id: int) -> dict:
    """Compute the registration counts to be cached for the given run.

    Args:
        run_id: Run id to update registration counts for
        event_id: Event id the run belongs to

    Returns:
        The spots counted by `count_occupied_spots`, plus the provisional registrations (count_provisional),
        the character options, and the name and order of the tickets (tickets_map, tickets_order).

    """
    query = get_active_registrations(run_id)
    registrations = list(query.select_related("ticket"))

    counts = _count_spots(query, registrations)
    counts["tickets_map"] = {}
    counts["tickets_order"] = {}

    features = get_event_features(event_id)
    context = {}

    for registration in registrations:
        if not registration.ticket:
            continue

        counts["tickets_map"][registration.ticket_id] = registration.ticket.name
        counts["tickets_order"][registration.ticket_id] = registration.ticket.order

        # Track provisional registrations separately
        if is_registration_provisional(registration, event_id=event_id, features=features, context=context):
            add_count(counts, "count_provisional", get_registration_spots(registration))

    # Count character writing choices, only for characters assigned to this run
    writing_choices = WritingChoice.objects.filter(
        element_id__in=get_run_assigned_character_ids(run_id),
        question__applicable=QuestionApplicable.CHARACTER,
    )
    for choice_data in writing_choices.values("option_id").annotate(total=Count("option_id")):
        counts[character_option_count_key(choice_data["option_id"])] = choice_data["total"]

    return counts
