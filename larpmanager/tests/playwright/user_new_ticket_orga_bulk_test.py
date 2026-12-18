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
Test: New player tickets and bulk operations.
Verifies new player ticket creation and availability, bulk operations for warehouse
(containers, tags), writing (factions, plots), quest builder, and experience points.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import fill_date, expect_normalized, get_modal_iframe, go_to, login_orga, submit_register, \
    submit_confirm, sidebar, save_modal, click_and_wait_question, _wait_select2_results, _wait_lm_ready

pytestmark = pytest.mark.e2e


def test_user_new_ticket(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    go_to(page, live_server, "test/manage/")

    new_ticket(live_server, page)


def test_orga_bulk_warehouse(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    bulk_warehouse(live_server, page)

    bulk_warehouse2(live_server, page)


def test_orga_bulk_writing(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    bulk_writing(live_server, page)

    bulk_questbuilder(live_server, page)

    bulk_exp(live_server, page)


def bulk_writing(live_server: Any, page: Any) -> None:
    # set feature
    go_to(page, live_server, "test/manage/")
    sidebar(page, "Features")
    page.get_by_role("checkbox", name="Characters").check()
    page.get_by_role("checkbox", name="Plots").check()
    page.get_by_role("checkbox", name="Factions").check()
    page.get_by_role("checkbox", name="Quests and Traits").check()
    page.get_by_role("checkbox", name="Experience points").check()
    submit_confirm(page)

    # add plot
    sidebar(page, "Plots")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").fill("plot")
    save_modal(page, edit_iframe)

    # add faction
    sidebar(page, "Factions")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("faz")
    save_modal(page, edit_iframe)

    # check base
    sidebar(page, "Characters")
    click_and_wait_question(page, "Faction")
    click_and_wait_question(page, "Plots")
    expect_normalized(page, page.locator("#one"), "Test Character Test Teaser Test Text")

    # set faction
    page.get_by_role("link", name="Bulk").click()
    page.get_by_role("cell", name="Test Teaser").click()
    submit_confirm(page)

    # check result
    click_and_wait_question(page, "Faction")
    expect_normalized(page, page.locator("#one"), "Test Character Test Teaser Test Text faz")

    # remove faction
    page.get_by_role("link", name="Bulk").click()
    page.get_by_role("cell", name="Test Teaser").click()
    page.locator("#operation").select_option("5")
    submit_confirm(page)

    # check result
    click_and_wait_question(page, "Faction")
    expect_normalized(page, page.locator("#one"), "Test Character Test Teaser Test Text")

    # add plot
    page.get_by_role("link", name="Bulk").click()
    page.get_by_role("cell", name="Test Teaser").click()
    page.locator("#operation").select_option("6")
    submit_confirm(page)

    # check result
    click_and_wait_question(page, "Plots")
    expect_normalized(page, page.locator("#one"), "Test Character Test Teaser Test Text plot")

    # remove plot
    page.get_by_role("link", name="Bulk").click()
    page.get_by_role("cell", name="Test Teaser").click()
    page.locator("#operation").select_option("7")
    submit_confirm(page)

    # check
    click_and_wait_question(page, "Plots")
    expect_normalized(page, page.locator("#one"), "Test Character Test Teaser Test Text")

    # set quest type
    sidebar(page, "Quest type")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("typ")
    save_modal(page, edit_iframe)


def bulk_questbuilder(live_server: Any, page: Any) -> None:
    # create quest
    sidebar(page, "Quest")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("q1")
    save_modal(page, edit_iframe)
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("q2")
    save_modal(page, edit_iframe)

    # create second quest type
    sidebar(page, "Quest type")
    _wait_lm_ready(page)
    expect_normalized(page, page.locator("#one"), "typ q1 q2")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").fill("t2")
    save_modal(page, edit_iframe)

    # test bulk set quest
    sidebar(page, "Quest")
    page.get_by_role("link", name="Bulk").click()
    page.locator('[id="u1"]').get_by_role("cell", name="typ").click()
    submit_confirm(page)
    expect_normalized(page, page.locator("#one"), "Q1 q1 t2 Q2 q2 typ")

    # create traits
    sidebar(page, "Traits")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("t1")
    save_modal(page, edit_iframe)

    # test bulk set quest
    page.reload()
    page.get_by_role("link", name="Bulk").click()
    page.locator(".writing_list td:nth-child(6)").click()
    page.locator("#objs_9").select_option("u2")
    submit_confirm(page)
    expect_normalized(page, page.locator("#one"), "T1 t1 Q2 q2")

    bulk_select_all(page)


def search_tables(page: Any, text: str) -> None:
    page.evaluate("text => Object.values(window.datatables).forEach(t => t.search(text).draw())", text)


def bulk_select_all(page: Any) -> None:
    sidebar(page, "Quest")
    expect_normalized(page, page.locator("#one"), "Q1 q1 t2 Q2 q2 typ")

    # deselect all clears the selection
    page.get_by_role("link", name="Bulk").click()
    page.locator("#bulk_select_all").click()
    expect(page.locator("tr.selected")).to_have_count(2)
    page.locator("#bulk_deselect_all").click()
    expect(page.locator("tr.selected")).to_have_count(0)

    # select all applies the operation to every row
    page.locator("#bulk_select_all").click()
    page.locator("#main_bulk .objs:not(.hide)").select_option(label="t2")
    submit_confirm(page)
    expect_normalized(page, page.locator("#one"), "Q1 q1 t2 Q2 q2 t2")

    # select all only picks the rows matching the search
    page.get_by_role("link", name="Bulk").click()
    search_tables(page, "q1")
    page.locator("#bulk_select_all").click()
    search_tables(page, "")
    expect(page.locator("tr.selected")).to_have_count(1)

    # rows selected but hidden by the search are not applied
    page.locator("#bulk_select_all").click()
    expect(page.locator("tr.selected")).to_have_count(2)
    search_tables(page, "q1")
    page.locator("#main_bulk .objs:not(.hide)").select_option(label="typ")
    submit_confirm(page)
    expect_normalized(page, page.locator("#one"), "Q1 q1 typ Q2 q2 t2")


def bulk_exp(live_server: Any, page: Any) -> None:
    # create ability type
    sidebar(page, "Ability type")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("t1")
    save_modal(page, edit_iframe)
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("2")
    save_modal(page, edit_iframe)

    # create ability
    sidebar(page, "Abilities")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("swor")
    edit_iframe.locator("#id_cost").click()
    edit_iframe.locator("#id_cost").fill("1")
    save_modal(page, edit_iframe)

    # test bulk set type
    page.reload()
    page.get_by_role("link", name="Bulk").click()
    page.locator(".writing td:nth-child(5)").click()
    submit_confirm(page)
    expect_normalized(page, page.locator("#one"), "swor 2 1")

    # test bulk change type
    page.reload()
    page.get_by_role("link", name="Bulk").click()
    page.locator(".writing td:nth-child(5)").click()
    page.locator("#objs_10").select_option("u1")
    submit_confirm(page)
    expect_normalized(page, page.locator("#one"), "swor t1 1")


def bulk_warehouse(live_server: Any, page: Any) -> None:
    # activate warehouse
    go_to(page, live_server, "manage/")
    sidebar(page, "Features")
    page.get_by_role("checkbox", name="Warehouse").check()
    submit_confirm(page)

    # add box
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("box")
    save_modal(page, edit_iframe)

    # add tag
    sidebar(page, "Tags")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("tag")
    save_modal(page, edit_iframe)

    # add items
    sidebar(page, "Items")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("item1")
    edit_iframe.locator("#select2-id_container-container").click()
    edit_iframe.get_by_role("searchbox").nth(1).fill("bo")
    _wait_select2_results(edit_iframe)
    edit_iframe.locator(".select2-results__option").first.click()
    save_modal(page, edit_iframe)

    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("item2")
    edit_iframe.locator("#select2-id_container-container").click()
    edit_iframe.get_by_role("searchbox").nth(1).fill("box")
    _wait_select2_results(edit_iframe)
    edit_iframe.locator(".select2-results__option").first.click()
    save_modal(page, edit_iframe)

    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("item3")
    edit_iframe.locator("#select2-id_container-container").click()
    edit_iframe.get_by_role("searchbox").nth(1).fill("box")
    _wait_select2_results(edit_iframe)
    edit_iframe.locator(".select2-results__option").first.click()
    save_modal(page, edit_iframe)

    # add second container
    sidebar(page, "Containers")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("box2")
    save_modal(page, edit_iframe)


def bulk_warehouse2(live_server: Any, page: Any) -> None:
    # bulk move to box
    sidebar(page, "Items")
    _wait_lm_ready(page)
    expect_normalized(page, page.locator("#one"), "item1 box")
    expect_normalized(page, page.locator("#one"), "item2 box")
    expect_normalized(page, page.locator("#one"), "item3 box")

    page.get_by_role("link", name="Bulk").click()
    page.locator('[id="u3"]').get_by_role("cell").nth(0).click()
    page.locator('[id="u1"]').get_by_role("cell").nth(0).click()
    page.locator("#objs_1").select_option("u2")
    submit_confirm(page)

    expect_normalized(page, page.locator("#one"), "item2 box")
    expect_normalized(page, page.locator("#one"), "item1 box2")
    expect_normalized(page, page.locator("#one"), "item3 box2")

    # bulk add tag
    page.get_by_role("link", name="Bulk").click()
    page.locator("#operation").select_option("2")
    page.locator('[id="u2"]').get_by_role("cell").nth(0).click()
    page.locator('[id="u1"]').get_by_role("cell").nth(0).click()
    submit_confirm(page)

    expect_normalized(page, page.locator("#one"), "item3 box2")
    expect_normalized(page, page.locator("#one"), "item2 box tag")
    expect_normalized(page, page.locator("#one"), "item1 box2 tag")

    # bulk remove tag
    page.get_by_role("link", name="Bulk").click()
    page.locator('[id="u2"]').get_by_role("cell").nth(0).click()
    page.locator("#operation").select_option("3")
    submit_confirm(page)

    expect_normalized(page, page.locator("#one"), "item3 box2")
    expect_normalized(page, page.locator("#one"), "item2 box")
    expect_normalized(page, page.locator("#one"), "item1 box2 tag")

    # check link when bulk active
    page.get_by_role("link", name="Bulk").click()
    page.locator('[id="u1"]').get_by_role("link", name="box2").click()
    _wait_lm_ready(page)
    expect_normalized(page, page.locator("body"), "Warehouse items - Organization")

    # check link when bulk not active
    page.get_by_role("link", name="Bulk").click()
    page.locator('[id="u1"]').get_by_role("link", name="box2").click()
    expect(page.locator("#id_name")).to_have_value("box2")


def new_ticket(live_server: Any, page: Any) -> None:
    # add feature for ticket for new players
    sidebar(page, "Features")
    page.get_by_role("checkbox", name="New player").check()
    submit_confirm(page)

    # add ticket
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_tier").select_option("y")
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("new")
    save_modal(page, edit_iframe)

    # sign up with the new ticket
    go_to(page, live_server, "test")
    page.get_by_role("link", name="Register").click()
    expect(page.locator("#id_ticket")).to_match_aria_snapshot('- radio "Standard"\n- text: Standard\n- radio "new"\n- text: new')
    page.locator('label[for="id_ticket_1"]').click()  # select "new" ticket
    submit_register(page)

    # create new event
    go_to(page, live_server, "manage/")
    sidebar(page, "Events")
    page.get_by_role("link", name="New event").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_form1-name").click()
    edit_iframe.locator("#id_form1-name").fill("Electric Boogaloo")
    # don't set slug, let it be auto filled
    edit_iframe.locator('label[for="id_form2-development_1"]').click()
    edit_iframe.locator('label[for="id_form2-registration_status_1"]').click()
    fill_date(edit_iframe, "#id_form2-start", "2045-06-11")
    fill_date(edit_iframe, "#id_form2-end", "2045-06-13")
    save_modal(page, edit_iframe)

    # add feature also to this
    sidebar(page, "Features")
    page.get_by_role("checkbox", name="New player").check()
    submit_confirm(page)

    # add new ticket
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_tier").select_option("y")
    edit_iframe.locator("#id_name").click()
    edit_iframe.locator("#id_name").fill("new")
    save_modal(page, edit_iframe)

    # check new ticket is not available
    go_to(page, live_server, "electricboogaloo/1/")
    page.get_by_role("link", name="Register").click()
    expect(page.locator("#id_ticket")).to_match_aria_snapshot('- radio "Standard"\n- text: Standard')
