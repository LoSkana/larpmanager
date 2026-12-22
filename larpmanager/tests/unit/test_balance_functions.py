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

"""Tests for balance calculation and accounting summary functions"""

from decimal import Decimal
from typing import Any
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext

from larpmanager.accounting.balance import (
    association_accounting,
    association_accounting_data,
    get_accounting_detail,
    get_accounting_registration_detail,
    get_accounting_registration_type,
    get_run_accounting,
)
from larpmanager.models.accounting import (
    AccountingItemDiscount,
    AccountingItemExpense,
    AccountingItemOther,
    AccountingItemPayment,
    Discount,
    DiscountType,
    ExpenseChoices,
    OtherChoices,
    PaymentChoices,
)
from larpmanager.models.event import DevelopStatus, Run
from larpmanager.models.form import (
    BaseQuestionType,
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
)
from larpmanager.models.registration import TicketTier
from larpmanager.tests.unit.base import BaseTestCase


class TestAccDetailFunctions(BaseTestCase):
    """Test cases for accounting detail calculation functions"""

    def test_get_accounting_detail_with_payments(self) -> None:
        """Test getting detailed accounting breakdown for payments"""
        run = self.get_run()
        member = self.get_member()
        association = self.get_association()
        registration = self.create_registration(member=member, run=run)

        # Create payments
        AccountingItemPayment.objects.create(
            member=member, association=association, registration=registration, pay=PaymentChoices.MONEY, value=Decimal("100.00")
        )
        AccountingItemPayment.objects.create(
            member=member, association=association, registration=registration, pay=PaymentChoices.MONEY, value=Decimal("50.00")
        )

        result = get_accounting_detail(
            "Test Payments",
            run,
            "Test description",
            AccountingItemPayment,
            PaymentChoices.choices,
            "pay",
            filter_by_registration=True,
        )

        self.assertEqual(result["name"], "Test Payments")
        self.assertEqual(result["descr"], "Test description")
        self.assertEqual(result["num"], 2)
        self.assertEqual(result["tot"], Decimal("150.00"))
        self.assertIn(PaymentChoices.MONEY, result["detail"])

    def test_get_accounting_detail_with_expenses(self) -> None:
        """Test getting detailed accounting breakdown for expenses"""
        run = self.get_run()
        member = self.get_member()
        association = self.get_association()

        # Create expenses
        AccountingItemExpense.objects.create(
            member=member,
            association=association,
            run=run,
            exp=ExpenseChoices.LOCAT,
            value=Decimal("200.00"),
            is_approved=True,
        )
        AccountingItemExpense.objects.create(
            member=member,
            association=association,
            run=run,
            exp=ExpenseChoices.COST,
            value=Decimal("150.00"),
            is_approved=True,
        )

        result = get_accounting_detail(
            "Test Expenses", run, "Test description", AccountingItemExpense, ExpenseChoices.choices, "exp"
        )

        self.assertEqual(result["num"], 2)
        self.assertEqual(result["tot"], Decimal("350.00"))
        self.assertIn(ExpenseChoices.LOCAT, result["detail"])
        self.assertIn(ExpenseChoices.COST, result["detail"])

    def test_get_accounting_detail_with_filters(self) -> None:
        """Test get_accounting_detail with additional filters"""
        run = self.get_run()
        member = self.get_member()
        association = self.get_association()

        # Create other items with different types
        AccountingItemOther.objects.create(
            member=member,
            association=association,
            run=run,
            oth=OtherChoices.TOKEN,
            value=Decimal("50.00"),
            cancellation=False,
        )
        AccountingItemOther.objects.create(
            member=member,
            association=association,
            run=run,
            oth=OtherChoices.CREDIT,
            value=Decimal("30.00"),
            cancellation=True,
        )

        # Filter only non-cancelled
        result = get_accounting_detail(
            "Test Other",
            run,
            "Test description",
            AccountingItemOther,
            OtherChoices.choices,
            "oth",
            filters={"cancellation__exact": False},
        )

        self.assertEqual(result["num"], 1)
        self.assertEqual(result["tot"], Decimal("50.00"))

    def test_get_accounting_detail_empty(self) -> None:
        """Test get_accounting_detail with no items"""
        run = self.get_run()

        result = get_accounting_detail(
            "Empty", run, "No items", AccountingItemPayment, PaymentChoices.choices, "pay", filter_by_registration=True
        )

        self.assertEqual(result["num"], 0)
        self.assertEqual(result["tot"], 0)
        self.assertEqual(result["detail"], {})


