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
Test: EasyVerein connection configuration.
Verifies that the API token is saved encrypted, never shown back, and kept when left empty.
"""

import re
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.cache.config import get_association_config
from larpmanager.models.association import Association
from larpmanager.tests.utils import go_to, login_orga, submit_confirm
from larpmanager.utils.services.easyverein import EASYVEREIN_TOKEN_CONFIG, get_easyverein_token

pytestmark = pytest.mark.e2e


def open_easyverein_section(page: Any, live_server: Any) -> None:
    """Open the EasyVerein section of the organization configuration."""
    go_to(page, live_server, "/manage/config")
    page.locator("#main_form").get_by_role("link", name=re.compile(r"^EasyVerein")).click()


def test_exe_easyverein_config(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    # Without the feature the section is not offered
    go_to(page, live_server, "/manage/config")
    expect(page.locator("#id_easyverein_api_token")).to_have_count(0)

    go_to(page, live_server, "/manage/features/easyverein/on")

    open_easyverein_section(page, live_server)
    expect(page.locator("#id_easyverein_api_url")).to_be_visible()
    page.locator("#id_easyverein_api_token").fill("secret-token")
    submit_confirm(page)

    # An empty API URL falls back to the default one
    association = Association.objects.get()
    assert get_association_config(association.id, "easyverein_api_url", bypass_cache=True) == (
        "https://easyverein.com/api/v2.0"
    )
    stored = get_association_config(association.id, EASYVEREIN_TOKEN_CONFIG, bypass_cache=True)
    assert "secret-token" not in stored
    assert get_easyverein_token(association.id) == "secret-token"

    # The token is never rendered back, and saving with the field empty keeps it
    open_easyverein_section(page, live_server)
    expect(page.locator("#id_easyverein_api_token")).to_have_value("")
    submit_confirm(page)
    assert get_easyverein_token(association.id) == "secret-token"
