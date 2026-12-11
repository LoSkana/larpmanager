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

"""Tests of the quantity question type: fee of priced quantities and experience per unit."""

from decimal import Decimal
from unittest.mock import patch

from django import forms

from larpmanager.accounting.base import get_registration_options_total, get_registration_quantities
from larpmanager.accounting.registration import get_registration_iscr
from larpmanager.forms.base import BaseRegistrationForm
from larpmanager.models.experience import CriterionExp, Operation, RuleExp
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    RegistrationAnswer,
    RegistrationChoice,
    WritingAnswer,
    WritingQuestion,
    WritingQuestionType,
    parse_quantity,
)
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.experience import _apply_criterion_exp, apply_rules_computed


class TestParseQuantity:
    """Parsing of the stored quantity answers."""

    def test_valid_and_invalid_values(self) -> None:
        """Whole numbers are read, anything else counts as zero."""
        assert parse_quantity("3") == 3
        assert parse_quantity(" 12 ") == 12
        assert parse_quantity("") == 0
        assert parse_quantity(None) == 0
        assert parse_quantity("abc") == 0
        assert parse_quantity("-2") == 0


class TestQuantityFee(BaseTestCase):
    """The fee includes the quantity times the unit price of quantity questions."""

    def _quantity_question(self, event: object, price: str, name: str = "Breakfast") -> object:
        return self.question(event=event, name=name, typ=BaseQuestionType.QUANTITY, price=Decimal(price))

    def test_quantity_times_unit_price(self) -> None:
        """Three units of 8.50 add 25.50 to the ticket and the chosen options."""
        run = self.get_run()
        ticket = self.ticket(event=run.event, price=Decimal("50.00"))
        registration = self.create_registration(member=self.get_member(), run=run, ticket=ticket)

        question, option, _other = self.question_with_options(event=run.event, order=2)
        option.price = Decimal("10.00")
        option.save()
        RegistrationChoice.objects.create(registration=registration, option=option, question=question)

        quantity_question = self._quantity_question(run.event, "8.50")
        RegistrationAnswer.objects.create(registration=registration, question=quantity_question, text="3")

        assert get_registration_options_total(registration) == Decimal("35.50")
        assert get_registration_iscr(registration) == Decimal("85.50")
        assert get_registration_quantities(registration) == [(quantity_question, Decimal("8.50"), 3)]

    def test_negative_unit_price_reduces_the_fee(self) -> None:
        """A negative unit price works as a discount for each unit."""
        run = self.get_run()
        ticket = self.ticket(event=run.event, price=Decimal("50.00"))
        registration = self.create_registration(member=self.get_member(), run=run, ticket=ticket)

        helper_days = self._quantity_question(run.event, "-5.00", name="Helper days")
        RegistrationAnswer.objects.create(registration=registration, question=helper_days, text="2")

        assert get_registration_options_total(registration) == Decimal("-10.00")
        assert get_registration_iscr(registration) == Decimal("40.00")

    def test_unpriced_empty_and_invalid_quantities_are_free(self) -> None:
        """Quantities without price, zero or not a number add nothing."""
        run = self.get_run()
        registration = self.create_registration(member=self.get_member(), run=run)

        free = self._quantity_question(run.event, "0", name="Free")
        zero = self._quantity_question(run.event, "5", name="Zero")
        invalid = self._quantity_question(run.event, "5", name="Invalid")
        for question, text in ((free, "4"), (zero, "0"), (invalid, "x")):
            RegistrationAnswer.objects.create(registration=registration, question=question, text=text)

        assert get_registration_options_total(registration) == Decimal(0)
        assert get_registration_quantities(registration) == []


class TestQuantityField(BaseTestCase):
    """Form field of the quantity questions."""

    def _form(self) -> BaseRegistrationForm:
        form = BaseRegistrationForm.__new__(BaseRegistrationForm)
        form.fields = {}
        form.initial = {}
        form.answers = {}
        form.params = {"currency_symbol": "EUR"}
        return form

    def _question(self, **kwargs: object) -> dict:
        question = {"id": 1, "name": "Breakfast", "description": "", "max_length": 0, "price": 0}
        question.update(kwargs)
        return question

    def test_number_field_with_limit_and_price(self) -> None:
        """The field accepts 0 to the maximum, and shows and exposes the unit price."""
        form = self._form()
        form.init_quantity("q1", self._question(max_length=4, price=Decimal("8.50")), is_required=False)

        field = form.fields["q1"]
        assert isinstance(field, forms.IntegerField)
        assert field.min_value == 0
        assert field.max_value == 4
        assert field.widget.attrs["data-unit-price"] == "8.50"
        assert "8.5" in str(field.help_text)
        assert field.clean("4") == 4
        with self.assertRaises(forms.ValidationError):
            field.clean("5")
        with self.assertRaises(forms.ValidationError):
            field.clean("-1")

    def test_without_price_nor_limit(self) -> None:
        """Without price the field has no price data, without maximum any quantity is accepted."""
        form = self._form()
        form.init_quantity("q1", self._question(), is_required=False, is_field_active=False)

        field = form.fields["q1"]
        assert field.max_value is None
        assert "data-unit-price" not in field.widget.attrs
        assert field.widget.attrs["readonly"] == "readonly"
        assert field.clean("1000") == 1000