class TestRegDetailFunctions(BaseTestCase):
    """Test cases for registration detail functions"""

    def test_get_accounting_registration_type_cancelled(self) -> None:
        """Test registration type for cancelled registration"""
        member = self.get_member()
        run = self.get_run()
        registration = self.create_registration(member=member, run=run)

        from django.utils import timezone

        registration.cancellation_date = timezone.now()
        registration.save()

        typ, descr = get_accounting_registration_type(registration)

        self.assertEqual(typ, "can")
        self.assertEqual(descr, "Disdetta")

    def test_get_accounting_registration_type_with_ticket(self) -> None:
        """Test registration type with ticket tier"""
        member = self.get_member()
        run = self.get_run()
        ticket = self.ticket(event=run.event, tier=TicketTier.PATRON)
        registration = self.create_registration(member=member, run=run, ticket=ticket)

        typ, descr = get_accounting_registration_type(registration)

        self.assertEqual(typ, TicketTier.PATRON)
        self.assertIsNotNone(descr)

    def test_get_accounting_registration_type_no_ticket(self) -> None:
        """Test registration type without ticket"""
        member = self.get_member()
        run = self.get_run()
        registration = self.create_registration(member=member, run=run, ticket=None)

        typ, descr = get_accounting_registration_type(registration)

        self.assertEqual(typ, "")
        self.assertEqual(descr, "")

    def test_get_accounting_registration_detail(self) -> None:
        """Test getting registration detail breakdown"""
        run = self.get_run()
        member1 = self.get_member()
        user2 = self.create_user(username="testuser2", email="test2@example.com")
        member2 = self.create_member(user=user2)

        ticket1 = self.ticket(event=run.event, price=Decimal("100.00"), tier=TicketTier.PATRON)
        ticket2 = self.ticket(event=run.event, price=Decimal("50.00"), tier=TicketTier.STANDARD)

        reg1 = self.create_registration(member=member1, run=run, ticket=ticket1, tot_iscr=Decimal("100.00"))
        reg2 = self.create_registration(member=member2, run=run, ticket=ticket2, tot_iscr=Decimal("50.00"))

        result = get_accounting_registration_detail("Registrations", run, "Total registrations")

        self.assertEqual(result["name"], "Registrations")
        self.assertEqual(result["num"], 2)
        self.assertEqual(result["tot"], Decimal("150.00"))
        self.assertIn(TicketTier.PATRON, result["detail"])
        self.assertIn(TicketTier.STANDARD, result["detail"])


