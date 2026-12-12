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
"""Home page reel: a player signs up and sees how to pay, the organizer reviews registrations, accounting, features."""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from playwright.sync_api import expect

from larpmanager.cache.association import clear_association_cache
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.accounting import (
    AccountingItemExpense,
    AccountingItemInflow,
    AccountingItemOutflow,
    AccountingItemPayment,
    BalanceChoices,
    ExpenseChoices,
    PaymentChoices,
)
from larpmanager.models.association import Association
from larpmanager.models.base import Feature, PaymentMethod
from larpmanager.models.event import Event, RegistrationStatus
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionStatus,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
)
from larpmanager.models.member import Member, Membership, MembershipStatus
from larpmanager.models.registration import Registration, RegistrationCharacterRel, TicketTier
from larpmanager.models.utils import get_payment_details_path, save_payment_details
from larpmanager.models.writing import Character
from larpmanager.tests.playwright.guide_videos.helpers import (
    PORTRAITS,
    login_as,
    open_menu,
    prepare_data,
    save_modal,
    set_avatar,
)
from larpmanager.tests.utils import get_modal_iframe, login_orga, login_user

if TYPE_CHECKING:
    from larpmanager.tests.playwright.guide_videos.director import Director

pytestmark = pytest.mark.e2e

TITLE = "LarpManager"
REEL = True
RICH_TEXT = True
PACE = 0.6

ORGANIZATION = "Vaelmoor Chronicle"
EVENT = "Vaelmoor"
PLAYER_NAME = "Alice Stone"
TICKET_PRICE = Decimal(80)
WIRE_IBAN = "XX00 DEMO 0000 0000 0000"
PAYMENT_DETAILS = {
    "wire_descr": "Bank transfer to the organization",
    "wire_fee": "0",
    "wire_payee": ORGANIZATION,
    "wire_iban": WIRE_IBAN,
    "wire_bic": "DEMOXXXX",
    "any_descr": "Pay in person at the next meeting",
    "any_fee": "0",
    "stripe_descr": "Credit or debit card",
    "sumup_descr": "Card, Apple Pay or Google Pay",
    "paypal_v2_descr": "PayPal account or card",
}
# Payment methods offered to players, by slug: only listed, never used, so only their descriptions are set
PAYMENT_METHODS = {"wire": "Wire", "paypal_v2": "Paypal", "stripe": "Stripe", "sumup": "SumUp", "any": "Freeform"}
# Features highlighted at the end, in page order
KEY_FEATURES = ("Casting algorithm", "Character creation", "Experience points", "Fixed instalments", "Plots")
# Questions of the registration form: name, type, mandatory, options with their price
QUESTIONS = (
    ("Arrival", BaseQuestionType.SINGLE, True, (("Own car", 0), ("Shuttle bus", 10))),
    ("Accommodation", BaseQuestionType.SINGLE, True, (("Own tent", 0), ("Rental tent", 15), ("Cabin bed", 25))),
    ("Meals", BaseQuestionType.MULTIPLE, False, (("Vegetarian", 0), ("Gluten free", 0), ("Snack pack", 8))),
    ("Weapon kit", BaseQuestionType.SINGLE, False, (("Bring my own", 0), ("Basic kit", 12), ("Deluxe kit", 20))),
)
# Orders after the ticket question, created with the event
QUESTION_FIRST_ORDER = 100
PLAYER_CHOICES = ("Shuttle bus", "Cabin bed", "Vegetarian", "Deluxe kit")
PLAYER_TOTAL = "135"
# Other players: name, surname, chosen options, amount paid
OTHER_PLAYERS = (
    ("Ben", "Hale", ("Own car", "Own tent", "Bring my own"), 80),
    ("Clara", "Wynn", ("Shuttle bus", "Rental tent", "Gluten free", "Basic kit"), 117),
    ("Dario", "Kell", ("Own car", "Cabin bed", "Snack pack", "Deluxe kit"), 133),
    ("Elena", "Marsh", ("Own car", "Own tent", "Vegetarian"), 40),
    ("Finn", "Oakes", ("Shuttle bus", "Cabin bed", "Deluxe kit"), 135),
    ("Greta", "Lind", ("Own car", "Rental tent", "Basic kit"), 107),
    ("Hugo", "Brandt", ("Own car", "Own tent", "Snack pack"), 88),
    ("Ines", "Varga", ("Shuttle bus", "Rental tent", "Vegetarian", "Bring my own"), 50),
)
# Characters assigned to the players, the first to the player recorded, the others in the order of OTHER_PLAYERS
CHARACTERS = {
    "Mara Voss": "Smuggler queen of the lower docks, owed favours by half the city.",
    "Lucian Thorne": "Heir to a fallen house, back to claim what was taken.",
    "Ilsa Morrow": "Archivist who found a name that should not exist.",
    "Cassius Vane": "Duelist for hire with a debt he cannot repay.",
    "Dorian Reed": "Court physician who knows every secret worth killing for.",
    "Aurelio Vance": "Captain of the guard, loyal to a crown that forgot him.",
    "Selene Ashgrave": "Oracle of the drowned temple, haunted by a vision of fire.",
    "Bram Hollow": "Gravedigger who hears the dead whisper their debts.",
    "Wren Calder": "Street thief raised by the temple she now robs.",
}
EDITED_CHARACTER = "Mara Voss"
CHARACTER_TEXT = "Tonight the harbor master calls in the favour you owe him."
# Registration questions shown as columns of the registrations list
LIST_QUESTIONS = ("Accommodation", "Meals", "Weapon kit")
EXPENSES = (
    ("Foam swords for the duel", 85, ExpenseChoices.PROP, BalanceChoices.MATER),
    ("Lanterns for the night camp", 45, ExpenseChoices.PROP, BalanceChoices.MATER),
    ("Groceries for the tavern", 160, ExpenseChoices.KITCH, BalanceChoices.MATER),
)
OUTFLOWS = (
    ("Campsite rent", 400, ExpenseChoices.LOCAT, BalanceChoices.SERV),
    ("Event insurance", 60, ExpenseChoices.OTHER, BalanceChoices.DIVER),
)
INFLOWS = (("Sponsorship from a local game shop", 150),)
REVENUE = "1035"
COSTS = "750"
PROFIT = "285"


