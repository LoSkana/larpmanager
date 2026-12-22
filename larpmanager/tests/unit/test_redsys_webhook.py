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


"""Tests for the Redsys webhook."""

import base64
import json
from typing import Any
from unittest.mock import patch

from django.test import RequestFactory

from larpmanager.accounting.gateway.redsys import RedSysClient, redsys_webhook
from larpmanager.models.accounting import PaymentStatus
from larpmanager.tests.unit.base import BaseTestCase

SECRET_KEY = base64.b64encode(b"0123456789abcdefghijklmn").decode()


class TestRedsysWebhook(BaseTestCase):
    """Test the Redsys webhook only pays invoices in the currency of the merchant."""

    def setUp(self) -> None:
        """Create a Redsys invoice awaiting payment."""
        super().setUp()
        self.invoice = self.payment_invoice(
            method=self.payment_method(slug="redsys", name="Redsys"), status=PaymentStatus.SUBMITTED, cod="12345ABCDEFG"
        )
        self.invoice.save()
        self.context = {
            "association_id": self.invoice.association_id,
            "redsys_merchant_code": "M1",
            "redsys_merchant_currency": "978",
            "redsys_secret_key": SECRET_KEY,
        }

    def _post(self, **kwargs: Any) -> Any:
        payload = {
            "Ds_Order": self.invoice.cod,
            "Ds_Response": "0000",
            "Ds_Amount": str(int(self.invoice.mc_gross * 100)),
            "Ds_Currency": "978",
        }
        payload.update(kwargs)
        parameters = base64.b64encode(json.dumps(payload).encode())
        client = RedSysClient(business_code="M1", secret_key=SECRET_KEY)
        signature = client.sign_hmac256(client.encrypt_order(self.invoice.cod), parameters).decode()
        request = RequestFactory().post(
            "/", data={"Ds_MerchantParameters": parameters.decode(), "Ds_Signature": signature}
        )
        with (
            patch("larpmanager.accounting.gateway.redsys.get_context", return_value=self.context),
            patch("larpmanager.accounting.gateway.redsys.update_payment_details"),
        ):
            return redsys_webhook(request)

    def test_expected_currency_accepted(self) -> None:
        """A payment in the merchant currency pays the invoice"""
        assert self._post()
        self.invoice.refresh_from_db()
        assert self.invoice.status == PaymentStatus.CHECKED

    def test_other_currency_rejected(self) -> None:
        """A payment in another currency leaves the invoice unpaid"""
        assert not self._post(Ds_Currency="840")
        self.invoice.refresh_from_db()
        assert self.invoice.status == PaymentStatus.SUBMITTED
