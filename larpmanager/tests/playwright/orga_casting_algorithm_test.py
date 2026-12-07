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

"""Test: Casting algorithm optimality.

Verifies that, with the default priority settings, the algorithm follows the order of the
preferences and finds the assignment with the least overall disappointment.
"""

from typing import Any

import pytest
from django.contrib.auth.models import User
from playwright.sync_api import expect

from larpmanager.models.casting import Casting
from larpmanager.models.event import Event
from larpmanager.models.member import Membership, MembershipStatus
from larpmanager.models.registration import Registration, RegistrationTicket, TicketTier
from larpmanager.models.writing import Character
from larpmanager.tests.utils import expect_normalized, go_to, login_orga

pytestmark = pytest.mark.e2e

# Only one assignment has the least disappointment: some players must get their second or third choice
PREFERENCES = {
    "Alice": ("Lucian", "Mara", "Dorian"),
    "Ben": ("Lucian", "Ilsa", "Aurelio"),
    "Clara": ("Ilsa", "Cassius", "Aurelio"),
    "Dario": ("Mara", "Ilsa", "Selene"),
    "Elena": ("Dorian", "Lucian", "Selene"),
    "Finn": ("Dorian", "Mara", "Cassius"),
}
EXPECTED = {
    "Alice": "Lucian",
    "Ben": "Ilsa",
    "Clara": "Cassius",
    "Dario": "Mara",
    "Elena": "Selene",
    "Finn": "Dorian",
}


def add_players(event: Event) -> None:
    """Create the characters and the players with their preferences already sent."""
    run = event.runs.first()
    ticket = event.tickets.get(tier=TicketTier.STANDARD)
    characters = {}
    for name in ("Lucian", "Mara", "Dorian", "Aurelio", "Selene", "Cassius", "Ilsa"):
        characters[name] = Character.objects.create(event=event, name=name)
    for name, preferences in PREFERENCES.items():
        user = User.objects.create(username=f"cast_{name.lower()}", email=f"cast_{name.lower()}@example.com")
        member = user.member
        member.name = name
        member.surname = "Player"
        member.save()
        Membership.objects.update_or_create(
            member=member,
            association_id=event.association_id,
            defaults={"status": MembershipStatus.ACCEPTED, "compiled": True},
        )
        Registration.objects.create(run=run, member=member, ticket=ticket)
        for rank, character in enumerate(preferences, start=1):
            Casting.objects.create(run=run, member=member, element=str(characters[character].uuid), pref=rank, typ=0)


def test_orga_casting_algorithm(pw_page: Any) -> None:
    """Run the casting algorithm and check it finds the only optimal assignment."""
    page, live_server, _ = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "/test/manage/features/character/on")
    go_to(page, live_server, "/test/manage/features/casting/on")
    add_players(Event.objects.get(slug="test"))

    go_to(page, live_server, "/test/manage/casting")
    page.locator("#exec").click()
    for player, character in EXPECTED.items():
        expect_normalized(page, page.locator("#assegnazioni"), f"{character} - {player} Player")

    # every player has the same ticket priority: no priority column
    expect(page.locator("#main_grid thead")).not_to_contain_text("Priority")

    # a ticket with a higher priority shows the column
    event = Event.objects.get(slug="test")
    vip = RegistrationTicket.objects.create(event=event, name="Vip", tier=TicketTier.STANDARD, casting_priority=5)
    Registration.objects.filter(run__event=event, member__name="Alice").update(ticket=vip)
    go_to(page, live_server, "/test/manage/casting")
    expect(page.locator("#main_grid thead")).to_contain_text("Priority")
