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
Test: Sections in the signup request form.
With the Sections feature and the "Sections in signup request" setting, request questions are
grouped by section, and a missing mandatory answer opens its section. Without the setting,
sections are ignored.
"""

import re
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import (
    _select2_search_and_pick,
    get_modal_iframe,
    go_to,
    login_orga,
    login_user,
    logout,
    save_modal,
    submit_confirm,
)

pytestmark = pytest.mark.e2e

SECTION = "Logistics"
QUESTION = "dietary needs"


def test_registration_request_sections(pw_page: Any) -> None:
    page, live_server, _unused = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "/test/manage/features/reg_que_sections/on/")
    set_request_sections(page, live_server, enabled=True)
    create_sectioned_question(page, live_server)

    logout(page)
    login_user(page, live_server)
    submit_request(page, live_server)

    logout(page)
    login_orga(page, live_server)
    set_request_sections(page, live_server, enabled=False)
    check_sections_ignored(page, live_server)


def set_request_sections(page: Any, live_server: Any, *, enabled: bool) -> None:
    go_to(page, live_server, "/test/manage/config")
    page.locator("#main_form").get_by_role("link", name=re.compile(r"^Registrations")).click()
    page.locator("#id_registration_approval_process").check()
    page.locator("#id_registration_reg_que_request_sections").set_checked(enabled)
    submit_confirm(page)


def pick_section(edit_iframe: Any, section: str) -> None:
    edit_iframe.locator("#select2-id_section-container").click()
    _select2_search_and_pick(
        edit_iframe.locator(".select2-container--open .select2-search__field"), edit_iframe, section
    )


def create_sectioned_question(page: Any, live_server: Any) -> None:
    go_to(page, live_server, "/test/manage/sections/")
    for section in ("About you", SECTION):
        page.get_by_role("link", name="New").click()
        edit_iframe = get_modal_iframe(page)
        edit_iframe.locator("#id_name").fill(section)
        save_modal(page, edit_iframe)
        expect(page.locator("tbody tr", has_text=section)).to_have_count(1)

    go_to(page, live_server, "/test/manage/form/request/")
    for name, status, section in ((QUESTION, "m", None), ("motivation", "o", "About you"), ("arrival", "o", SECTION)):
        page.get_by_role("link", name="New").click()
        edit_iframe = get_modal_iframe(page)
        edit_iframe.locator("#id_typ").select_option("t")
        edit_iframe.locator("#id_name").fill(name)
        edit_iframe.locator("#id_status").select_option(status)
        if section:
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


def check_sections_ignored(page: Any, live_server: Any) -> None:
    go_to(page, live_server, "/test/manage/form/request/")
    expect(page.locator("h1 a", has_text=SECTION)).to_have_count(0)
    page.get_by_role("row", name=re.compile(QUESTION)).locator("a[href*='/edit/']").first.click()
    edit_iframe = get_modal_iframe(page)
    expect(edit_iframe.locator("#id_name")).to_have_value(QUESTION)
    expect(edit_iframe.locator("#id_section")).to_have_count(0)