class TestRunAccountingFunctions(BaseTestCase):
    """Test cases for run accounting calculation"""

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_get_run_accounting_basic(self, mock_features: Any) -> None:
        """Test basic run accounting calculation"""
        mock_features.return_value = {"payment": True}

        run = self.get_run()
        run.development = DevelopStatus.SHOW
        run.save()

        member = self.get_member()
        association = self.get_association()
        registration = self.create_registration(member=member, run=run, tot_iscr=Decimal("100.00"))

        # Create payment
        AccountingItemPayment.objects.create(
            member=member, association=association, registration=registration, pay=PaymentChoices.MONEY, value=Decimal("100.00")
        )

        summary, details = get_run_accounting(run, {})

        self.assertIn("pay", details)
        self.assertEqual(details["pay"]["tot"], Decimal("100.00"))
        self.assertGreaterEqual(summary["revenue"], Decimal("0.00"))

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_get_run_accounting_with_expenses(self, mock_features: Any) -> None:
        """Test run accounting with expenses"""
        mock_features.return_value = {"payment": True, "expense": True}

        run = self.get_run()
        run.development = DevelopStatus.SHOW
        run.save()

        member = self.get_member()
        association = self.get_association()

        # Create expense
        AccountingItemExpense.objects.create(
            member=member,
            association=association,
            run=run,
            exp=ExpenseChoices.LOCAT,
            value=Decimal("50.00"),
            is_approved=True,
        )

        summary, details = get_run_accounting(run, {})

        self.assertIn("exp", details)
        self.assertEqual(details["exp"]["tot"], Decimal("50.00"))
        self.assertEqual(summary["costs"], Decimal("50.00"))

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_get_run_accounting_with_tokens_credits(self, mock_features: Any) -> None:
        """Test run accounting with tokens and credits"""
        mock_features.return_value = {"payment": True, "tokens": True, "credits": True}

        run = self.get_run()
        run.development = DevelopStatus.SHOW
        run.save()

        member = self.get_member()
        association = self.get_association()

        # Create tokens and credits
        AccountingItemOther.objects.create(
            member=member,
            association=association,
            run=run,
            oth=OtherChoices.TOKEN,
            value=Decimal("20.00"),
            cancellation=False,
        )
        AccountingItemOther.objects.create(
            member=member,
            association=association,
            run=run,
            oth=OtherChoices.CREDIT,
            value=Decimal("30.00"),
            cancellation=False,
        )

        summary, details = get_run_accounting(run, {"tokens_name": "Tokens", "credits_name": "Credits"})

        self.assertIn("tok", details)
        self.assertIn("cre", details)
        self.assertEqual(details["tok"]["tot"], Decimal("20.00"))
        self.assertEqual(details["cre"]["tot"], Decimal("30.00"))
        self.assertEqual(summary["costs"], Decimal("50.00"))

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_get_run_accounting_with_discounts(self, mock_features: Any) -> None:
        """Test run accounting with discounts"""
        mock_features.return_value = {"payment": True, "discount": True}

        run = self.get_run()
        run.development = DevelopStatus.SHOW
        run.save()

        member = self.get_member()
        association = self.get_association()

        # Create discount
        discount = Discount.objects.create(
            name="Test Discount",
            value=Decimal("20.00"),
            max_redeem=10,
            typ=DiscountType.STANDARD,
            event=run.event,
            number=1,
        )
        discount.runs.add(run)

        ticket = self.ticket(event=run.event, price=Decimal("100.00"))
        registration = self.create_registration(member=member, run=run, ticket=ticket)
        AccountingItemDiscount.objects.create(
            registration=registration, disc=discount, value=Decimal("20.00"), association=association
        )

        summary, details = get_run_accounting(run, {})

        self.assertIn("dis", details)
        self.assertEqual(details["dis"]["tot"], Decimal("20.00"))

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_discounts_report_only_the_effective_reduction(self, mock_features: Any) -> None:
        """Report discounts up to the amount actually deducted from each registration."""
        mock_features.return_value = {"discount": True}
        run = self.get_run()
        association = self.get_association()
        discount = Discount.objects.create(
            name="Discount", value=Decimal("5.00"), max_redeem=0, typ=DiscountType.STANDARD, event=run.event, number=1
        )
        second_discount = Discount.objects.create(
            name="Second", value=Decimal("5.00"), max_redeem=0, typ=DiscountType.STANDARD, event=run.event, number=2
        )
        for index, price in enumerate((0, 0, 0, 3, 10, 7)):
            user = self.create_user(username=f"discount-user-{index}", email=f"discount-{index}@example.com")
            member = self.create_member(user=user)
            ticket = self.ticket(event=run.event, price=Decimal(price))
            registration = self.create_registration(member=member, run=run, ticket=ticket)
            AccountingItemDiscount.objects.create(
                registration=registration, disc=discount, value=Decimal("5.00"), association=association
            )
            if price == 7:
                AccountingItemDiscount.objects.create(
                    registration=registration, disc=second_discount, value=Decimal("5.00"), association=association
                )
            if index == 2:
                _summary, details = get_run_accounting(run, {})
                self.assertEqual(details["dis"]["num"], 3)
                self.assertEqual(details["dis"]["tot"], Decimal("0.00"))

        _summary, details = get_run_accounting(run, {})

        self.assertEqual(details["dis"]["num"], 7)
        self.assertEqual(details["dis"]["tot"], Decimal("15.00"))

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_discounts_respect_surcharges_and_gifted_registrations(self, mock_features: Any) -> None:
        """Match the fee calculation for surcharges and gifted registrations."""
        mock_features.return_value = {"discount": True}
        run = self.get_run()
        association = self.get_association()
        discount = Discount.objects.create(
            name="Discount", value=Decimal("5.00"), max_redeem=0, typ=DiscountType.STANDARD, event=run.event, number=1
        )
        ticket = self.ticket(event=run.event, price=Decimal("0.00"))
        registration = self.create_registration(run=run, ticket=ticket)
        AccountingItemDiscount.objects.create(
            registration=registration, disc=discount, value=Decimal("5.00"), association=association
        )
        type(registration).objects.filter(pk=registration.pk).update(surcharge=3)

        _summary, details = get_run_accounting(run, {})
        self.assertEqual(details["dis"]["tot"], Decimal("3.00"))

        type(registration).objects.filter(pk=registration.pk).update(redeem_code="gift")
        _summary, details = get_run_accounting(run, {})
        self.assertEqual(details["dis"]["tot"], Decimal("0.00"))

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_discounts_cover_every_fee_component(self, mock_features: Any) -> None:
        """Count additional tickets, pay-what-you-want and priced quantities in the discountable fee."""
        mock_features.return_value = {"discount": True}
        run = self.get_run()
        association = self.get_association()
        # The discount exceeds every fee, so the effective reduction is the whole fee
        discount = Discount.objects.create(
            name="Full", value=Decimal("1000.00"), max_redeem=0, typ=DiscountType.STANDARD, event=run.event, number=1
        )
        ticket = self.ticket(event=run.event, price=Decimal("10.00"))
        question = RegistrationQuestion.objects.create(
            event=run.event, name="Breakfast", typ=BaseQuestionType.QUANTITY, price=Decimal("2.50"), order=1
        )

        expected_total = Decimal("0.00")
        cases = (
            ("additionals", {"additionals": 2}, None, "30.00"),
            ("pay_what", {"pay_what": 4}, None, "14.00"),
            ("quantity", {}, "3", "17.50"),
        )
        for name, fields, quantity, fee in cases:
            with self.subTest(name):
                user = self.create_user(username=f"fee-{name}", email=f"fee-{name}@example.com")
                registration = self.create_registration(
                    member=self.create_member(user=user), run=run, ticket=ticket, **fields
                )
                if quantity:
                    RegistrationAnswer.objects.create(registration=registration, question=question, text=quantity)
                AccountingItemDiscount.objects.create(
                    registration=registration, disc=discount, value=discount.value, association=association
                )
                expected_total += Decimal(fee)

                _summary, details = get_run_accounting(run, {})
                self.assertEqual(details["dis"]["tot"], expected_total)

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_discount_edited_after_signup_matches_recomputed_fee(self, mock_features: Any) -> None:
        """Report the edited discount value once the registration fee has been recomputed."""
        mock_features.return_value = {"discount": True}
        run = self.get_run()
        discount = Discount.objects.create(
            name="Discount", value=Decimal("5.00"), max_redeem=0, typ=DiscountType.STANDARD, event=run.event, number=1
        )
        ticket = self.ticket(event=run.event, price=Decimal("100.00"))
        registration = self.create_registration(run=run, ticket=ticket)
        AccountingItemDiscount.objects.create(
            registration=registration, disc=discount, value=discount.value, association=self.get_association()
        )

        discount.value = Decimal("10.00")
        discount.save()
        registration.save()
        registration.refresh_from_db()

        _summary, details = get_run_accounting(run, {})
        self.assertEqual(registration.tot_iscr, Decimal("90.00"))
        self.assertEqual(details["dis"]["tot"], Decimal("10.00"))

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_discounts_queries_do_not_grow_with_registrations(self, mock_features: Any) -> None:
        """Compute the discounts total, options included, with a constant number of queries."""
        mock_features.return_value = {"discount": True}
        run = self.get_run()
        association = self.get_association()
        discount = Discount.objects.create(
            name="Discount", value=Decimal("5.00"), max_redeem=0, typ=DiscountType.STANDARD, event=run.event, number=1
        )
        ticket = self.ticket(event=run.event, price=Decimal("0.00"))
        question = RegistrationQuestion.objects.create(
            event=run.event, name="Extra", typ=BaseQuestionType.SINGLE, order=1
        )
        option = RegistrationOption.objects.create(
            event=run.event, question=question, name="Meal", price=Decimal("2.00"), order=1
        )

        query_counts = []
        for index in range(5):
            user = self.create_user(username=f"query-user-{index}", email=f"query-{index}@example.com")
            registration = self.create_registration(member=self.create_member(user=user), run=run, ticket=ticket)
            RegistrationChoice.objects.create(registration=registration, question=question, option=option)
            AccountingItemDiscount.objects.create(
                registration=registration, disc=discount, value=Decimal("5.00"), association=association
            )
            get_run_accounting(run, {})
            with CaptureQueriesContext(connection) as queries:
                _summary, details = get_run_accounting(run, {})
            query_counts.append(len(queries))
            self.assertEqual(details["dis"]["tot"], Decimal("2.00") * (index + 1))

        self.assertEqual(len(set(query_counts)), 1, query_counts)

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_get_run_accounting_calculates_balance(self, mock_features: Any) -> None:
        """Test run accounting calculates correct balance"""
        mock_features.return_value = {"payment": True, "expense": True}

        run = self.get_run()
        run.development = DevelopStatus.SHOW
        run.save()

        member = self.get_member()
        association = self.get_association()
        registration = self.create_registration(member=member, run=run, tot_iscr=Decimal("200.00"))

        # Create payment and expense
        AccountingItemPayment.objects.create(
            member=member, association=association, registration=registration, pay=PaymentChoices.MONEY, value=Decimal("200.00")
        )
        AccountingItemExpense.objects.create(
            member=member,
            association=association,
            run=run,
            exp=ExpenseChoices.LOCAT,
            value=Decimal("80.00"),
            is_approved=True,
        )

        summary, details = get_run_accounting(run, {})

        self.assertEqual(summary["revenue"], Decimal("200.00"))
        self.assertEqual(summary["costs"], Decimal("80.00"))
        self.assertEqual(summary["balance"], Decimal("120.00"))


