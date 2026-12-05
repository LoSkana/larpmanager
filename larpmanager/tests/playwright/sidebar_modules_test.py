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

"""Test: collapsible modules of the management sidebar.

Verifies that a module shows only its first page until opened, keeps its state after a reload, opens by itself
on the pages it holds, and that recap modules link to a page with a card for each of their pages.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import go_to, login_orga, sidebar

pytestmark = pytest.mark.e2e


def test_sidebar_modules(pw_page: Any) -> None:
    """Open and close a module, then check the active module and a recap page."""
    page, live_server, _unused = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "/manage/")

    module = page.locator('#sidebar .sidebar-module[data-module="organization"]')
    toggle = module.locator(".sidebar-module-toggle")

    def click_toggle() -> None:
        # wait for the open state to be saved, so a reload right after keeps it
        with page.expect_response(lambda response: "/sidebar_module/" in response.url):
            toggle.click()

    # only the header page is shown
    expect(module.locator("a#exe_association")).to_be_visible()
    expect(module.locator("a#exe_roles")).to_be_hidden()

    # opened, and still open after a reload
    click_toggle()
    expect(module.locator("a#exe_roles")).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    go_to(page, live_server, "/manage/")
    expect(module.locator("a#exe_roles")).to_be_visible()

    # closed, and still closed after a reload
    click_toggle()
    expect(module.locator("a#exe_roles")).to_be_hidden()
    go_to(page, live_server, "/manage/")
    expect(module.locator("a#exe_roles")).to_be_hidden()

    # the module holding the current page is open
    go_to(page, live_server, "/manage/roles/")
    expect(module.locator("a#exe_roles")).to_be_visible()

    # the test helper opens the module of a hidden link
    go_to(page, live_server, "/manage/")
    sidebar(page, "Features")
    expect(page).to_have_url(f"{live_server}/manage/features/")

    # a recap module links to a page with a card for each of its pages
    go_to(page, live_server, "/manage/features/urlshortner/on")
    go_to(page, live_server, "/manage/")
    recap = page.locator('#sidebar .sidebar-module[data-module="miscellany"]')
    expect(recap.locator("a.sidebar-module-recap")).to_be_visible()
    recap.locator("a.sidebar-module-recap").click()
    expect(page).to_have_url(f"{live_server}/manage/module/miscellany/")
    card = page.locator(".module-recap-card").filter(has_text="URL shortener")
    expect(card).to_contain_text("Short links: 0")
    expect(recap.locator("a#exe_urlshortner")).to_be_visible()

    # a module that is not a recap one has no recap page
    response = page.goto(f"{live_server}/manage/module/organization/")
    assert response.status == 404

    # the event recap module shows the status of each of its pages
    go_to(page, live_server, "/test/manage/features/milestones/on")
    go_to(page, live_server, "/test/manage/features/problems/on")
    go_to(page, live_server, "/test/manage/")
    event_recap = page.locator('#sidebar .sidebar-module[data-module="miscellany"]')
    event_recap.locator("a.sidebar-module-recap").click()
    expect(page).to_have_url(f"{live_server}/test/manage/module/miscellany/")
    expect(page.locator(".module-recap-card").filter(has_text="Milestones")).to_contain_text("Open: 0, overdue: 0")
    expect(page.locator(".module-recap-card").filter(has_text="Problems")).to_contain_text("Open: 0, urgent: 0")
    expect(event_recap.locator("a#orga_milestones")).to_be_visible()