def prepare_event() -> str:
    """Create an open event with a priced form, paid registrations, expenses and payment methods; return the slug."""
    prepare_data(ORGANIZATION)
    association = Association.objects.get()
    Path(get_payment_details_path(association)).unlink(missing_ok=True)
    for slug in ("payment", "expense", "outflow", "inflow"):
        association.features.add(Feature.objects.get(slug=slug))
    association.payment_methods.set(PaymentMethod.objects.filter(slug__in=PAYMENT_METHODS))
    save_payment_details(association, PAYMENT_DETAILS)
    reset_association_features(association.id)
    clear_association_cache(association.slug)

    event = Event.objects.create(association=association, name=EVENT, slug="vaelmoor")
    run = event.runs.first()
    run.start = timezone.localdate() + dt.timedelta(days=45)
    run.end = run.start + dt.timedelta(days=2)
    run.registration_status = RegistrationStatus.OPEN
    run.save()
    event.features.add(Feature.objects.get(slug="character"))
    for name, teaser in CHARACTERS.items():
        Character.objects.create(event=event, name=name, teaser=teaser)
    ticket = event.tickets.get(tier=TicketTier.STANDARD)
    ticket.price = TICKET_PRICE
    ticket.save()

    options = {}
    for order, (name, typ, mandatory, choices) in enumerate(QUESTIONS, start=QUESTION_FIRST_ORDER):
        question = RegistrationQuestion.objects.create(
            event=event,
            name=name,
            typ=typ,
            order=order,
            status=QuestionStatus.MANDATORY if mandatory else QuestionStatus.OPTIONAL,
        )
        for number, (option, price) in enumerate(choices, start=1):
            options[option] = RegistrationOption.objects.create(
                event=event, question=question, name=option, price=price, order=number
            )

    set_avatar(Member.objects.get(user__email="user@test.it"))
    for (name, surname, choices, paid), character in zip(OTHER_PLAYERS, list(CHARACTERS)[1:], strict=True):
        member = add_member(association, name, surname)
        registration = Registration.objects.create(run=run, member=member, ticket=ticket)
        for option in choices:
            RegistrationChoice.objects.create(
                registration=registration, question=options[option].question, option=options[option]
            )
        registration.save()
        assign_character(registration, character)
        AccountingItemPayment.objects.create(
            member=member, association=association, registration=registration, value=paid, pay=PaymentChoices.MONEY
        )

    staff = Member.objects.get(user__username="ben")
    for description, value, kind, balance in EXPENSES:
        AccountingItemExpense.objects.create(
            member=staff,
            association=association,
            run=run,
            descr=description,
            value=value,
            exp=kind,
            balance=balance,
            is_approved=True,
        )
    for description, value, kind, balance in OUTFLOWS:
        AccountingItemOutflow.objects.create(
            association=association,
            run=run,
            descr=description,
            value=value,
            exp=kind,
            balance=balance,
            payment_date=timezone.localdate(),
        )
    for description, value in INFLOWS:
        AccountingItemInflow.objects.create(
            association=association, run=run, descr=description, value=value, payment_date=timezone.localdate()
        )
    return event.slug