class TestCriterionPerUnit(BaseTestCase):
    """Criteria with a quantity field count their amount once for each unit."""

    def setUp(self) -> None:
        super().setUp()
        self.event = self.get_event()
        self.system = self.get_system_exp(event=self.event)
        self.character = self.character(event=self.event)
        self.days = WritingQuestion.objects.create(
            event=self.event, name="Convention days", typ=BaseQuestionType.QUANTITY, applicable=QuestionApplicable.CHARACTER
        )

    def _apply(self, criterions: list[CriterionExp]) -> dict[int, int]:
        deliveries = {self.system.id: 10}
        with patch("larpmanager.utils.services.experience.get_event_config", return_value=True):
            _apply_criterion_exp(self.character, deliveries, criterions=criterions)
        return deliveries

    def _criterion(self, **kwargs: object) -> CriterionExp:
        defaults = {"event": self.event, "system": self.system, "operation": Operation.ADDITION, "amount": 5}
        defaults.update(kwargs)
        return CriterionExp.objects.create(**defaults)

    def test_amount_per_unit(self) -> None:
        """14 convention days at 5 experience points each give 70 points."""
        WritingAnswer.objects.create(element_id=self.character.id, question=self.days, text="14")
        criterion = self._criterion(per_unit=self.days)

        assert self._apply([criterion]) == {self.system.id: 80}

    def test_no_units_skips_the_criterion(self) -> None:
        """Without units the criterion is not applied, not even a multiplication."""
        criterion = self._criterion(per_unit=self.days, operation=Operation.MULTIPLICATION, amount=2)

        assert self._apply([criterion]) == {self.system.id: 10}

    def test_criterion_without_quantity_field(self) -> None:
        """A criterion without quantity field applies its amount once."""
        WritingAnswer.objects.create(element_id=self.character.id, question=self.days, text="14")
        criterion = self._criterion()

        assert self._apply([criterion]) == {self.system.id: 15}


class TestRulePerUnit(BaseTestCase):
    """Rules with a quantity field apply their amount once for each unit."""

    def setUp(self) -> None:
        super().setUp()
        self.event = self.get_event()
        self.character = self.character(event=self.event)
        self.days = WritingQuestion.objects.create(
            event=self.event, name="Convention days", typ=BaseQuestionType.QUANTITY, applicable=QuestionApplicable.CHARACTER
        )
        self.points = WritingQuestion.objects.create(
            event=self.event, name="Hit points", typ=WritingQuestionType.COMPUTED, applicable=QuestionApplicable.CHARACTER
        )

    def _computed(self) -> str:
        apply_rules_computed(self.character, set())
        return WritingAnswer.objects.get(element_id=self.character.id, question=self.points).text

    def test_amount_per_unit(self) -> None:
        """A base of 10 plus 2 per convention day gives 38 with 14 days."""
        WritingAnswer.objects.create(element_id=self.character.id, question=self.days, text="14")
        RuleExp.objects.create(event=self.event, field=self.points, operation=Operation.ADDITION, amount=10, order=1)
        RuleExp.objects.create(
            event=self.event, field=self.points, operation=Operation.ADDITION, amount=2, per_unit=self.days, order=2
        )

        assert self._computed() == "38"

    def test_no_units_skips_the_rule(self) -> None:
        """Without units the rule is not applied, not even a multiplication."""
        RuleExp.objects.create(event=self.event, field=self.points, operation=Operation.ADDITION, amount=10, order=1)
        RuleExp.objects.create(
            event=self.event, field=self.points, operation=Operation.MULTIPLICATION, amount=3, per_unit=self.days, order=2
        )

        assert self._computed() == "10"
