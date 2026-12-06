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

"""Short vertical video: players rank characters, then one click casts everyone."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from playwright.sync_api import expect

from larpmanager.models.association import Association
from larpmanager.models.base import Feature
from larpmanager.models.casting import Casting
from larpmanager.models.event import Event, EventConfig
from larpmanager.models.member import Member, Membership, MembershipStatus
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.models.writing import Character
from larpmanager.tests.playwright.guide_videos.helpers import login_as, prepare_data, set_avatar
from larpmanager.tests.utils import login_orga, login_user

if TYPE_CHECKING:
    from larpmanager.tests.playwright.guide_videos.director import Director

pytestmark = pytest.mark.e2e

TITLE = "Casting"
VERTICAL = True
PACE = 0.8

EVENT = "Vaelmoor"
FIRST_CHOICE = "Lucian Thorne"
SECOND_CHOICE = "Mara Voss"
THIRD_CHOICE = "Dorian Reed"
CHARACTERS = (
    FIRST_CHOICE,
    SECOND_CHOICE,
    THIRD_CHOICE,
    "Aurelio Vance",
    "Selene Ashgrave",
    "Cassius Vane",
    "Ilsa Morrow",
)
# Only one assignment has the least disappointment: several players get their second or third choice
OTHER_PLAYERS = {
    "Ben": ("Hale", (FIRST_CHOICE, "Ilsa Morrow", "Aurelio Vance")),
    "Clara": ("Wynn", ("Ilsa Morrow", "Cassius Vane", "Aurelio Vance")),
    "Dario": ("Kell", (SECOND_CHOICE, "Ilsa Morrow", "Selene Ashgrave")),
    "Elena": ("Marsh", (THIRD_CHOICE, FIRST_CHOICE, "Selene Ashgrave")),
    "Finn": ("Oakes", (THIRD_CHOICE, SECOND_CHOICE, "Cassius Vane")),
}
FIRST_RUN = {
    "Alice Stone": FIRST_CHOICE,
    "Ben Hale": "Ilsa Morrow",
    "Clara Wynn": "Cassius Vane",
    "Dario Kell": SECOND_CHOICE,
    "Elena Marsh": "Selene Ashgrave",
    "Finn Oakes": THIRD_CHOICE,
}
# Blocking Alice from her first choice moves three players
SECOND_RUN = {"Alice Stone": SECOND_CHOICE, "Ben Hale": FIRST_CHOICE, "Dario Kell": "Ilsa Morrow"}
PLAYER_NAME = "Alice Stone"


def prepare_event() -> str:
    """Create an event with casting, its characters and other players with preferences sent; return the slug."""
    prepare_data("Vaelmoor Chronicle")
    association = Association.objects.first()
    event = Event.objects.create(association=association, name=EVENT, slug="vaelmoor")
    run = event.runs.first()
    run.start = timezone.localdate() + dt.timedelta(days=30)
    run.end = run.start + dt.timedelta(days=2)
    run.save()
    for slug in ("character", "casting"):
        event.features.add(Feature.objects.get(slug=slug))
    EventConfig.objects.create(event=event, name="casting_min", value="2")
    EventConfig.objects.create(event=event, name="casting_max", value="3")
    for name in CHARACTERS:
        Character.objects.create(event=event, name=name)

    ticket = event.tickets.get(tier=TicketTier.STANDARD)
    player = Member.objects.get(user__email="user@test.it")
    set_avatar(player)
    Registration.objects.create(run=run, member=player, ticket=ticket)
    for name, (surname, preferences) in OTHER_PLAYERS.items():
        user = User.objects.create(username=name.lower(), email=f"{name.lower()}@example.com")
        member = user.member
        member.name = name
        member.surname = surname
        member.save()
        Membership.objects.update_or_create(
            member=member,
            association_id=association.id,
            defaults={"status": MembershipStatus.ACCEPTED, "compiled": True},
        )
        Registration.objects.create(run=run, member=member, ticket=ticket)
        for rank, character in enumerate(preferences, start=1):
            element = str(Character.objects.get(event=event, name=character).uuid)
            Casting.objects.create(run=run, member=member, element=element, pref=rank, typ=0)
    return event.slug


def choice(slug: str, character: str) -> str:
    """Return the selector of the lock toggle of a character, in the row of the player."""
    member = Member.objects.get(user__email="user@test.it")
    element = Character.objects.get(event__slug=slug, name=character).uuid
    return f'#main_grid a.change[pid="{member.uuid}"][oid="{element}"]'


def test_assign_short_video(director: Director) -> None:
    """Record a player ranking characters, then the organizer casting everyone at once."""
    page = director.page
    slug = prepare_event()
    login_user(page, director.base_url)
    director.goto(f"/{slug}/casting/")
    director.start()

    director.hook("Players pick who they want to play")
    director.hold(2.0)
    director.say("Tap the characters, in order of preference")
    for character in (FIRST_CHOICE, SECOND_CHOICE, THIRD_CHOICE):
        director.click(page.locator("#char-list .char-card").filter(has_text=character))
    expect(page.locator("#pref-list")).to_contain_text(THIRD_CHOICE)
    director.say("Drag to reorder, then send")
    director.spotlight(page.locator("#pref-list"), 2.0)
    director.confirm(page.locator("#submit"), settle=1.0)
    expect(page.locator("#pref-list")).to_contain_text(FIRST_CHOICE)

    with director.off_camera():
        login_as(director, login_orga, f"/{slug}/manage/casting/")()
    director.hook("One click casts everyone")
    grid = page.locator("#main_grid")
    expect(grid).to_contain_text(PLAYER_NAME)
    director.hold(1.5)
    director.say("Every player, every preference")
    director.spotlight(grid, 2.5)
    director.say("Not everyone gets a first pick...")
    director.click(page.locator("#exec"), settle=1.5)
    assigned = page.locator("#assegnazioni")
    for player, character in FIRST_RUN.items():
        expect(assigned).to_contain_text(f"{character} - {player}")
    director.say("...but it finds the best match for all")
    director.spotlight(assigned, 3.0)

    director.say("Block a pairing, run it again")
    blocked = page.locator(choice(slug, FIRST_CHOICE))
    director.click(blocked, settle=1.0)
    expect(blocked).to_have_text("NO")
    director.click(page.locator("#exec"), settle=1.5)
    for player, character in SECOND_RUN.items():
        expect(assigned).to_contain_text(f"{character} - {player}")
    director.say("Everyone else is rebalanced")
    director.spotlight(assigned, 3.0)
    director.say("Happy with it? Publish")
    director.confirm(page.locator("#go"), settle=1.5)

    with director.off_camera():
        login_as(director, login_user, f"/{slug}/")()
    director.hook("Every player sees their character")
    character = page.locator("#one").get_by_role("link", name=SECOND_CHOICE)
    expect(character).to_be_visible()
    director.spotlight(character, 3.0)
    director.stop()