class TestAssocAccountingFunctions(BaseTestCase):
    """Test cases for association accounting functions"""

    def test_association_accounting_data_basic(self) -> None:
        """Test basic association accounting data gathering"""
        association = self.get_association()
        context = {"association_id": association.id}

        association_accounting_data(context)

        self.assertIn("outflow_exec_sum", context)
        self.assertIn("inflow_exec_sum", context)
        self.assertIn("membership_sum", context)
        self.assertIn("donations_sum", context)
        self.assertIn("in_sum", context)
        self.assertIn("out_sum", context)

    def test_association_accounting_data_with_year_filter(self) -> None:
        """Test association accounting data with year filter"""
        association = self.get_association()
        context = {"association_id": association.id}

        association_accounting_data(context, year=2024)

        self.assertIn("membership_sum", context)
        # Should only include items from 2024

    def test_association_accounting_calculates_totals(self) -> None:
        """Test association accounting calculates correct totals"""
        association = self.get_association()
        context = {"association_id": association.id}

        association_accounting(context)

        self.assertIn("list", context)
        self.assertIn("tokens_sum", context)
        self.assertIn("credits_sum", context)
        self.assertIn("balance_sum", context)
        self.assertIn("global_sum", context)
        self.assertIn("bank_sum", context)

    def test_association_accounting_includes_member_balances(self) -> None:
        """Test association accounting includes member token/credit balances"""
        association = self.get_association()
        member = self.get_member()
        membership = member.membership

        membership.tokens = Decimal("50.00")
        membership.credit = Decimal("30.00")
        membership.save()

        context = {"association_id": association.id}
        association_accounting(context)

        self.assertGreaterEqual(context["tokens_sum"], Decimal("50.00"))
        self.assertGreaterEqual(context["credits_sum"], Decimal("30.00"))

    def test_association_accounting_includes_run_balances(self) -> None:
        """Test association accounting includes completed run balances"""
        association = self.get_association()
        run = self.get_run()
        Run.objects.filter(pk=run.pk).update(development=DevelopStatus.DONE, balance=Decimal("100.00"))

        context = {"association_id": association.id}
        association_accounting(context)

        self.assertIn("runs", context)
        self.assertGreaterEqual(context["balance_sum"], Decimal("100.00"))


