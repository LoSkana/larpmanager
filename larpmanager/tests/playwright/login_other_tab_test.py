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

"""Test: a page left open keeps saving after a login made in another tab.

While the user is logged out nothing is reported as saved. The new login replaces the
CSRF token the page was opened with, so background saves, form submissions and queued
check-ins have to use the current one.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import go_to, login_orga, login_user, logout, submit_register

pytestmark = pytest.mark.e2e

LOGIN_NEEDED = "log in again"


def _csrf_cookie(page: Any) -> str:
    """Return the current CSRF cookie of the browser."""
    return next(cookie["value"] for cookie in page.context.cookies() if cookie["name"] == "csrftoken")


def _come_back(page: Any) -> None:
    """Tell the page that the user came back to its tab, as headless tabs never lose the focus."""
    page.evaluate("window.dispatchEvent(new Event('focus'))")


def _in_other_tab(page: Any, live_server: Any, action: Any) -> None:
    """Run an action on another tab of the same browser."""
    other_tab = page.context.new_page()
    go_to(other_tab, live_server, "/")
    action(other_tab)
    other_tab.close()


def _auto_save(page: Any) -> Any:
    """Trigger the auto-save with the keyboard shortcut, and return the first answer."""
    with page.expect_response(lambda response: response.request.method == "POST") as response_info:
        page.keyboard.press("Control+s")
    return response_info.value


def test_login_in_other_tab(pw_page: Any) -> None:
    page, live_server, _unused = pw_page

    login_user(page, live_server)
    go_to(page, live_server, "/test/register/")
    submit_register(page)

    profile_auto_save(page, live_server)
    checkin_queue(page, live_server)
    other_account_refused(page, live_server)


def profile_auto_save(page: Any, live_server: Any) -> None:
    """The profile is saved in background only while logged in, and only if edited."""
    go_to(page, live_server, "/profile")
    old_token = _csrf_cookie(page)

    # coming back to the tab is not an edit: nothing to save
    posts = []
    page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
    _come_back(page)
    page.keyboard.press("Control+s")
    page.wait_for_timeout(500)
    assert not posts

    # logged out: the answer is the login page, that is not a successful save
    _in_other_tab(page, live_server, logout)
    page.locator("#id_name").fill("written while logged out")
    _auto_save(page)
    expect(page.locator(".jq-toast-wrap")).to_contain_text(LOGIN_NEEDED)

    # logged in again: the same data is sent, with the new token
    # (by the timer, or by the shortcut if it has not run yet)
    with page.expect_response(lambda response: response.request.method == "POST" and response.ok):
        _in_other_tab(page, live_server, lambda tab: login_user(tab, live_server))
        page.keyboard.press("Control+s")
    assert _csrf_cookie(page) != old_token
    expect(page.locator(".jq-toast-single", has_text=LOGIN_NEEDED)).to_have_count(0)

    # form submission, starting from the token of the page as it was opened
    page.evaluate(
        "token => document.querySelectorAll('input[name=csrfmiddlewaretoken]').forEach(el => { el.value = token; })",
        old_token,
    )
    page.locator("#main_form input[type=checkbox][required]").check()
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.request.is_navigation_request()
    ) as response_info:
        page.locator("#form_submit").click()
    assert response_info.value.status == 302
    go_to(page, live_server, "/profile")
    expect(page.locator("#id_name")).to_have_value("written while logged out")


def checkin_queue(page: Any, live_server: Any) -> None:
    """A check-in made while logged out is queued with a warning, and sent when coming back after the login."""
    go_to(page, live_server, "/")
    logout(page)
    login_orga(page, live_server)
    go_to(page, live_server, "/test/manage/features/checkin/on")
    go_to(page, live_server, "/test/manage/checkin/")

    _in_other_tab(page, live_server, logout)
    row = page.locator("#checkin_table tbody tr")
    row.locator(".checkin-signin-btn").click()
    page.locator("#checkin_signin_confirm").click()
    queue_count = page.locator("#checkin_queue_count")
    expect(queue_count).to_contain_text("1")
    expect(queue_count).to_contain_text("Log in again")

    _in_other_tab(page, live_server, lambda tab: login_orga(tab, live_server))
    _come_back(page)
    expect(queue_count).to_have_text("")

    # recorded by the server, not only on this page
    page.reload()
    expect(row.locator(".checkin-present")).to_have_text("Yes")


def other_account_refused(page: Any, live_server: Any) -> None:
    """A page opened with an account never saves its data into the one logged in from another tab."""
    go_to(page, live_server, "/profile")
    organizer_name = page.locator("#id_name").input_value()
    logout(page)
    login_user(page, live_server)
    go_to(page, live_server, "/profile")

    def change_account(tab: Any) -> None:
        logout(tab)
        login_orga(tab, live_server)

    _in_other_tab(page, live_server, change_account)
    _come_back(page)

    page.locator("#id_name").fill("data of the user")
    assert _auto_save(page).status == 409
    expect(page.locator(".jq-toast-wrap")).to_contain_text("another account")

    page.locator(".close-jq-toast-single").first.click()
    share = page.locator("#main_form input[type=checkbox][required]")
    if share.count():
        share.check()
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.request.is_navigation_request()
    ) as response_info:
        page.locator("#form_submit").click()
    assert response_info.value.status == 409
    expect(page.locator("body")).to_contain_text("nothing was saved")

    go_to(page, live_server, "/profile")
    expect(page.locator("#id_name")).to_have_value(organizer_name)
    expect(page.locator(".auto-save-draft-banner")).to_have_count(0)
