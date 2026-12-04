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

"""Test: pinning pages in the management sidebar.

Verifies that a page is pinned from its hover button, kept after a reload, and unpinned.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import go_to, login_orga

pytestmark = pytest.mark.e2e


def test_sidebar_pin(pw_page: Any) -> None:
    """Pin a page, reload, then unpin it."""
    page, live_server, _unused = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "/manage/")

    sidebar = page.locator("#sidebar")
    pinned = sidebar.locator(".sidebar-pinned")
    expect(pinned).to_have_count(0)

    # the pin button shows on hover, and pins the page on top of the sidebar
    link = sidebar.locator(".sidebar-link-wrap").filter(has=page.locator("a#exe_events"))
    link.hover()
    link.locator(".sidebar-pin").click()
    expect(pinned.locator(".sidebar-link")).to_have_text(["Events"])
    expect(link.locator(".sidebar-pin")).to_have_attribute("title", "Unpin")

    # the pinned page is kept after a reload
    go_to(page, live_server, "/manage/")
    expect(pinned.locator(".sidebar-link")).to_have_text(["Events"])

    # unpinned from the pinned section
    pinned.locator(".sidebar-link-wrap").hover()
    pinned.locator(".sidebar-pin").click()
    expect(pinned).to_have_count(0)
    expect(link.locator(".sidebar-pin")).to_have_attribute("title", "Pin")

    go_to(page, live_server, "/manage/")
    expect(pinned).to_have_count(0)
