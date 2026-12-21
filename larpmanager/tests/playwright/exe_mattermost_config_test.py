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

"""Test: Mattermost configuration.
Verifies that an organizer can configure server and access token of the organization,
the team of an event and the channels of a ticket, and that the token is never shown back.
"""

import re
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import get_modal_iframe, go_to, login_orga, save_modal, submit_confirm

pytestmark = pytest.mark.e2e


def _open_section(page: Any, live_server: Any, path: str) -> None:
    go_to(page, live_server, path)
    page.get_by_role("link", name=re.compile(r"^Mattermost")).click()


def test_exe_mattermost_config(pw_page: Any) -> None:
    page, live_server, _ = pw_page
    login_orga(page, live_server)

    go_to(page, live_server, "/manage/features/mattermost/on")

    # Organization: server and access token
    _open_section(page, live_server, "/manage/config/")
    page.locator("#id_mattermost_url").fill("https://chat.example.org")
    page.locator("#id_mattermost_token").fill("secret-token-value")
    submit_confirm(page)

    _open_section(page, live_server, "/manage/config/")
    expect(page.locator("#id_mattermost_url")).to_have_value(re.compile(r"chat\.example\.org"))
    expect(page.locator("#id_mattermost_token")).to_have_attribute("type", "password")
    expect(page.locator("#id_mattermost_token")).to_have_attribute("autocomplete", "new-password")
    expect(page.locator("#id_mattermost_token")).to_have_value("")
    expect(page.locator("body")).not_to_contain_text("secret-token-value")

    # Event: team
    _open_section(page, live_server, "/test/manage/config/")
    page.locator("#id_mattermost_team").fill("crew")
    submit_confirm(page)
    _open_section(page, live_server, "/test/manage/config/")
    expect(page.locator("#id_mattermost_team")).to_have_value("crew")

    # Ticket: channels
    go_to(page, live_server, "/test/manage/tickets/")
    page.locator(".fa-edit").first.click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_mattermost_channels").fill("town-square,  camp")
    save_modal(page, edit_iframe)

    go_to(page, live_server, "/test/manage/tickets/")
    page.locator(".fa-edit").first.click()
    edit_iframe = get_modal_iframe(page)
    expect(edit_iframe.locator("#id_mattermost_channels")).to_have_value("town-square, camp")
