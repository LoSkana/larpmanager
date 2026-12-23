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
Test: EasyVerein association member discount.
Verifies that the discount is offered only with the integration, is never redeemable by code,
and is applied automatically to the registration of a linked association member.
"""

import json
import re
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.cache.config import save_single_config
from larpmanager.models.accounting import AccountingItemDiscount
from larpmanager.models.association import Association
from larpmanager.models.member import Member
from larpmanager.models.registration import Registration, RegistrationTicket
from larpmanager.tests.utils import expect_normalized, get_modal_iframe, go_to, login_orga, save_modal, submit_register

pytestmark = pytest.mark.e2e


def create_discount(page: Any, live_server: Any) -> None:
    """Create an association member discount on the test event."""
    go_to(page, live_server, "/test/manage/discounts/")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").fill("Members")
    edit_iframe.locator("#id_value").fill("20")
    edit_iframe.locator("#id_max_redeem").fill("0")
    edit_iframe.locator("#id_cod").fill("evcode")
    edit_iframe.locator("#id_typ").select_option("m")
    edit_iframe.locator("#id_visible").check()
    edit_iframe.locator("#id_only_reg").uncheck()
    save_modal(page, edit_iframe)


def test_orga_easyverein_discount(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    go_to(page, live_server, "/manage/features/payment/on")
    RegistrationTicket.objects.filter(event__slug="test").update(price=100)
    go_to(page, live_server, "/test/manage/features/discount/on")

    # Without the integration the member types are not offered
    go_to(page, live_server, "/test/manage/discounts/")
    page.get_by_role("link", name="New").click()
    expect(get_modal_iframe(page).locator("#id_typ option[value='m']")).to_have_count(0)

    go_to(page, live_server, "/manage/features/easyverein/on")
    save_single_config(Association.objects.get(), "easyverein_member_groups", "Hauptverein")
    save_single_config(Association.objects.get(), "easyverein_orgs", "2143")
    create_discount(page, live_server)

    # Link the organizer to an EasyVerein association member
    member = Member.objects.get(user__email="orga@test.it")
    save_single_config(member, "easyverein_member_id", "1001")
    save_single_config(member, "easyverein_org", "2143")
    save_single_config(member, "easyverein_groups", json.dumps(["Hauptverein"]))

    # The code of an automatic discount cannot be redeemed
    go_to(page, live_server, "/test/register/")
    page.locator("#register_form").get_by_role("link", name=re.compile(r"^Discounts")).click()
    page.locator("#id_discount").fill("evcode")
    page.locator("#discount_go").click()
    expect_normalized(page, page.locator("#discount_res"), "Discount code not valid")

    # Before registering, the summary already shows the fee with the discount
    expect(page.locator("#discount_tbl")).to_contain_text("Members")
    page.locator("#confirm").click()
    expect_normalized(page, page.locator("#riepilogo"), "80")

    # The discount is applied when registering
    submit_register(page)
    registration = Registration.objects.get(member=member, run__event__slug="test", cancellation_date__isnull=True)
    discount_items = AccountingItemDiscount.objects.filter(registration=registration)
    assert [item.disc.name for item in discount_items] == ["Members"]
    registration.refresh_from_db()
    assert registration.tot_iscr == 80

    # The organizer can neither add nor remove it by hand
    go_to(page, live_server, f"/test/manage/registrations/{registration.uuid}/discounts/")
    expect(page.locator("#discounts_active")).to_contain_text("Members")
    expect(page.locator("#discounts_active a.frame-confirm")).to_have_count(0)
    expect(page.locator("#discounts_availble")).to_have_count(0)
