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
Test: Signup requests of several events handled by one of them.
Two events point to a third one with the "Signup requests handled by" config, so
their players send the signup request there. Approving a request assigns the
player to one or more of the events, and only to them.
"""

import re
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import (
    SHORT_TIMEOUT,
    _wait_lm_ready,
    click_option,
    confirm_modal,
    fill_date,
    fill_slug,
    get_modal_iframe,
    go_to,
    login,
    login_orga,
    logout,
    save_modal,
    submit,
    submit_confirm,
    test_user,
)

pytestmark = pytest.mark.e2e

# Names of the events by slug: the one taking the requests, and the ones pointing to it
OWNER = "test"
POINTING = ("north", "south")
EVENT_NAMES = {"test": "Test Larp", "north": "North Larp", "south": "South Larp"}

# Players by email: their name, the event they register from, and the events they get assigned to
OWNER_PLAYER = test_user
OTHER_PLAYER = "player@test.it"
NEW_PLAYER = "newcomer@test.it"
NEW_PLAYER_PASSWORD = "banana1234!"
PLAYER_NAMES = {OWNER_PLAYER: "User Test", OTHER_PLAYER: "Orga Test", NEW_PLAYER: "New Comer"}
REGISTER_FROM = {OWNER_PLAYER: "test", OTHER_PLAYER: "north", NEW_PLAYER: "south"}
ASSIGNED_TO = {OWNER_PLAYER: ["test"], OTHER_PLAYER: ["south"], NEW_PLAYER: ["north", "south"]}


def test_shared_signup_requests(pw_page: Any) -> None:
    page, live_server, _unused = pw_page

    login_orga(page, live_server)

    link_events(page, live_server)

    logout(page)

    submit_requests(page, live_server)

    login_orga(page, live_server)

    check_pointing_events(page, live_server)

    confirm_without_events(page, live_server)

    assign_requests(page, live_server)

    logout(page)

    complete_registrations(page, live_server)

    reopen_owner_event(page, live_server)

    login_orga(page, live_server)

    check_registrations(page, live_server)


def link_events(page: Any, live_server: Any) -> None:
    enable_approval_process(page, live_server, OWNER)

    for slug in POINTING:
        create_event(page, live_server, slug)
        enable_approval_process(page, live_server, slug)
        point_to_owner(page, live_server, slug)


def create_event(page: Any, live_server: Any, slug: str) -> None:
    go_to(page, live_server, "/manage/events")
    page.get_by_role("link", name="New event").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_form1-name").fill(EVENT_NAMES[slug])
    edit_iframe.locator("#id_form1-name").press("Tab")
    fill_slug(edit_iframe, slug)
    # visible, with open registrations
    edit_iframe.locator('label[for="id_form2-development_1"]').click()
    edit_iframe.locator('label[for="id_form2-registration_status_1"]').click()
    fill_date(edit_iframe, "#id_form2-start", "2055-06-11")
    fill_date(edit_iframe, "#id_form2-end", "2055-06-13")
    save_modal(page, edit_iframe)


def open_registrations_config(page: Any, live_server: Any, slug: str) -> None:
    go_to(page, live_server, f"/{slug}/manage/config")
    page.locator("#main_form").get_by_role("link", name=re.compile(r"^Registrations")).click()
    expect(page.locator("#id_registration_approval_process")).to_be_visible()


def enable_approval_process(page: Any, live_server: Any, slug: str) -> None:
    open_registrations_config(page, live_server, slug)
    # the event handling the requests can be chosen only after enabling them
    expect(page.locator("#id_signup_requests_owner")).to_have_count(0)
    page.locator("#id_registration_approval_process").check()
    submit_confirm(page)


def point_to_owner(page: Any, live_server: Any, slug: str) -> None:
    open_registrations_config(page, live_server, slug)
    page.locator("#id_signup_requests_owner").select_option(label=EVENT_NAMES[OWNER])
    submit_confirm(page)


def submit_requests(page: Any, live_server: Any) -> None:
    for email, slug in REGISTER_FROM.items():
        if email == NEW_PLAYER:
            sign_up(page, live_server)
        else:
            login(page, live_server, email)

        submit_request(page, live_server, slug)

        logout(page)


def sign_up(page: Any, live_server: Any) -> None:
    name, surname = PLAYER_NAMES[NEW_PLAYER].split()
    go_to(page, live_server, "/register")
    page.locator("#id_email").fill(NEW_PLAYER)
    page.locator("#id_password1").fill(NEW_PLAYER_PASSWORD)
    page.locator("#id_password2").fill(NEW_PLAYER_PASSWORD)
    page.locator("#id_name").fill(name)
    page.locator("#id_surname").fill(surname)
    page.locator("#id_share").check()
    submit(page)


def login_player(page: Any, live_server: Any, email: str) -> None:
    if email != NEW_PLAYER:
        login(page, live_server, email)
        return

    # the password of the other test users is too short to sign up with
    go_to(page, live_server, "/login")
    page.locator("#id_username").fill(email)
    page.locator("#id_password").fill(NEW_PLAYER_PASSWORD)
    submit_confirm(page)
    expect(page.locator("#banner")).not_to_contain_text("Login")


def submit_request(page: Any, live_server: Any, slug: str) -> None:
    # Whatever the event, the request form is the one of the owner
    go_to(page, live_server, f"/{slug}/register/")
    expect(page).to_have_url(f"{live_server}/{OWNER}/register/request/")
    expect(page.locator(".form_container")).to_contain_text(f"This signup request covers {EVENT_NAMES[OWNER]}, ")

    page.locator("#id_confirm").check()
    page.get_by_role("button", name="Confirm").click()

    expect(page.locator(".jq-toast-single")).to_contain_text("Your signup request has been submitted")


def check_pointing_events(page: Any, live_server: Any) -> None:
    note = f"Signup requests for this event are handled by {EVENT_NAMES[OWNER]}"

    for slug in POINTING:
        go_to(page, live_server, f"/{slug}/manage/form/request/")
        expect(page.locator("#one")).to_contain_text(note)

        go_to(page, live_server, f"/{slug}/manage/registrations/requests/")
        expect(page.locator("#one")).to_contain_text(note)
        expect(page.locator("#one")).to_contain_text("No pending signup requests")

    # The owner is told whose requests it handles
    pointing_names = ", ".join(EVENT_NAMES[slug] for slug in POINTING)
    for path in ("form/request", "registrations/requests"):
        go_to(page, live_server, f"/{OWNER}/manage/{path}/")
        expect(page.locator("#one")).to_contain_text(f"This event also handles the signup requests of {pointing_names}")


def request_row(page: Any, email: str) -> Any:
    return page.locator("#registration_requests tbody tr").filter(has_text=email)


def open_approve_popup(page: Any, live_server: Any, email: str) -> Any:
    go_to(page, live_server, f"/{OWNER}/manage/registrations/requests/")
    request_row(page, email).get_by_role("link", name="Approve").click()
    return get_modal_iframe(page)


def confirm_without_events(page: Any, live_server: Any) -> None:
    frame = open_approve_popup(page, live_server, OWNER_PLAYER)

    expect(frame.get_by_role("checkbox")).to_have_count(len(EVENT_NAMES))
    for name in EVENT_NAMES.values():
        expect(frame.get_by_role("checkbox", name=name)).not_to_be_checked()

    frame.get_by_role("button", name="Confirm").click()
    expect(frame.locator(".errorlist")).to_contain_text("Select at least one event")

    # Nothing is approved
    go_to(page, live_server, f"/{OWNER}/manage/registrations/requests/")
    for email in REGISTER_FROM:
        expect(request_row(page, email)).to_have_count(1)


def assign_requests(page: Any, live_server: Any) -> None:
    for email, slugs in ASSIGNED_TO.items():
        frame = open_approve_popup(page, live_server, email)
        for slug in slugs:
            click_option(frame.get_by_role("checkbox", name=EVENT_NAMES[slug]))
        confirm_modal(page)

    go_to(page, live_server, f"/{OWNER}/manage/registrations/requests/")
    expect(page.locator("body")).to_contain_text("No pending signup requests")


def complete_registrations(page: Any, live_server: Any) -> None:
    for email, slugs in ASSIGNED_TO.items():
        login_player(page, live_server, email)

        for slug in slugs:
            complete_registration(page, live_server, slug)

        logout(page)


def complete_registration(page: Any, live_server: Any, slug: str) -> None:
    register_url = f"{live_server}/{slug}/register/"
    go_to(page, live_server, f"/{slug}/register/")
    expect(page).to_have_url(register_url)

    # With a single, free-priced ticket the summary auto-submits instead of showing
    page.get_by_role("button", name="Continue").click()
    page.wait_for_url(lambda url: url != register_url, timeout=SHORT_TIMEOUT)
    _wait_lm_ready(page)


def reopen_owner_event(page: Any, live_server: Any) -> None:
    # The player assigned only to another event is sent there
    slug = ASSIGNED_TO[OTHER_PLAYER][0]
    login_player(page, live_server, OTHER_PLAYER)

    go_to(page, live_server, f"/{OWNER}/register/")
    expect(page).to_have_url(f"{live_server}/{slug}/register/")
    expect(page.locator(".jq-toast-single")).to_contain_text(
        f"You already have a registration for {EVENT_NAMES[slug]}. "
        f"To join {EVENT_NAMES[OWNER]} as well, contact the organizers."
    )

    logout(page)


def check_registrations(page: Any, live_server: Any) -> None:
    # Each player has a ticket in all the events they were assigned to, and no registration in the others
    for slug in EVENT_NAMES:
        go_to(page, live_server, f"/{slug}/manage/registrations/")
        rows = page.locator(".registration_list tbody tr")

        assigned = [email for email, slugs in ASSIGNED_TO.items() if slug in slugs]
        expect(rows).to_have_count(len(assigned))

        for email, name in PLAYER_NAMES.items():
            player_row = rows.filter(has_text=name)
            if email in assigned:
                expect(player_row).to_contain_text("Standard")
            else:
                expect(player_row).to_have_count(0)

    go_to(page, live_server, f"/{OWNER}/manage/registrations/requests/")
    expect(page.locator("body")).to_contain_text("No pending signup requests")
