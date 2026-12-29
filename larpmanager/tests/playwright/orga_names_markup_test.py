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

"""Test: names containing markup.
Verifies that a character or plot name containing HTML is shown as text, and never parsed,
in the relationship editor, in the plot editors, and in the popup editing a single field.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import (
    char_dual_pick,
    check_feature,
    get_modal_iframe,
    go_to,
    login_orga,
    save_modal,
    sidebar,
    submit_confirm,
    wait_for_inline_edit,
)

pytestmark = pytest.mark.e2e

CHARACTER = "Zed <img src=x class=injected>"
PLOT = "Yarn <img src=x class=injected>"


def test_names_are_text(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    go_to(page, live_server, "/test/manage/")
    sidebar(page, "Features")
    check_feature(page, "Characters")
    check_feature(page, "Relationships")
    check_feature(page, "Plots")
    submit_confirm(page)

    sidebar(page, "Characters")
    page.get_by_role("link", name="New").click()
    frame = get_modal_iframe(page)
    frame.locator("#id_name").fill(CHARACTER)
    save_modal(page, frame)

    # popup editing a single field
    cell = page.locator('[id="u2"]').get_by_role("cell", name="Zed")
    expect(cell).to_contain_text(CHARACTER)
    cell.dblclick()
    panel = wait_for_inline_edit(page)
    expect(panel.locator("h2")).to_contain_text(CHARACTER)
    expect(page.locator("img.injected")).to_have_count(0)
    page.locator("#excel-edit a.close").click()
    expect(page.locator("#excel-edit.visible")).to_have_count(0)

    # character added to a plot
    sidebar(page, "Plots")
    page.get_by_role("link", name="New").click()
    frame = get_modal_iframe(page)
    frame.locator("#id_name").fill(PLOT)
    char_dual_pick(frame, "Zed", "Zed")
    expect(frame.locator("tr[id^=id_char_role_] th")).to_contain_text(CHARACTER)
    expect(frame.locator("img.injected")).to_have_count(0)
    save_modal(page, frame)

    # relationship and plot added to a character
    sidebar(page, "Characters")
    page.locator('[id="u1"]').locator(".fa-edit").click()
    frame = get_modal_iframe(page)
    frame.locator("#select2-new_rel_select-container").click()
    frame.get_by_role("searchbox").last.fill("Zed")
    frame.get_by_role("option", name="Zed").click()
    expect(frame.locator("#form_relationships h3")).to_contain_text(CHARACTER)
    frame.locator("#id_plots_tr .select2-selection").click()
    frame.locator("#id_plots_tr").get_by_role("searchbox").fill("Yarn")
    frame.get_by_role("option", name="Yarn").click()
    expect(frame.locator("tr[id^=id_pl_] th")).to_contain_text(PLOT)
    expect(frame.locator("img.injected")).to_have_count(0)
