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
Test: Character search page.
Verifies the characters are listed, and filtered by the text typed.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import go_to, login_orga

pytestmark = pytest.mark.e2e


def test_character_search(pw_page: Any) -> None:
    page, live_server, _context = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "/test/manage/features/character/on")

    go_to(page, live_server, "/test/search/")
    expect(page.locator("#characters h3")).to_have_text(["Test Character"])
    expect(page.locator(".num")).to_have_text("1")

    page.locator("a[tog='text_search']").first.click()
    page.locator("#search").fill("missing")
    expect(page.locator("#characters h3")).to_have_count(0)

    page.locator("#search").fill("test char")
    expect(page.locator("#characters h3")).to_have_count(1)
