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

"""Short vertical video: a player levels up a character, then the organizer designs the ability tree."""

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
from larpmanager.models.experience import AbilityExp, AbilityTypeExp, Operation, RuleExp, SystemExp
from larpmanager.models.form import WritingChoice, WritingOption, WritingQuestion, WritingQuestionType
from larpmanager.models.member import Member
from larpmanager.models.registration import Registration, RegistrationCharacterRel, TicketTier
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
from larpmanager.tests.utils import login_orga, login_user

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

    from larpmanager.tests.playwright.guide_videos.director import Director

pytestmark = pytest.mark.e2e

TITLE = "Character abilities"
VERTICAL = True

EVENT = "Vaelmoor"
CHARACTER = "Bram Ironfist"
STARTING_XP = "20"
BOOSTED_HIT_POINTS = "25"
NEW_ABILITY = "Berserker Rage"
NEW_ABILITY_COST = "10"
PACE = 0.8


def prepare_event() -> tuple[str, str]:
    """Create an event with a Fighter character of the player and a small ability tree; return slug and uuid."""
    prepare_data("Vaelmoor Chronicle")
    association = Association.objects.first()
    event = Event.objects.create(association=association, name=EVENT, slug="vaelmoor")
    run = event.runs.first()
    run.start = timezone.localdate() + dt.timedelta(days=30)
    run.end = run.start + dt.timedelta(days=2)
    run.save()
    for slug in ("character", "user_character", "experience"):
        event.features.add(Feature.objects.get(slug=slug))
    EventConfig.objects.create(event=event, name="exp_user", value="True")
    EventConfig.objects.create(event=event, name="exp_start", value=STARTING_XP)
    system, _created = SystemExp.objects.get_or_create(event=event, number=1, defaults={"name": "XP"})

    race = WritingQuestion.objects.create(event=event, name="Race", typ=WritingQuestionType.SINGLE)
    klass = WritingQuestion.objects.create(event=event, name="Class", typ=WritingQuestionType.SINGLE)
    dwarf = WritingOption.objects.create(event=event, question=race, name="Dwarf")
    WritingOption.objects.create(event=event, question=race, name="Elf")
    fighter = WritingOption.objects.create(event=event, question=klass, name="Fighter")
    mage = WritingOption.objects.create(event=event, question=klass, name="Mage")
    hit_points = WritingQuestion.objects.create(event=event, name="Hit Points", typ=WritingQuestionType.COMPUTED)

    combat = AbilityTypeExp.objects.create(event=event, name="Combat")
    magic = AbilityTypeExp.objects.create(event=event, name="Magic")
    general = AbilityTypeExp.objects.create(event=event, name="General")

    def ability(
        name: str, typ: AbilityTypeExp, cost: int, descr: str, requirement=None, prerequisite=None
    ) -> AbilityExp:
        created = AbilityExp.objects.create(event=event, system=system, typ=typ, name=name, cost=cost, descr=descr)
        if requirement:
            created.requirements.set([requirement])
        if prerequisite:
            created.prerequisites.set([prerequisite])
        return created

    weapon = ability("Weapon Training", combat, 5, "Basic mastery of melee weapons.", fighter)
    shield = ability("Shield Wall", combat, 5, "Hold the line against any charge.", fighter, weapon)
    ability("Arcane Bolt", magic, 5, "A basic bolt of arcane energy.", mage)
    # Affordable alternatives, left unbought to show the player has a choice
    ability("Battle Cry", combat, 10, "Rally your allies with a roar.", fighter)
    ability("First Aid", general, 5, "Bind wounds and stop the bleeding.")
    ability("Tracking", general, 5, "Follow footprints through any terrain.")
    ability("Haggling", general, 10, "Always get a better price.")
    RuleExp.objects.create(
        event=event, name="Base Hit Points", field=hit_points, operation=Operation.ADDITION, amount=10
    )
    toughness = RuleExp.objects.create(
        event=event, name="Shield Wall Toughness", field=hit_points, operation=Operation.ADDITION, amount=15
    )
    toughness.abilities.set([shield])

    character = Character.objects.create(event=event, name=CHARACTER, teaser="A dwarven shield-bearer.")
    WritingChoice.objects.create(element_id=character.id, question=race, option=dwarf)
    WritingChoice.objects.create(element_id=character.id, question=klass, option=fighter)
    player = Member.objects.get(user__email="user@test.it")
    set_avatar(player)
    character.player = player
    character.save()
    ticket = event.tickets.get(tier=TicketTier.STANDARD)
    registration = Registration.objects.create(run=run, member=player, ticket=ticket)
    RegistrationCharacterRel.objects.create(registration=registration, character=character)
    return event.slug, str(character.uuid)


def ability_card(page: Page, name: str) -> Locator:
    """Return the card of an ability the player can buy."""
    return page.locator(".ability-card", has_text=name)


def buy(director: Director, name: str) -> None:
    """Select an ability card and confirm the purchase."""
    page = director.page
    director.click(ability_card(page, name))
    director.confirm(page.get_by_role("button", name=CONFIRM), settle=1.2)


def pick_option(director: Director, modal: Locator, row: str, name: str) -> None:
    """Search an option in a multiple choice field of the ability form and pick it."""
    director.type(modal.get_by_role("row", name=row).get_by_role("searchbox"), name[:5])
    director.click(modal.get_by_role("option", name=name))


def test_abilities_short_video(director: Director) -> None:
    """Record a player unlocking abilities, then the organizer adding one to the tree."""
    page = director.page
    slug, uuid = prepare_event()
    abilities_path = f"/{slug}/character/{uuid}/abilities/"
    login_user(page, director.base_url)
    director.goto(abilities_path)
    director.start()

    director.hook("Your players level up their own characters")
    director.hold(2.5)
    director.say("Spend XP on an ability...")
    buy(director, "Weapon Training")
    director.say("...and the next one unlocks")
    expect(ability_card(page, "Shield Wall")).to_be_visible()
    director.hold(1.5)
    buy(director, "Shield Wall")
    director.say("Abilities change the character sheet")
    open_menu(director, CHARACTER)
    hit_points = page.get_by_text(re.compile(r"Hit Points:?\s*\d+")).first
    expect(hit_points).to_contain_text(BOOSTED_HIT_POINTS)
    director.spotlight(hit_points, 2.5)

    with director.off_camera():
        login_as(director, login_orga, f"/{slug}/manage/experience/abilities/")()
    director.hook("You design the whole tree")
    director.hold(2.0)
    director.say("Any ability, with its type and XP cost")
    modal = open_new(director)
    director.type(modal.locator("#id_name"), NEW_ABILITY)
    director.click(modal.locator("#select2-id_typ-container"))
    director.click(modal.get_by_role("option", name="Combat"))
    director.type(modal.locator("#id_cost"), NEW_ABILITY_COST)
    director.say("Pre-requisites: abilities needed first")
    pick_option(director, modal, "Pre-requisites", "Shield Wall")
    director.say("Requirements: a class, a race, any character option")
    pick_option(director, modal, "Requirements", "Fighter")
    director.hold(1.0)
    save_modal(director, modal)
    expect(page.locator("tr", has_text=NEW_ABILITY)).to_be_visible()
    director.spotlight(page.locator("tr", has_text=NEW_ABILITY), 1.5)

    with director.off_camera():
        login_as(director, login_user, abilities_path)()
    director.say(f"{CHARACTER} can now reach {NEW_ABILITY}")
    expect(ability_card(page, NEW_ABILITY)).to_be_visible()
    director.spotlight(ability_card(page, NEW_ABILITY), 3.0)
    director.stop()
