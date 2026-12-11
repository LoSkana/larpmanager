"""
Test: Custom texts and translations on the login and account sign up pages.
Verifies that the organization "Login page" and "Account sign up page" texts are shown above their
forms, and that the login page title can be changed with a custom translation.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import fill_tinymce, get_modal_iframe, go_to, login_orga, logout, save_modal

pytestmark = pytest.mark.e2e

LOGIN_TEXT = "Welcome back, adventurer"
SIGNUP_TEXT = "Create your account to join our events"
LOGIN_TITLE = "Enter the realm"


def test_login_signup_text(pw_page: Any) -> None:
    page, live_server, _unused = pw_page

    login_orga(page, live_server)

    add_text(live_server, page, "lo", LOGIN_TEXT)
    add_text(live_server, page, "ac", SIGNUP_TEXT)

    go_to(page, live_server, "/manage/features/translation/on")
    go_to(page, live_server, "/manage/translations")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_language").select_option("en")
    edit_iframe.locator("#id_msgid").fill("Login")
    edit_iframe.locator("#id_msgstr").fill(LOGIN_TITLE)
    save_modal(page, edit_iframe)

    logout(page)

    # login page shows its own text, and the translated title
    go_to(page, live_server, "/login")
    expect(page.locator("#page-wrapper")).to_contain_text(LOGIN_TEXT)
    expect(page.locator("#page-wrapper")).not_to_contain_text(SIGNUP_TEXT)
    expect(page.locator("#banner")).to_contain_text(LOGIN_TITLE)

    # account sign up page shows its own text
    go_to(page, live_server, "/register")
    expect(page.locator("#page-wrapper")).to_contain_text(SIGNUP_TEXT)
    expect(page.locator("#page-wrapper")).not_to_contain_text(LOGIN_TEXT)


def add_text(live_server: Any, page: Any, typ: str, text: str) -> None:
    """Create an organization text of the given type."""
    go_to(page, live_server, "/manage/texts")
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    fill_tinymce(edit_iframe, "id_text", text, show=False)
    edit_iframe.locator("#id_typ").select_option(typ)
    save_modal(page, edit_iframe)
