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

    def _post(self, received_signature: str | None = None, **kwargs: Any) -> Any:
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
        self.expected_signature = signature
        request = RequestFactory().post(
            "/", data={"Ds_MerchantParameters": parameters.decode(), "Ds_Signature": received_signature or signature}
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

    def test_wrong_signature_rejected(self) -> None:
        """A wrong signature leaves the invoice unpaid, without logging the expected one"""
        for received_signature in ("wrong", "wr\u00f6ng"):
            with self.assertLogs("larpmanager.accounting.gateway.redsys", level="ERROR") as logs:
                assert not self._post(received_signature=received_signature)
            assert self.expected_signature not in "".join(logs.output)
        self.invoice.refresh_from_db()
        assert self.invoice.status == PaymentStatus.SUBMITTED

    def test_unsigned_requests_never_notify(self) -> None:
        """Requests without a valid signature are rejected without notifying the admins"""
        payloads = (
            b"not json",
            b"[]",
            b"{}",
            json.dumps({"Ds_Response": "9999"}).encode(),
            json.dumps({"Ds_Response": "9999", "Ds_Order": 1}).encode(),
            json.dumps({"Ds_Response": "9999", "Ds_Order": "x" * 17}).encode(),
            json.dumps({"Ds_Response": "9999", "Ds_Order": self.invoice.cod}).encode(),
            json.dumps({"Ds_Order": self.invoice.cod}).encode(),
            json.dumps({"Ds_Order": "\ud800"}).encode(),
            b"[" * 200000,
        )
        client = RedSysClient(business_code="M1", secret_key=SECRET_KEY)
        with patch("larpmanager.accounting.gateway.redsys.notify_admins") as notify:
            for payload in payloads:
                assert client.redsys_check_response("wrong", base64.b64encode(payload).decode()) is None
            assert client.redsys_check_response("wrong", "%") is None
        notify.assert_not_called()

    def test_missing_fields_rejected(self) -> None:
        """Requests without parameters or signature are rejected without errors"""
        factory = RequestFactory()
        requests = (
            factory.get("/"),
            factory.post("/"),
            factory.post("/", data={"Ds_MerchantParameters": "x"}),
            factory.post("/", data={"Ds_Signature": "x"}),
        )
        with (
            patch("larpmanager.accounting.gateway.redsys.get_context", return_value=self.context),
            patch("larpmanager.accounting.gateway.redsys.update_payment_details"),
        ):
            for request in requests:
                assert redsys_webhook(request) is False

    def test_unconfigured_gateway_rejected(self) -> None:
        """Requests to an organization without Redsys credentials are rejected without errors"""
        for key in ("redsys_merchant_code", "redsys_secret_key"):
            for missing in ({}, {key: ""}, {key: None}):
                context = {name: value for name, value in self.context.items() if name != key} | missing
                with (
                    self.subTest(key=key, missing=missing),
                    patch.object(self, "context", context),
                    self.assertLogs("larpmanager.accounting.gateway.redsys", level="WARNING"),
                ):
                    assert self._post() is False
        self.invoice.refresh_from_db()
        assert self.invoice.status == PaymentStatus.SUBMITTED

    def test_unverified_values_logged_safely(self) -> None:
        """Unverified values are escaped and truncated in the logs"""
        client = RedSysClient(business_code="M1", secret_key=SECRET_KEY)
        long_order = json.dumps({"Ds_Order": "a\nb" * 10000}).encode()
        short_order = json.dumps({"Ds_Order": "a\nb", "Extra": "x" * 10000}).encode()
        for parameters in (
            "%\n" * 10000,
            base64.b64encode(long_order).decode(),
            base64.b64encode(short_order).decode(),
        ):
            with self.assertLogs("larpmanager.accounting.gateway.redsys", level="WARNING") as logs:
                assert client.redsys_check_response("bad\nsignature" * 1000, parameters) is None
            message = logs.records[0].getMessage()
            assert "\n" not in message
            assert len(message) < 2000

    def test_signed_failure_notifies(self) -> None:
        """A signed response of a failed payment notifies the admins and leaves the invoice unpaid"""
        with patch("larpmanager.accounting.gateway.redsys.notify_admins", return_value=None) as notify:
            assert not self._post(Ds_Response="0190")
        notify.assert_called_once()
        self.invoice.refresh_from_db()
        assert self.invoice.status == PaymentStatus.SUBMITTED
