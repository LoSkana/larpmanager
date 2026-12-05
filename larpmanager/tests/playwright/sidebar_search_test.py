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

"""Test: search of the management sidebar pages.

Verifies that typing in the sidebar search shows only the pages matching by name or description, keeping the
header of their module, that Escape restores the full sidebar, and that Enter opens the first result.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import go_to, login_orga

pytestmark = pytest.mark.e2e


def test_sidebar_search(pw_page: Any) -> None:
    """Filter the sidebar pages, clear the search and open the first result."""
    page, live_server, _unused = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "/manage/")

    search = page.locator("#sidebar .sidebar-search-input")
    module = page.locator('#sidebar .sidebar-module[data-module="organization"]')

    # a page hidden in a closed module shows with its module header, the other pages are hidden
    expect(module.locator("a#exe_roles")).to_be_hidden()
    search.fill("roles")
    expect(module.locator("a#exe_roles")).to_be_visible()
    expect(module.locator("a#exe_association")).to_be_visible()
    expect(page.locator("#sidebar a#exe_features")).to_be_hidden()

    # a page matches by its description too
    search.fill("collaborators")
    expect(module.locator("a#exe_roles")).to_be_visible()
    expect(page.locator("#sidebar a#exe_features")).to_be_hidden()

    # no match hides every page
    search.fill("zzzz")
    expect(page.locator("#sidebar .sidebar-links .sidebar-link:visible")).to_have_count(0)

    # Escape restores the sidebar
    search.press("Escape")
    expect(search).to_have_value("")
    expect(module.locator("a#exe_association")).to_be_visible()
    expect(module.locator("a#exe_roles")).to_be_hidden()

    # Enter opens the first result
    search.fill("roles")
    search.press("Enter")
    expect(page).to_have_url(f"{live_server}/manage/roles/")
