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

"""Tests for the EasyVerein registration invoices and payment reconciliation."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

import requests
import urllib3
from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone, translation

from larpmanager.accounting.recompute import recompute_registration
from larpmanager.accounting.registration import cancel_reg, cancel_run, get_cancel_run_summary, get_registration_iscr
from larpmanager.cache.config import get_member_config, reset_element_configs, save_single_config
from larpmanager.cache.feature import clear_event_features_cache, reset_association_features
from larpmanager.forms.accounting import OrgaPaymentForm
from larpmanager.mail.registration import (
    send_registration_deletion_email,
    update_registration_cancellation,
    update_registration_status,
)
from larpmanager.mail.remind import remember_pay
from larpmanager.management.commands.automate import Command
from larpmanager.models.accounting import (
    AccountingItemDiscount,
    AccountingItemOther,
    AccountingItemPayment,
    Discount,
    DiscountType,
    PaymentChoices,
)
from larpmanager.models.association import AssociationConfig
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Run
from larpmanager.models.form import RegistrationAnswer, RegistrationChoice, RegistrationOption, RegistrationQuestion
from larpmanager.models.member import Member, Membership, get_user_membership
from larpmanager.models.miscellanea import EasyvereinRegistration, EmailContent
from larpmanager.models.registration import Registration, RegistrationTicket
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.easyverein.client import (
    EasyvereinBusyError,
    EasyvereinClient,
    EasyvereinError,
    exclusive_lock,
    save_easyverein_token,
)
from larpmanager.utils.services.easyverein.invoice import (
    _cancel_invoice,
    _recover_pending_document,
    _refund_text,
    build_invoice_items,
    epc_qr_payload,
    get_bank_account_id,
    get_current_invoice,
    get_invoice_display,
    get_invoice_pdf,
    get_invoice_state,
    has_member_documents,
    locked_invoice_state,
    may_issue_first_invoice,
    queue_profile_invoices,
    refresh_registration_payments,
    safe_document_filename,
    sync_easyverein_payments,
    sync_member_missing_invoices,
    sync_missing_invoices,
    sync_registration_invoice,
    update_guest_contact,
    waits_for_profile,
)
from larpmanager.utils.services.easyverein.mail import send_waiting_registration_mails

ORG = "2143"
INVOICE_MODULE = "larpmanager.utils.services.easyverein.invoice"


@contextmanager
def busy_lock(_name: str, _object_id: int) -> Iterator[bool]:
    """Stand in for a lock held by another process."""
    yield False


class FakeEasyverein:
    """In-memory stand-in for the EasyVerein invoice and contact endpoints."""

    def __init__(self) -> None:
        """Start with no invoices and no contacts."""
        self.invoices: dict[int, dict] = {}
        self.posts: list[tuple[str, dict]] = []
        self.patches: list[tuple[str, dict]] = []
        self.contacts: list[dict] = []
        self.gone: set[str] = set()
        self.fail_invoices = False
        self.fail_links = False
        self.pdf_url = ""
        self.pdf_requests: list[str] = []
        self.bookings: dict[int, dict] = {}
        self.projects = [{"id": 31, "short": "Q326"}, {"id": 32, "short": "I"}]

    def pay(self, invoice_id: int, amount: float) -> int:
        """Book in EasyVerein a payment (or a refund, if negative) on an invoice."""
        booking_id = 9000 + len(self.bookings)
        self.bookings[booking_id] = {"id": booking_id, "amount": f"{amount:.2f}"}
        self.invoices[invoice_id].setdefault("relatedBookings", []).append(
            f"https://easyverein.com/api/v2.0/booking/{booking_id}"
        )
        return booking_id

    def post(self, _client: Any, path: str, payload: dict | None = None) -> dict:
        """Record created contacts and invoices."""
        if self.fail_invoices and path == "invoice/create-invoice":
            msg = "down"
            raise EasyvereinError(msg)
        self.posts.append((path, payload))
        new_id = 500 + len(self.posts)
        if path == "invoice/create-invoice":
            self.invoices[new_id] = {
                "id": new_id,
                "invNumber": payload["invNumber"],
                "kind": payload["kind"],
                "totalPrice": payload["totalPrice"],
                "relatedAddress": f"https://easyverein.com/api/v2.0/contact-details/{payload['relatedAddress']}",
                "paymentDifference": payload["totalPrice"],
                "receiver": "Erika Muster",
                "bankAccount": f"https://easyverein.com/api/v2.0/bank-account/{payload.get('bankAccount', 7001)}",
            }
        return {"id": new_id, "invNumber": payload.get("invNumber")}

    def patch(self, _client: Any, path: str, payload: dict | None = None) -> dict:
        """Record updated contacts and finalized cancellations, linking them as EasyVerein does."""
        if self.fail_links and "relatedBookings" in (payload or {}):
            msg = "down"
            raise EasyvereinError(msg, status=500)
        self.patches.append((path, payload))
        booking_id = int(path.split("/")[1]) if path.startswith("booking/") else None
        if booking_id in self.bookings:
            self.bookings[booking_id].update(payload)
        invoice_id = int(path.split("/")[1]) if path.startswith("invoice/") else None
        if invoice_id in self.invoices and "relatedBookings" in (payload or {}):
            self.invoices[invoice_id]["relatedBookings"] = [
                f"https://easyverein.com/api/v2.0/booking/{booking_id}" for booking_id in payload["relatedBookings"]
            ]
        cancelled = (payload or {}).get("canceledInvoice")
        if cancelled in self.invoices:
            self.invoices[cancelled]["cancelInvoice"] = path
            self.invoices[cancelled]["paymentDifference"] = 0
        return {}

    def get(self, _client: Any, path: str, params: dict | None = None) -> dict:
        """Return the PDF link of an invoice, or find the configured existing contacts."""
        if path.startswith("bank-account/"):
            return {"IBAN": "DE89 3704 0044 0532 0130 00", "BIC": "COBADEFFXXX", "accountHolder": "Test Verein"}
        if path.startswith("invoice/"):
            self.pdf_requests.append(path)
            return {"path": self.pdf_url}
        if path == "organization":
            return {"results": [{"id": int(ORG)}]}
        if path in self.gone:
            msg = "gone"
            raise EasyvereinError(msg, status=404)
        return {"results": self.contacts}

    def get_all(self, _client: Any, path: str, params: dict | None = None) -> list[dict]:
        """Return the billing account 43010, or the requested invoices."""
        if path == "billing-account":
            return [{"id": 58291, "number": 43010}]
        if path == "booking-project":
            return self.projects
        if path == "bank-account":
            return [{"id": 7001, "IBAN": "DE89370400440532013000", "name": "Girokonto", "short": "GK"}]
        if "invNumber__in" in params:
            numbers = params["invNumber__in"].split(",")
            return [invoice for invoice in self.invoices.values() if invoice.get("invNumber") in numbers]
        ids = params["id__in"].split(",")
        if path == "booking":
            return [
                {**booking, "relatedInvoice": self._booking_invoices(booking_id)}
                for booking_id, booking in self.bookings.items()
                if str(booking_id) in ids
            ]
        return [invoice for invoice_id, invoice in self.invoices.items() if str(invoice_id) in ids]

    def _booking_invoices(self, booking_id: int) -> list[str]:
        """Return the URLs of the invoices a booking is linked to."""
        return [
            f"https://easyverein.com/api/v2.0/invoice/{invoice_id}"
            for invoice_id, invoice in self.invoices.items()
            if any(str(url).endswith(f"/{booking_id}") for url in invoice.get("relatedBookings", []))
        ]

    def paths(self) -> list[str]:
        """Return the paths of the POST requests."""
        return [path for path, _payload in self.posts]


class TestEasyvereinInvoice(BaseTestCase):
    """Test invoice items, issuing, cancellation and payment booking."""

    def setUp(self) -> None:
        """Enable invoicing on the test organization and create a registration with a priced ticket."""
        super().setUp()
        cache.clear()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)
        save_easyverein_token(self.association.id, "token")
        save_single_config(self.association, "easyverein_invoices", "True")
        save_single_config(self.association, "easyverein_invoice_prefix", "IDM-")
        save_single_config(self.association, "vat_ticket", "7")
        save_single_config(self.association, "vat_options", "19")
        save_single_config(self.association, "easyverein_billing_account", "43010")
        save_single_config(self.association, "easyverein_sphere", "3")
        save_single_config(self.association, "easyverein_orgs", ORG)

        self.run = self.get_run()
        today = timezone.localdate()
        Run.objects.filter(pk=self.run.pk).update(start=today + timedelta(days=30), end=today + timedelta(days=32))
        self.run.refresh_from_db()
        self.ticket = RegistrationTicket.objects.create(
            event=self.run.event, name="Player", price=Decimal("100.00"), number=90
        )
        self.registration = self.create_registration(run=self.run, ticket=self.ticket, additionals=1, pay_what=10)
        membership = get_user_membership(self.registration.member, self.association.id)
        membership.compiled = True
        membership.save()
        self.fake = FakeEasyverein()
        self.patches = [
            patch.object(EasyvereinClient, "post", autospec=True, side_effect=self.fake.post),
            patch.object(EasyvereinClient, "get", autospec=True, side_effect=self.fake.get),
            patch.object(EasyvereinClient, "get_all", autospec=True, side_effect=self.fake.get_all),
            patch.object(EasyvereinClient, "patch", autospec=True, side_effect=self.fake.patch),
            # Background tasks run at once here: a failed sync is only tried again where tested
            patch(f"{INVOICE_MODULE}.FAILED_RETRY_ATTEMPTS", 0),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def number(sequence: int) -> str:
        """Return the expected invoice number with the given yearly running number."""
        return f"IDM-{timezone.localdate().year}-{sequence}"

    def _refresh(self) -> Registration:
        """Reload the test registration."""
        return Registration.objects.select_related("ticket", "run").get(pk=self.registration.pk)

    def _refresh_payments(self) -> bool:
        """Open the payment page: refresh the payments, ignoring the throttle of earlier page loads."""
        cache.delete(f"easyverein_payments_refresh_{self.registration.id}")
        return refresh_registration_payments(self._refresh())

    def test_items_match_registration_fee(self) -> None:
        """The invoice items add up to the registration fee, with tax and billing account."""
        discount = Discount.objects.create(
            name="Members", value=Decimal(20), max_redeem=0, typ=DiscountType.STANDARD, event=self.run.event, number=1
        )
        AccountingItemDiscount.objects.create(
            registration=self.registration, disc=discount, value=discount.value, association=self.association
        )
        Registration.objects.filter(pk=self.registration.pk).update(surcharge=5)
        registration = self._refresh()

        items = build_invoice_items(registration, self.association.id)
        total = sum(Decimal(str(item["unitPrice"])) * item["quantity"] for item in items)
        assert total == get_registration_iscr(registration) == Decimal("195.00")
        assert items[0]["quantity"] == 2
        assert all(item["taxRate"] == 7.0 and item["sphere"] == 3 for item in items)

    def test_items_do_not_depend_on_the_language(self) -> None:
        """Items are in German whoever triggers the sync, so the page in another language finds the invoice."""
        discount = Discount.objects.create(
            name="Members", value=Decimal(20), max_redeem=0, typ=DiscountType.STANDARD, event=self.run.event, number=1
        )
        AccountingItemDiscount.objects.create(
            registration=self.registration, disc=discount, value=discount.value, association=self.association
        )
        with translation.override("en"):
            sync_registration_invoice(self.registration.id)
        with translation.override("it"):
            display = get_invoice_display(self._refresh())
        assert not display["pending"]
        assert "Rabatt: Members" in [item["title"] for item in display["documents"][0]["items"]]

    def test_paid_options_are_separate_items(self) -> None:
        """Every paid option chosen in the registration form is its own invoice item."""
        event = self.run.event
        question = RegistrationQuestion.objects.create(event=event, typ="m", name="Extras", order=1)
        for order, (name, price) in enumerate([("Meals", 30), ("Bed", 15), ("Free", 0)], start=1):
            option = RegistrationOption.objects.create(
                event=event, question=question, name=name, price=price, order=order
            )
            RegistrationChoice.objects.create(registration=self.registration, question=question, option=option)

        items = build_invoice_items(self._refresh(), self.association.id)
        options = [(item["title"], item["unitPrice"]) for item in items if item["title"].startswith("Extras")]
        assert options == [("Extras: Meals", 30.0), ("Extras: Bed", 15.0)]

    def test_discount_option_invoice_matches_fee_and_is_capped(self) -> None:
        event = self.run.event
        question = RegistrationQuestion.objects.create(event=event, typ="s", name="Sleeping", order=1)
        option = RegistrationOption.objects.create(event=event, question=question, name="Home", price=-20)
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=option)
        for price, expected in ((-20, 190), (-500, 0)):
            option.price = price
            option.save()
            registration = self._refresh()
            items = build_invoice_items(registration, self.association.id)
            total = sum(Decimal(str(item["unitPrice"])) * item["quantity"] for item in items)
            assert total == get_registration_iscr(registration) == expected
            assert any(item["key"] == f"option:{option.uuid}" and item["unitPrice"] < 0 for item in items)

    def test_issue_invoice_once(self) -> None:
        """A guest gets a contact and one invoice; an unchanged registration is not invoiced again."""
        sync_registration_invoice(self.registration.id)
        sync_registration_invoice(self.registration.id)

        assert self.fake.paths() == ["contact-details", "invoice/create-invoice"]
        payload = self.fake.posts[1][1]
        assert payload["invNumber"] == self.number(1)
        assert payload["relatedAddress"] == 501
        assert payload["totalPrice"] == 210.0
        assert all(item["billingAccount"] == 58291 and item["sphere"] == 3 for item in payload["invoiceItems"])
        assert get_member_config(self.registration.member_id, f"easyverein_contact_id_{ORG}") == "501"
        assert get_current_invoice(self._refresh())["number"] == self.number(1)

    def test_bank_account_by_iban(self) -> None:
        """The bank account can be configured by IBAN, name or id."""
        save_single_config(self.association, "easyverein_bank_account", "DE89 3704 0044 0532 0130 00")
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts[1][1]["bankAccount"] == 7001

        client = EasyvereinClient(self.association.id)
        assert get_bank_account_id(client, "Girokonto") == 7001
        assert get_bank_account_id(client, "7001") == 7001
        assert get_bank_account_id(client, "") is None

    def test_change_cancels_and_reissues(self) -> None:
        """A changed fee cancels the invoice and issues a new one."""
        sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=0)
        sync_registration_invoice(self.registration.id)

        items = len(self.fake.posts[1][1]["invoiceItems"])
        assert self.fake.paths() == [
            "contact-details",
            "invoice/create-invoice",
            "invoice",
            *["invoice-item"] * items,
            "booking",
            "invoice/create-invoice",
        ]
        exclusion = dict(self.fake.posts)["booking"]
        assert (exclusion["amount"], exclusion["relatedInvoice"]) == ("0.00", [502, 503])
        assert exclusion["receiver"]
        assert exclusion["bankAccount"] == 7001
        assert "bookingProject" not in exclusion
        assert exclusion["description"] == "0-\u20ac-Buchung zum Verbuchen einer automatisch stornierten Rechnung"
        cancellation = self.fake.posts[2][1]
        assert (cancellation["kind"], cancellation["totalPrice"], cancellation["isDraft"]) == ("cancel", 0, True)
        cancel_items = [payload for path, payload in self.fake.posts if path == "invoice-item"]
        assert all(item["unitPrice"] > 0 and item["relatedInvoice"] == 503 for item in cancel_items)
        assert self.fake.patches[-1] == ("invoice/503", {"isDraft": False, "canceledInvoice": 502, "totalPrice": 210.0})
        assert self.fake.invoices[502]["cancelInvoice"]
        new_invoice = self.fake.posts[-1][1]
        assert new_invoice["totalPrice"] == 200.0
        assert cancellation["invNumber"] == f"{self.number(1)}-S"
        assert new_invoice["invNumber"] == self.number(2)
        state = get_invoice_state(self._refresh())
        assert [invoice.get("cancelled", False) for invoice in state["invoices"]] == [True, False]

    def test_paid_change_issues_corrections(self) -> None:
        """Once paid, changes issue the difference: revenue if positive, expense if negative, linked to the payments."""
        sync_registration_invoice(self.registration.id)
        booking_id = self.fake.pay(502, 210)
        event = self.run.event
        question = RegistrationQuestion.objects.create(event=event, typ="m", name="Extras", order=1)
        meals = RegistrationOption.objects.create(event=event, question=question, name="Meals", price=30, order=1)
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=meals)
        sync_registration_invoice(self.registration.id)

        # No cancellation: a revenue invoice for the added option, linked to the payment
        assert "invoice" not in self.fake.paths()
        added = self.fake.posts[-1][1]
        assert (added["kind"], added["totalPrice"], added["invNumber"]) == ("revenue", 30.0, self.number(2))
        assert [item["title"] for item in added["invoiceItems"]] == ["Extras: Meals"]
        assert self.number(1) in added["description"]
        added_id = get_invoice_state(self._refresh())["invoices"][-1]["id"]
        assert self.fake.patches[-1] == (f"invoice/{added_id}", {"relatedBookings": [booking_id]})

        # Removing the option and the donation (40) while adding a bed (15): one expense invoice of 25
        bed = RegistrationOption.objects.create(event=event, question=question, name="Bed", price=15, order=2)
        RegistrationChoice.objects.filter(registration=self.registration).delete()
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=bed)
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=0)
        sync_registration_invoice(self.registration.id)
        refund = self.fake.posts[-1][1]
        assert (refund["kind"], refund["totalPrice"]) == ("expense", 25.0)
        assert refund["paymentInformation"] == "nothing"
        # 210 paid of the new fee of 215: nothing is paid back
        with translation.override("de"):
            assert refund["closingDescription"] == _refund_text(Decimal(0), Decimal(25))
        assert added["paymentInformation"] == "account"
        assert "closingDescription" not in added
        assert {item["title"]: item["unitPrice"] for item in refund["invoiceItems"]} == {
            "Extras: Meals": 30.0,
            "Freiwillige Spende": 10.0,
            "Extras: Bed": -15.0,
        }
        state = get_invoice_state(self._refresh())
        assert [(document["kind"], document.get("cancelled", False)) for document in state["invoices"]] == [
            ("revenue", False),
            ("revenue", False),
            ("expense", False),
        ]

        # Nothing changed: nothing issued
        posts = len(self.fake.posts)
        sync_registration_invoice(self.registration.id)
        assert len(self.fake.posts) == posts
        display = get_invoice_display(self._refresh())
        assert not display["pending"]
        assert [document["refund"] for document in display["documents"]] == [False, False, True]

    def test_documents_follow_easyverein(self) -> None:
        """A document deleted in EasyVerein stops counting; an invoice whose cancellation was deleted counts again."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        self._refresh_payments()
        # As done before the corrections: the paid invoice was cancelled and a new one issued
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=0)
        state = get_invoice_state(self._refresh())
        state["invoices"][0]["cancelled"] = True
        state["invoices"].append(
            {"id": 777, "number": "IDM-OLD", "kind": "revenue", "total": 200.0, "items": [], "amounts": {"x": "200"}}
        )
        EasyvereinRegistration.objects.filter(registration=self.registration).update(state=state)

        # In EasyVerein the cancellation and the new invoice are deleted: the difference is issued as a correction
        self._refresh_payments()
        state = get_invoice_state(self._refresh())
        assert state["invoices"][0].get("cancelled") is False
        assert state["invoices"][1]["deleted"]
        refund = self.fake.posts[-1][1]
        assert (refund["kind"], refund["totalPrice"]) == ("expense", 10.0)
        assert refund["closingDescription"] == "Den Betrag \u00fcberweisen wir dir zur\u00fcck."
        assert [(item["title"], item["unitPrice"]) for item in refund["invoiceItems"]] == [("Freiwillige Spende", 10.0)]
        assert not AccountingItemPayment.objects.filter(registration=self.registration, value__lt=0).exists()

    def test_sync_follows_deleted_documents(self) -> None:
        """Saving the registration first follows the documents deleted in EasyVerein."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        self._refresh_payments()
        del self.fake.invoices[502]
        sync_registration_invoice(self.registration.id)
        state = get_invoice_state(self._refresh())
        assert state["invoices"][0]["deleted"]
        # Still paid: the payment of the deleted invoice counts, the new invoice is linked to it, no refund
        added = self.fake.posts[-1][1]
        assert (added["kind"], added["totalPrice"], added["invNumber"]) == ("revenue", 210.0, self.number(2))
        assert self.fake.patches[-1][1] == {"relatedBookings": [9000]}
        self._refresh_payments()
        assert not AccountingItemPayment.objects.filter(registration=self.registration, value__lt=0).exists()

    def test_paid_cancelled_registration(self) -> None:
        """A paid registration cancelled gets an expense invoice of the whole amount, to refund."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 100)
        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date="2026-01-01")
        sync_registration_invoice(self.registration.id)
        refund = self.fake.posts[-1][1]
        assert (refund["kind"], refund["totalPrice"]) == ("expense", 210.0)
        assert "invoice" not in self.fake.paths()

    def test_reissue_only_on_booking_changes(self) -> None:
        """Accounting settings and titles do not issue a new invoice; items, amounts and member do."""
        sync_registration_invoice(self.registration.id)
        save_single_config(self.association, "vat_ticket", "19")
        save_single_config(self.association, "easyverein_billing_account", "43020")
        RegistrationTicket.objects.filter(pk=self.registration.ticket_id).update(name="Renamed")
        sync_registration_invoice(self.registration.id)
        assert self.fake.paths().count("invoice/create-invoice") == 1

        Registration.objects.filter(pk=self.registration.pk).update(
            member=self.create_member(self.create_user(username="other", email="other@example.com"))
        )
        assert get_invoice_display(self._refresh())["pending"]

    def test_tax_rate(self) -> None:
        """Ticket and options get the VAT rates of the VAT feature; without them no VAT."""
        question = RegistrationQuestion.objects.create(event=self.run.event, typ="s", name="Bed", order=1)
        option = RegistrationOption.objects.create(
            event=self.run.event, question=question, name="Single", price=15, order=1
        )
        RegistrationChoice.objects.create(registration=self.registration, question=question, option=option)
        items = build_invoice_items(self._refresh(), self.association.id)
        assert {item["title"].split(": ")[-1]: item["taxRate"] for item in items} == {
            "Player": 7.0,
            "Freiwillige Spende": 7.0,
            "Single": 19.0,
        }

        AssociationConfig.objects.filter(association=self.association, name__startswith="vat_").delete()
        reset_element_configs(self.association.id, "association")
        items = build_invoice_items(self._refresh(), self.association.id)
        assert {item["taxRate"] for item in items} == {0.0}

    def test_failed_invoice_keeps_its_number(self) -> None:
        """A failed request retries with the reserved number, so the numbering has no gap."""
        self.fake.fail_invoices = True
        sync_registration_invoice(self.registration.id)
        self.fake.fail_invoices = False
        sync_registration_invoice(self.registration.id)

        assert self.fake.posts[-1][1]["invNumber"] == self.number(1)
        assert "pending_number" not in get_invoice_state(self._refresh())

    def test_cancelled_registration(self) -> None:
        """A cancelled registration only cancels its invoice."""
        sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date="2026-01-01")
        sync_registration_invoice(self.registration.id)

        assert "invoice" in self.fake.paths()
        assert get_current_invoice(self._refresh()) is None

    def test_deleted_or_cancelled_invoice_not_cancelled_again(self) -> None:
        """An invoice deleted or already cancelled in EasyVerein gets no further cancellation."""
        for remove in (True, False):
            Registration.objects.filter(pk=self.registration.pk).update(cancellation_date=None)
            sync_registration_invoice(self.registration.id)
            invoice_id = get_current_invoice(self._refresh())["id"]
            if remove:
                del self.fake.invoices[invoice_id]
            else:
                self.fake.invoices[invoice_id]["cancelInvoice"] = "invoice/1"
            self.fake.posts.clear()
            Registration.objects.filter(pk=self.registration.pk).update(cancellation_date="2026-01-01")
            sync_registration_invoice(self.registration.id)

            assert "invoice" not in self.fake.paths()
            assert get_current_invoice(self._refresh()) is None

    def test_payments_booked_once(self) -> None:
        """Amounts booked in EasyVerein become registration payments, without duplicates; refunds are negative."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 150)
        assert sync_easyverein_payments() == 1
        assert sync_easyverein_payments() == 0

        self.fake.pay(502, 60)
        self.fake.bookings[self.fake.pay(502, 0)]["amount"] = "0.00"
        sync_easyverein_payments()
        self.fake.pay(502, -20)
        sync_easyverein_payments()

        payments = AccountingItemPayment.objects.filter(registration=self.registration).order_by("id")
        assert [payment.value for payment in payments] == [Decimal("150.00"), Decimal("60.00"), Decimal("-20.00")]
        assert payments[0].info == f"EasyVerein {self.number(1)}"

    def test_bookings_assigned_to_the_event_project(self) -> None:
        """The bookings of the registration get the EasyVerein project of the event, also those without amount."""
        sync_registration_invoice(self.registration.id)
        paid = self.fake.pay(502, 150)
        sync_easyverein_payments()
        assert self.fake.bookings[paid].get("bookingProject") is None

        save_single_config(self.run.event, "easyverein_project", "Q326")
        excluded = self.fake.pay(502, 0)
        own = self.fake.pay(502, 10)
        self.fake.bookings[own]["bookingProject"] = "https://easyverein.com/api/v2.0/booking-project/32"
        self.fake.patches.clear()
        sync_easyverein_payments()

        assert self.fake.bookings[paid]["bookingProject"] == 31
        assert self.fake.bookings[excluded]["bookingProject"] == 31
        assert self.fake.bookings[own]["bookingProject"].endswith("/32")
        assert sorted(path for path, _payload in self.fake.patches if path.startswith("booking/")) == [
            f"booking/{paid}",
            f"booking/{excluded}",
        ]

        # Assigned once: the next sync patches nothing
        self.fake.patches.clear()
        sync_easyverein_payments()
        assert not [path for path, _payload in self.fake.patches if path.startswith("booking/")]

    def test_cancellation_booking_in_the_event_project(self) -> None:
        """The booking without amount of an automatic cancellation is created in the project of the event."""
        save_single_config(self.run.event, "easyverein_project", "Q326")
        sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=0)
        sync_registration_invoice(self.registration.id)
        assert dict(self.fake.posts)["booking"]["bookingProject"] == 31

        # An unknown project does not prevent the cancellation
        save_single_config(self.run.event, "easyverein_project", "XXXX")
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=10)
        sync_registration_invoice(self.registration.id)
        exclusions = [payload for path, payload in self.fake.posts if path == "booking"]
        assert len(exclusions) == 2
        assert "bookingProject" not in exclusions[1]

    def test_unknown_project_does_not_block_payments(self) -> None:
        """With a project short name unknown to EasyVerein the payments are booked all the same."""
        save_single_config(self.run.event, "easyverein_project", "XXXX")
        sync_registration_invoice(self.registration.id)
        paid = self.fake.pay(502, 150)
        assert sync_easyverein_payments() == 1
        assert self.fake.bookings[paid].get("bookingProject") is None
        payments = AccountingItemPayment.objects.filter(registration=self.registration)
        assert [payment.value for payment in payments] == [Decimal("150.00")]

    def test_payments_refreshed_on_payment_page(self) -> None:
        """The payment page books right away the payment of its registration reconciled in EasyVerein."""
        sync_registration_invoice(self.registration.id)
        assert not self._refresh_payments()
        self.fake.pay(502, 210)
        assert self._refresh_payments()
        assert not self._refresh_payments()
        payments = AccountingItemPayment.objects.filter(registration=self.registration)
        assert [payment.value for payment in payments] == [Decimal("210.00")]

    def test_display(self) -> None:
        """The participant sees invoice number, open amount and payment instructions."""
        save_single_config(self.association, "easyverein_payment_info", "IBAN DE00, reference {number}")
        sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210, tot_payed=10)

        display = get_invoice_display(self._refresh())
        assert display["number"] == self.number(1)
        assert display["open"] == Decimal(200)
        assert display["payment_info"] == f"<p>IBAN DE00, reference {self.number(1)}</p>"

    def test_epc_qr_code(self) -> None:
        """The payment instructions can show amount and EPC QR code; the text itself stays escaped."""
        assert epc_qr_payload("Test Verein", "DE89 3704 0044 0532 0130 00", "cobadeffxxx", Decimal(200), "IDM-1") == (
            "BCD\n002\n1\nSCT\nCOBADEFFXXX\nTest Verein\nDE89370400440532013000\nEUR200.00\n\n\nIDM-1"
        )
        save_single_config(self.association, "easyverein_bank_account", "7001")
        save_single_config(self.association, "easyverein_payment_info", "Pay {amount} EUR:\n{epc_qr}")
        sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210, tot_payed=10)

        info = get_invoice_display(self._refresh())["payment_info"]
        assert info.startswith("<p>Pay 200.00 EUR:<br>")
        assert '<img class="epc-qr" src="data:image/png;base64,' in info

    def test_formatted_payment_info(self) -> None:
        """Formatted instructions keep their markup, lose scripts and show the bank account."""
        save_single_config(self.association, "easyverein_bank_account", "7001")
        save_single_config(
            self.association,
            "easyverein_payment_info",
            "<p><b>{account_holder}</b><br>IBAN {iban}, BIC {bic}</p><script>alert(1)</script>"
            '<p onclick="x()">Ref {number}</p>'
            '<table><tr><td style="vertical-align: top;">{epc_qr}</td>'
            '<td style="background: url(x)" valign="top">Scan</td></tr></table>',
        )
        sync_registration_invoice(self.registration.id)

        info = get_invoice_display(self._refresh())["payment_info"]
        assert info.startswith(
            "<p><b>Test Verein</b><br>IBAN DE89 3704 0044 0532 0130 00, BIC COBADEFFXXX</p>"
            f'<p>Ref {self.number(1)}</p><table><tr><td style="vertical-align: top;"><img class="epc-qr"'
        )
        assert info.endswith('<td valign="top">Scan</td></tr></table>')

    def test_display_items_and_pdf(self) -> None:
        """The participant sees the invoice items, and gets its PDF downloaded with the API token."""
        sync_registration_invoice(self.registration.id)
        display = get_invoice_display(self._refresh())
        assert sum(item["total"] for item in display["documents"][0]["items"]) == display["total"] == Decimal(210)

        invoice_id = get_current_invoice(self._refresh())["id"]
        self.fake.pdf_url = "https://easyverein.com/app/file?category=invoice&path=x.pdf"
        response = MagicMock(headers={"Content-Type": "application/pdf;charset=utf-8"})
        response.raw.read.return_value = b"%PDF-1.4"
        with patch.object(requests.Session, "get", autospec=True, return_value=response) as download:
            assert get_invoice_pdf(self._refresh()) == (f"{self.number(1)}.pdf", b"%PDF-1.4")
        assert self.fake.pdf_requests == [f"invoice/{invoice_id}"]
        assert download.call_args.args[1] == self.fake.pdf_url
        assert download.call_args.kwargs["headers"] == {"Authorization": "Bearer token"}

        # A link to another host is never followed with the token
        self.fake.pdf_url = "https://evil.example/x.pdf"
        assert get_invoice_pdf(self._refresh()) is None

    def test_payment_information_of_members(self) -> None:
        """Association and department members pay by direct debit, guests by transfer."""
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts[-1][1]["paymentInformation"] == "account"

        with patch("larpmanager.utils.services.easyverein.invoice.is_easyverein_association_member", return_value=True):
            Registration.objects.filter(pk=self.registration.pk).update(pay_what=20)
            sync_registration_invoice(self.registration.id)
        issued = [payload for path, payload in self.fake.posts if path == "invoice/create-invoice"]
        assert issued[-1]["paymentInformation"] == "debit"

    def _pdf_available(self) -> Any:
        """Serve a PDF for every EasyVerein document from now on."""
        self.fake.pdf_url = "https://easyverein.com/app/file?category=invoice&path=x.pdf"
        response = MagicMock(headers={"Content-Type": "application/pdf"})
        response.raw.read.return_value = b"%PDF-1.4"
        return patch.object(requests.Session, "get", autospec=True, return_value=response)

    def _participant_mails(self) -> list[EmailContent]:
        """Return the mails queued for the participant, oldest first."""
        recipient = self.registration.member.email
        return list(EmailContent.objects.filter(recipients__recipient=recipient).order_by("id"))

    def test_registration_mail_waits_for_the_invoice(self) -> None:
        """The confirmation waits for the invoice PDF and is sent with it."""
        Registration.objects.filter(pk=self.registration.pk).update(modified=1)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_status(self._refresh())
        assert self._participant_mails() == []

        # Issued, but EasyVerein has no PDF yet
        sync_registration_invoice(self.registration.id)
        assert self._participant_mails() == []

        with self._pdf_available():
            send_waiting_registration_mails(self.registration.id)
        mails = self._participant_mails()
        assert len(mails) == 1
        assert [name for _path, name in mails[0].extra_attachments] == [f"{self.number(1)}.pdf"]
        invoice = get_current_invoice(self._refresh())
        assert invoice["mailed"] is True

        # A change that issues no document is mailed right away, without documents
        Registration.objects.filter(pk=self.registration.pk).update(modified=2)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_status(self._refresh())
        mails = self._participant_mails()
        assert len(mails) == 2
        assert mails[1].extra_attachments == []

    def test_cancellation_mail_without_the_cancellation_invoice(self) -> None:
        """The cancellation is mailed once the invoice is cancelled, without the cancellation invoice."""
        with self._pdf_available():
            Registration.objects.filter(pk=self.registration.pk).update(modified=1)
            with self.captureOnCommitCallbacks(execute=True):
                update_registration_status(self._refresh())
            sync_registration_invoice(self.registration.id)
            assert [name for _path, name in self._participant_mails()[0].extra_attachments] == [f"{self.number(1)}.pdf"]

            Registration.objects.filter(pk=self.registration.pk).update(cancellation_date="2026-01-01")
            with self.captureOnCommitCallbacks(execute=True):
                update_registration_cancellation(self._refresh())
            assert len(self._participant_mails()) == 1

            sync_registration_invoice(self.registration.id)
        mails = self._participant_mails()
        assert len(mails) == 2
        assert mails[1].extra_attachments == []
        assert get_invoice_state(self._refresh())["invoices"][0]["cancel_id"]

    def test_invoice_cancelled_before_mailing_is_not_sent(self) -> None:
        """An invoice cancelled before its mail went out is not attached anymore, only the new one."""
        sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=0, modified=1)
        with self._pdf_available():
            with self.captureOnCommitCallbacks(execute=True):
                update_registration_status(self._refresh())
            sync_registration_invoice(self.registration.id)
        mails = self._participant_mails()
        assert len(mails) == 1
        assert [name for _path, name in mails[0].extra_attachments] == [f"{self.number(2)}.pdf"]

    def test_registration_mail_right_away_without_invoices(self) -> None:
        """Without EasyVerein invoices the confirmation is sent right away, as always."""
        save_single_config(self.association, "easyverein_invoices", "")
        Registration.objects.filter(pk=self.registration.pk).update(modified=1)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_status(self._refresh())
        mails = self._participant_mails()
        assert len(mails) == 1
        assert mails[0].extra_attachments == []

    def test_display_pending(self) -> None:
        """Until the changed registration is invoiced again, the previous invoice is not shown."""
        save_single_config(self.association, "easyverein_payment_info", "IBAN DE00, reference {number}")
        display = get_invoice_display(self._refresh())
        assert (display["pending"], display["number"], display["total"]) == (True, "", Decimal(210))

        sync_registration_invoice(self.registration.id)
        assert not get_invoice_display(self._refresh())["pending"]

        Registration.objects.filter(pk=self.registration.pk).update(pay_what=0)
        display = get_invoice_display(self._refresh())
        assert (display["pending"], display["number"], display["payment_info"]) == (True, "", "")

    def test_guest_contact(self) -> None:
        """A guest contact is created from the profile, with the country name as EasyVerein stores it."""
        Member.objects.filter(pk=self.registration.member_id).update(
            name="Erika", surname="Muster", residence_address="DE|DE-BY|Penzberg|82377|Musterweg|12"
        )
        sync_registration_invoice(self.registration.id)

        path, payload = self.fake.posts[0]
        assert path == "contact-details"
        assert payload["_isCompany"] is False
        assert (payload["country"], payload["city"], payload["zip"], payload["street"]) == (
            "Deutschland",
            "Penzberg",
            "82377",
            "Musterweg 12",
        )

    def test_disabled(self) -> None:
        """Nothing is sent without the invoices option."""
        save_single_config(self.association, "easyverein_invoices", "False")
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts == []
        assert get_invoice_display(self._refresh()) is None

    def test_missing_invoices_caught_up(self) -> None:
        """Registrations whose invoice failed are invoiced by the catch-up, invoiced ones are left alone."""
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210)
        with patch.object(EasyvereinClient, "post", side_effect=EasyvereinError("down")):
            sync_registration_invoice(self.registration.id)
        assert get_current_invoice(self._refresh()) is None

        assert sync_missing_invoices() == 1
        assert get_current_invoice(self._refresh())["number"] == self.number(1)
        assert sync_missing_invoices() == 0

        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date="2026-01-01")
        assert sync_missing_invoices() == 0

    def test_missing_invoice_retried_for_member(self) -> None:
        """The missing invoices of one member are issued, e.g. at login."""
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210)
        assert sync_member_missing_invoices(self.registration.member_id) == 1
        assert get_current_invoice(self._refresh()) is not None
        assert sync_member_missing_invoices(self.registration.member_id) == 0

    def test_guest_contact_kept_updated(self) -> None:
        """A contact created for a guest carries phone and birth date, and follows profile changes once."""
        Member.objects.filter(pk=self.registration.member_id).update(
            name="Erika", surname="Muster", phone_contact="+491701234567", birth_date="1990-05-17"
        )
        sync_registration_invoice(self.registration.id)
        payload = self.fake.posts[0][1]
        assert (payload["mobilePhone"], payload["dateOfBirth"]) == ("+491701234567", "1990-05-17")
        member = Member.objects.get(pk=self.registration.member_id)
        assert get_member_config(member.id, f"easyverein_contact_owned_{ORG}")

        client = EasyvereinClient(self.association.id)
        assert not update_guest_contact(client, member)
        Member.objects.filter(pk=member.pk).update(surname="Neu")
        member.refresh_from_db()
        assert update_guest_contact(client, member)
        assert self.fake.patches == [("contact-details/501", self.fake.patches[0][1])]
        assert self.fake.patches[0][1]["familyName"] == "Neu"
        assert not update_guest_contact(client, member)

    def test_foreign_contacts_never_updated(self) -> None:
        """Contacts found by email, or of EasyVerein members, are used but never modified."""
        self.fake.contacts = [{"id": 77}]
        sync_registration_invoice(self.registration.id)
        member = Member.objects.get(pk=self.registration.member_id)
        assert get_member_config(member.id, f"easyverein_contact_id_{ORG}") == "77"
        Member.objects.filter(pk=member.pk).update(surname="Anders")
        member.refresh_from_db()
        assert not update_guest_contact(EasyvereinClient(self.association.id), member)
        assert self.fake.patches == []

    def test_guest_invoice_waits_for_profile(self) -> None:
        """The first invoice of a guest waits until the profile is filled in, then carries the address."""
        member_id = self.registration.member_id
        Membership.objects.filter(member_id=member_id, association_id=self.association.id).update(compiled=False)
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210)
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts == []
        assert sync_member_missing_invoices(member_id) == 0
        assert sync_missing_invoices() == 0

        Member.objects.filter(pk=member_id).update(
            name="Erika", surname="Muster", residence_address="DE|DE-BY|Penzberg|82377|Musterweg|12"
        )
        Membership.objects.filter(member_id=member_id, association_id=self.association.id).update(compiled=True)
        with self.captureOnCommitCallbacks(execute=True):
            queue_profile_invoices(Member.objects.get(pk=member_id), self.association.id)
        assert self.fake.paths() == ["contact-details", "invoice/create-invoice"]
        assert self.fake.posts[0][1]["city"] == "Penzberg"

    def test_easyverein_member_invoice_does_not_wait(self) -> None:
        """EasyVerein members already have a contact with address: their invoice is issued at once."""
        member = self.registration.member
        Membership.objects.filter(member_id=member.id, association_id=self.association.id).update(compiled=False)
        save_single_config(member, "easyverein_member_id", "42")
        # Linked through another EasyVerein organization, unknown to this one
        save_single_config(member, "easyverein_org", "999")
        assert waits_for_profile(member.id, self.association.id)
        save_single_config(member, "easyverein_org", ORG)
        assert not waits_for_profile(member.id, self.association.id)

    def test_profile_save_updates_guest_contact(self) -> None:
        """Saving the profile pushes the changes to the contact created for the guest."""
        sync_registration_invoice(self.registration.id)
        member = Member.objects.get(pk=self.registration.member_id)
        Member.objects.filter(pk=member.pk).update(residence_address="DE|DE-BY|Penzberg|82377|Musterweg|12")
        with self.captureOnCommitCallbacks(execute=True):
            queue_profile_invoices(member, self.association.id)
        assert [path for path, _payload in self.fake.patches] == ["contact-details/501"]
        assert self.fake.patches[0][1]["street"] == "Musterweg 12"

    def test_quantity_questions_are_items(self) -> None:
        """Priced quantity questions are invoice items, so that the invoice matches the registration fee."""
        question = RegistrationQuestion.objects.create(
            event=self.run.event, typ="n", name="Extra nights", order=1, price=Decimal(30), max_length=5
        )
        RegistrationAnswer.objects.create(registration=self.registration, question=question, text="2")
        registration = self._refresh()

        items = build_invoice_items(registration, self.association.id)
        line = next(item for item in items if item["key"] == f"quantity:{question.uuid}")
        assert (line["title"], line["quantity"], line["unitPrice"], line["taxRate"]) == ("Extra nights", 2, 30.0, 19.0)
        total = sum(Decimal(str(item["unitPrice"])) * item["quantity"] for item in items)
        assert total == get_registration_iscr(registration) == Decimal("270.00")

    def test_later_syncs_keep_the_booked_amount(self) -> None:
        """Invoice syncs and mail rounds work on the current state: a payment is never booked twice."""
        Registration.objects.filter(pk=self.registration.pk).update(modified=1)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_status(self._refresh())
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        assert sync_easyverein_payments() == 1

        with self._pdf_available():
            send_waiting_registration_mails(self.registration.id)
        state = get_invoice_state(self._refresh())
        assert (state["booked"], state["invoices"][0]["mailed"]) == (210.0, True)

        Registration.objects.filter(pk=self.registration.pk).update(pay_what=20)
        sync_registration_invoice(self.registration.id)
        assert get_invoice_state(self._refresh())["booked"] == 210.0
        assert sync_easyverein_payments() == 0
        assert self._refresh_payments() is False
        payments = AccountingItemPayment.objects.filter(registration=self.registration)
        assert [payment.value for payment in payments] == [Decimal("210.00")]

    def test_locked_state_is_saved_on_exit(self) -> None:
        """Changes to the locked state are saved, also when the registration had no record yet."""
        with locked_invoice_state(self.registration) as state:
            state["booked"] = 5.0
        assert get_invoice_state(self._refresh())["booked"] == 5.0
        assert EasyvereinRegistration.objects.filter(registration=self.registration).count() == 1

    def test_no_first_invoice_before_invoicing_or_after_the_run(self) -> None:
        """Registrations from before invoicing was used, or of ended runs, never get a first invoice."""
        today = timezone.localdate()
        save_single_config(self.association, "easyverein_invoices_since", (today + timedelta(days=1)).isoformat())
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts == []

        save_single_config(self.association, "easyverein_invoices_since", today.isoformat())
        Run.objects.filter(pk=self.run.pk).update(start=today - timedelta(days=3), end=today - timedelta(days=1))
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts == []
        assert not may_issue_first_invoice(self._refresh(), build_invoice_items(self._refresh(), self.association.id))

        Run.objects.filter(pk=self.run.pk).update(start=today, end=today)
        sync_registration_invoice(self.registration.id)
        assert "invoice/create-invoice" in self.fake.paths()

    def test_invoices_since_set_on_first_use(self) -> None:
        """The first use of the invoices stores the day, so later runs skip the older registrations."""
        assert not AssociationConfig.objects.filter(
            association=self.association, name="easyverein_invoices_since"
        ).exists()
        sync_registration_invoice(self.registration.id)
        config = AssociationConfig.objects.get(association=self.association, name="easyverein_invoices_since")
        assert config.value == timezone.localdate().isoformat()

    def test_missing_invoice_jobs_skip_paid_registrations(self) -> None:
        """Fully paid registrations get no missing invoice, neither daily nor at login."""
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210, tot_payed=210)
        assert sync_missing_invoices() == 0
        assert sync_member_missing_invoices(self.registration.member_id) == 0
        assert self.fake.posts == []

    def test_document_file_names(self) -> None:
        """Document numbers become safe file names: no folders, no absolute paths."""
        assert safe_document_filename("LM/2026-1") == "LM_2026-1.pdf"
        assert safe_document_filename("../x") == "x.pdf"
        assert safe_document_filename("/etc/IDM-1") == "etc_IDM-1.pdf"
        assert safe_document_filename("") == "invoice.pdf"

    def test_mail_with_slash_in_prefix(self) -> None:
        """An invoice prefix with a slash does not block the mail, its PDF stays in the attachments folder."""
        save_single_config(self.association, "easyverein_invoice_prefix", "LM/")
        Registration.objects.filter(pk=self.registration.pk).update(modified=1)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_status(self._refresh())
        with self._pdf_available():
            sync_registration_invoice(self.registration.id)
        mails = self._participant_mails()
        assert len(mails) == 1
        [(path, name)] = mails[0].extra_attachments
        assert name == f"LM_{timezone.localdate().year}-1.pdf"
        assert "larpmanager-easyverein" in path

        invoice_id = get_current_invoice(self._refresh())["id"]
        self.fake.pdf_url = "https://easyverein.com/app/file?category=invoice&path=x.pdf"
        response = MagicMock(headers={"Content-Type": "application/pdf"})
        response.raw.read.return_value = b"%PDF-1.4"
        with patch.object(requests.Session, "get", autospec=True, return_value=response):
            assert get_invoice_pdf(self._refresh(), invoice_id)[0] == f"LM_{timezone.localdate().year}-1.pdf"

    def test_payment_page_refresh_throttled_and_interactive(self) -> None:
        """The payment page asks EasyVerein at most every few minutes, with the interactive client."""
        sync_registration_invoice(self.registration.id)
        with patch(
            "larpmanager.utils.services.easyverein.invoice.EasyvereinClient", wraps=EasyvereinClient
        ) as client_class:
            assert not refresh_registration_payments(self._refresh())
            assert client_class.call_args.kwargs == {"interactive": True}
            self.fake.pay(502, 210)
            assert not refresh_registration_payments(self._refresh())
        assert not AccountingItemPayment.objects.filter(registration=self.registration).exists()
        assert self._refresh_payments()

    def test_lost_reply_invoice_taken_over(self) -> None:
        """An invoice created in EasyVerein whose reply was lost is found by its number, not created again."""

        def lost_reply(client: Any, path: str, payload: dict | None = None) -> dict:
            result = self.fake.post(client, path, payload)
            if path == "invoice/create-invoice":
                msg = "timeout"
                raise EasyvereinError(msg)
            return result

        with patch.object(EasyvereinClient, "post", new=lost_reply):
            sync_registration_invoice(self.registration.id)
        assert get_current_invoice(self._refresh()) is None
        assert get_invoice_state(self._refresh())["pending_number"] == self.number(1)

        sync_registration_invoice(self.registration.id)
        assert self.fake.paths().count("invoice/create-invoice") == 1
        invoice = get_current_invoice(self._refresh())
        assert (invoice["id"], invoice["number"]) == (502, self.number(1))
        assert "pending_number" not in get_invoice_state(self._refresh())

    def test_lost_reply_then_changed(self) -> None:
        """An invoice whose reply was lost keeps its own items: a change made meanwhile cancels and reissues it."""

        def lost_reply(client: Any, path: str, payload: dict | None = None) -> dict:
            result = self.fake.post(client, path, payload)
            if path == "invoice/create-invoice":
                msg = "timeout"
                raise EasyvereinError(msg)
            return result

        with patch.object(EasyvereinClient, "post", new=lost_reply):
            sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=0)
        sync_registration_invoice(self.registration.id)
        documents = get_invoice_state(self._refresh())["invoices"]
        assert [(doc["number"], doc["total"], doc.get("cancelled", False)) for doc in documents] == [
            (self.number(1), 210.0, True),
            (self.number(2), 200.0, False),
        ]

    def test_invoice_of_others_never_taken_over(self) -> None:
        """An EasyVerein invoice with the same number, of another contact, is left alone and its number skipped."""
        foreign = {"totalPrice": 210.0, "relatedAddress": "https://easyverein.com/api/v2.0/contact-details/9"}
        self.fake.invoices[700] = {"id": 700, "invNumber": self.number(1), **foreign}
        sync_registration_invoice(self.registration.id)
        assert get_current_invoice(self._refresh())["number"] == self.number(2)
        assert get_current_invoice(self._refresh())["id"] != 700

        # Also if the number was taken after it was reserved
        self.fake.invoices[701] = {"id": 701, "invNumber": "IDM-X-1", **foreign}
        request = {"contact_id": 501, "document": {"total": 210.0}}
        state = {"invoices": [], "pending_number": "IDM-X-1", "pending_document": request}
        _recover_pending_document(EasyvereinClient(self.association.id), state)
        assert state == {"invoices": []}

    def test_lost_reply_cancellation_draft_finalized(self) -> None:
        """A cancellation draft created before, whose reply was lost, is finalized instead of created again."""
        sync_registration_invoice(self.registration.id)
        cancel_number = f"{self.number(1)}-S"
        self.fake.invoices[900] = {"id": 900, "invNumber": cancel_number, "invoiceItems": ["ticket"]}
        invoice = get_current_invoice(self._refresh())
        self.fake.posts.clear()
        _cancel_invoice(EasyvereinClient(self.association.id), invoice, 501, self._refresh())
        assert "invoice" not in self.fake.paths()
        # Only the item the interrupted attempt did not post
        items = [payload for path, payload in self.fake.posts if path == "invoice-item"]
        assert [(item["title"], item["relatedInvoice"]) for item in items] == [("Freiwillige Spende", 900)]
        assert ("invoice/900", {"isDraft": False, "canceledInvoice": 502, "totalPrice": 210.0}) in self.fake.patches
        assert invoice["cancel_id"] == 900

    def test_member_change_keeps_the_documents(self) -> None:
        """The documents and booked payments follow the registration when its member changes."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        assert sync_easyverein_payments() == 1
        old_member = self.registration.member_id
        other = self.create_member(self.create_user(username="other", email="other@example.com"))
        Registration.objects.filter(pk=self.registration.pk).update(member=other)

        state = get_invoice_state(self._refresh())
        assert (len(state["invoices"]), state["booked"], state["member_id"]) == (1, 210.0, old_member)
        sync_registration_invoice(self.registration.id)
        assert self.fake.paths().count("invoice/create-invoice") == 1
        assert sync_easyverein_payments() == 0
        payments = AccountingItemPayment.objects.filter(registration=self.registration)
        assert [payment.value for payment in payments] == [Decimal("210.00")]

    def test_closed_after_the_run(self) -> None:
        """A settled registration of a run ended long ago is not synchronized anymore, until it changes."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        assert sync_easyverein_payments() == 1
        record = EasyvereinRegistration.objects.get(registration=self.registration)
        assert not record.closed

        today = timezone.localdate()
        Run.objects.filter(pk=self.run.pk).update(start=today - timedelta(days=40), end=today - timedelta(days=35))
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210, tot_payed=210)
        sync_easyverein_payments()
        record.refresh_from_db()
        assert record.closed

        self.fake.pay(502, 5)
        assert sync_easyverein_payments() == 0
        assert AccountingItemPayment.objects.filter(registration=self.registration).count() == 1

        Registration.objects.filter(pk=self.registration.pk).update(pay_what=20)
        sync_registration_invoice(self.registration.id)
        record.refresh_from_db()
        assert not record.closed

    def test_not_closed_with_open_amount(self) -> None:
        """A registration with something left to pay stays synchronized after its run ended."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 100)
        today = timezone.localdate()
        Run.objects.filter(pk=self.run.pk).update(start=today - timedelta(days=40), end=today - timedelta(days=35))
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210, tot_payed=100)
        sync_easyverein_payments()
        assert not EasyvereinRegistration.objects.get(registration=self.registration).closed

    def _enable_event_feature(self, slug: str) -> None:
        """Enable a feature on the test event."""
        feature, _created = Feature.objects.get_or_create(slug=slug, defaults={"overall": False})
        self.run.event.features.add(feature)
        clear_event_features_cache(self.run.event_id)

    def test_deleted_registration_cancels_its_invoice(self) -> None:
        """Deleting a registration cancels its open invoice; the record stays deleted."""
        sync_registration_invoice(self.registration.id)
        with self.captureOnCommitCallbacks(execute=True):
            self._refresh().delete()
        assert self.fake.invoices[502]["cancelInvoice"]
        record = EasyvereinRegistration.all_objects.get(registration_id=self.registration.id)
        assert record.deleted
        assert record.state["invoices"][0]["cancelled"]

    def test_excluded_registration_pays_and_is_mailed_as_usual(self) -> None:
        """A registration that never gets an invoice shows none as pending, and its mails do not wait."""
        tomorrow = timezone.localdate() + timedelta(days=1)
        save_single_config(self.association, "easyverein_invoices_since", tomorrow.isoformat())
        assert get_invoice_display(self._refresh()) is None

        Registration.objects.filter(pk=self.registration.pk).update(modified=2)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_status(self._refresh())
        assert len(self._participant_mails()) == 1

    def test_first_invoice_waits_for_the_membership_approval(self) -> None:
        """With the membership feature the invoice is issued once the application is approved."""
        self._enable_event_feature("membership")
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts == []
        assert get_invoice_display(self._refresh()) is None

        Membership.objects.filter(member_id=self.registration.member_id).update(date=timezone.localdate())
        sync_registration_invoice(self.registration.id)
        assert get_current_invoice(self._refresh())["number"] == self.number(1)

    def test_cancelled_run_refunds_once(self) -> None:
        """Money paid in EasyVerein is paid back there, not also as credits; other money is given as credits."""
        self._enable_event_feature("credits")
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 150)
        sync_easyverein_payments()
        AccountingItemPayment.objects.create(
            member=self.registration.member,
            registration=self.registration,
            value=60,
            pay="a",
            association=self.association,
        )
        self.run.development = DevelopStatus.CANC
        Run.objects.filter(pk=self.run.pk).update(development=DevelopStatus.CANC)
        summary = get_cancel_run_summary(self.run)
        assert (summary["money"], summary["easyverein"]) == (Decimal(60), Decimal(150))
        assert cancel_run(self.run) == 1
        assert [item.value for item in AccountingItemOther.objects.filter(run=self.run)] == [Decimal(60)]

    def test_registering_again_keeps_the_payments(self) -> None:
        """Documents and bookings follow the payments moved to the new registration of the participant."""
        sync_registration_invoice(self.registration.id)
        booking_id = self.fake.pay(502, 210)
        sync_easyverein_payments()
        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date=timezone.now())
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts[-1][1]["kind"] == "expense"

        again = self.create_registration(run=self.run, ticket=self.ticket, additionals=1, pay_what=10)
        recompute_registration(again)
        sync_registration_invoice(again.id)
        assert get_invoice_state(self._refresh())["invoices"] == []
        state = get_invoice_state(again)
        assert [document["kind"] for document in state["invoices"]] == ["revenue", "expense", "revenue"]
        assert (state["booked"], state["booking_ids"]) == (210.0, [booking_id])
        assert self.fake.patches[-1] == (f"invoice/{state['invoices'][-1]['id']}", {"relatedBookings": [booking_id]})
        sync_easyverein_payments()
        payments = AccountingItemPayment.objects.filter(registration__run=self.run)
        assert [(payment.registration_id, payment.value) for payment in payments] == [(again.id, Decimal("210.00"))]

    def test_change_while_waiting_for_the_lock(self) -> None:
        """The registration is read once the lock is held: a change made before is invoiced."""

        @contextmanager
        def changed_meanwhile(name: str, registration_id: int) -> Iterator[bool]:
            with exclusive_lock(name, registration_id) as acquired:
                Registration.objects.filter(pk=registration_id).update(pay_what=0)
                yield acquired

        with patch(f"{INVOICE_MODULE}.exclusive_lock", new=changed_meanwhile):
            sync_registration_invoice(self.registration.id)
        assert get_current_invoice(self._refresh())["total"] == 200.0

    def test_discounts_never_exceed_the_fee(self) -> None:
        """Discounts higher than the fee bring it to zero: at most what was paid is given back."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        for number, value in ((1, 150), (2, 100)):
            discount = Discount.objects.create(
                name=f"D{number}", value=value, max_redeem=0, typ="a", event=self.run.event, number=number
            )
            AccountingItemDiscount.objects.create(
                registration=self.registration, disc=discount, value=value, association=self.association
            )
        items = build_invoice_items(self._refresh(), self.association.id)
        assert [item["unitPrice"] for item in items if item["key"].startswith("discount")] == [-150.0, -60.0]
        sync_registration_invoice(self.registration.id)
        refund = self.fake.posts[-1][1]
        assert (refund["kind"], refund["totalPrice"]) == ("expense", 210.0)

    def test_failed_link_to_the_payments_is_retried(self) -> None:
        """A correction not linked to the payments is linked by the next sync, without issuing it again."""
        for retry in (sync_easyverein_payments, lambda: sync_registration_invoice(self.registration.id)):
            pay_what = self._refresh().pay_what
            sync_registration_invoice(self.registration.id)
            if not self.fake.bookings:
                self.fake.pay(502, 210)
            Registration.objects.filter(pk=self.registration.pk).update(pay_what=pay_what + 20)
            self.fake.fail_links = True
            sync_registration_invoice(self.registration.id)
            document = get_invoice_state(self._refresh())["invoices"][-1]
            assert document["unlinked"]

            self.fake.fail_links = False
            posts = len(self.fake.posts)
            retry()
            assert self.fake.patches[-1] == (f"invoice/{document['id']}", {"relatedBookings": [9000]})
            assert "unlinked" not in get_invoice_state(self._refresh())["invoices"][-1]
            assert len(self.fake.posts) == posts

    def test_interrupted_pdf_download(self) -> None:
        """A PDF whose download breaks while reading is reported as not available."""
        sync_registration_invoice(self.registration.id)
        with self._pdf_available() as download:
            download.return_value.raw.read.side_effect = urllib3.exceptions.ProtocolError("broken")
            assert get_invoice_pdf(self._refresh()) is None

    def _add_payment(self, value: float, pay: str = "a", registration: Registration | None = None) -> None:
        """Record in LarpManager a payment of a registration, by default of the test one."""
        registration = registration or self.registration
        AccountingItemPayment.objects.create(
            member=registration.member, registration=registration, value=value, pay=pay, association=self.association
        )

    def test_payments_in_larpmanager_are_deducted(self) -> None:
        """Credits, tokens and other money already paid are not asked again by the invoice."""
        self._add_payment(50, "b")
        self._add_payment(20, "c")
        self._add_payment(40)
        sync_registration_invoice(self.registration.id)
        payload = self.fake.posts[-1][1]
        assert payload["totalPrice"] == 100.0
        assert sorted(item["unitPrice"] for item in payload["invoiceItems"] if item["unitPrice"] < 0) == [-50, -40, -20]

        # What EasyVerein books pays the invoice: it is not deducted from it
        self.fake.pay(502, 100)
        sync_easyverein_payments()
        posts = len(self.fake.posts)
        sync_registration_invoice(self.registration.id)
        assert len(self.fake.posts) == posts

    def test_no_invoice_when_paid_with_credits(self) -> None:
        """A registration settled with credits gets no invoice; an open one is cancelled when they pay it."""
        self._add_payment(210, "b")
        sync_registration_invoice(self.registration.id)
        assert self.fake.posts == []

        AccountingItemPayment.objects.filter(registration=self.registration).delete()
        sync_registration_invoice(self.registration.id)
        self._add_payment(210, "b")
        sync_registration_invoice(self.registration.id)
        assert self.fake.invoices[502]["cancelInvoice"]
        assert get_current_invoice(self._refresh()) is None

    def test_transfer_shared_by_registrations(self) -> None:
        """A transfer paying several registrations is split by their invoices, and stays so if one is deleted."""
        other = self.create_registration(
            member=self.create_member(self.create_user(username="other", email="other@example.com")),
            run=self.run,
            ticket=self.ticket,
        )
        membership = get_user_membership(other.member, self.association.id)
        membership.compiled = True
        membership.save()
        sync_registration_invoice(self.registration.id)
        sync_registration_invoice(other.id)
        other_id = get_current_invoice(other)["id"]
        booking_id = self.fake.pay(502, 310)
        self.fake.invoices[other_id]["relatedBookings"] = list(self.fake.invoices[502]["relatedBookings"])

        assert sync_easyverein_payments() == 2
        booked = AccountingItemPayment.objects.order_by("-value").values_list("registration_id", "value")
        expected = [(self.registration.id, Decimal(210)), (other.id, Decimal(100))]
        assert list(booked) == expected

        # A correction of one of them, linked to the same transfer, takes nothing from the other
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=30)
        sync_registration_invoice(self.registration.id)
        assert self.fake.patches[-1][1] == {"relatedBookings": [booking_id]}
        assert sync_easyverein_payments() == 0
        del self.fake.invoices[other_id]
        assert self._refresh_payments() is False
        assert get_invoice_state(self._refresh())["booked"] == 210.0

    def test_booking_moved_to_another_invoice(self) -> None:
        """A booking taken off the invoice does not pay the registration anymore."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        sync_easyverein_payments()
        self.fake.invoices[600] = {"id": 600, "relatedBookings": self.fake.invoices[502].pop("relatedBookings")}
        sync_easyverein_payments()
        values = AccountingItemPayment.objects.filter(registration=self.registration).values_list("value", flat=True)
        assert sorted(values) == [Decimal(-210), Decimal(210)]

    def test_failed_cancellation_of_deleted_registration_is_retried(self) -> None:
        """The invoice of a deleted registration is cancelled by the daily sync if EasyVerein failed before."""
        sync_registration_invoice(self.registration.id)
        with (
            patch(f"{INVOICE_MODULE}._cancel_invoice", side_effect=EasyvereinError("down")),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self._refresh().delete()
        assert "cancelInvoice" not in self.fake.invoices[502]
        assert get_invoice_state(self.registration)["resync"]

        sync_easyverein_payments()
        assert self.fake.invoices[502]["cancelInvoice"]
        assert "resync" not in get_invoice_state(self.registration)

    def test_unknown_organization_issues_nothing(self) -> None:
        """While EasyVerein does not tell its organization, nobody is invoiced as a guest by mistake."""
        save_single_config(self.association, "easyverein_orgs", "")

        def no_organization(client: Any, path: str, params: dict | None = None) -> dict:
            if path == "organization":
                assert not client.interactive
                msg = "rate limited"
                raise EasyvereinError(msg, status=429)
            return self.fake.get(client, path, params)

        save_single_config(self.registration.member, "easyverein_member_id", "")
        with patch.object(EasyvereinClient, "get", new=no_organization):
            sync_registration_invoice(self.registration.id)
        assert self.fake.posts == []

        sync_registration_invoice(self.registration.id)
        assert get_current_invoice(self._refresh())["number"] == self.number(1)

    def test_no_row_locked_during_requests(self) -> None:
        """The requests to EasyVerein are made out of the short transactions that lock the registration."""
        depths = []

        def tracked(client: Any, path: str, payload: dict | None = None) -> dict:
            depths.append(len(connection.savepoint_ids))
            return self.fake.post(client, path, payload)

        outside = len(connection.savepoint_ids)
        with patch.object(EasyvereinClient, "post", new=tracked):
            sync_registration_invoice(self.registration.id)
        assert set(depths) == {outside}

    def test_busy_sync_is_tried_again(self) -> None:
        """A sync finding another one running books nothing, issues nothing and is tried again."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        with (
            patch(f"{INVOICE_MODULE}.exclusive_lock", new=busy_lock),
            patch(f"{INVOICE_MODULE}.BUSY_RETRY_ATTEMPTS", 2),
            patch(f"{INVOICE_MODULE}._sync_registration_invoice", return_value=EasyvereinBusyError("busy")) as attempts,
        ):
            assert sync_easyverein_payments() == 0
            sync_registration_invoice(self.registration.id)
        assert attempts.call_count == 3
        assert sync_easyverein_payments() == 1

    def test_document_saved_before_its_request(self) -> None:
        """An unexpected crash while issuing leaves the number tracked: the invoice is not issued twice."""

        def crash(client: Any, path: str, payload: dict | None = None) -> dict:
            result = self.fake.post(client, path, payload)
            if path == "invoice/create-invoice":
                assert get_invoice_state(self._refresh())["pending_number"] == self.number(1)
                msg = "crash"
                raise RuntimeError(msg)
            return result

        with patch.object(EasyvereinClient, "post", new=crash), self.assertRaises(RuntimeError):
            sync_registration_invoice(self.registration.id)
        sync_registration_invoice(self.registration.id)
        assert self.fake.paths().count("invoice/create-invoice") == 1
        assert get_current_invoice(self._refresh())["id"] == 502

    def test_invoice_mailed_after_the_approval(self) -> None:
        """Who waits for the approval is mailed at once, and gets the first invoice in a second mail."""
        self._enable_event_feature("membership")
        Registration.objects.filter(pk=self.registration.pk).update(modified=1)
        with self._pdf_available():
            with self.captureOnCommitCallbacks(execute=True):
                update_registration_status(self._refresh())
            assert [mail.extra_attachments for mail in self._participant_mails()] == [[]]

            Membership.objects.filter(member_id=self.registration.member_id).update(date=timezone.localdate())
            sync_registration_invoice(self.registration.id)
            sync_registration_invoice(self.registration.id)
        mails = self._participant_mails()
        assert len(mails) == 2
        assert [name for _path, name in mails[1].extra_attachments] == [f"{self.number(1)}.pdf"]

    def test_provisional_registration_gets_only_the_invoice(self) -> None:
        """A registration to confirm with the payment is mailed its invoice, and nothing without one."""
        self._enable_event_feature("payment")
        Registration.objects.filter(pk=self.registration.pk).update(modified=1, tot_iscr=210)
        with self._pdf_available():
            with self.captureOnCommitCallbacks(execute=True):
                update_registration_status(self._refresh())
            assert self._participant_mails() == []
            sync_registration_invoice(self.registration.id)
            assert len(self._participant_mails()) == 1
            with self.captureOnCommitCallbacks(execute=True):
                update_registration_status(self._refresh())
        assert len(self._participant_mails()) == 1

    def test_mails_checked_again_when_another_worker_sends(self) -> None:
        """A sender finding the lock taken checks again later, as the other one may have read older documents."""
        Registration.objects.filter(pk=self.registration.pk).update(modified=1)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_status(self._refresh())
        cache.set(f"easyverein_mails_lock_{self.registration.id}", 1)
        with patch("larpmanager.utils.services.easyverein.mail._retry_waiting_mails") as retry:
            send_waiting_registration_mails(self.registration.id)
        retry.assert_called_once_with(self.registration.id, 1, schedule=30)

    def test_single_cancellation_refunds_once(self) -> None:
        """The refund page leaves out the money paid in EasyVerein, and refuses to refund it."""
        self._enable_event_feature("credits")
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 150)
        sync_easyverein_payments()
        self._add_payment(60)
        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date=timezone.now())
        self.client.force_login(self.registration.member.user)
        slug = self.run.get_slug()
        url = reverse("orga_cancellation_refund", args=[slug, self.registration.uuid])
        views = "larpmanager.views.orga.registration"

        def context(*_args: Any) -> dict:
            return {"run": self.run, "event": self.run.event, "association_id": self.association.id, "features": {}}

        with (
            patch(f"{views}.check_event_context", side_effect=context),
            patch(f"{views}.render", return_value=HttpResponse()) as render,
        ):
            self.client.get(reverse("orga_cancellations", args=[slug]))
            listed = render.call_args.args[2]["list"]
            assert [(reg.payments["a"], reg.easyverein_booked) for reg in listed] == [(60, 150)]

            self.client.get(url)
            assert render.call_args.args[2]["registration"].payments["a"] == 60
            self.client.post(url, {"inp_credit": "210"})
            assert not AccountingItemOther.objects.filter(run=self.run).exists()
            self.client.post(url, {"inp_credit": "60"})
        assert [item.value for item in AccountingItemOther.objects.filter(run=self.run)] == [Decimal(60)]

    def _end_run_long_ago(self, development: str = DevelopStatus.DONE) -> None:
        """Move the test run to the past, with the given status."""
        today = timezone.localdate()
        Run.objects.filter(pk=self.run.pk).update(
            start=today - timedelta(days=40), end=today - timedelta(days=35), development=development
        )

    def test_cancelled_registration_open_until_paid_back(self) -> None:
        """A cancelled registration is followed until its payment is paid back, and closed at once if never paid."""
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210)
        sync_registration_invoice(self.registration.id)
        booking_id = self.fake.pay(502, 210)
        sync_easyverein_payments()
        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date=timezone.now())
        sync_registration_invoice(self.registration.id)
        self._end_run_long_ago()
        sync_easyverein_payments()
        assert not EasyvereinRegistration.objects.get(registration=self.registration).closed

        refund = get_current_invoice(self._refresh())
        assert refund["linked"] == [booking_id]
        self.fake.pay(refund["id"], -210)
        assert sync_easyverein_payments() == 1
        assert self._refresh().tot_payed == 0
        assert EasyvereinRegistration.objects.get(registration=self.registration).closed

    def test_unpaid_cancelled_registration_is_closed(self) -> None:
        """A registration cancelled without payments is not followed after its run."""
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210)
        sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date=timezone.now())
        sync_registration_invoice(self.registration.id)
        self._end_run_long_ago()
        sync_easyverein_payments()
        assert EasyvereinRegistration.objects.get(registration=self.registration).closed

    def test_payment_after_the_run_is_concluded(self) -> None:
        """A payment booked after the run is concluded counts as paid, the fee staying as it is."""
        Registration.objects.filter(pk=self.registration.pk).update(tot_iscr=210)
        sync_registration_invoice(self.registration.id)
        self._end_run_long_ago()
        RegistrationTicket.objects.filter(pk=self.ticket.pk).update(price=Decimal(500))
        self.fake.pay(502, 210)
        assert sync_easyverein_payments() == 1
        registration = self._refresh()
        assert (registration.tot_iscr, registration.tot_payed) == (Decimal(210), Decimal(210))
        assert registration.payment_date

    def test_credit_note_tells_what_is_paid_back(self) -> None:
        """A credit note promises only the money overpaid, not what was still to pay."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 100)
        Registration.objects.filter(pk=self.registration.pk).update(pay_what=0)
        with patch(f"{INVOICE_MODULE}.INVOICE_LANGUAGE", "en"):
            sync_registration_invoice(self.registration.id)
        note = self.fake.posts[-1][1]
        assert (note["kind"], note["totalPrice"]) == ("expense", 10.0)
        with translation.override("en"):
            assert _refund_text(Decimal(0), Decimal(10)) != _refund_text(Decimal(10), Decimal(10))
            assert "100.00" in _refund_text(Decimal(100), Decimal(200))
        assert note["closingDescription"] != "Den Betrag \u00fcberweisen wir dir zur\u00fcck."

        with patch(f"{INVOICE_MODULE}._refund_text", side_effect=_refund_text) as text:
            Registration.objects.filter(pk=self.registration.pk).update(cancellation_date=timezone.now())
            sync_registration_invoice(self.registration.id)
        text.assert_called_once_with(Decimal(100), Decimal(200))

    def test_no_transfer_instructions_for_direct_debit(self) -> None:
        """Who pays by direct debit sees no instructions for a transfer."""
        save_single_config(self.association, "easyverein_payment_info", "Transfer {amount}")
        with patch(f"{INVOICE_MODULE}.is_easyverein_association_member", return_value=True):
            sync_registration_invoice(self.registration.id)
        display = get_invoice_display(self._refresh())
        assert (display["debit"], display["payment_info"]) == (True, "")

    def test_cancellation_addressed_to_the_invoiced_member(self) -> None:
        """The invoice of a member replaced by another is cancelled to its own contact."""
        sync_registration_invoice(self.registration.id)
        other = self.create_member(self.create_user(username="other", email="other@example.com"))
        membership = get_user_membership(other, self.association.id)
        membership.compiled = True
        membership.save()
        Registration.objects.filter(pk=self.registration.pk).update(member=other)
        sync_registration_invoice(self.registration.id)
        cancellation = next(payload for path, payload in self.fake.posts if path == "invoice")
        issued = [payload for path, payload in self.fake.posts if path == "invoice/create-invoice"]
        assert cancellation["relatedAddress"] == issued[0]["relatedAddress"]
        assert issued[1]["relatedAddress"] != issued[0]["relatedAddress"]

    def test_mail_without_invoice_when_it_cannot_be_issued(self) -> None:
        """After some failures the mail goes without invoice and the organization is told; the invoice follows."""
        Registration.objects.filter(pk=self.registration.pk).update(modified=1)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_status(self._refresh())
        self.association.main_mail = "board@example.com"
        self.association.save()
        self.fake.fail_invoices = True
        with (
            patch(f"{INVOICE_MODULE}.FAILED_RETRY_ATTEMPTS", 2),
            patch(f"{INVOICE_MODULE}._apply_changes", side_effect=EasyvereinError("bad account")) as attempts,
        ):
            sync_registration_invoice(self.registration.id)
        assert attempts.call_count == 3
        assert [mail.extra_attachments for mail in self._participant_mails()] == [[]]
        sync_registration_invoice(self.registration.id)
        notices = EmailContent.objects.filter(recipients__recipient="board@example.com")
        assert notices.count() == 1
        assert "bad account" in notices.get().body

        self.fake.fail_invoices = False
        with self._pdf_available():
            sync_registration_invoice(self.registration.id)
        mails = self._participant_mails()
        assert len(mails) == 2
        assert [name for _path, name in mails[1].extra_attachments] == [f"{self.number(1)}.pdf"]

    def test_cancellation_of_a_provisional_registration_with_invoice(self) -> None:
        """Who got an invoice to pay is told when the registration is cancelled or deleted, not to pay it."""
        self._enable_event_feature("payment")
        Registration.objects.filter(pk=self.registration.pk).update(modified=1, tot_iscr=210)
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_cancellation(self._refresh())
        assert self._participant_mails() == []

        sync_registration_invoice(self.registration.id)
        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date=timezone.now())
        with self.captureOnCommitCallbacks(execute=True):
            update_registration_cancellation(self._refresh())
        sync_registration_invoice(self.registration.id)
        assert ["no longer valid" in mail.body for mail in self._participant_mails()] == [True]

        Registration.objects.filter(pk=self.registration.pk).update(cancellation_date=None)
        send_registration_deletion_email(self._refresh())
        assert ["no longer valid" in mail.body for mail in self._participant_mails()] == [True, True]

    def _redeem_as_other(self) -> Member:
        """Assign the registration to another member, as when a gift is redeemed."""
        other = self.create_member(self.create_user(username="other", email="other@example.com"))
        membership = get_user_membership(other, self.association.id)
        membership.compiled = True
        membership.save()
        Registration.objects.filter(pk=self.registration.pk).update(member=other)
        return other

    def test_documents_only_for_who_they_were_issued_to(self) -> None:
        """The invoice of who paid a gift is neither shown, served nor mailed to who redeems it."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        self._refresh_payments()
        other = self._redeem_as_other()
        with self._pdf_available():
            sync_registration_invoice(self.registration.id)
            registration = self._refresh()
            display = get_invoice_display(registration)
            assert not display["pending"]
            assert display["documents"] == []
            assert not has_member_documents(registration)
            assert get_invoice_pdf(registration) is None
            assert get_invoice_pdf(registration, 502) is None

            Registration.objects.filter(pk=self.registration.pk).update(modified=2)
            with self.captureOnCommitCallbacks(execute=True):
                update_registration_status(self._refresh())
            mails = EmailContent.objects.filter(recipients__recipient=other.email)
            assert [mail.extra_attachments for mail in mails] == [[]]

            # A later correction is issued to the new member, who gets only that one
            Registration.objects.filter(pk=self.registration.pk).update(pay_what=30)
            sync_registration_invoice(self.registration.id)
            documents = get_invoice_display(self._refresh())["documents"]
            assert [document["number"] for document in documents] == [self.number(2)]
            assert get_invoice_pdf(self._refresh())[0] == f"{self.number(2)}.pdf"

    def test_documents_tracked_without_member(self) -> None:
        """Documents tracked before without their member belong to the last synchronized one."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 210)
        self._refresh_payments()
        record = EasyvereinRegistration.objects.get(registration=self.registration)
        del record.state["invoices"][0]["member_id"]
        record.save()
        assert has_member_documents(self._refresh())
        self._redeem_as_other()
        sync_registration_invoice(self.registration.id)
        assert not has_member_documents(self._refresh())

    def test_cancellation_mail_waits_for_the_saved_cancellation(self) -> None:
        """The mail of a single cancellation is checked once the registration is saved as cancelled."""
        sync_registration_invoice(self.registration.id)
        seen = []

        def check(registration_id: int, **_kwargs: Any) -> None:
            seen.append(Registration.objects.get(pk=registration_id).cancellation_date is not None)

        with (
            patch("larpmanager.utils.services.easyverein.mail.send_waiting_registration_mails", side_effect=check),
            patch("larpmanager.accounting.registration.reset_event_links") as last_step,
            self.captureOnCommitCallbacks(execute=True),
        ):
            last_step.side_effect = lambda *_args: seen.append(len(connection.savepoint_ids) > 1)
            cancel_reg(self._refresh())
        # Still in its transaction at the last step, then checked as cancelled
        assert len(seen) > 1
        assert all(seen)

    def test_contact_deleted_in_easyverein(self) -> None:
        """A contact deleted in EasyVerein is created again, so that the invoice can be issued."""
        member = self.registration.member
        for suffix, value in (("id", "123"), ("owned", "True"), ("hash", "old")):
            save_single_config(member, f"easyverein_contact_{suffix}_{ORG}", value)
        self.fake.gone.add("contact-details/123")
        sync_registration_invoice(self.registration.id)
        assert self.fake.paths() == ["contact-details", "invoice/create-invoice"]
        assert self.fake.posts[1][1]["relatedAddress"] == 501
        assert get_member_config(member.id, f"easyverein_contact_id_{ORG}") == "501"

    def test_no_payment_reminder_for_direct_debit(self) -> None:
        """Who pays by direct debit is not asked to pay; who makes a transfer is."""
        with patch(f"{INVOICE_MODULE}.is_easyverein_association_member", return_value=True):
            sync_registration_invoice(self.registration.id)
        with patch("larpmanager.mail.remind.my_send_mail") as mock_send:
            remember_pay(self._refresh())
            mock_send.assert_not_called()
            with locked_invoice_state(self.registration) as state:
                state["invoices"][0]["payment"] = "account"
            remember_pay(self._refresh())
            mock_send.assert_called_once()

    def test_description_of_booked_payments_is_fixed(self) -> None:
        """The description of a payment booked from EasyVerein cannot be edited, nor given to another payment."""
        sync_registration_invoice(self.registration.id)
        self.fake.pay(502, 100)
        self._refresh_payments()
        booked = AccountingItemPayment.objects.get(registration=self.registration)
        params = {"association_id": self.association.id, "features": {}, "run": self.run, "request": None}
        data = {"registration": self.registration.id, "value": "100", "pay": PaymentChoices.MONEY}

        form = OrgaPaymentForm({**data, "info": "Bank transfer"}, instance=booked, context=params)
        assert form.is_valid(), form.errors
        assert form.cleaned_data["info"] == f"EasyVerein {self.number(1)}"

        form = OrgaPaymentForm({**data, "info": "EasyVerein cash"}, context=params)
        assert "info" in form.errors
        form = OrgaPaymentForm({**data, "info": "Cash"}, context=params)
        assert "info" not in form.errors

    def test_payments_booked_before_the_reminders(self) -> None:
        """The daily job books the EasyVerein payments before checking who has to be reminded."""
        module = "larpmanager.management.commands.automate"
        order = []

        def stop(*_args: Any) -> None:
            order.append("association")
            raise InterruptedError

        skipped = ("clean_db", "clean_associations", "regenerate_missing_thumbnails", "reload_incomplete_registrations")
        with (
            patch.multiple(Command, **dict.fromkeys(skipped, MagicMock())),
            patch(f"{module}.delete_old_media_backups"),
            patch(f"{module}.sync_easyverein_members", side_effect=lambda: order.append("members")),
            patch(f"{module}.sync_easyverein_payments", side_effect=lambda: order.append("payments")),
            patch.object(Command, "check_association", side_effect=stop),
            self.assertRaises(InterruptedError),
        ):
            Command().go()
        assert order == ["members", "payments", "association"]
