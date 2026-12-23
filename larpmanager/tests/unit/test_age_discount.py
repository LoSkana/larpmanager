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

"""Tests for the age discounts and the percentage discounts."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.http import Http404
from django.test import RequestFactory

from larpmanager.accounting.balance import get_accounting_discount_detail
from larpmanager.accounting.base import get_registration_extras
from larpmanager.accounting.discount import age_on, get_registrations_waiting_discount
from larpmanager.accounting.recompute import recompute_registration
from larpmanager.accounting.registration import cancel_reg
from larpmanager.cache.config import save_single_config
from larpmanager.forms.accounting import OrgaDiscountForm
from larpmanager.models.accounting import AccountingItemDiscount, Discount, DiscountType
from larpmanager.models.base import Feature
from larpmanager.models.event import Event, Run
from larpmanager.models.form import (
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
)
from larpmanager.models.member import Member
from larpmanager.models.registration import Registration, RegistrationTicket, TicketTier
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.copy import copy_registration
from larpmanager.views.orga.registration import orga_registration_discount_add, orga_registration_discounts


class TestAgeDiscount(BaseTestCase):
    """The age discount deducts a percentage of the ticket (and options), after the amount discounts."""

    def setUp(self) -> None:
        """Create a run on 1 May 2027, a ticket of 100 and age discounts 0-6 100%, 7-12 50%, 13-16 25%."""
        super().setUp()
        cache.clear()
        for module in ("registration", "recompute"):
            features = patch(f"larpmanager.accounting.{module}.get_event_features", return_value={"discount": 1})
            features.start()
            self.addCleanup(features.stop)
        self.association = self.get_association()
        self.run = self.get_run()
        Run.objects.filter(pk=self.run.pk).update(start=date(2027, 5, 1), end=date(2027, 5, 3))
        self.run.refresh_from_db()
        self.event = self.run.event
        self.ticket = RegistrationTicket.objects.create(event=self.event, name="Player", price=Decimal(100), number=91)
        for number, (low, high, percent) in enumerate([(0, 6, 100), (7, 12, 50), (13, 16, 25)], start=1):
            discount = Discount.objects.create(
                name=f"Age {low}-{high}",
                typ=DiscountType.AGE,
                additionals={"min_age": low, "max_age": high},
                value=Decimal(percent),
                percentage=True,
                max_redeem=0,
                event=self.event,
                number=100 + number,
            )
            discount.runs.add(self.run)
        self.member = self.get_member()
        self.registration = self.create_registration(member=self.member, run=self.run, ticket=self.ticket)

    def _born(self, birth_date: date | None) -> Registration:
        Member.objects.filter(pk=self.member.pk).update(birth_date=birth_date)
        return Registration.objects.select_related("member", "run", "ticket").get(pk=self.registration.pk)

    def _age_discounts(self) -> list[tuple[str, Decimal]]:
        items = AccountingItemDiscount.objects.filter(registration=self.registration, disc__typ=DiscountType.AGE)
        return [(item.disc.name, item.value) for item in items]

    def test_age_on_first_day(self) -> None:
        """The age counts on the first day of the event."""
        assert age_on(date(2020, 5, 1), date(2027, 5, 1)) == 7
        assert age_on(date(2020, 5, 2), date(2027, 5, 1)) == 6

    def test_percentage_by_age(self) -> None:
        """The discount of the age range applies; outside the ranges or without birth date none."""
        recompute_registration(self._born(date(2017, 1, 1)))
        assert self._age_discounts() == [("Age 7-12", Decimal("50.00"))]

        recompute_registration(self._born(date(2022, 1, 1)))
        assert self._age_discounts() == [("Age 0-6", Decimal("100.00"))]

        recompute_registration(self._born(date(1990, 1, 1)))
        assert self._age_discounts() == []

        recompute_registration(self._born(None))
        assert self._age_discounts() == []

    def test_after_amount_discounts(self) -> None:
        """A percentage applies to what is left after all amount discounts."""
        code_discount = Discount.objects.create(
            name="Code",
            typ=DiscountType.STANDARD,
            value=Decimal(10),
            max_redeem=0,
            cod="code",
            event=self.event,
            number=99,
        )
        AccountingItemDiscount.objects.create(
            registration=self.registration, disc=code_discount, value=Decimal(10), association=self.association
        )
        recompute_registration(self._born(date(2017, 1, 1)))
        assert self._age_discounts() == [("Age 7-12", Decimal("45.00"))]
        assert get_accounting_discount_detail("Discount", self.run, "")["tot"] == Decimal("55.00")

    def test_options_when_configured(self) -> None:
        """The paid options count only if the event is so configured."""
        question = RegistrationQuestion.objects.create(event=self.event, typ="s", name="Tables", order=1)
        option = RegistrationOption.objects.create(event=self.event, question=question, name="Table", price=20, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=option)

        recompute_registration(self._born(date(2012, 1, 1)))
        assert self._age_discounts() == [("Age 13-16", Decimal("25.00"))]

        save_single_config(self.event, "discount_percentage_options", "True")
        recompute_registration(self._born(date(2012, 1, 1)))
        assert self._age_discounts() == [("Age 13-16", Decimal("30.00"))]

    def test_options_of_questions_without_percentage_discounts(self) -> None:
        """The options of a question excluded from percentage discounts never count, even if configured."""
        save_single_config(self.event, "discount_percentage_options", "True")
        tables = RegistrationQuestion.objects.create(event=self.event, typ="s", name="Tables", order=1)
        table = RegistrationOption.objects.create(event=self.event, question=tables, name="Table", price=20, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=tables, option=table)
        beds = RegistrationQuestion.objects.create(
            event=self.event, typ="s", name="Beds", order=2, percentage_discounts=False
        )
        bed = RegistrationOption.objects.create(event=self.event, question=beds, name="Bed", price=40, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=beds, option=bed)

        recompute_registration(self._born(date(2012, 1, 1)))
        assert self._age_discounts() == [("Age 13-16", Decimal("30.00"))]

    def test_quantity_questions_and_percentage_discounts(self) -> None:
        """A quantity question counts only if it allows percentage discounts."""
        save_single_config(self.event, "discount_percentage_options", "True")
        meals = RegistrationQuestion.objects.create(event=self.event, typ="n", name="Meals", order=1, price=10)
        RegistrationAnswer.objects.create(registration=self.registration, question=meals, text="2")
        nights = RegistrationQuestion.objects.create(
            event=self.event, typ="n", name="Nights", order=2, price=30, percentage_discounts=False
        )
        RegistrationAnswer.objects.create(registration=self.registration, question=nights, text="2")

        recompute_registration(self._born(date(2012, 1, 1)))
        assert self._age_discounts() == [("Age 13-16", Decimal("30.00"))]

    def test_gifted_registration(self) -> None:
        """Gifted registrations get no age discount."""
        Registration.objects.filter(pk=self.registration.pk).update(redeem_code="gift")
        recompute_registration(self._born(date(2017, 1, 1)))
        assert self._age_discounts() == []

    def test_excluded_ticket_tiers(self) -> None:
        """Waiting list, staff and NPC tickets take no use of a limited age discount, until moved to another ticket."""
        discount = Discount.objects.get(typ=DiscountType.AGE, name="Age 7-12")
        discount.max_redeem = 1
        discount.save()
        for number, tier in enumerate((TicketTier.WAITING, TicketTier.STAFF, TicketTier.NPC), start=92):
            ticket = RegistrationTicket.objects.create(
                event=self.event, name=tier.label, tier=tier, price=Decimal(10), number=number
            )
            Registration.objects.filter(pk=self.registration.pk).update(ticket=ticket)
            self._born(date(2017, 1, 1)).save()
            assert self._age_discounts() == []
            assert get_registrations_waiting_discount(discount, self.run) == []

        registration = Registration.objects.get(pk=self.registration.pk)
        registration.ticket = self.ticket
        registration.save()
        assert self._age_discounts() == [("Age 7-12", Decimal("50.00"))]

    def test_feature_toggle(self) -> None:
        """Deactivating the feature withdraws the age discounts, activating it applies them again."""
        self._born(date(2017, 1, 1)).save()
        assert self._fee() == Decimal(50)
        feature, _created = Feature.objects.get_or_create(slug="discount", defaults={"name": "Discount", "order": 1})

        self.event.features.add(feature)
        with (
            patch("larpmanager.accounting.registration.get_event_features", return_value={}),
            patch("larpmanager.accounting.recompute.get_event_features", return_value={}),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.event.features.remove(feature)
        assert self._age_discounts() == []
        assert self._fee() == Decimal(100)

        with self.captureOnCommitCallbacks(execute=True):
            self.event.features.add(feature)
        assert self._age_discounts() == [("Age 7-12", Decimal("50.00"))]
        assert self._fee() == Decimal(50)

    def test_displayed_value(self) -> None:
        """Percentages are displayed with their decimals."""
        assert Discount(name="d", value=Decimal("12.50"), percentage=True).show()["display_value"] == "12.5%"
        assert Discount(name="d", value=Decimal("12.50")).show()["display_value"] == "12.50"

    def _fee(self) -> Decimal:
        return Registration.objects.get(pk=self.registration.pk).tot_iscr

    def _discount(self, name: str, value: int, number: int, *, percentage: bool) -> Discount:
        discount = Discount.objects.create(
            name=name,
            typ=DiscountType.STANDARD,
            value=Decimal(value),
            percentage=percentage,
            max_redeem=0,
            cod=name,
            event=self.event,
            number=number,
        )
        discount.runs.add(self.run)
        return discount

    def _give(self, discount: Discount) -> None:
        AccountingItemDiscount.objects.create(
            registration=self.registration,
            disc=discount,
            value=discount.initial_deduction,
            association=self.association,
        )

    def _deductions(self) -> list[Decimal]:
        items = AccountingItemDiscount.objects.filter(registration=self.registration).order_by("id")
        return [item.deducted for item in items.select_related("disc")]

    def test_amount_age_discount(self) -> None:
        """An age discount can also be an amount."""
        Discount.objects.filter(typ=DiscountType.AGE, name="Age 7-12").update(percentage=False, value=Decimal(30))
        recompute_registration(self._born(date(2017, 1, 1)))
        assert self._age_discounts() == [("Age 7-12", Decimal("30.00"))]
        assert self._fee() == Decimal(70)

    def test_ticket_change_recomputes_percentage(self) -> None:
        """Moving a participant to another ticket recomputes the percentage deducted."""
        self._born(date(2017, 1, 1)).save()
        assert self._fee() == Decimal(50)

        registration = Registration.objects.get(pk=self.registration.pk)
        registration.ticket = RegistrationTicket.objects.create(
            event=self.event, name="Premium", price=Decimal(200), number=92
        )
        registration.save()
        assert self._age_discounts() == [("Age 7-12", Decimal("100.00"))]
        assert self._fee() == Decimal(100)

    def test_ticket_price_change_recomputes_percentage(self) -> None:
        """A new price of the ticket recomputes the percentage deducted on the next accounting update."""
        self._born(date(2017, 1, 1)).save()
        RegistrationTicket.objects.filter(pk=self.ticket.pk).update(price=Decimal(300))
        Registration.objects.get(pk=self.registration.pk).save()
        assert self._fee() == Decimal(150)

    def test_standard_percentage(self) -> None:
        """A percentage of any type applies after the amounts, whatever the order they were added in."""
        self._give(self._discount("quarter", 25, 98, percentage=True))
        assert self._deductions() == [Decimal("25.00")]
        assert self._fee() == Decimal(75)

        self._give(self._discount("ten", 10, 99, percentage=False))
        assert self._deductions() == [Decimal("22.50"), Decimal("10.00")]
        assert self._fee() == Decimal("67.50")

    def test_percentages_never_exceed_their_base(self) -> None:
        """Several percentages never reduce the options they do not apply to."""
        question = RegistrationQuestion.objects.create(event=self.event, typ="s", name="Beds", order=1)
        option = RegistrationOption.objects.create(event=self.event, question=question, name="Bed", price=40, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=option)
        self._give(self._discount("first", 60, 98, percentage=True))
        self._give(self._discount("second", 60, 99, percentage=True))
        assert self._deductions() == [Decimal("60.00"), Decimal("40.00")]
        assert self._fee() == Decimal(40)

    def test_cancelled_registration(self) -> None:
        """A cancelled registration does not get the age discount back."""
        registration = self._born(date(2017, 1, 1))
        registration.save()
        cancel_reg(registration)
        Registration.objects.get(pk=self.registration.pk).save()
        assert self._age_discounts() == []

    def test_run_accounting_reports_percentages(self) -> None:
        """The event accounting reports the amount deducted, not the percentage."""
        self._give(self._discount("half", 50, 98, percentage=True))
        Registration.objects.filter(pk=self.registration.pk).update(ticket=self.ticket)
        RegistrationTicket.objects.filter(pk=self.ticket.pk).update(price=Decimal(200))
        Registration.objects.get(pk=self.registration.pk).save()
        assert get_accounting_discount_detail("", self.run, "")["tot"] == Decimal(100)

    def test_organizer_discount_page(self) -> None:
        """Organizers can add percentages by hand, but not the age discounts."""
        user = self.create_user(username="staff-discount", email="staff-discount@example.com")
        user.is_superuser = True
        user.save()
        self.client.force_login(user)
        context = {
            "run": self.run,
            "registration": self.registration,
            "association_id": self.association.id,
            "features": {"discount": 1},
        }
        age_discount = Discount.objects.get(typ=DiscountType.AGE, name="Age 13-16")
        percentage = self._discount("quarter", 25, 98, percentage=True)
        request = RequestFactory().post("/")
        request.user = user

        with (
            patch("larpmanager.views.orga.registration.check_event_context", return_value=context),
            patch("larpmanager.views.orga.registration.get_registration"),
            patch("larpmanager.views.orga.registration.render") as render,
        ):
            orga_registration_discounts(request, "test", self.registration.uuid)
            assert list(render.call_args.args[2]["available"]) == [percentage]

            with pytest.raises(Http404):
                orga_registration_discount_add(request, "test", self.registration.uuid, age_discount.uuid)
            assert self._deductions() == []

            orga_registration_discount_add(request, "test", self.registration.uuid, percentage.uuid)
        assert self._deductions() == [Decimal("25.00")]

    def test_form(self) -> None:
        """Percentages up to 100 are allowed for every type; the age range is kept for age discounts only."""
        context = {"run": self.run, "event": self.event, "features": {}, "elementTyp": Discount}
        data = {
            "name": "Kids",
            "value": "40",
            "percentage": "on",
            "max_redeem": 0,
            "cod": "kids",
            "typ": DiscountType.AGE,
            "min_age": 7,
            "max_age": 12,
            "runs": [self.run.id],
        }
        form = OrgaDiscountForm(data=data, context=context)
        assert form.is_valid(), form.errors
        discount = form.save()
        discount.refresh_from_db()
        assert (discount.value, discount.percentage) == (Decimal(40), True)
        assert discount.additionals == {"min_age": 7, "max_age": 12}
        assert OrgaDiscountForm(instance=discount, context=context).initial["max_age"] == 12

        form = OrgaDiscountForm(data={**data, "typ": DiscountType.STANDARD}, instance=discount, context=context)
        assert form.is_valid(), form.errors
        assert form.save().additionals == {}

        data.update({"name": "Teens", "cod": "teens"})
        for typ in (DiscountType.AGE, DiscountType.STANDARD):
            form = OrgaDiscountForm(data={**data, "typ": typ, "value": "120"}, context=context)
            assert "value" in form.errors
        form = OrgaDiscountForm(data={**data, "value": "120", "percentage": ""}, context=context)
        assert form.is_valid(), form.errors
        form = OrgaDiscountForm(data={**data, "min_age": 13}, context=context)
        assert "max_age" in form.errors

    def test_discount_changes_recompute_registrations(self) -> None:
        """Creating, editing, moving or deleting an age discount updates the existing registrations."""
        Discount.objects.filter(typ=DiscountType.AGE).delete()
        self._born(date(2017, 1, 1)).save()
        assert self._fee() == Decimal(100)

        discount = Discount.objects.create(
            name="Kids",
            typ=DiscountType.AGE,
            additionals={"min_age": 7, "max_age": 12},
            value=Decimal(50),
            percentage=True,
            max_redeem=0,
            event=self.event,
            number=110,
        )
        discount.runs.add(self.run)
        assert self._fee() == Decimal(50)

        discount.value = Decimal(20)
        discount.save()
        assert self._fee() == Decimal(80)

        discount.additionals = {"min_age": 11, "max_age": 12}
        discount.save()
        assert self._fee() == Decimal(100)

        discount.additionals = {}
        discount.save()
        assert self._fee() == Decimal(80)
        discount.runs.remove(self.run)
        assert self._fee() == Decimal(100)

        discount.runs.add(self.run)
        assert self._fee() == Decimal(80)
        discount.delete()
        assert self._fee() == Decimal(100)
        assert self._age_discounts() == []

    def test_type_no_longer_age(self) -> None:
        """An age discount turned into a code is withdrawn from who got it automatically."""
        self._born(date(2017, 1, 1)).save()
        discount = Discount.objects.get(typ=DiscountType.AGE, name="Age 7-12")
        discount.typ = DiscountType.STANDARD
        discount.save()
        assert self._deductions() == []
        assert self._fee() == Decimal(100)

    def test_amount_turned_into_percentage(self) -> None:
        """A discount changed from amount to percentage is deducted as percentage at once."""
        discount = self._discount("ten", 10, 98, percentage=False)
        self._give(discount)
        assert self._fee() == Decimal(90)
        discount.percentage = True
        discount.value = Decimal(50)
        discount.save()
        assert self._deductions() == [Decimal("50.00")]
        assert self._fee() == Decimal(50)

    def test_percentage_base_changes_recompute_registrations(self) -> None:
        """The event configuration and the question flag update the existing registrations."""
        question = RegistrationQuestion.objects.create(event=self.event, typ="s", name="Beds", order=1)
        option = RegistrationOption.objects.create(event=self.event, question=question, name="Bed", price=40, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=option)
        self._give(self._discount("half", 50, 98, percentage=True))
        assert self._fee() == Decimal(90)

        save_single_config(self.event, "discount_percentage_options", "True")
        assert self._fee() == Decimal(70)

        question.percentage_discounts = False
        question.save()
        assert self._fee() == Decimal(90)

    def test_birth_date_and_start_changes_recompute_registrations(self) -> None:
        """The age discount follows the birth date of the member and the first day of the run."""
        member = Member.objects.get(pk=self.member.pk)
        member.birth_date = date(2014, 6, 1)
        member.save()
        assert self._age_discounts() == [("Age 7-12", Decimal("50.00"))]

        run = Run.objects.get(pk=self.run.pk)
        run.start = date(2027, 7, 1)
        run.end = date(2027, 7, 3)
        run.save()
        assert self._age_discounts() == [("Age 13-16", Decimal("25.00"))]
        assert self._fee() == Decimal(75)

    def test_maximum_uses(self) -> None:
        """An age discount stops at its maximum number of uses; who already has it keeps it."""
        self._born(date(2017, 1, 1)).save()
        user = self.create_user(username="second-child", email="second-child@example.com")
        other = user.member
        Member.objects.filter(pk=other.pk).update(birth_date=date(2017, 1, 1))
        other.refresh_from_db()
        discount = Discount.objects.get(typ=DiscountType.AGE, name="Age 7-12")
        discount.max_redeem = 1
        discount.save()

        second = self.create_registration(member=other, run=self.run, ticket=self.ticket)
        second.save()
        assert Registration.objects.get(pk=second.pk).tot_iscr == Decimal(100)
        Registration.objects.get(pk=self.registration.pk).save()
        assert self._fee() == Decimal(50)

        discount.max_redeem = 2
        discount.save()
        assert Registration.objects.get(pk=second.pk).tot_iscr == Decimal(50)

    def _limited_discount_queue(self) -> tuple[Discount, list[Registration]]:
        """Give the only use of the age discount to the first registration, with two others waiting for it."""
        discount = Discount.objects.get(typ=DiscountType.AGE, name="Age 7-12")
        discount.max_redeem = 1
        discount.save()
        self._born(date(2017, 1, 1)).save()
        waiting = []
        for name in ("second-child", "third-child"):
            member = self.create_user(username=name, email=f"{name}@example.com").member
            Member.objects.filter(pk=member.pk).update(birth_date=date(2017, 1, 1))
            member.refresh_from_db()
            waiting.append(self.create_registration(member=member, run=self.run, ticket=self.ticket))
        assert self._holders(discount) == [self.registration.pk]
        return discount, waiting

    def _holders(self, discount: Discount) -> list[int]:
        items = AccountingItemDiscount.objects.filter(disc=discount).order_by("registration_id")
        return list(items.values_list("registration_id", flat=True))

    def test_cancellation_reassigns_to_oldest(self) -> None:
        """The use freed by a cancellation goes at once to the oldest registration waiting for it."""
        discount, (second, third) = self._limited_discount_queue()
        cancel_reg(Registration.objects.get(pk=self.registration.pk))
        assert self._holders(discount) == [second.pk]
        assert Registration.objects.get(pk=second.pk).tot_iscr == Decimal(50)

        Registration.objects.get(pk=third.pk).save()
        assert self._holders(discount) == [second.pk]
        assert Registration.objects.get(pk=third.pk).tot_iscr == Decimal(100)

    def test_deletion_reassigns_to_oldest(self) -> None:
        """A deleted registration keeps no age discount, and frees its use for the oldest waiting."""
        discount, (second, _third) = self._limited_discount_queue()
        Registration.objects.get(pk=self.registration.pk).delete()
        assert self._holders(discount) == [second.pk]

    def test_birth_date_change_reassigns_to_oldest(self) -> None:
        """A registration that no longer matches frees its use for the oldest waiting."""
        discount, (second, _third) = self._limited_discount_queue()
        self._born(date(1990, 1, 1)).save()
        assert self._holders(discount) == [second.pk]

    def test_restored_registration(self) -> None:
        """Restoring a deleted registration computes its age discount again, without duplicates."""
        self._born(date(2017, 1, 1)).save()
        Registration.objects.get(pk=self.registration.pk).delete()
        assert self._age_discounts() == []

        Registration.all_objects.get(pk=self.registration.pk).undelete()
        assert self._age_discounts() == [("Age 7-12", Decimal("50.00"))]
        assert self._fee() == Decimal(50)

    def test_extras_net_of_percentage_discounts(self) -> None:
        """The extras of the first installment are reduced by the part of the percentages on the options."""
        question = RegistrationQuestion.objects.create(event=self.event, typ="s", name="Beds", order=1)
        option = RegistrationOption.objects.create(event=self.event, question=question, name="Bed", price=100, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=option)
        self._give(self._discount("half", 50, 98, percentage=True))
        assert get_registration_extras(Registration.objects.get(pk=self.registration.pk)) == Decimal(100)

        save_single_config(self.event, "discount_percentage_options", "True")
        assert self._fee() == Decimal(100)
        assert get_registration_extras(Registration.objects.get(pk=self.registration.pk)) == Decimal(50)

    def test_copy_to_another_event(self) -> None:
        """Copied discounts are active on the sessions of the target event only."""
        target = Event.objects.create(name="Copy target", slug="copy-target", association=self.association)
        target_run = target.runs.first() or Run.objects.create(event=target, number=1)
        copy_registration(target.id, self.event.id, ["discount"], {})

        copied = Discount.objects.filter(event=target, typ=DiscountType.AGE)
        assert copied.count() == 3
        for discount in copied:
            assert set(discount.runs.values_list("id", flat=True)) == set(target.runs.values_list("id", flat=True))
        assert target_run in copied.first().runs.all()
        self._born(date(2017, 1, 1)).save()
        item = AccountingItemDiscount.objects.get(registration=self.registration)
        assert item.disc.event_id == self.event.id
