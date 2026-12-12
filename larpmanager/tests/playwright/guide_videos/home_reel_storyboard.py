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
"""Home page reel: a player signs up, the organizer casts everyone, the player opens their character."""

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
from larpmanager.models.event import Event, EventConfig, RegistrationStatus
from larpmanager.models.member import Member, Membership, MembershipStatus
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.models.writing import Character
from larpmanager.tests.playwright.guide_videos.helpers import (
    PORTRAITS,
    login_as,
    open_menu,
    prepare_data,
    set_avatar,
)
from larpmanager.tests.utils import login_orga, login_user

if TYPE_CHECKING:
    from larpmanager.tests.playwright.guide_videos.director import Director

pytestmark = pytest.mark.e2e

TITLE = "LarpManager"
REEL = True
PACE = 0.7

EVENT = "Vaelmoor"
PLAYER_NAME = "Alice Stone"
PLAYER_CHOICES = ("Lucian Thorne", "Mara Voss", "Dorian Reed")
CHARACTERS = {
    "Lucian Thorne": "Heir to a fallen house, back to claim what was taken.",
    "Mara Voss": "Smuggler queen of the lower docks, owed favours by half the city.",
    "Dorian Reed": "Court physician who knows every secret worth killing for.",
    "Aurelio Vance": "Captain of the guard, loyal to a crown that forgot him.",
    "Selene Ashgrave": "Oracle of the drowned temple, haunted by a vision of fire.",
    "Cassius Vane": "Duelist for hire with a debt he cannot repay.",
    "Ilsa Morrow": "Archivist who found a name that should not exist.",
}
# With these preferences the least disappointing cast gives the player her second choice
OTHER_PLAYERS = {
    "Ben": ("Hale", ("Lucian Thorne", "Ilsa Morrow", "Aurelio Vance")),
    "Clara": ("Wynn", ("Ilsa Morrow", "Cassius Vane", "Aurelio Vance")),
    "Dario": ("Kell", ("Cassius Vane", "Ilsa Morrow", "Selene Ashgrave")),
    "Elena": ("Marsh", ("Dorian Reed", "Lucian Thorne", "Selene Ashgrave")),
    "Finn": ("Oakes", ("Aurelio Vance", "Selene Ashgrave", "Cassius Vane")),
    "Greta": ("Lind", ("Lucian Thorne", "Dorian Reed", "Selene Ashgrave")),
}


def prepare_event() -> str:
    """Create an open event with casting, its characters and other players with preferences sent; return the slug."""
    prepare_data("Vaelmoor Chronicle")
    association = Association.objects.first()
    event = Event.objects.create(association=association, name=EVENT, slug="vaelmoor")
    run = event.runs.first()
    run.start = timezone.localdate() + dt.timedelta(days=45)
    run.end = run.start + dt.timedelta(days=2)
    run.registration_status = RegistrationStatus.OPEN
    run.save()
    for slug in ("character", "casting"):
        event.features.add(Feature.objects.get(slug=slug))
    EventConfig.objects.create(event=event, name="casting_min", value="2")
    EventConfig.objects.create(event=event, name="casting_max", value="3")
    for name, teaser in CHARACTERS.items():
        Character.objects.create(event=event, name=name, teaser=teaser)

    set_avatar(Member.objects.get(user__email="user@test.it"))
    ticket = event.tickets.get(tier=TicketTier.STANDARD)
    for name, (surname, preferences) in OTHER_PLAYERS.items():
        user = User.objects.create(username=name.lower(), email=f"{name.lower()}@example.com")
        member = user.member
        member.name = name
        member.surname = surname
        member.save()
        if name in PORTRAITS:
            set_avatar(member)
        Membership.objects.update_or_create(
            member=member,
            association_id=association.id,
            defaults={"status": MembershipStatus.ACCEPTED, "compiled": True},
        )
        Registration.objects.create(run=run, member=member, ticket=ticket)
        add_preferences(event, member, preferences)
    return event.slug


def add_preferences(event: Event, member: Member, preferences: tuple[str, ...]) -> None:
    """Save the casting preferences of a player, in order."""
    run = event.runs.first()
    for rank, character in enumerate(preferences, start=1):
        element = str(Character.objects.get(event=event, name=character).uuid)
        Casting.objects.create(run=run, member=member, element=element, pref=rank, typ=0)


def test_home_reel_video(director: Director) -> None:
    """Record one event from signup to casting, as a silent loop for the home page."""
    page = director.page
    slug = prepare_event()
    login_user(page, director.base_url)
    director.goto(f"/{slug}/register/")
    director.start()

    director.hook("Players sign up in a minute")
    director.hold(1.0)
    director.confirm(page.get_by_role("button", name="Continue"), settle=0.8)
    director.confirm(page.locator("#register_go"), settle=1.2)
    director.hook("...and pick who they want to play")
    for name in PLAYER_CHOICES:
        director.click(page.locator("#char-list .char-card").filter(has_text=name), settle=0.3)
    expect(page.locator("#pref-list")).to_contain_text(PLAYER_CHOICES[-1])
    director.confirm(page.locator("#submit"), settle=1.0)
    expect(page.locator("#pref-list")).to_contain_text(PLAYER_CHOICES[0])

    with director.off_camera():
        login_as(director, login_orga, f"/{slug}/manage/registrations/")()
    director.hook("You see every signup at a glance")
    expect(page.locator("#page-wrapper")).to_contain_text(PLAYER_NAME)
    director.spotlight(page.locator("table").filter(has_text=PLAYER_NAME).first, 2.5)

    director.hook("Casting matches characters to preferences")
    open_menu(director, "Casting")
    grid = page.locator("#main_grid")
    expect(grid).to_contain_text(PLAYER_NAME)
    director.hold(1.0)
    director.click(page.locator("#exec"), settle=1.2)
    assigned = page.locator("#assegnazioni")
    expect(assigned).to_contain_text(PLAYER_NAME)
    director.spotlight(assigned, 2.5)
    director.confirm(page.locator("#go"), settle=1.2)

    with director.off_camera():
        login_as(director, login_user, f"/{slug}/")()
    director.hook("Every player gets their character")
    character = page.locator("#one").get_by_role("link", name=PLAYER_CHOICES[1])
    expect(character).to_be_visible()
    director.spotlight(character, 1.5)
    director.click(character, settle=1.2)
    expect(page.locator("#one")).to_contain_text(CHARACTERS[PLAYER_CHOICES[1]])
    director.hold(2.5)
    director.stop()
