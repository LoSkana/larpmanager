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

"""Tests for the organization balance sheet view."""

from decimal import Decimal
from typing import Any
from unittest.mock import patch

from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone

from larpmanager.models.accounting import AccountingItemOutflow, BalanceChoices, ExpenseChoices
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.views.exe.accounting import exe_balance


class TestExeBalance(BaseTestCase):
    """Balance sheet aggregation of outflows by balance category."""

    def _render_balance(self) -> dict:
        """Run exe_balance for the current year and return the rendered context."""
        association = self.get_association()
        request = RequestFactory().get("/manage/balance/")
        request.user = self.get_user()
        captured = {}

        def fake_render(_request: Any, _template: str, context: dict) -> HttpResponse:
            captured.update(context)
            return HttpResponse()

        with (
            patch(
                "larpmanager.views.exe.accounting.check_association_context",
                return_value={"association_id": association.id},
            ),
            patch("larpmanager.views.exe.accounting.check_year", return_value=timezone.now().year),
            patch("larpmanager.views.exe.accounting.render", side_effect=fake_render),
        ):
            exe_balance(request)
        return captured

    def _outflow(self, value: str, balance: str | None) -> None:
        """Create an outflow paid today with the given balance category."""
        AccountingItemOutflow.objects.create(
            association=self.get_association(),
            value=Decimal(value),
            exp=ExpenseChoices.choices[0][0],
            balance=balance,
            descr="test",
            payment_date=timezone.now().date(),
        )

    def test_outflow_without_balance_goes_to_unspecified(self) -> None:
        """Outflows with no balance category are grouped apart and counted in the total."""
        self._outflow("30.00", None)
        self._outflow("20.00", BalanceChoices.MATER)

        context = self._render_balance()

        assert context["expenditure"][None]["value"] == Decimal("30.00")
        assert context["expenditure"][BalanceChoices.MATER]["value"] == Decimal("20.00")
        assert context["out"] == Decimal("50.00")

    def test_unspecified_hidden_when_empty(self) -> None:
        """The unspecified bucket is not shown when every outflow has a category."""
        self._outflow("20.00", BalanceChoices.MATER)

        context = self._render_balance()

        assert None not in context["expenditure"]
