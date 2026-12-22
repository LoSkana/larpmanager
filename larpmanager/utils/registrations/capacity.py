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
"""Capacity of a run: spots left for players, tickets and options, and check of the spots a registration takes.

Every function reads the counts built by larpmanager.cache.registration_counts: cached to show the spots left,
counted again from the database when a registration is saved under the lock of the run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from django.core.exceptions import PermissionDenied

from larpmanager.cache.registration_counts import (
    character_option_count_key,
    count_occupied_spots,
    get_option_choices,
    get_registration_spots,
    option_count_key,
    ticket_count_key,
)
from larpmanager.models.form import RegistrationOption
from larpmanager.models.registration import Registration, RegistrationTicket, TicketTier

if TYPE_CHECKING:
    from larpmanager.models.event import Run


def get_remaining_player_spots(run: Run, counts: dict) -> int:
    """Return the player spots left in the event, never negative. Meaningful only if max_pg is set."""
    return max(run.event.max_pg - counts.get("count_player", 0), 0)


def get_ticket_taken(ticket_id: int, counts: dict) -> int:
    """Return the spots taken for a ticket."""
    return counts.get(ticket_count_key(ticket_id), 0)


def get_remaining_ticket_spots(ticket_id: int, max_available: int, counts: dict) -> int:
    """Return the spots left for a limited ticket, never negative."""
    return max(max_available - get_ticket_taken(ticket_id, counts), 0)


def get_remaining_option_spots(option_id: int, max_available: int, counts: dict) -> int:
    """Return the spots left for a limited registration option, never negative."""
    return max(max_available - counts.get(option_count_key(option_id), 0), 0)


def get_remaining_character_option_spots(option_id: int, max_available: int, counts: dict) -> int:
    """Return the spots left for a limited character option, never negative."""
    return max(max_available - counts.get(character_option_count_key(option_id), 0), 0)


@dataclass(frozen=True)
class HeldSpots:
    """Spots taken by a single registration."""

    ticket_id: int | None = None
    tier: str | None = None
    spots: int = 0
    option_ids: frozenset[int] = field(default_factory=frozenset)

    @property
    def player_spots(self) -> int:
        """Return the player spots taken in the event."""
        if self.ticket_id is None or self.tier in TicketTier.non_player_tiers():
            return 0
        return self.spots

    def get_ticket_spots(self, ticket_id: int | None) -> int:
        """Return the spots taken for the given ticket."""
        return self.spots if ticket_id is not None and self.ticket_id == ticket_id else 0


def get_held_spots(registration: Registration) -> HeldSpots:
    """Return the spots taken by the registration: none if it is cancelled, or a pending signup request."""
    if registration.pending or registration.cancellation_date:
        return HeldSpots()

    option_ids = frozenset()
    if registration.pk:
        option_ids = frozenset(get_option_choices([registration]).values_list("option_id", flat=True))

    return HeldSpots(
        ticket_id=registration.ticket_id,
        tier=registration.ticket.tier if registration.ticket else None,
        spots=get_registration_spots(registration),
        option_ids=option_ids,
    )


def get_saved_held_spots(registration_id: int) -> HeldSpots:
    """Return the spots taken by the registration as stored in the database."""
    return get_held_spots(Registration.objects.select_related("ticket").get(pk=registration_id))


def get_counts_without(counts: dict, held: HeldSpots) -> dict:
    """Return the player and ticket spots taken by the other registrations, leaving out the held ones."""
    others = dict(counts)
    others["count_player"] = counts.get("count_player", 0) - held.player_spots
    if held.ticket_id is not None:
        others[ticket_count_key(held.ticket_id)] = get_ticket_taken(held.ticket_id, counts) - held.spots
    return others


def get_exceeded_spots(run: Run, ticket: RegistrationTicket, spots: int, held: HeldSpots, others: dict) -> int | None:
    """Check if a ticket and its additional tickets exceed the player spots of the event or those of the ticket.

    Only the limits on which the registration takes more spots than it already holds are checked, so that a
    registration over a lowered limit can still be changed.

    Args:
        run: Run of the registration
        ticket: Ticket chosen
        spots: Spots to take, additional tickets included
        held: Spots already held by the registration
        others: Counts of the spots taken by the other registrations

    Returns:
        The most spots the registration could take, or None if the chosen ones fit

    """
    wanted = HeldSpots(ticket_id=ticket.id, tier=ticket.tier, spots=spots)
    allowed = []

    if run.event.max_pg > 0 and wanted.player_spots > held.player_spots:
        allowed.append(get_remaining_player_spots(run, others))

    if ticket.max_available > 0 and spots > held.get_ticket_spots(ticket.id):
        allowed.append(get_remaining_ticket_spots(ticket.id, ticket.max_available, others))

    if allowed and spots > min(allowed):
        return min(allowed)
    return None


def enforce_capacity_under_lock(run: Run, registration: Registration, held: HeldSpots | None = None) -> None:
    """Check that the registration fits in the limits of the event, of its ticket and of its options.

    Must be called inside the transaction that locked the run row, after the answers have been saved.

    Args:
        run: Run of the registration
        registration: Registration with its new values
        held: Spots held before the change, None for a new registration

    Raises:
        PermissionDenied: If the registration takes more spots than those left

    """
    held = held or HeldSpots()
    wanted = get_held_spots(registration)

    new_options = list(
        RegistrationOption.objects.filter(pk__in=wanted.option_ids - held.option_ids, max_available__gt=0)
    )
    more_spots = wanted.player_spots > held.player_spots or wanted.spots > held.get_ticket_spots(wanted.ticket_id)
    if not more_spots and not new_options:
        return

    others = count_occupied_spots(run.id, exclude_id=registration.pk)

    if (
        wanted.ticket_id is not None
        and get_exceeded_spots(run, registration.ticket, wanted.spots, held, others) is not None
    ):
        raise PermissionDenied

    if any(get_remaining_option_spots(option.id, option.max_available, others) <= 0 for option in new_options):
        raise PermissionDenied
