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

"""Test: Users page without the membership feature.
Verifies the users list is available without membership, hides membership columns and
actions, shows a read-only profile and keeps membership pages behind the feature.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import expect_normalized, go_to, login_orga, submit_register

pytestmark = pytest.mark.e2e


def test_exe_users(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    # register, so the user is listed
    go_to(page, live_server, "/test/register")
    submit_register(page)

    # users list without membership
    go_to(page, live_server, "/manage/membership/")
    expect_normalized(page, page.locator("#one"), "Total users: 1")
    expect_normalized(page, page.locator("#one"), "orga@test.it")
    expect(page.get_by_role("link", name="Upload membership document")).to_have_count(0)
    expect(page.locator(".fa-id-card")).to_have_count(0)
    expect(page.locator("#memberships th", has_text="Status")).to_have_count(0)

    # read-only profile
    page.locator(".fa-eye").click()
    expect_normalized(page, page.locator("#one"), "Personal data")
    expect(page.locator("#one form")).to_have_count(0)

    # registrations of the user
    go_to(page, live_server, "/manage/membership/")
    page.locator(".fa-calendar-check").click()
    expect_normalized(page, page.locator("#one"), "Test Larp")

    # membership pages still require the feature
    go_to(page, live_server, "/manage/membership/fee")
    expect_normalized(page, page.locator("#one"), "you need to activate the following feature: Membership")
