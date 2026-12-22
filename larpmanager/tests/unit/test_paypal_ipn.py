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

from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

from paypal.standard.models import ST_PP_COMPLETED

from larpmanager.accounting.gateway.paypal import handle_valid_paypal_ipn
from larpmanager.models.accounting import PaymentInvoice, PaymentStatus, PaymentType
from larpmanager.models.association import Currency
from larpmanager.models.base import PaymentMethod
from larpmanager.tests.unit.base import BaseTestCase


class TestPaypalIpnCurrency(BaseTestCase):
    """Test the currency of a notification must match the one of the association."""

    def _receive(self, association_currency: str | None, paid_currency: str) -> tuple[Any, PaymentInvoice]:
        """Handle a completed notification, returning its result and the updated invoice."""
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
        ipn = MagicMock(
            payment_status=ST_PP_COMPLETED,
            invoice=invoice.cod,
            receiver_email="Org@example.com",
            mc_currency=paid_currency,
            mc_gross=Decimal(100),
            mc_fee=Decimal(3),
            txn_id="TXN1",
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
