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

"""Test: Experience points ability tree.
Verifies the organizer tree of abilities and prerequisites, and the participant tree with owned,
available, reachable and locked abilities, buying an ability from it.
"""

import re
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import (
    _select2_search_and_pick,
    _wait_lm_ready,
    get_modal_iframe,
    go_to,
    login_orga,
    save_modal,
    submit_confirm,
    submit_register,
)

pytestmark = pytest.mark.e2e


def test_exp_ability_tree(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    setup(live_server, page)

    abilities(live_server, page)

    orga_tree(live_server, page)

    assign_character(live_server, page)

    player_tree(live_server, page)


def setup(live_server: Any, page: Any) -> None:
    go_to(page, live_server, "/test/manage/features/character/on")
    go_to(page, live_server, "/test/manage/features/experience/on")

    go_to(page, live_server, "/test/manage/config/")
    page.locator("#main_form").get_by_role("link", name=re.compile(r"^Experience points")).click()
    page.locator("#id_exp_start").fill("6")
    page.locator("#id_exp_user").check()
    page.locator("#id_exp_tree").check()
    submit_confirm(page)


def new_ability(page: Any, name: str, cost: int, prerequisite: str = "") -> None:
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#select2-id_typ-container").click()
    _select2_search_and_pick(edit_iframe.locator(".select2-container--open .select2-search__field"), edit_iframe, "base")
    edit_iframe.locator("#id_name").fill(name)
    edit_iframe.locator("#id_cost").fill(str(cost))
    if prerequisite:
        row = edit_iframe.get_by_role("row", name="Pre-requisites")
        _select2_search_and_pick(row.get_by_role("searchbox"), edit_iframe, prerequisite)
    save_modal(page, edit_iframe)


def abilities(live_server: Any, page: Any) -> None:
    go_to(page, live_server, "/test/manage/experience/ability_types/")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").fill("base ability")
    save_modal(page, edit_iframe)

    go_to(page, live_server, "/test/manage/experience/abilities/")
    new_ability(page, "basics", 1)
    new_ability(page, "advanced", 2, "basics")
    new_ability(page, "master", 3, "advanced")
    new_ability(page, "grandmaster", 20, "master")
    new_ability(page, "loner", 1)


def node(page: Any, name: str) -> Any:
    return page.locator(".ability-tree-node", has=page.locator(".ability-tree-node-name", has_text=re.compile(rf"^\s*{name}\s*$")))


def orga_tree(live_server: Any, page: Any) -> None:
    go_to(page, live_server, "/test/manage/experience/abilities/")
    page.get_by_role("link", name="Ability tree").click()
    _wait_lm_ready(page)

    canvas = page.locator("#ability_tree_canvas")
    for name in ("basics", "advanced", "master", "grandmaster"):
        expect(canvas.locator(".ability-tree-node", has_text=name).first).to_be_visible()
    expect(page.locator("#ability_tree_standalone_grid")).to_contain_text("loner")
    expect(page.locator("#ability_tree_svg .ability-tree-edge")).to_have_count(3)

    node(page, "advanced").click()
    panel = page.locator("#ability_tree_panel")
    expect(panel).to_contain_text("Prerequisites: basics")
    expect(panel).to_contain_text("Unlocks: master")
    expect(panel.get_by_role("link", name="Edit")).to_be_visible()


def assign_character(live_server: Any, page: Any) -> None:
    go_to(page, live_server, "/")
    page.get_by_role("link", name="Registrations are open!").click()
    submit_register(page)

    go_to(page, live_server, "/test/manage/registrations/")
    page.locator(".fa-edit").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.get_by_role("searchbox").fill("te")
    edit_iframe.get_by_role("option", name="Test Character").click()
    save_modal(page, edit_iframe)


def player_tree(live_server: Any, page: Any) -> None:
    go_to(page, live_server, "/test/character/u1/abilities/")
    _wait_lm_ready(page)
    expect(page.locator("#ability_view_cards")).to_be_visible()
    expect(page.locator("#ability_view_tree")).to_be_hidden()
    page.get_by_role("button", name="Tree").click()
    expect(page.locator("#ability_view_cards")).to_be_hidden()

    expect(node(page, "basics")).to_have_class(re.compile(r"state-available"))
    expect(node(page, "advanced")).to_have_class(re.compile(r"state-reachable"))
    expect(node(page, "master")).to_have_class(re.compile(r"state-reachable"))
    expect(node(page, "grandmaster")).to_have_class(re.compile(r"state-locked"))
    expect(node(page, "loner")).to_have_class(re.compile(r"state-available"))

    # The panel lists the prerequisites to buy and the total cost of the path
    node(page, "master").click()
    panel = page.locator("#ability_tree_panel")
    expect(panel).to_contain_text("Reachable")
    expect(panel).to_contain_text("Total cost with prerequisites: 6 XP")
    expect(panel).to_contain_text("Prerequisites to buy first: advanced, basics")
    expect(panel.get_by_role("button", name="Buy")).to_have_count(0)

    node(page, "grandmaster").click()
    expect(panel).to_contain_text("Not enough experience points")

    # Buying from the tree reloads the page still showing the tree
    node(page, "basics").click()
    panel.get_by_role("button", name="Buy").click()
    _wait_lm_ready(page)
    expect(page.locator("#ability_view_tree")).to_be_visible()
    expect(node(page, "basics")).to_have_class(re.compile(r"state-owned"))
    expect(node(page, "advanced")).to_have_class(re.compile(r"state-available"))
    expect(node(page, "loner")).to_have_class(re.compile(r"state-available"))

    # The cards list only the abilities that can be bought now
    page.get_by_role("button", name="Cards").click()
    grid = page.locator(".ability-cards-grid")
    expect(grid).to_contain_text("advanced")
    expect(grid).to_contain_text("loner")
    expect(grid).not_to_contain_text("master")
