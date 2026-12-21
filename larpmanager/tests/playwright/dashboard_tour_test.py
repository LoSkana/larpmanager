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
"""Test: dashboard tours and table exports.
Verifies that a tour left before being shown is not lost, that it fits small screens,
and that the PDF library is loaded only by the PDF export.
"""

import re
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Route, expect

from larpmanager.cache.config import save_single_config
from larpmanager.models.association import Association
from larpmanager.tests.utils import go_to, login_orga

pytestmark = pytest.mark.e2e


def test_pending_tour_mobile(pw_page: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    page, live_server, _ = pw_page
    height = 560
    page.set_viewport_size({"width": 360, "height": height})
    login_orga(page, live_server)

    # the pending tours are disabled under pytest
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    save_single_config(Association.objects.first(), "intro_driver", "welcome")

    # a page left before the tour starts does not consume it
    driver_script = re.compile(r"driver\.js\.iife\.js")
    page.route(driver_script, lambda route: route.abort())
    go_to(page, live_server, "/manage/")
    popover = page.locator(".driver-popover")
    expect(popover).to_have_count(0)
    page.unroute(driver_script)

    with page.expect_response("**/intro_driver_seen/") as seen:
        go_to(page, live_server, "/manage/")
    assert seen.value.ok

    # every step fits the screen
    for title in ("Welcome to", "How it is organized", "Watch the guide", "Start here:"):
        expect(popover).to_contain_text(title)
        box = popover.bounding_box()
        assert box["y"] >= 0
        assert box["y"] + box["height"] <= height
        popover.locator(".driver-popover-next-btn").click()
    expect(popover).to_have_count(0)

    # once shown, it is not repeated
    go_to(page, live_server, "/manage/")
    expect(page.locator("#manage")).to_be_visible()
    expect(popover).to_have_count(0)


def test_pdf_export_on_demand(pw_page: Any) -> None:
    page, live_server, _ = pw_page
    login_orga(page, live_server)

    requested: list[str] = []
    page.on("request", lambda request: requested.append(request.url) if "/pdfmake/" in request.url else None)

    # serve the dashboard with a table offering the export buttons
    def add_table(route: Route) -> None:
        response = route.fetch()
        table = (
            '<table class="go_datatable" force_buttons><thead><tr><th>Name</th></tr></thead>'
            "<tbody><tr><td>Row</td></tr></tbody></table>"
        )
        route.fulfill(
            response=response, body=response.text().replace('<div id="manage">', f'<div id="manage">{table}', 1)
        )

    page.route("**/manage/", add_table)
    go_to(page, live_server, "/manage/")
    expect(page.locator(".buttons-pdf")).to_be_visible()
    assert not requested

    for _attempt in range(2):
        with page.expect_download() as download:
            page.locator(".buttons-pdf").click()
        assert Path(download.value.path()).read_bytes().startswith(b"%PDF")
    assert len(requested) == 2  # noqa: PLR2004