class TestRunBalancePersistence(BaseTestCase):
    """Test cases for the stored run balance."""

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_concluding_run_stores_balance(self, mock_features: Any) -> None:
        """Test concluding a run stores its balance and feeds the global balance."""
        mock_features.return_value = {"payment": True, "expense": True}
        association = self.get_association()
        member = self.get_member()
        run = self.get_run()
        registration = self.create_registration(member=member, run=run, tot_iscr=Decimal("100.00"))
        AccountingItemPayment.objects.create(
            member=member,
            association=association,
            registration=registration,
            pay=PaymentChoices.MONEY,
            value=Decimal("100.00"),
        )
        AccountingItemExpense.objects.create(
            member=member, association=association, run=run, exp=ExpenseChoices.LOCAT, value=Decimal("30.00")
        )

        run.development = DevelopStatus.DONE
        run.save()

        run.refresh_from_db()
        self.assertEqual(run.balance, Decimal("70.00"))
        context = {"association_id": association.id}
        association_accounting(context)
        self.assertEqual(context["balance_sum"], Decimal("70.00"))

    @patch("larpmanager.accounting.balance.get_event_features")
    def test_run_accounting_updates_stored_balance(self, mock_features: Any) -> None:
        """Test computing the run accounting refreshes the stored balance."""
        mock_features.return_value = {"payment": True, "expense": True}
        association = self.get_association()
        member = self.get_member()
        run = self.get_run()
        AccountingItemExpense.objects.create(
            member=member, association=association, run=run, exp=ExpenseChoices.LOCAT, value=Decimal("40.00")
        )

        get_run_accounting(run, {})

        run.refresh_from_db()
        self.assertEqual(run.balance, Decimal("-40.00"))
