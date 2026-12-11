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

"""Test: Event navigation button opening in a new tab.
Verifies that an organizer can choose whether a navigation button opens in a new tab,
and that the event navigation shows the link accordingly.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import go_to, login_orga, submit_confirm

pytestmark = pytest.mark.e2e


def _add_button(page: Any, live_server: Any, name: str, link: str, *, new_tab: bool) -> None:
    go_to(page, live_server, "/test/manage/buttons/new/")
    page.locator("#id_name").fill(name)
    page.locator("#id_tooltip").fill(f"{name} tooltip")
    page.locator("#id_link").fill(link)
    if new_tab:
        page.locator("#id_new_tab").check()
    submit_confirm(page)


def test_orga_navigation_new_tab(pw_page: Any) -> None:
    page, live_server, _ = pw_page
    login_orga(page, live_server)

    _add_button(page, live_server, "Rulebook", "https://example.com/rules", new_tab=False)
    _add_button(page, live_server, "Shop", "https://example.com/shop", new_tab=True)

    go_to(page, live_server, "/test/manage/buttons/")
    expect(page.locator("#buttons tr", has_text="Shop").locator(".fa-up-right-from-square")).to_have_count(1)
    expect(page.locator("#buttons tr", has_text="Rulebook").locator(".fa-up-right-from-square")).to_have_count(0)

    go_to(page, live_server, "/test/")
    expect(page.locator('a[href="https://example.com/shop"]').first).to_have_attribute("target", "_blank")
    expect(page.locator('a[href="https://example.com/rules"]').first).not_to_have_attribute("target", "_blank")
