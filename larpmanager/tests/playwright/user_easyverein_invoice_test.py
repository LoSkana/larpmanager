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

"""Test: Registration invoiced in EasyVerein.
Verifies that a registration gets an EasyVerein invoice once the profile is filled in, that the payment page shows it
with the payment instructions, and that the amounts reconciled in EasyVerein are booked.
"""

import re
from typing import Any
from unittest.mock import patch

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from larpmanager.models.registration import Registration, RegistrationTicket
from larpmanager.tests.unit.test_easyverein_invoice import FakeEasyverein
from larpmanager.tests.utils import expect_normalized, go_to, login_orga, submit, submit_confirm, submit_register
from larpmanager.utils.services.easyverein.client import EasyvereinClient
from larpmanager.utils.services.easyverein.invoice import sync_easyverein_payments, sync_registration_invoice

pytestmark = pytest.mark.e2e


def test_user_easyverein_invoice(pw_page: Any) -> None:
    page, live_server, _ = pw_page
    fake = FakeEasyverein()

    with (
        patch.object(EasyvereinClient, "post", autospec=True, side_effect=fake.post),
        patch.object(EasyvereinClient, "get", autospec=True, side_effect=fake.get),
        patch.object(EasyvereinClient, "get_all", autospec=True, side_effect=fake.get_all),
        patch.object(EasyvereinClient, "patch", autospec=True, side_effect=fake.patch),
    ):
        login_orga(page, live_server)

        go_to(page, live_server, "/manage/features/payment/on")
        RegistrationTicket.objects.filter(event__slug="test").update(price=100)
        go_to(page, live_server, "/manage/features/easyverein/on")

        go_to(page, live_server, "/manage/config")
        page.locator("#main_form").get_by_role("link", name=re.compile(r"^EasyVerein")).click()
        page.locator("#id_easyverein_api_token").fill("token")
        page.locator("#id_easyverein_invoices").check()
        page.locator("#id_easyverein_invoice_prefix").fill("IDM-")
        # Rich text field: set the editor content (or the plain textarea when the editor is not loaded)
        page.locator("#id_easyverein_payment_info").evaluate(
            """(el, html) => {
                el.value = html;
                const editor = window.tinymce && window.tinymce.get(el.id);
                if (editor) { editor.setContent(html); }
            }""",
            "<p>Pay to IBAN DE00 with reference {number}</p>",
        )
        submit_confirm(page)

        go_to(page, live_server, "/test/register")
        submit_register(page)

        registration = Registration.objects.get(
            member__user__email="orga@test.it", run__event__slug="test", cancellation_date__isnull=True
        )
        number = f"IDM-{timezone.localdate().year}-1"
        # Without a filled in profile the invoice waits, so that it carries the address
        assert "invoice/create-invoice" not in fake.paths()
        go_to(page, live_server, f"/accounting/registration/{registration.uuid}/")
        expect(page).to_have_url(re.compile(r"/profile/?$"))
        authorisation = page.get_by_role("checkbox", name="Authorisation")
        if authorisation.count():
            authorisation.check()
        submit(page)
        assert "invoice/create-invoice" in fake.paths()

        go_to(page, live_server, f"/accounting/registration/{registration.uuid}/")
        expect_normalized(page, page.locator("#one"), number)
        expect_normalized(page, page.locator("#one"), f"Pay to IBAN DE00 with reference {number}")
        expect_normalized(page, page.locator(".easyverein_invoice_items").first, "100")

        # The PDF of the invoice is passed on from EasyVerein
        with (
            patch("larpmanager.views.user.accounting.get_invoice_pdf", return_value=(f"{number}.pdf", b"%PDF-1.4")),
            page.expect_download() as download_info,
        ):
            page.locator(".easyverein_invoice_pdf").first.click()
        assert download_info.value.suggested_filename == f"{number}.pdf"

        # The invoice is paid in EasyVerein
        invoice_id = next(key for key, invoice in fake.invoices.items() if invoice["invNumber"] == number)
        fake.pay(invoice_id, 100)
        assert sync_easyverein_payments() == 1
        registration.refresh_from_db()
        assert registration.tot_payed == registration.tot_iscr == 100

        # Fully paid, the invoice is still shown, linked from the payments overview
        go_to(page, live_server, f"/{registration.run.get_slug()}/payments/")
        page.locator("#easyverein_documents").click()
        expect(page.locator(".easyverein_document")).to_have_count(1)

        # Right after a change the invoice is pending, and the page updates by itself once the difference
        # (the invoice is paid, so it cannot change anymore) is issued
        Registration.objects.filter(pk=registration.pk).update(pay_what=10, tot_iscr=110)
        go_to(page, live_server, f"/accounting/registration/{registration.uuid}/")
        expect(page.locator("#easyverein_invoice_pending")).to_be_visible()
        sync_registration_invoice(registration.id)
        expect(page.locator("#one")).to_contain_text(f"IDM-{timezone.localdate().year}-2", timeout=15000)
        expect(page.locator(".easyverein_document")).to_have_count(2)