def assign_character(registration: Registration, name: str) -> None:
    """Assign a character of the event to a registration."""
    character = Character.objects.get(event_id=registration.run.event_id, name=name)
    RegistrationCharacterRel.objects.create(registration=registration, character=character)


def complete_player_registration(slug: str) -> None:
    """Record the payment of the recorded player and assign her the first character."""
    registration = Registration.objects.get(run__event__slug=slug, member__user__email="user@test.it")
    AccountingItemPayment.objects.create(
        member=registration.member,
        association_id=registration.run.event.association_id,
        registration=registration,
        value=Decimal(PLAYER_TOTAL),
        pay=PaymentChoices.MONEY,
    )
    assign_character(registration, next(iter(CHARACTERS)))


def add_member(association: Association, name: str, surname: str) -> Member:
    """Create a player with an accepted membership, and a portrait if one exists."""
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
    return member


def test_home_reel_video(director: Director) -> None:
    """Record a registration with options, payment methods, registrations list, accounting and key features."""
    page = director.page
    slug = prepare_event()
    login_user(page, director.base_url)
    director.goto(f"/{slug}/register/")
    director.start()

    director.hook("Your registration form, your options")
    director.hold(0.8)
    for option in PLAYER_CHOICES:
        director.click(page.locator("label", has_text=option), settle=0.2)
    director.confirm(page.get_by_role("button", name="Continue"), settle=0.8)
    director.hook("Prices add up by themselves")
    summary = page.locator("#riepilogo")
    expect(summary).to_contain_text(PLAYER_TOTAL)
    director.spotlight(summary, 2.0)
    director.confirm(page.locator("#register_go"), settle=1.0)

    director.hook("Players pay the way you choose")
    director.click(page.get_by_role("link", name=re.compile(f"A payment of {PLAYER_TOTAL}")), settle=1.0)
    methods = page.locator("table").filter(has=page.get_by_role("columnheader", name="Wire", exact=True))
    for method in PAYMENT_METHODS.values():
        expect(methods).to_contain_text(method)
    director.spotlight(methods, 2.0)
    director.hook("Money comes directly to you")
    director.hold(2.0)

    with director.off_camera():
        complete_player_registration(slug)
        login_as(director, login_orga, f"/{slug}/manage/registrations/")()
    director.hook("Manage the registrations and assigned characters")
    registrations = page.locator("#page-wrapper table").filter(has_text=PLAYER_NAME).first
    for name in CHARACTERS:
        expect(registrations).to_contain_text(name)
    director.spotlight(registrations, 2.0)
    for question in LIST_QUESTIONS:
        director.click(page.locator("a.load_que", has_text=question), settle=0.6)
    expect(registrations).to_contain_text("Cabin bed")
    director.spotlight(registrations, 2.5)

    director.hook("Write and edit your characters")
    open_menu(director, "Characters")
    character_row = page.locator("tr", has_text=EDITED_CHARACTER)
    expect(character_row).to_be_visible()
    director.hold(1.0)
    director.click(character_row.locator(".fa-edit"), settle=0.8)
    modal = get_modal_iframe(page)
    director.click(modal.locator('a.my_toggle[tog^="f_id_text"]'), settle=0.8)
    director.type(modal.frame_locator('iframe[id^="id_text"]').locator("body"), CHARACTER_TEXT)
    director.hold(0.6)
    save_modal(director, modal)
    director.spotlight(page.locator("tr", has_text=EDITED_CHARACTER), 1.2)

    director.hook("Your accounting, always under control")
    open_menu(director, "Accounting")
    revenue = page.locator("h2", has_text="Realized revenue")
    costs = page.locator("h2", has_text="Total costs")
    profit = page.locator("h2", has_text="Net profit")
    expect(revenue).to_contain_text(REVENUE)
    expect(costs).to_contain_text(COSTS)
    expect(profit).to_contain_text(PROFIT)
    director.spotlight(revenue, 1.2)
    director.spotlight(profit, 1.5)

    director.hook("Turn on only what your larp needs")
    open_menu(director, "Features")
    for feature in KEY_FEATURES:
        director.spotlight(page.locator(".feature_checkbox").filter(has=page.get_by_text(feature, exact=True)), 1.6)
    director.hold(1.0)
    director.stop()
