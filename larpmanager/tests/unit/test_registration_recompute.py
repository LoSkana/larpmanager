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

"""Tests for the recompute of the registration accounting after payments and balance changes."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.utils import timezone

from larpmanager.accounting.recompute import check_registration_background, recompute_registration
from larpmanager.cache.feature import clear_event_features_cache, reset_association_features
from larpmanager.cache.widget import get_widget_cache_key
from larpmanager.management.commands.automate import Command
from larpmanager.models.accounting import (
    AccountingItemOther,
    AccountingItemPayment,
    OtherChoices,
    PaymentChoices,
)
from larpmanager.models.base import Feature
from larpmanager.models.event import Run
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    QuestionStatus,
    WritingChoice,
    WritingOption,
    WritingQuestion,
)
from larpmanager.models.member import Member, Membership
from larpmanager.models.registration import Registration, RegistrationCharacterRel, RegistrationSurcharge
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.event import reload_registrations


class TestRegistrationRecompute(BaseTestCase):
    """The totals of the registrations and the balances of the member stay aligned."""

    def setUp(self) -> None:
        super().setUp()
        member = self.create_member(user=self.create_user(username="recompute", email="recompute@example.org"))
        Membership.objects.filter(member=member).update(credit=0, tokens=0)
        # Fetched again, without the membership attached by the helper
        self.member = Member.objects.get(pk=member.pk)
        self.association = self.get_association()
        self.run = self.get_run()
        self.event = self.run.event
        for slug in ("tokens", "credits"):
            feature, _created = Feature.objects.get_or_create(
                slug=slug, defaults={"name": slug.capitalize(), "overall": True}
            )
            self.association.features.add(feature)
        reset_association_features(self.association.id)
        clear_event_features_cache(self.event.id)
        self.paid_ticket = self.ticket(event=self.event, price=Decimal(100))

    def register(self, run: Run | None = None) -> Registration:
        """Create a registration of the member costing 100."""
        return self.create_registration(member=self.member, run=run or self.run, ticket=self.paid_ticket)

    def other_run(self) -> Run:
        """Create a second run of the event."""
        start = timezone.localdate() + timedelta(days=60)
        return self.create_run(event=self.event, number=9, start=start, end=start)

    def give(self, value: int, oth: str = OtherChoices.CREDIT) -> AccountingItemOther:
        """Give credits or tokens to the member."""
        return AccountingItemOther.objects.create(
            member=self.member,
            association=self.association,
            value=Decimal(value),
            oth=oth,
            descr="Balance",
        )

    def pay(self, registration: Registration, value: int) -> AccountingItemPayment:
        """Pay the registration with money."""
        return AccountingItemPayment.objects.create(
            member=self.member,
            association=self.association,
            registration=registration,
            value=Decimal(value),
            pay=PaymentChoices.MONEY,
        )

    def paid_with(self, registration: Registration, pay: str) -> Decimal:
        """Return how much of the registration was paid with a payment type."""
        items = AccountingItemPayment.objects.filter(registration=registration, pay=pay)
        return sum((item.value for item in items), Decimal(0))

    def check(self, registration: Registration, *, payed: int, credit: int, tokens: int = 0) -> None:
        """Check the total paid of the registration and the balances of the member."""
        registration.refresh_from_db()
        membership = Membership.objects.get(member=self.member, association=self.association)
        actual = (registration.tot_iscr, registration.tot_payed, membership.credit, membership.tokens)
        assert actual == (Decimal(100), Decimal(payed), Decimal(credit), Decimal(tokens))

    def test_payment_updates_totals(self) -> None:
        registration = self.register()
        self.pay(registration, 30)
        self.check(registration, payed=30, credit=0)

    def test_payment_deletion_updates_totals(self) -> None:
        registration = self.register()
        payment = self.pay(registration, 30)
        payment.delete()
        self.check(registration, payed=0, credit=0)

    def test_given_balance_pays_registration_once(self) -> None:
        registration = self.register()
        self.give(30, OtherChoices.TOKEN)
        self.give(90)
        self.check(registration, payed=100, credit=20)
        assert self.paid_with(registration, PaymentChoices.TOKEN) == Decimal(30)
        assert self.paid_with(registration, PaymentChoices.CREDIT) == Decimal(70)

    def test_balance_never_spent_twice(self) -> None:
        first, second = self.register(), self.register(self.other_run())
        self.give(130)
        paid = self.paid_with(first, PaymentChoices.CREDIT) + self.paid_with(second, PaymentChoices.CREDIT)
        assert paid == Decimal(130)
        assert Membership.objects.get(member=self.member, association=self.association).credit == 0

    def test_overpayment_returns_credits(self) -> None:
        registration = self.register()
        self.give(60)
        self.pay(registration, 70)
        self.check(registration, payed=100, credit=30)

    def test_overpayment_sets_payment_date(self) -> None:
        """A payment settled by returning the exceeding credits is complete."""
        registration = self.register()
        self.give(60)
        registration.refresh_from_db()
        assert registration.payment_date is None
        self.pay(registration, 70)
        registration.refresh_from_db()
        assert registration.payment_date is not None
        assert registration.quota == 0

    def test_balance_payment_sets_payment_date(self) -> None:
        """A payment settled entirely with credits is complete."""
        registration = self.register()
        self.give(100)
        registration.refresh_from_db()
        assert registration.payment_date is not None

    def test_overpayment_returns_multiple_balances(self) -> None:
        registration = self.register()
        self.give(30, OtherChoices.TOKEN)
        self.give(20)
        self.pay(registration, 90)
        self.check(registration, payed=100, credit=20, tokens=20)

    def test_freed_credits_pay_other_registration(self) -> None:
        registration = self.register()
        self.give(100)
        other = self.register(self.other_run())
        self.pay(registration, 40)
        self.check(registration, payed=100, credit=0)
        self.check(other, payed=40, credit=0)

    def test_recompute_does_not_save_registration(self) -> None:
        """Only the accounting is updated, without the other effects of saving a registration."""
        registration = self.register()
        updated = registration.updated
        with patch("larpmanager.models.signals.assign_previous_campaign_character") as assign_mock:
            self.pay(registration, 30)
        assign_mock.assert_not_called()
        registration.refresh_from_db()
        assert registration.updated == updated

    def test_payment_resets_run_widgets(self) -> None:
        """The event dashboard does not keep showing the values before the payment."""
        registration = self.register()
        cache_key = get_widget_cache_key("run", self.run.id, "deadlines")
        cache.set(cache_key, {"stale": True})
        self.pay(registration, 100)
        assert cache.get(cache_key) is None

    def test_recompute_ignores_stale_instance(self) -> None:
        """The values not yet reloaded by the caller are never written back."""
        registration = self.register()
        Registration.objects.filter(pk=registration.pk).update(additionals=1)
        recompute_registration(registration)
        registration.refresh_from_db()
        assert registration.additionals == 1
        assert registration.tot_iscr == Decimal(200)

    def test_recompute_updates_surcharge(self) -> None:
        """A surcharge added later is applied without saving the registration."""
        registration = self.register()
        RegistrationSurcharge.objects.create(
            event=self.event, number=1, amount=15, date=timezone.localdate() - timedelta(days=5)
        )
        recompute_registration(registration)
        registration.refresh_from_db()
        assert registration.surcharge == Decimal(15)
        assert registration.tot_iscr == Decimal(115)

    def test_pending_request_is_skipped(self) -> None:
        """Signup requests awaiting approval are not recomputed."""
        registration = self.create_registration(member=self.member, run=self.run, pending=True)
        with patch("larpmanager.accounting.recompute.update_registration_accounting") as update_mock:
            recompute_registration(registration)
        update_mock.assert_not_called()

    def test_background_task_name(self) -> None:
        """The tasks already queued in the database are still found by name."""
        name = "larpmanager.accounting.registration.check_registration_background"
        assert check_registration_background.task.name == name

    def test_reload_removes_options_not_allowed(self) -> None:
        """Reloading removes the character options restricted to other tickets after the signup."""
        self.register()
        character = self.character(event=self.event, player=self.member)
        question = WritingQuestion.objects.create(
            event=self.event,
            applicable=QuestionApplicable.CHARACTER,
            typ=BaseQuestionType.SINGLE,
            status=QuestionStatus.OPTIONAL,
            name="Origin",
            order=2,
        )
        option = WritingOption.objects.create(event=self.event, question=question, name="Bunker", order=1)
        choice = WritingChoice.objects.create(question=question, option=option, element_id=character.id)
        option.tickets.add(self.ticket(event=self.event, name="Other", number=2))
        assert WritingChoice.objects.filter(pk=choice.pk).exists()

        reload_registrations([registration.id for registration in Registration.objects.filter(run=self.run)])
        assert not WritingChoice.objects.filter(pk=choice.pk).exists()

    def test_reload_assigns_previous_character(self) -> None:
        """Reloading tries again to assign the character of the previous campaign event."""
        registration = self.register()
        with patch("larpmanager.utils.services.event.assign_previous_campaign_character") as assign_mock:
            reload_registrations([registration.id])
        assign_mock.assert_called_once_with(registration)

    def test_automation_assigns_previous_character(self) -> None:
        """The daily automation assigns the character given in the previous campaign event after the signup."""
        feature, _created = Feature.objects.get_or_create(slug="campaign", defaults={"name": "Campaign"})
        # The features are read from the parent event
        self.event.features.add(feature)
        clear_event_features_cache(self.event.id)
        chapter = self.create_event(association=self.association, name="Chapter 2", slug="chapter2", parent=self.event)
        # The first run is created with the event
        run = chapter.runs.get()

        previous = self.register()
        registration = self.register(run=run)
        character = self.character(event=self.event)
        RegistrationCharacterRel.objects.create(registration=previous, character=character)
        assert not RegistrationCharacterRel.objects.filter(registration=registration).exists()

        Command.reload_incomplete_registrations()
        assert RegistrationCharacterRel.objects.get(registration=registration).character_id == character.id
