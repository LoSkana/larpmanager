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
Test: Sections of the signup request and matchmaker forms.
With the Sections feature, every form has its own sections, reached from its form page (the old Sections
address leads to the registration ones); questions can only be placed in the sections of their own form,
a missing mandatory answer opens its section, and deleting a section removes its questions only.
With the feature off, saved sections are kept but not shown.
"""

import re
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import (
    _select2_search_and_pick,
    delete_modal,
    get_modal_iframe,
    go_to,
    login_orga,
    login_user,
    logout,
    save_modal,
    submit_confirm,
    submit_register,
)

pytestmark = pytest.mark.e2e

REGISTRATION_SECTION = "Registration only"
SECTION = "Logistics"
QUESTION = "dietary needs"
MATCHMAKER_SECTION = "Gear_list"
MATCHMAKER_QUESTION = "gear needs"


def test_registration_request_sections(pw_page: Any) -> None:
    page, live_server, _unused = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "/test/manage/features/reg_que_sections/on/")

    go_to(page, live_server, "/test/manage/features/matchmaker/on/")
    create_matchmaker_sections(page, live_server)
    check_matchmaker_missing_answer(page, live_server)

    enable_approval_process(page, live_server)
    create_registration_section(page, live_server)
    create_request_sections(page, live_server)
    create_sectioned_questions(page, live_server)

    logout(page)
    login_user(page, live_server)
    submit_request(page, live_server)

    logout(page)
    login_orga(page, live_server)
    delete_request_section(page, live_server)
    check_sections_hidden_without_feature(page, live_server)


def enable_approval_process(page: Any, live_server: Any) -> None:
    go_to(page, live_server, "/test/manage/config")
    page.locator("#main_form").get_by_role("link", name=re.compile(r"^Registrations")).click()
    page.locator("#id_registration_approval_process").check()
    submit_confirm(page)


def new_section(page: Any, name: str) -> None:
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_name").fill(name)
    save_modal(page, edit_iframe)
    expect(page.locator("tbody tr", has_text=name)).to_have_count(1)


def pick_section(edit_iframe: Any, section: str) -> None:
    edit_iframe.locator("#select2-id_section-container").click()
    _select2_search_and_pick(
        edit_iframe.locator(".select2-container--open .select2-search__field"), edit_iframe, section
    )


def create_matchmaker_sections(page: Any, live_server: Any) -> None:
    go_to(page, live_server, "/test/manage/sections/matchmaker/")
    new_section(page, MATCHMAKER_SECTION)

    go_to(page, live_server, "/test/manage/form/matchmaker/")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_typ").select_option("t")
    edit_iframe.locator("#id_name").fill(MATCHMAKER_QUESTION)
    edit_iframe.locator("#id_status").select_option("m")
    pick_section(edit_iframe, MATCHMAKER_SECTION)
    save_modal(page, edit_iframe)
    expect(page.locator("#registration_questions_gear_list tbody tr", has_text=MATCHMAKER_QUESTION)).to_have_count(1)


def check_matchmaker_missing_answer(page: Any, live_server: Any) -> None:
    go_to(page, live_server, "/test/register")
    submit_register(page)

    go_to(page, live_server, "/test/matchmaker/")
    expect(page.locator("a.section-link", has_text=re.compile(MATCHMAKER_SECTION, re.IGNORECASE))).to_have_count(1)

    # the empty mandatory answer blocks the save and opens its section
    question = page.get_by_role("textbox", name=MATCHMAKER_QUESTION)
    expect(question).to_be_hidden()
    page.locator("#matchmaker_go").click()
    expect(page.locator("#mandatory-summary")).to_contain_text(MATCHMAKER_QUESTION)
    expect(question).to_be_visible()

    question.fill("a lot of gear")
    page.locator("#matchmaker_go").click()
    expect(page.locator(".jq-toast-single")).to_contain_text("Answers saved")


def create_registration_section(page: Any, live_server: Any) -> None:
    # the old Sections address leads to the sections of the registration form
    go_to(page, live_server, "/test/manage/sections/")
    expect(page).to_have_url(re.compile(r"/test/manage/sections/registration/$"))
    new_section(page, REGISTRATION_SECTION)


def create_request_sections(page: Any, live_server: Any) -> None:
    # each form page links to its own sections
    go_to(page, live_server, "/test/manage/form/request/")
    page.locator(".orga-buttons").get_by_role("link", name="Sections").click()
    expect(page).to_have_url(re.compile(r"/test/manage/sections/request/$"))
    expect(page.locator("tbody tr", has_text=REGISTRATION_SECTION)).to_have_count(0)

    for section in ("About you", SECTION):
        new_section(page, section)

    # the sections page switches form like the form page, each list shows the sections of its form only
    page.locator("#one").get_by_role("link", name="Registration", exact=True).click()
    expect(page).to_have_url(re.compile(r"/test/manage/sections/registration/$"))
    expect(page.locator("tbody tr", has_text=REGISTRATION_SECTION)).to_have_count(1)
    expect(page.locator("tbody tr", has_text=SECTION)).to_have_count(0)


def create_sectioned_questions(page: Any, live_server: Any) -> None:
    go_to(page, live_server, "/test/manage/form/request/")

    # a request question is offered the request sections only
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#select2-id_section-container").click()
    expect(edit_iframe.locator(".select2-results__option", has_text=SECTION)).to_have_count(1)
    expect(edit_iframe.locator(".select2-results__option", has_text=REGISTRATION_SECTION)).to_have_count(0)
    expect(edit_iframe.locator(".select2-results__option", has_text=MATCHMAKER_SECTION)).to_have_count(0)
    edit_iframe.locator("#select2-id_section-container").press("Escape")
    edit_iframe.locator("#id_typ").select_option("t")
    edit_iframe.locator("#id_name").fill(QUESTION)
    edit_iframe.locator("#id_status").select_option("m")
    save_modal(page, edit_iframe)
    expect(page.locator("tbody tr", has_text=QUESTION)).to_have_count(1)

    for name, section in (("motivation", "About you"), ("arrival", SECTION)):
        page.get_by_role("link", name="New").click()
        edit_iframe = get_modal_iframe(page)
        edit_iframe.locator("#id_typ").select_option("t")
        edit_iframe.locator("#id_name").fill(name)
        edit_iframe.locator("#id_status").select_option("o")
        pick_section(edit_iframe, section)
        save_modal(page, edit_iframe)
        expect(page.locator("tbody tr", has_text=name)).to_have_count(1)

    # moving the last unsectioned question into a section refreshes the list in place, without duplicates
    go_to(page, live_server, "/test/manage/form/request/")
    page.get_by_role("row", name=re.compile(QUESTION)).locator("a[href*='/edit/']").first.click()
    edit_iframe = get_modal_iframe(page)
    pick_section(edit_iframe, SECTION)
    save_modal(page, edit_iframe)
    expect(page.locator("#registration_questions_logistics tbody tr", has_text=QUESTION)).to_have_count(1)
    expect(page.locator("tbody tr", has_text=QUESTION)).to_have_count(1)
    expect(page.locator("h1 a", has_text=SECTION)).to_have_count(1)


def submit_request(page: Any, live_server: Any) -> None:
    go_to(page, live_server, "/test/register/request/")
    expect(page.locator("a.section-link", has_text=re.compile(SECTION, re.IGNORECASE))).to_have_count(1)

    # the empty mandatory answer blocks the submit and opens its section
    question = page.get_by_role("textbox", name=QUESTION)
    expect(question).to_be_hidden()
    page.get_by_role("button", name="Confirm").click()
    expect(page.locator("#mandatory-summary")).to_contain_text(QUESTION)
    expect(question).to_be_visible()

    question.fill("vegetarian")
    page.locator("#id_confirm").check()
    page.get_by_role("button", name="Confirm").click()
    expect(page.locator(".jq-toast-single")).to_contain_text("Your signup request has been submitted")


def delete_request_section(page: Any, live_server: Any) -> None:
    # deleting a section removes its questions, only in its own form
    go_to(page, live_server, "/test/manage/sections/request/")
    row = page.locator("tbody tr", has_text="About you")
    delete_modal(page, row.locator("a:has(i.fa-trash)"), name="About you")
    expect(page.locator("tbody tr", has_text="About you")).to_have_count(0)

    go_to(page, live_server, "/test/manage/form/request/")
    expect(page.locator("tbody tr", has_text="motivation")).to_have_count(0)
    expect(page.locator("tbody tr", has_text=QUESTION)).to_have_count(1)

    go_to(page, live_server, "/test/manage/sections/registration/")
    expect(page.locator("tbody tr", has_text=REGISTRATION_SECTION)).to_have_count(1)
    go_to(page, live_server, "/test/manage/form/matchmaker/")
    expect(page.locator("tbody tr", has_text=MATCHMAKER_QUESTION)).to_have_count(1)


def check_sections_hidden_without_feature(page: Any, live_server: Any) -> None:
    # with the Sections feature off, the saved sections are kept but not shown
    go_to(page, live_server, "/test/manage/features/reg_que_sections/off/")

    go_to(page, live_server, "/test/manage/form/request/")
    expect(page.locator("tbody tr", has_text=QUESTION)).to_have_count(1)
    expect(page.locator("h1 a", has_text=SECTION)).to_have_count(0)
    expect(page.locator(".orga-buttons").get_by_role("link", name="Sections")).to_have_count(0)

    go_to(page, live_server, "/test/matchmaker/")
    expect(page.locator("a.section-link")).to_have_count(0)
    expect(page.get_by_role("textbox", name=MATCHMAKER_QUESTION)).to_be_visible()

    # turning the feature back on shows them again
    go_to(page, live_server, "/test/manage/features/reg_que_sections/on/")
    go_to(page, live_server, "/test/manage/form/request/")
    expect(page.locator("h1 a", has_text=SECTION)).to_have_count(1)
