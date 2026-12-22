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

"""Tests for the registry of the payment gateways and the code relying on it."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import yaml
from django.test import RequestFactory

from larpmanager.accounting.gateway.registry import PAYMENT_GATEWAYS
from larpmanager.accounting.payment import _prepare_gateway_form
from larpmanager.management.commands.automate import Command
from larpmanager.models.accounting import PaymentInvoice, PaymentStatus, PaymentType
from larpmanager.models.base import PaymentMethod
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.views.exe.accounting import exe_verification

# Methods confirmed by hand, all the others need a gateway
MANUAL_METHODS = {"wire", "paypal_nf", "any"}


def _method(slug: str) -> PaymentMethod:
    """Return the payment method with the slug, creating it if missing."""
    return PaymentMethod.objects.get_or_create(slug=slug, defaults={"name": slug, "fields": ""})[0]


class TestGatewayRegistry(BaseTestCase):
    """Test every automatic payment method is declared once, and used wherever it matters."""

    def _invoice(self, slug: str, **kwargs: Any) -> Any:
        """Save an invoice of a payment method."""
        return PaymentInvoice.objects.create(
            member=self.get_member(),
            association=self.get_association(),
            method=_method(slug),
            typ=PaymentType.DONATE,
            mc_gross=Decimal(100),
            causal="Test payment",
            cod=f"COD-{slug}",
            **kwargs,
        )

    def test_all_payment_methods_covered(self) -> None:
        """Test each payment method of the fixtures is either manual or has a gateway."""
        path = Path(__file__).resolve().parents[2] / "fixtures" / "payment_methods.yaml"
        slugs = {entry["fields"]["slug"] for entry in yaml.safe_load(path.read_text(encoding="utf-8"))}

        assert set(PAYMENT_GATEWAYS) == slugs - MANUAL_METHODS

    def test_form_prepared_by_gateway(self) -> None:
        """Test each gateway prepares the form of its own payment method."""
        for slug, gateway in PAYMENT_GATEWAYS.items():
            with self.subTest(slug=slug):
                invoice = self._invoice(slug)
                context = dict.fromkeys(gateway.required_keys, "x")
                request, form = MagicMock(), MagicMock()

                with patch.dict(PAYMENT_GATEWAYS, {slug: replace(gateway, prepare_form=form)}):
                    _prepare_gateway_form(request, context, invoice, Decimal(100), slug, require_receipt=False)

                form.assert_called_once_with(request, context, invoice, Decimal(100))
                assert "gateway_error" not in context

    def test_verification_lists_only_manual_methods(self) -> None:
        """Test the payments to verify by hand exclude the ones confirmed by a gateway."""
        for slug in [*MANUAL_METHODS, *PAYMENT_GATEWAYS]:
            self._invoice(slug, status=PaymentStatus.CHECKED)
        context = {"association_id": self.get_association().id}

        with (
            patch("larpmanager.views.exe.accounting.check_association_context", return_value=context),
            patch("larpmanager.views.exe.accounting.render"),
        ):
            request = RequestFactory().get("/")
            request.user = self.get_member().user
            exe_verification(request)

        assert {invoice.method.slug for invoice in context["todo"]} == MANUAL_METHODS

    @patch("larpmanager.management.commands.automate.notify_admins")
    def test_stuck_payments_checked_only_for_gateways(self, mock_notify: Any) -> None:
        """Test never confirmed payments are reported for gateways, not for manual methods."""
        for slug in [*MANUAL_METHODS, *PAYMENT_GATEWAYS]:
            self._invoice(slug, status=PaymentStatus.CREATED)

        Command.check_gateway_payments()

        reported = {call.args[1].split("'")[1] for call in mock_notify.call_args_list}
        assert reported == set(PAYMENT_GATEWAYS)
