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

"""Tests for the age discounts."""

from datetime import date
from decimal import Decimal

from django.core.cache import cache

from larpmanager.accounting.balance import get_accounting_discount_detail
from larpmanager.cache.config import save_single_config
from larpmanager.forms.accounting import OrgaDiscountForm
from larpmanager.models.accounting import AccountingItemDiscount, Discount, DiscountType
from larpmanager.models.event import Run
from larpmanager.models.form import (
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
)
from larpmanager.models.member import Member
from larpmanager.models.registration import Registration, RegistrationTicket
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.registrations.age_discount import age_on, apply_age_discount


class TestAgeDiscount(BaseTestCase):
    """The age discount deducts a percentage of the ticket (and options), after the amount discounts."""

    def setUp(self) -> None:
        """Create a run on 1 May 2027, a ticket of 100 and age discounts 0-6 100%, 7-12 50%, 13-16 25%."""
        super().setUp()
        cache.clear()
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
                min_age=low,
                max_age=high,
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
        apply_age_discount(self._born(date(2017, 1, 1)), self.association.id)
        assert self._age_discounts() == [("Age 7-12", Decimal("50.00"))]

        apply_age_discount(self._born(date(2022, 1, 1)), self.association.id)
        assert self._age_discounts() == [("Age 0-6", Decimal("100.00"))]

        apply_age_discount(self._born(date(1990, 1, 1)), self.association.id)
        assert self._age_discounts() == []

        apply_age_discount(self._born(None), self.association.id)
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
        apply_age_discount(self._born(date(2017, 1, 1)), self.association.id)
        assert self._age_discounts() == [("Age 7-12", Decimal("45.00"))]
        assert get_accounting_discount_detail("Discount", self.run, "")["tot"] == Decimal("55.00")

    def test_options_when_configured(self) -> None:
        """The paid options count only if the event is so configured."""
        question = RegistrationQuestion.objects.create(event=self.event, typ="s", name="Tables", order=1)
        option = RegistrationOption.objects.create(event=self.event, question=question, name="Table", price=20, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=option)

        apply_age_discount(self._born(date(2012, 1, 1)), self.association.id)
        assert self._age_discounts() == [("Age 13-16", Decimal("25.00"))]

        save_single_config(self.event, "discount_age_options", "True")
        apply_age_discount(self._born(date(2012, 1, 1)), self.association.id)
        assert self._age_discounts() == [("Age 13-16", Decimal("30.00"))]

    def test_options_of_questions_without_percentage_discounts(self) -> None:
        """The options of a question excluded from percentage discounts never count, even if configured."""
        save_single_config(self.event, "discount_age_options", "True")
        tables = RegistrationQuestion.objects.create(event=self.event, typ="s", name="Tables", order=1)
        table = RegistrationOption.objects.create(event=self.event, question=tables, name="Table", price=20, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=tables, option=table)
        beds = RegistrationQuestion.objects.create(
            event=self.event, typ="s", name="Beds", order=2, percentage_discounts=False
        )
        bed = RegistrationOption.objects.create(event=self.event, question=beds, name="Bed", price=40, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=beds, option=bed)

        apply_age_discount(self._born(date(2012, 1, 1)), self.association.id)
        assert self._age_discounts() == [("Age 13-16", Decimal("30.00"))]

    def test_quantity_questions_and_percentage_discounts(self) -> None:
        """A quantity question counts only if it allows percentage discounts."""
        save_single_config(self.event, "discount_age_options", "True")
        meals = RegistrationQuestion.objects.create(event=self.event, typ="n", name="Meals", order=1, price=10)
        RegistrationAnswer.objects.create(registration=self.registration, question=meals, text="2")
        nights = RegistrationQuestion.objects.create(
            event=self.event, typ="n", name="Nights", order=2, price=30, percentage_discounts=False
        )
        RegistrationAnswer.objects.create(registration=self.registration, question=nights, text="2")

        apply_age_discount(self._born(date(2012, 1, 1)), self.association.id)
        assert self._age_discounts() == [("Age 13-16", Decimal("30.00"))]

    def test_gifted_registration(self) -> None:
        """Gifted registrations get no age discount."""
        Registration.objects.filter(pk=self.registration.pk).update(redeem_code="gift")
        apply_age_discount(self._born(date(2017, 1, 1)), self.association.id)
        assert self._age_discounts() == []

    def test_amount_age_discount(self) -> None:
        """An age discount can also be an amount, at most the fee."""
        Discount.objects.filter(typ=DiscountType.AGE, min_age=7).update(percentage=False, value=Decimal(30))
        apply_age_discount(self._born(date(2017, 1, 1)), self.association.id)
        assert self._age_discounts() == [("Age 7-12", Decimal("30.00"))]

    def test_form_percentage_toggle(self) -> None:
        """The value is stored as percentage when toggled, for age discounts only."""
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
        assert (discount.value, discount.percentage) == (Decimal(40), True)

        form = OrgaDiscountForm(data={**data, "typ": DiscountType.STANDARD}, context=context)
        assert "percentage" in form.errors
        form = OrgaDiscountForm(data={**data, "value": "120"}, context=context)
        assert "value" in form.errors
