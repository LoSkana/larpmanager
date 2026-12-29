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

"""Tests for the legacy PayPal gateway notifications"""

import time
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, override_settings
from paypal.standard.models import ST_PP_COMPLETED

from larpmanager.accounting.gateway.paypal import get_paypal_form, handle_valid_paypal_ipn
from larpmanager.models.accounting import PaymentInvoice, PaymentStatus, PaymentType
from larpmanager.models.association import Currency
from larpmanager.models.base import PaymentMethod
from larpmanager.tests.unit.base import BaseTestCase


class TestPaypalIpnCurrency(BaseTestCase):
    """Test the currency of a notification must match the one asked at checkout."""

    def _custom(self, invoice: PaymentInvoice, currency: str, amount: Decimal) -> str:
        """Return the value sent to PayPal by the payment form, to be returned in the notification."""
        context = {"paypal_id": "org@example.com", "payment_currency": currency}
        get_paypal_form(RequestFactory().get("/"), context, invoice, amount)
        assert 'name="custom"' in context["paypal_form"].render()
        return context["paypal_form"].initial["custom"]

    def _receive(
        self,
        association_currency: str | None,
        paid_currency: str,
        checkout_currency: str | None = None,
        checkout_cod: str = "COD-IPN",
        checkout_amount: Decimal = Decimal(100),
        checkout_age: timedelta = timedelta(0),
        *,
        test_ipn: bool = False,
    ) -> tuple[Any, PaymentInvoice]:
        """Handle a completed notification, returning its result and the updated invoice.

        Without a checkout currency, the notification has no signed value.
        """
        association = self.get_association()
        association.payment_currency = association_currency
        association.save()
        method = PaymentMethod.objects.get_or_create(slug="paypal", defaults={"name": "paypal", "fields": ""})[0]
        invoice = PaymentInvoice.objects.create(
            member=self.get_member(),
            association=association,
            method=method,
            typ=PaymentType.DONATE,
            status=PaymentStatus.CREATED,
            mc_gross=Decimal(100),
            causal="Test payment",
            cod="COD-IPN",
        )
        custom = ""
        if checkout_currency:
            checkout_time = time.time() - checkout_age.total_seconds()
            with patch("django.core.signing.time.time", return_value=checkout_time):
                custom = self._custom(
                    PaymentInvoice(uuid=invoice.uuid, cod=checkout_cod), checkout_currency, checkout_amount
                )
            # Longer values are refused by PayPal
            assert len(custom) <= 256
        ipn = MagicMock(
            custom=custom,
            payment_status=ST_PP_COMPLETED,
            invoice=invoice.cod,
            receiver_email="Org@example.com",
            mc_currency=paid_currency,
            mc_gross=Decimal(100),
            mc_fee=Decimal(3),
            txn_id="TXN1",
            test_ipn=test_ipn,
        )
        # The stored details hold only the gateway fields, never the currency
        with patch(
            "larpmanager.accounting.gateway.paypal.get_payment_details", return_value={"paypal_id": "org@example.com"}
        ):
            result = handle_valid_paypal_ipn(ipn)
        invoice.refresh_from_db()
        return result, invoice

    def test_matching_currency_accepted(self) -> None:
        """Test a payment in the currency of the association is registered."""
        result, invoice = self._receive(Currency.USD, "USD")

        assert result is True
        assert invoice.status != PaymentStatus.CREATED
        assert invoice.txn_id == "TXN1"

    def test_other_currency_rejected(self) -> None:
        """Test a payment of the same amount in another currency is rejected."""
        result, invoice = self._receive(Currency.EUR, "JPY")

        assert result is None
        assert invoice.status == PaymentStatus.CREATED

    def test_unset_currency_defaults_to_euro(self) -> None:
        """Test an association without a currency only accepts euro."""
        result, invoice = self._receive(None, "JPY")

        assert result is None
        assert invoice.status == PaymentStatus.CREATED

    def test_currency_changed_after_checkout_accepted(self) -> None:
        """Test a payment in the checkout currency is registered even if the association changed it."""
        result, invoice = self._receive(Currency.GBP, "EUR", checkout_currency="EUR")

        assert result is True
        assert invoice.status != PaymentStatus.CREATED

    def test_currency_other_than_checkout_rejected(self) -> None:
        """Test a payment in the new association currency is rejected if the checkout asked another one."""
        result, invoice = self._receive(Currency.JPY, "JPY", checkout_currency="EUR")

        assert result is None
        assert invoice.status == PaymentStatus.CREATED

    def test_checkout_of_other_invoice_ignored(self) -> None:
        """Test the currency signed for another invoice is not trusted."""
        result, invoice = self._receive(Currency.EUR, "JPY", checkout_currency="JPY", checkout_cod="COD-OTHER")

        assert result is None
        assert invoice.status == PaymentStatus.CREATED

    def test_checkout_of_other_amount_ignored(self) -> None:
        """Test an older checkout of the same invoice, for another amount, does not change the currency expected."""
        result, invoice = self._receive(Currency.EUR, "JPY", checkout_currency="JPY", checkout_amount=Decimal(16000))

        assert result is None
        assert invoice.status == PaymentStatus.CREATED

    def test_expired_checkout_ignored(self) -> None:
        """Test the currency of an expired checkout is not trusted."""
        result, invoice = self._receive(Currency.EUR, "JPY", checkout_currency="JPY", checkout_age=timedelta(days=2))

        assert result is None
        assert invoice.status == PaymentStatus.CREATED

    def test_expired_checkout_in_association_currency_accepted(self) -> None:
        """Test a payment notified late is registered if the association currency did not change."""
        result, invoice = self._receive(Currency.USD, "USD", checkout_currency="USD", checkout_age=timedelta(days=30))

        assert result is True
        assert invoice.status != PaymentStatus.CREATED

    @override_settings(PAYPAL_TEST=False)
    def test_sandbox_notification_rejected(self) -> None:
        """Test a sandbox payment is not registered by a live installation."""
        result, invoice = self._receive(Currency.EUR, "EUR", test_ipn=True)

        assert result is None
        assert invoice.status == PaymentStatus.CREATED

    @override_settings(PAYPAL_TEST=False)
    def test_live_notification_accepted(self) -> None:
        """Test a real payment is registered by a live installation."""
        result, invoice = self._receive(Currency.EUR, "EUR")

        assert result is True
        assert invoice.status != PaymentStatus.CREATED

    @override_settings(PAYPAL_TEST=True)
    def test_sandbox_notification_accepted_in_test_mode(self) -> None:
        """Test a sandbox payment is registered by a test installation."""
        result, invoice = self._receive(Currency.EUR, "EUR", test_ipn=True)

        assert result is True
        assert invoice.status != PaymentStatus.CREATED
