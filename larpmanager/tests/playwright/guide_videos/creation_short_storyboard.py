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

"""Short vertical video: a player writes a character, staff approve it, and approved fields lock."""

from __future__ import annotations

import datetime as dt
import re
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from larpmanager.models.association import Association
from larpmanager.models.base import Feature
from larpmanager.models.event import Event, EventConfig
from larpmanager.models.form import WritingOption, WritingQuestion, WritingQuestionType
from larpmanager.models.member import Member
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.models.writing import Character
from larpmanager.tests.playwright.guide_videos.helpers import (
    CONFIRM,
    login_as,
    open_menu,
    open_new,
    prepare_data,
    save_modal,
    set_avatar,
)
from larpmanager.tests.utils import get_modal_iframe, login_orga, login_user

if TYPE_CHECKING:
    from larpmanager.tests.playwright.guide_videos.director import Director

pytestmark = pytest.mark.e2e

TITLE = "Character creation"
VERTICAL = True
PACE = 0.8

EVENT = "Vaelmoor"
CHARACTER = "Mireille Duskwood"
LOCKED_FIELD = "Clan"
LOCKED_OPTIONS = ("Ashblood Court", "Silver Veil", "Iron Oath")
CHOSEN_OPTION = LOCKED_OPTIONS[1]
EDITABLE_FIELD = "Personal Notes"
NOTES = "Trusts no one at court."
NEW_FIELD = "Secret Ambition"
AMBITION = "Claim the Ashblood throne."


def prepare_event() -> str:
    """Create an event with character creation under approval, its fields and the player registered."""
    prepare_data("Vaelmoor Chronicle")
    association = Association.objects.first()
    event = Event.objects.create(association=association, name=EVENT, slug="vaelmoor")
    run = event.runs.first()
    run.start = timezone.localdate() + dt.timedelta(days=30)
    run.end = run.start + dt.timedelta(days=2)
    run.save()
    for slug in ("character", "user_character"):
        event.features.add(Feature.objects.get(slug=slug))
    # Saving again creates the default character fields of the enabled features
    event.save()
    EventConfig.objects.create(event=event, name="user_character_approval", value="True")

    clan = WritingQuestion.objects.create(
        event=event, name=LOCKED_FIELD, typ=WritingQuestionType.SINGLE, editable="c,s,r"
    )
    for name in LOCKED_OPTIONS:
        WritingOption.objects.create(event=event, question=clan, name=name)
    WritingQuestion.objects.create(event=event, name=EDITABLE_FIELD, typ="t", editable="c,s,r,a")

    player = Member.objects.get(user__email="user@test.it")
    set_avatar(player)
    ticket = event.tickets.get(tier=TicketTier.STANDARD)
    Registration.objects.create(run=run, member=player, ticket=ticket)
    return event.slug


def character_uuid(slug: str) -> str:
    """Return the uuid of the character created by the player."""
    return str(Character.objects.get(event__slug=slug, name=CHARACTER).uuid)


def test_creation_short_video(director: Director) -> None:
    """Record a player creating a character, staff approving it, and the approved field locking."""
    page = director.page
    slug = prepare_event()
    login_user(page, director.base_url)
    director.goto(f"/{slug}/")
    director.start()

    director.hook("Your players write their own characters")
    director.hold(1.5)
    director.say("Name, clan, notes: the fields you choose")
    director.click(page.locator("#one").get_by_role("link", name="Create your character"))
    director.type(page.locator("#id_name"), CHARACTER)
    director.click(page.locator("label", has_text=CHOSEN_OPTION))
    director.type(page.locator('input[type="text"][id^="id_que_"]'), NOTES)
    director.confirm(page.get_by_role("button", name=CONFIRM), settle=1.5)
    director.say("Then send it to staff for approval")
    director.click(page.locator("a.reg-action-link", has_text="ready to propose"))
    director.click(page.get_by_text("Click here to confirm that"))
    director.confirm(page.get_by_role("button", name="Confirm"), settle=1.0)
    status = page.locator("#one").get_by_text("Status: Proposed")
    expect(status).to_be_visible()
    director.spotlight(status, 2.0)

    with director.off_camera():
        uuid = character_uuid(slug)
        login_as(director, login_orga, f"/{slug}/manage/")()
    director.hook("You stay in control")
    notice = page.get_by_text("characters to approve")
    expect(notice).to_be_visible()
    director.spotlight(notice, 2.0)
    director.say("Review it")
    open_menu(director, re.compile(r"^Characters"))
    director.click(page.locator("tr", has_text=CHARACTER).locator(".fa-edit"), settle=0.8)
    modal = get_modal_iframe(page)
    # The modal sits low on a phone: the headline at the top keeps its Confirm uncovered
    director.hook("Request changes, or approve")
    director.select(modal.locator("#id_status"), "a")
    save_modal(director, modal)
    approved = page.get_by_role("heading", name=re.compile("Approved", re.IGNORECASE))
    expect(approved).to_be_visible()
    director.spotlight(approved, 1.5)

    director.hook("Add any field you need, any time")
    open_menu(director, "Sheet")
    modal = open_new(director)
    director.select(modal.locator("#id_typ"), "t")
    director.type(modal.locator("#id_name"), NEW_FIELD)
    save_modal(director, modal)
    new_field = page.locator("tr", has_text=NEW_FIELD)
    expect(new_field).to_be_visible()
    director.spotlight(new_field, 1.5)

    with director.off_camera():
        login_as(director, login_user, f"/{slug}/character/{uuid}/")()
    director.hook("Approved: ready to play")
    status = page.locator("#one").get_by_text("Status: Approved")
    expect(status).to_be_visible()
    director.spotlight(status, 2.0)
    director.say(f"{LOCKED_FIELD} is now locked, new fields open to fill")
    open_menu(director, "Edit")
    expect(page.locator("label", has_text=CHOSEN_OPTION)).to_have_count(0)
    ambition = page.locator('input[type="text"][id^="id_que_"]').last
    director.type(ambition, AMBITION)
    director.confirm(page.get_by_role("button", name=CONFIRM), settle=1.5)
    saved = page.locator("#one").get_by_text(AMBITION)
    expect(saved).to_be_visible()
    director.spotlight(saved, 2.5)
    director.stop()
