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


"""Tests for the SumUp webhook."""

import json
from typing import Any
from unittest.mock import patch

from django.test import RequestFactory

from larpmanager.accounting.gateway.sumup import sumup_webhook
from larpmanager.models.accounting import PaymentStatus
from larpmanager.tests.unit.base import BaseTestCase


class TestSumupWebhook(BaseTestCase):
    """Test the SumUp webhook only pays checkouts confirmed by the SumUp API for the association invoices."""

    def setUp(self) -> None:
        """Create a SumUp invoice awaiting payment."""
        super().setUp()
        self.invoice = self.payment_invoice(
            method=self.payment_method(slug="sumup", name="SumUp"), status=PaymentStatus.SUBMITTED, cod="CHK1"
        )
        self.invoice.save()
        self.context = {
            "association_id": self.invoice.association_id,
            "sumup_merchant_id": "M1",
            "payment_currency": "EUR",
        }

    def _checkout(self, **kwargs: Any) -> dict:
        checkout = {"id": "CHK1", "status": "PAID", "merchant_code": "M1", "currency": "EUR", "amount": 100.0}
        checkout.update(kwargs)
        return checkout

    def _post(self, context: dict, payload: dict, checkout: dict | None) -> Any:
        request = RequestFactory().post("/", data=json.dumps(payload), content_type="application/json")
        with (
            patch("larpmanager.accounting.gateway.sumup.get_context", return_value=context),
            patch("larpmanager.accounting.gateway.sumup.update_payment_details"),
            patch("larpmanager.accounting.gateway.sumup._fetch_sumup_checkout", return_value=checkout) as mock_fetch,
        ):
            return sumup_webhook(request), mock_fetch

    def _status(self) -> str:
        self.invoice.refresh_from_db()
        return self.invoice.status

    def test_paid_checkout_accepted(self) -> None:
        """Test a checkout paid on SumUp with the full amount pays the invoice."""
        result, mock_fetch = self._post(self.context, {"id": "CHK1"}, self._checkout())
        self.assertTrue(result)
        mock_fetch.assert_called_once_with(self.context, "CHK1")
        self.assertEqual(self._status(), PaymentStatus.CHECKED)

    def test_forged_payload_not_paid_on_sumup(self) -> None:
        """Test a payload claiming success is ignored when SumUp reports the checkout as pending."""
        result, _mock = self._post(
            self.context, {"id": "CHK1", "status": "SUCCESSFUL", "amount": 100}, self._checkout(status="PENDING")
        )
        self.assertFalse(result)
        self.assertEqual(self._status(), PaymentStatus.SUBMITTED)

    def test_other_association_rejected(self) -> None:
        """Test an association cannot pay the invoice of another one."""
        other = self.create_association(slug="other-assoc", name="Other")
        context = {**self.context, "association_id": other.id}
        result, mock_fetch = self._post(context, {"id": "CHK1"}, self._checkout())
        self.assertFalse(result)
        mock_fetch.assert_not_called()
        self.assertEqual(self._status(), PaymentStatus.SUBMITTED)

    def test_other_merchant_rejected(self) -> None:
        """Test a checkout of another merchant does not pay the invoice."""
        result, _mock = self._post(self.context, {"id": "CHK1"}, self._checkout(merchant_code="M2"))
        self.assertFalse(result)
        self.assertEqual(self._status(), PaymentStatus.SUBMITTED)

    def test_missing_amount_rejected(self) -> None:
        """Test a checkout without amount does not pay the invoice."""
        result, _mock = self._post(self.context, {"id": "CHK1"}, self._checkout(amount=None))
        self.assertFalse(result)
        self.assertEqual(self._status(), PaymentStatus.SUBMITTED)

    def test_insufficient_amount_rejected(self) -> None:
        """Test a checkout paid for less than the invoice does not pay it."""
        result, _mock = self._post(self.context, {"id": "CHK1"}, self._checkout(amount=1.0))
        self.assertFalse(result)
        self.assertEqual(self._status(), PaymentStatus.SUBMITTED)
