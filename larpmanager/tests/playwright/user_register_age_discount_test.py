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

"""
Test: Age discount in the registration summary.
Verifies that the summary deducts the age discount before registering, and that the registration
gets it when saved.
"""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.models.accounting import Discount, DiscountType
from larpmanager.models.event import Event, Run
from larpmanager.models.member import Member
from larpmanager.models.registration import Registration, RegistrationTicket
from larpmanager.tests.utils import _wait_lm_ready, expect_normalized, go_to, login_orga, submit_register

pytestmark = pytest.mark.e2e


def test_user_register_age_discount(pw_page: Any) -> None:
    """A participant of 10 years gets 50% off the ticket of 100, shown before and applied when registering."""
    page, live_server, _ = pw_page

    event = Event.objects.get(slug="test")
    RegistrationTicket.objects.filter(event=event).update(price=100)
    run = Run.objects.get(event=event)
    Run.objects.filter(pk=run.pk).update(start=date(2030, 5, 1), end=date(2030, 5, 3))
    discount = Discount.objects.create(
        name="Kids",
        typ=DiscountType.AGE,
        min_age=7,
        max_age=12,
        value=Decimal(50),
        percentage=True,
        max_redeem=0,
        event=event,
        number=50,
    )
    discount.runs.add(run)
    Member.objects.filter(user__email="orga@test.it").update(birth_date=date(2020, 1, 1))

    login_orga(page, live_server)
    go_to(page, live_server, "/manage/features/payment/on")
    go_to(page, live_server, "/test/manage/features/discount/on")
    go_to(page, live_server, "/test/register")
    _wait_lm_ready(page)
    expect(page.locator("#discount_tbl")).to_contain_text("Kids (50%)")
    page.locator("#confirm").click()
    expect_normalized(page, page.locator("#riepilogo"), "50")

    submit_register(page)
    registration = Registration.objects.get(member__user__email="orga@test.it", run=run, cancellation_date__isnull=True)
    assert registration.tot_iscr == 50
