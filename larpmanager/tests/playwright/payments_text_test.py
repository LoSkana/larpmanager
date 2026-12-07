"""
Test: Custom Payments texts for organization and event.
Verifies that the organization "Payments" text is shown on the user payments pages, and that an
event "Payments" text replaces it on the event payment pages.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.tests.utils import (
    fill_tinymce,
    get_modal_iframe,
    go_to,
    login_orga,
    save_modal,
    submit_confirm,
    submit_register,
)

pytestmark = pytest.mark.e2e

ORGA_TEXT = "Alternate payment plans available"
EVENT_TEXT = "Payment window closes one month before the event"


def test_payments_text(pw_page: Any) -> None:
    page, live_server, _unused = pw_page

    login_orga(page, live_server)

    setup_payment(live_server, page)

    go_to(page, live_server, "/accounting")
    expect(page.locator("#page-wrapper")).not_to_contain_text(ORGA_TEXT)

    add_text(live_server, page, "/manage/texts", ORGA_TEXT)

    # organization text shown on organization and event payment pages
    go_to(page, live_server, "/accounting")
    expect(page.locator("#page-wrapper")).to_contain_text(ORGA_TEXT)
    go_to(page, live_server, "/test/payments/")
    expect(page.locator("#page-wrapper")).to_contain_text(ORGA_TEXT)

    add_text(live_server, page, "/test/manage/texts", EVENT_TEXT)

    # event text replaces the organization one on the event payment pages
    go_to(page, live_server, "/test/payments/")
    expect(page.locator("#page-wrapper")).to_contain_text(EVENT_TEXT)
    expect(page.locator("#page-wrapper")).not_to_contain_text(ORGA_TEXT)

    # organization payments page keeps the organization text
    go_to(page, live_server, "/accounting")
    expect(page.locator("#page-wrapper")).to_contain_text(ORGA_TEXT)
    expect(page.locator("#page-wrapper")).not_to_contain_text(EVENT_TEXT)

    # event text shown on the payment method selection page
    page.get_by_role("link", name="You must pay").click()
    expect(page.locator("#page-wrapper")).to_contain_text(EVENT_TEXT)
    expect(page.locator("#page-wrapper")).not_to_contain_text(ORGA_TEXT)


def setup_payment(live_server: Any, page: Any) -> None:
    """Activate payments with wire method, set a ticket price and register."""
    go_to(page, live_server, "/manage/features/payment/on")

    go_to(page, live_server, "/manage/methods")
    page.get_by_role("checkbox", name="Wire").check()
    page.locator("#id_wire_descr").fill("test wire")
    page.locator("#id_wire_fee").fill("0")
    page.locator("#id_wire_payee").fill("test beneficiary")
    page.locator("#id_wire_iban").fill("test iban")
    page.locator("#id_wire_bic").fill("test bic")
    submit_confirm(page)

    go_to(page, live_server, "/test/manage/tickets")
    page.locator(".fa-edit").click()
    edit_iframe = get_modal_iframe(page)
    edit_iframe.locator("#id_price").fill("100.00")
    save_modal(page, edit_iframe)

    go_to(page, live_server, "/test/register")
    submit_register(page)


def add_text(live_server: Any, page: Any, path: str, text: str) -> None:
    """Create a Payments text from the given texts page."""
    go_to(page, live_server, path)
    page.get_by_role("link", name="New").click()
    edit_iframe = get_modal_iframe(page)
    fill_tinymce(edit_iframe, "id_text", text, show=False)
    edit_iframe.locator("#id_typ").select_option("pa")
    save_modal(page, edit_iframe)
