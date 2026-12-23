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

"""Registration invoices in EasyVerein, and payments reconciled there.

Each registration gets an EasyVerein invoice with one item per ticket, donation,
option, discount and surcharge. When the registration changes, the invoice is
cancelled and a new one is issued. EasyVerein is the only source of payments:
the amounts it reconciles on the invoices are booked as registration payments.

The invoices of a registration are tracked in its EasyvereinRegistration, locked
while they are changed so that concurrent syncs never book a payment twice.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import qrcode
import requests
from django.core.cache import cache
from django.db import models, transaction
from django.utils import timezone, translation
from django.utils.html import escape, format_html, linebreaks
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _

from larpmanager.accounting.base import get_registration_quantities
from larpmanager.cache.basic import get_run_basic_cache
from larpmanager.cache.config import (
    get_association_config,
    get_event_config,
    get_member_config,
    reset_element_configs,
    save_single_config,
    save_single_config_by_id,
)
from larpmanager.models.accounting import AccountingItemDiscount, AccountingItemPayment, PaymentChoices
from larpmanager.models.association import Association, AssociationConfig
from larpmanager.models.form import BaseQuestionType, RegistrationChoice
from larpmanager.models.member import Member, Membership
from larpmanager.models.miscellanea import EasyvereinRegistration
from larpmanager.models.registration import Registration
from larpmanager.templatetags.show_tags import _sanitize_html
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.services.easyverein.client import EasyvereinClient, EasyvereinError, is_easyverein_active
from larpmanager.utils.services.easyverein.member import (
    contact_config_name,
    country_name,
    is_easyverein_association_member,
    is_easyverein_department_member,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

SEQUENCE_CONFIG_PREFIX = "easyverein_invoice_sequence_"
INVOICES_SINCE_CONFIG = "easyverein_invoices_since"
# Registrations of runs ended since this many days, with nothing left to pay, are not synchronized anymore
CLOSE_AFTER_DAYS = 30
# Payments reconciled in EasyVerein are fetched at most this often when the payment page is opened
PAGE_REFRESH_SECONDS = 2 * 60
KIND_REVENUE = "revenue"
KIND_EXPENSE = "expense"
BILLING_ACCOUNT_CACHE_SECONDS = 24 * 60 * 60
EPC_QR_PLACEHOLDER = "{epc_qr}"
# EasyVerein is a German service: invoice texts do not depend on who triggers them
INVOICE_LANGUAGE = "de"
BANK_ACCOUNT_PLACEHOLDERS = ("{iban}", "{bic}", "{account_holder}")
# Formatting of the rich text editor kept in the payment instructions (alignment, table layout)
PAYMENT_INFO_EXTRA_ATTRS = {
    "*": {"style"},
    "table": {"border", "cellpadding", "cellspacing", "width"},
    "td": {"align", "valign", "width"},
    "th": {"align", "valign", "width"},
}
INVOICE_PDF_MAX_SIZE = 10 * 1024 * 1024
INVOICE_PDF_TIMEOUT = 30


def is_easyverein_invoicing(association_id: int) -> bool:
    """Return whether registration invoices are issued in EasyVerein for the organization."""
    return is_easyverein_active(association_id) and bool(get_association_config(association_id, "easyverein_invoices"))


def _decimal(value: Any) -> Decimal:
    """Convert a value to Decimal, defaulting to zero."""
    try:
        return Decimal(str(value or 0))
    except InvalidOperation:
        return Decimal(0)


def next_invoice_number(association_id: int, prefix: str) -> str:
    """Return the next invoice number of the organization: prefix, year and a yearly running number."""
    year = timezone.localdate().year
    with transaction.atomic():
        config, _created = AssociationConfig.objects.select_for_update().get_or_create(
            association_id=association_id,
            name=f"{SEQUENCE_CONFIG_PREFIX}{year}",
            deleted=None,
            defaults={"value": "0"},
        )
        sequence = int(_decimal(config.value)) + 1
        config.value = str(sequence)
        config.save()
    reset_element_configs(association_id, "association")
    return f"{prefix}{year}-{sequence}"


def _normalize_state(raw: Any, registration: Registration) -> dict:
    """Return a tracked state with its default keys."""
    state = dict(raw) if isinstance(raw, dict) else {}
    state.setdefault("invoices", [])
    state.setdefault("member_id", registration.member_id)
    state.setdefault("booked", 0.0)
    return state


def get_invoice_state(registration: Registration) -> dict:
    """Return the tracked EasyVerein documents of a registration, to read: changes go through locked_invoice_state."""
    raw = EasyvereinRegistration.objects.filter(registration_id=registration.id).values_list("state", flat=True).first()
    return _normalize_state(raw, registration)


@contextmanager
def locked_invoice_state(registration: Registration, *, skip_locked: bool = False) -> Iterator[dict | None]:
    """Yield the tracked state of a registration, locked against concurrent changes, and save it on exit.

    The state is read inside the lock, so it is never older than the last change; payments
    booked meanwhile are saved in the same transaction. With skip_locked, None is yielded
    when another sync holds the lock. An exception discards the changes to the state.
    """
    with transaction.atomic():
        EasyvereinRegistration.objects.get_or_create(registration_id=registration.id)
        record = (
            EasyvereinRegistration.objects.select_for_update(skip_locked=skip_locked)
            .filter(registration_id=registration.id)
            .first()
        )
        if record is None:
            yield None
            return
        state = _normalize_state(record.state, registration)
        yield state
        record.state = state
        record.closed = bool(state.get("closed"))
        record.save(update_fields=["state", "closed", "updated"])


def _active_documents(state: dict) -> list[dict]:
    """Return the documents of a tracked state that are not cancelled: invoices and corrections."""
    return [document for document in state["invoices"] if not document.get("cancelled")]


def _current_invoice(state: dict) -> dict | None:
    """Return the last document of a tracked state that is not cancelled."""
    active = _active_documents(state)
    return active[-1] if active else None


def get_current_invoice(registration: Registration) -> dict | None:
    """Return the last EasyVerein document of a registration that is not cancelled."""
    return _current_invoice(get_invoice_state(registration))


def build_invoice_items(
    registration: Registration, association_id: int, language: str = INVOICE_LANGUAGE
) -> list[dict]:
    """Build the invoice items of a registration; their total matches the registration fee.

    Each item has a "key" naming its source (ticket, option, discount...): changes are
    detected on keys and amounts, never on the titles, which are translated. The key
    is removed and the billing account added when sending, as it needs an API lookup.
    """
    with translation.override(language):
        return _build_invoice_items(registration, association_id)


def _build_invoice_items(registration: Registration, association_id: int) -> list[dict]:
    """Build the invoice items of a registration in the active language."""
    # VAT rates of the VAT feature: one for the ticket, one for the registration options
    ticket_tax = float(_decimal(get_association_config(association_id, "vat_ticket")))
    options_tax = float(_decimal(get_association_config(association_id, "vat_options")))
    defaults: dict[str, Any] = {"taxRate": ticket_tax, "gross": True}
    sphere = get_association_config(association_id, "easyverein_sphere")
    if sphere:
        defaults["sphere"] = int(sphere)

    event_name = str(registration.run)
    items = []

    if registration.ticket and registration.ticket.price:
        items.append(
            {
                "key": f"ticket:{registration.ticket.uuid}",
                "title": f"{event_name}: {registration.ticket.name}"[:300],
                "quantity": 1 + (registration.additionals or 0),
                "unitPrice": float(registration.ticket.price),
            }
        )

    if registration.pay_what:
        items.append(
            {
                "key": "pay_what",
                "title": _("Voluntary donation"),
                "quantity": 1,
                "unitPrice": float(registration.pay_what),
            }
        )

    choices = RegistrationChoice.objects.filter(
        registration=registration,
        question__typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE],
        option__price__gt=0,
    ).select_related("question", "option")
    items.extend(
        {
            "key": f"option:{choice.option.uuid}",
            "taxRate": options_tax,
            "title": f"{choice.question.name}: {choice.option.name}"[:300],
            "quantity": 1,
            "unitPrice": float(choice.option.price),
        }
        for choice in choices.order_by("question__order", "option__order")
    )

    items.extend(
        {
            "key": f"quantity:{question.uuid}",
            "taxRate": options_tax,
            "title": question.name[:300],
            "quantity": quantity,
            "unitPrice": float(unit_price),
        }
        for question, unit_price, quantity in get_registration_quantities(registration)
    )

    if not registration.redeem_code:
        discounts = AccountingItemDiscount.objects.filter(registration=registration).select_related("disc")
        items.extend(
            {
                "key": f"discount:{item.disc_id}",
                "title": (_("Discount") + f": {item.disc.name}")[:300],
                "quantity": 1,
                "unitPrice": -float(item.deducted),
            }
            for item in discounts
        )

    if registration.surcharge:
        items.append(
            {"key": "surcharge", "title": _("Surcharge"), "quantity": 1, "unitPrice": float(registration.surcharge)}
        )

    return [{**defaults, **item} for item in items]


def get_billing_account_id(client: EasyvereinClient, account_number: str) -> int | None:
    """Return the EasyVerein id of a billing account given its number (cached for a day)."""
    if not account_number:
        return None
    cache_key = f"easyverein_billing_account_{client.association_id}_{account_number}"
    account_id = cache.get(cache_key)
    if account_id:
        return account_id
    results = client.get_all(
        "billing-account",
        {"number__gte": account_number, "number__lte": account_number, "query": "{id,number}"},
    )
    account_id = next((data["id"] for data in results if str(data.get("number")) == account_number), None)
    if not account_id:
        msg = f"EasyVerein billing account {account_number} not found"
        raise EasyvereinError(msg)
    cache.set(cache_key, account_id, BILLING_ACCOUNT_CACHE_SECONDS)
    return account_id


def get_bank_account_id(client: EasyvereinClient, value: str) -> int | None:
    """Return the EasyVerein id of a bank account given its id, IBAN, name or short name (cached for a day)."""
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    cache_key = f"easyverein_bank_account_{client.association_id}_{value}"
    account_id = cache.get(cache_key)
    if account_id:
        return account_id
    iban = re.sub(r"\s+", "", value).upper()
    for data in client.get_all("bank-account", {"query": "{id,IBAN,name,short}"}):
        if re.sub(r"\s+", "", data.get("IBAN") or "").upper() == iban or value in (data.get("name"), data.get("short")):
            account_id = data["id"]
            break
    if not account_id:
        msg = f"EasyVerein bank account {value} not found"
        raise EasyvereinError(msg)
    cache.set(cache_key, account_id, BILLING_ACCOUNT_CACHE_SECONDS)
    return account_id


def _items_total(items: list[dict]) -> Decimal:
    """Return the gross total of invoice items."""
    return sum((_decimal(item["unitPrice"]) * item["quantity"] for item in items), Decimal(0))


def _strip_keys(items: list[dict]) -> list[dict]:
    """Return the items as sent to EasyVerein, without their source key."""
    return [{name: value for name, value in item.items() if name != "key"} for item in items]


def _item_amount(item: dict) -> Decimal:
    """Return the gross amount of an invoice item."""
    return _decimal(item["unitPrice"]) * _decimal(item["quantity"])


def _amounts_by_key(items: list[dict]) -> dict[str, Decimal]:
    """Return the gross amount of the items by source key."""
    amounts: dict[str, Decimal] = {}
    for item in items:
        amounts[item["key"]] = amounts.get(item["key"], Decimal(0)) + _item_amount(item)
    return amounts


def _document_sign(document: dict) -> int:
    """Return how a document counts for the organization: revenue invoices add, expense invoices subtract."""
    return -1 if document.get("kind") == KIND_EXPENSE else 1


def _issued_amounts(state: dict) -> dict[str, Decimal]:
    """Return the amounts invoiced by source key: all the documents not cancelled, taken together."""
    issued: dict[str, Decimal] = {}
    for document in _active_documents(state):
        for key, amount in (document.get("amounts") or {}).items():
            issued[key] = issued.get(key, Decimal(0)) + _document_sign(document) * _decimal(amount)
    return issued


def _differences(expected: dict[str, Decimal], issued: dict[str, Decimal]) -> dict[str, Decimal]:
    """Return by source key the amounts still to invoice (positive) or to refund (negative)."""
    keys = dict.fromkeys([*expected, *issued])
    differences = {key: expected.get(key, Decimal(0)) - issued.get(key, Decimal(0)) for key in keys}
    return {key: difference for key, difference in differences.items() if difference}


def _item_template(key: str, items: list[dict], state: dict) -> dict:
    """Return title and accounting of the items of a source key, from the registration or the documents."""
    for item in items:
        if item["key"] == key:
            return item
    for document in reversed(state["invoices"]):
        for item in document.get("items", []):
            if item.get("key") == key:
                return item
    return {"key": key, "title": key}


def _difference_items(differences: dict[str, Decimal], items: list[dict], state: dict, sign: int) -> list[dict]:
    """Build the items of a correction document: one line by source key with its difference."""
    lines = []
    for key, difference in differences.items():
        template = _item_template(key, items, state)
        line = {name: value for name, value in template.items() if name not in ("billingAccount", "relatedInvoice")}
        line.update({"key": key, "quantity": 1, "unitPrice": float(difference * sign)})
        lines.append(line)
    return lines


def _payment_information(registration: Registration) -> str:
    """Return how the invoice is paid: by direct debit for association and department members, else by transfer.

    EasyVerein prints the matching closing text, the bank details for a transfer.
    """
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    member_id = registration.member_id
    if is_easyverein_association_member(member_id, association_id) or is_easyverein_department_member(
        member_id, association_id
    ):
        return "debit"
    return "account"


@translation.override(INVOICE_LANGUAGE)
def _invoice_payload(
    registration: Registration,
    contact_id: int,
    number: str,
    items: list[dict],
    bank_account_id: int | None,
    kind: str = KIND_REVENUE,
    corrected: list[str] | None = None,
) -> dict:
    """Build the create-invoice payload of a registration invoice, or of a correction of its invoices."""
    today = timezone.localdate().isoformat()
    description = _("Registration to %(event)s") % {"event": registration.run}
    if corrected:
        description = _("Change of the registration to %(event)s, correcting %(invoices)s") % {
            "event": registration.run,
            "invoices": ", ".join(corrected),
        }
    payload = {
        "invNumber": number,
        "relatedAddress": contact_id,
        "description": description,
        "totalPrice": float(_items_total(items)),
        "gross": True,
        "kind": kind,
        "isDraft": False,
        "isTemplate": False,
        "isRequest": False,
        "paymentInformation": _payment_information(registration),
        "date": today,
        "dateItHappend": today,
        "invoiceItems": items,
    }
    if bank_account_id:
        payload["bankAccount"] = bank_account_id
    if kind == KIND_EXPENSE:
        # The organization pays back: no transfer request, but a closing text saying so
        payload["paymentInformation"] = "nothing"
        payload["closingDescription"] = _("We will transfer the amount back to you.")
    return payload


def get_easyverein_contact_id(client: EasyvereinClient, member: Member) -> int:
    """Return the EasyVerein contact of a member, creating one for external guests.

    Linked members use the contact of their EasyVerein membership; guests are
    matched by email, or created from their profile.
    """
    org = client.org
    stored = _contact_config(member, org, "id")
    if stored:
        return int(stored)

    contact_id = None
    easyverein_member_id = get_member_config(member.id, "easyverein_member_id")
    if easyverein_member_id:
        data = client.get(f"member/{easyverein_member_id}", {"query": "{contactDetails{id}}"}) or {}
        contact_id = (data.get("contactDetails") or {}).get("id")

    if not contact_id and member.email:
        found = client.get("contact-details", {"primaryEmail": member.email, "query": "{id}", "limit": 1}) or {}
        results = found.get("results", []) if isinstance(found, dict) else found
        if results:
            contact_id = results[0]["id"]

    if not contact_id:
        payload = _contact_payload(member)
        contact_id = client.post("contact-details", payload)["id"]
        # Contacts created here belong to guests: they are kept updated from the profile
        save_single_config(member, contact_config_name(org, "owned"), "True")
        save_single_config(member, contact_config_name(org, "hash"), _payload_hash(payload))

    save_single_config(member, contact_config_name(org, "id"), str(contact_id))
    return int(contact_id)


def _contact_config(member: Member, org: str, suffix: str) -> str:
    """Return a config of the EasyVerein contact of a member in an organization."""
    return get_member_config(member.id, contact_config_name(org, suffix))


def waits_for_profile(member_id: int, association_id: int) -> bool:
    """Return whether the first invoice of a guest waits for the personal profile, so that it carries the address.

    EasyVerein members already have a contact with their address.
    """
    if get_member_config(member_id, "easyverein_member_id"):
        return False
    return not Membership.objects.filter(member_id=member_id, association_id=association_id, compiled=True).exists()


def queue_profile_invoices(member: Member, association_id: int) -> None:
    """Once committed, push the saved profile to the guest contact and issue the invoices that waited for it."""
    if not is_easyverein_invoicing(association_id):
        return
    member_id = member.id
    transaction.on_commit(lambda: _sync_profile_invoices(member_id, association_id))


def _sync_profile_invoices(member_id: int, association_id: int) -> None:
    """Update the guest contact of a member and issue the missing invoices of the member."""
    member = Member.objects.filter(pk=member_id).first()
    if not member:
        return
    try:
        update_guest_contact(EasyvereinClient(association_id), member)
    except EasyvereinError:
        logger.exception("EasyVerein contact update failed for member %s", member_id)
    sync_member_missing_invoices(member_id)


def _payload_hash(payload: dict) -> str:
    """Return a stable fingerprint of a contact payload."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def update_guest_contact(client: EasyvereinClient, member: Member) -> bool:
    """Push the profile of a guest to the EasyVerein contact created for them, when it changed (before invoicing).

    Only contacts created by LarpManager are updated: contacts of EasyVerein members,
    or found by email, are never modified.

    Returns:
        Whether the contact was updated.

    """
    org = client.org
    contact_id = _contact_config(member, org, "id")
    if not contact_id or not _contact_config(member, org, "owned"):
        return False
    if get_member_config(member.id, "easyverein_member_id"):
        return False
    payload = _contact_payload(member)
    payload_hash = _payload_hash(payload)
    if _contact_config(member, org, "hash") == payload_hash:
        return False
    client.patch(f"contact-details/{contact_id}", payload)
    save_single_config(member, contact_config_name(org, "hash"), payload_hash)
    return True


def _contact_payload(member: Member) -> dict:
    """Build the EasyVerein contact of an external guest from the profile."""
    payload = {
        "firstName": member.name or member.email,
        "familyName": member.surname or "-",
        "primaryEmail": member.email,
        "privateEmail": member.email,
        "_isCompany": False,
    }
    if member.phone_contact:
        payload["mobilePhone"] = str(member.phone_contact)
    if member.birth_date:
        payload["dateOfBirth"] = member.birth_date.isoformat()
    parts = (member.residence_address or "").split("|")
    if len(parts) == 6:  # noqa: PLR2004  # country|province|city|zip|street|number
        payload.update(
            {
                "country": country_name(parts[0]),
                "city": parts[2],
                "zip": parts[3],
                "street": f"{parts[4]} {parts[5]}".strip(),
            }
        )
    return payload


@translation.override(INVOICE_LANGUAGE)
def _cancel_invoice(client: EasyvereinClient, invoice: dict, contact_id: int, registration: Registration) -> None:
    """Issue a cancellation invoice of an EasyVerein invoice, freezing its reconciled amount.

    As in EasyVerein, the cancellation has kind "cancel" and repeats the items of
    the cancelled invoice with their positive amounts. EasyVerein only links a
    cancellation to the cancelled invoice (which then shows no open amount) when
    a draft is finalized, and fixes the open amount of the cancellation itself
    when it is created. So the cancellation is created as a draft with no amount,
    gets its items, and is finalized together with the link and its amount: like
    the cancellations made in EasyVerein, both then show no open amount. An
    invoice deleted or already cancelled in EasyVerein is not cancelled again.
    Both are then excluded from booking, as nothing is left to reconcile on them.
    """
    found = client.get_all(
        "invoice", {"id__in": str(invoice["id"]), "query": "{id,cancelInvoice,receiver,bankAccount}"}
    )
    if not found or found[0].get("cancelInvoice"):
        invoice["cancelled"] = True
        return

    today = timezone.localdate().isoformat()
    cancel_number = f"{invoice['number']}-S"
    # A draft created before, whose reply was lost, is finalized instead of created again
    draft = _find_invoice(client, cancel_number) or client.post(
        "invoice",
        {
            "invNumber": cancel_number,
            "relatedAddress": contact_id,
            "cancellationDescription": _("Registration to %(event)s changed or cancelled")
            % {"event": registration.run},
            "totalPrice": 0,
            "gross": True,
            "kind": "cancel",
            "isDraft": True,
            "paymentInformation": "nothing",
            "date": today,
            "dateItHappend": today,
        },
    )
    if not draft.get("invoiceItems"):
        for item in _strip_keys(invoice.get("items", [])):
            client.post("invoice-item", {**item, "relatedInvoice": draft["id"]})
    client.patch(
        f"invoice/{draft['id']}", {"isDraft": False, "canceledInvoice": invoice["id"], "totalPrice": invoice["total"]}
    )
    invoice["cancelled"] = True
    invoice["cancel_id"] = draft["id"]
    _exclude_from_booking(
        client,
        registration,
        [invoice["id"], draft["id"]],
        found[0].get("receiver") or str(registration.member),
        _reference_id(found[0].get("bankAccount")),
    )


def _find_invoice(client: EasyvereinClient, number: str) -> dict | None:
    """Return the EasyVerein invoice with the given number, None if there is none.

    EasyVerein refuses a second invoice with the same number: an invoice created by a request
    whose reply was lost is taken over instead of being created again.
    """
    found = client.get_all("invoice", {"invNumber__in": number, "query": "{id,invNumber,invoiceItems}"})
    return next((invoice for invoice in found if invoice.get("invNumber") == number), None)


def _exclude_from_booking(
    client: EasyvereinClient,
    registration: Registration,
    invoice_ids: list[int],
    receiver: str,
    bank_account_id: int | None,
) -> None:
    """Exclude invoices from booking, as EasyVerein does: with a booking of no amount linked to them.

    The booking is on the bank account of the invoice, in the booking project of the event,
    with a purpose telling why it has no amount.
    """
    payload = {
        "amount": "0.00",
        "relatedInvoice": invoice_ids,
        "receiver": receiver[:500],
        "description": _("0 EUR booking to settle an automatically cancelled invoice"),
        "date": timezone.now().isoformat(timespec="seconds"),
    }
    if bank_account_id:
        payload["bankAccount"] = bank_account_id
    try:
        project_id = _event_booking_project_id(client, registration)
    except EasyvereinError:
        # The payment sync assigns it once the project is fixed
        logger.warning("Booking project of the event of registration %s not found", registration.id)
        project_id = None
    if project_id:
        payload["bookingProject"] = project_id
    try:
        client.post("booking", payload)
    except EasyvereinError:
        logger.warning("Cannot exclude the EasyVerein invoices %s from booking", invoice_ids)


def _expected_items(registration: Registration, association_id: int) -> list[dict]:
    """Return the items the invoices of a registration should have, none if it is cancelled."""
    active = not registration.deleted and not registration.cancellation_date
    return build_invoice_items(registration, association_id) if active else []


@background_auto(queue="easyverein", skip_duplicates=True)
def sync_registration_invoice(registration_id: int) -> None:
    """Bring the EasyVerein documents of a registration in line with its fee, then send the mails waiting for them."""
    _sync_registration_invoice(registration_id)
    # Imported here: the mails of the registrations import these services
    from larpmanager.utils.services.easyverein.mail import send_waiting_registration_mails  # noqa: PLC0415

    send_waiting_registration_mails(registration_id)


def _sync_registration_invoice(registration_id: int) -> None:
    """Bring the EasyVerein documents of a registration in line with its current fee.

    All the documents of the registration are taken together. While nothing is paid,
    a change cancels them and issues a new invoice. Once something is paid, invoices
    cannot change anymore: the difference is issued as a correction, a revenue
    invoice if positive or an expense invoice if negative, linked to the payments of
    the registration so that EasyVerein computes the open amount on all of them.
    The first invoice is issued only to registrations allowed by may_issue_first_invoice.
    """
    registration = (
        Registration.all_objects.select_related("ticket", "run", "run__event").filter(pk=registration_id).first()
    )
    if not registration:
        return
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        return
    items = _expected_items(registration, association_id)
    if not get_invoice_state(registration)["invoices"] and not may_issue_first_invoice(registration, items):
        return

    with locked_invoice_state(registration) as state:
        _sync_locked_invoice(registration, association_id, state, items)


def _sync_locked_invoice(registration: Registration, association_id: int, state: dict, items: list[dict]) -> None:
    """Bring the documents of the locked state of a registration in line with its fee."""
    if state["invoices"]:
        # Follow first what was deleted or undone in EasyVerein
        try:
            _reconcile_documents(EasyvereinClient(association_id), state)
        except EasyvereinError:
            logger.exception("EasyVerein invoice sync failed for registration %s", registration.id)
            return
    differences = _differences(_amounts_by_key(items), _issued_amounts(state))
    member_changed = state["member_id"] != registration.member_id
    if not differences and not member_changed:
        return
    # A changed registration is synchronized again, also after its run ended
    state["closed"] = False
    if not _active_documents(state) and not may_issue_first_invoice(registration, items):
        return

    try:
        _apply_changes(EasyvereinClient(association_id), state, registration, items, differences)
        state["member_id"] = registration.member_id
    except EasyvereinError:
        logger.exception("EasyVerein invoice sync failed for registration %s", registration.id)
    finally:
        state["association_id"] = association_id


def get_invoices_since(association_id: int) -> date:
    """Return the day since which registrations get EasyVerein invoices: the day invoicing was first used.

    Older registrations (e.g. paid before invoicing was turned on) never get a first invoice.
    """
    value = str(get_association_config(association_id, INVOICES_SINCE_CONFIG) or "")
    try:
        return date.fromisoformat(value)
    except ValueError:
        today = timezone.localdate()
        save_single_config_by_id(Association, association_id, INVOICES_SINCE_CONFIG, today.isoformat())
        return today


def may_issue_first_invoice(registration: Registration, items: list[dict]) -> bool:
    """Return whether a registration without documents gets its first invoice.

    It needs an amount to pay, a guest the filled in profile, the registration must date from
    invoicing on and its run must not have ended.
    """
    if not items or _items_total(items) <= 0:
        return False
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if waits_for_profile(registration.member_id, association_id):
        return False
    if timezone.localdate(registration.created) < get_invoices_since(association_id):
        return False
    end = registration.run.end or registration.run.start
    return not end or end >= timezone.localdate()


def _apply_changes(
    client: EasyvereinClient, state: dict, registration: Registration, items: list[dict], differences: dict
) -> None:
    """Cancel and reissue the documents while nothing is paid, else issue the difference as a correction."""
    member = Member.objects.get(pk=registration.member_id)
    contact_id = get_easyverein_contact_id(client, member)
    update_guest_contact(client, member)
    booked, booking_ids = _group_bookings(client, state)
    expenses = any(document.get("kind") == KIND_EXPENSE for document in _active_documents(state))
    if not booked and not booking_ids and not expenses:
        for document in _active_documents(state):
            _cancel_invoice(client, document, contact_id, registration)
        if items and _items_total(items) > 0:
            _issue_document(client, state, registration, contact_id, KIND_REVENUE, items)
    elif differences:
        _issue_correction(client, state, registration, contact_id, differences, items, booking_ids)


def _issue_document(
    client: EasyvereinClient,
    state: dict,
    registration: Registration,
    contact_id: int,
    kind: str,
    items: list[dict],
    corrected: list[str] | None = None,
) -> dict:
    """Issue an EasyVerein invoice of the registration with the given items, tracking it in the state."""
    association_id = state.get("association_id") or get_run_basic_cache(registration.run_id)["association_id"]
    sent_items = _strip_keys(items)
    account_number = str(get_association_config(association_id, "easyverein_billing_account") or "").strip()
    account_id = get_billing_account_id(client, account_number)
    if account_id:
        sent_items = [{**item, "billingAccount": account_id} for item in sent_items]
    bank_account_id = get_bank_account_id(
        client, str(get_association_config(association_id, "easyverein_bank_account") or "")
    )
    prefix = get_association_config(association_id, "easyverein_invoice_prefix")
    # Reserve the number first, so a failed request retries with it and leaves no gap
    number = state.get("pending_number")
    created = _find_invoice(client, number) if number else None
    if not created:
        number = number or next_invoice_number(association_id, prefix)
        state["pending_number"] = number
        created = client.post(
            "invoice/create-invoice",
            _invoice_payload(registration, contact_id, number, sent_items, bank_account_id, kind, corrected),
        )
    document = {
        "id": created["id"],
        "number": created.get("invNumber") or number,
        "kind": kind,
        "total": float(_items_total(items)),
        "items": [{**item, "billingAccount": account_id} if account_id else dict(item) for item in items],
        "amounts": {key: str(amount) for key, amount in _amounts_by_key(items).items()},
        # Not yet sent to the participant (documents tracked before have no flag and count as sent)
        "mailed": False,
    }
    state["invoices"].append(document)
    state.pop("pending_number", None)
    return document


def _issue_correction(
    client: EasyvereinClient,
    state: dict,
    registration: Registration,
    contact_id: int,
    differences: dict[str, Decimal],
    items: list[dict],
    booking_ids: list[int],
) -> None:
    """Issue the difference to the paid documents: a revenue invoice if positive, an expense invoice if negative."""
    total = sum(differences.values(), Decimal(0))
    kind = KIND_EXPENSE if total < 0 else KIND_REVENUE
    sign = -1 if kind == KIND_EXPENSE else 1
    corrected = [document["number"] for document in _active_documents(state)]
    lines = _difference_items(differences, items, state, sign)
    document = _issue_document(client, state, registration, contact_id, kind, lines, corrected)
    if booking_ids:
        # Linked to the payments, the open amount is computed on all the documents of the registration
        client.patch(f"invoice/{document['id']}", {"relatedBookings": booking_ids})


def _reference_id(value: Any) -> int | None:
    """Return the id of an EasyVerein reference, given as id or as URL."""
    match = re.search(r"(\d+)/?$", str(value or ""))
    return int(match.group(1)) if match else None


def _group_bookings(client: EasyvereinClient, state: dict) -> tuple[Decimal, list[int]]:
    """Return the net amount booked in EasyVerein on the documents of a registration, and those bookings."""
    return _paid_bookings(state, _related_bookings(client, state))


def _related_bookings(client: EasyvereinClient, state: dict) -> list[dict]:
    """Return the EasyVerein bookings on the documents of a registration, also those without amount."""
    ids = [str(document["id"]) for document in state["invoices"] if not document.get("deleted")]
    ids += [str(document["cancel_id"]) for document in state["invoices"] if document.get("cancel_id")]
    # Bookings seen before still count if their document was deleted: only a refund pays back
    booking_ids = {int(booking_id) for booking_id in state.get("booking_ids", [])}
    if ids:
        invoices = client.get_all("invoice", {"id__in": ",".join(ids), "query": "{id,relatedBookings}"})
        booking_ids |= {
            booking_id
            for invoice in invoices
            for reference in invoice.get("relatedBookings") or []
            if (booking_id := _reference_id(reference))
        }
    if not booking_ids:
        return []
    return client.get_all(
        "booking",
        {
            "id__in": ",".join(str(booking_id) for booking_id in sorted(booking_ids)),
            "query": "{id,amount,bookingProject}",
        },
    )


def _paid_bookings(state: dict, bookings: list[dict]) -> tuple[Decimal, list[int]]:
    """Return the net amount of the bookings and their ids, tracked in the state.

    Bookings without amount (exclusions from booking) are not counted.
    """
    paid = [booking for booking in bookings if _decimal(booking.get("amount"))]
    state["booking_ids"] = sorted(int(booking["id"]) for booking in paid)
    total = sum((_decimal(booking.get("amount")) for booking in paid), Decimal(0))
    return total, state["booking_ids"]


def find_booking_project_id(client: EasyvereinClient, short: str) -> int | None:
    """Return the EasyVerein id of the booking project with the given short name, None if there is none.

    Found ids are cached for a day.
    """
    short = (short or "").strip()
    if not short:
        return None
    cache_key = f"easyverein_booking_project_{client.association_id}_{short}"
    project_id = cache.get(cache_key)
    if project_id:
        return project_id
    projects = client.get_all("booking-project", {"query": "{id,short}"})
    project_id = next((data["id"] for data in projects if str(data.get("short") or "").strip() == short), None)
    if project_id:
        cache.set(cache_key, project_id, BILLING_ACCOUNT_CACHE_SECONDS)
    return project_id


def _event_booking_project_id(client: EasyvereinClient, registration: Registration) -> int | None:
    """Return the EasyVerein id of the booking project of the event of the registration, None if it has none.

    Raises:
        EasyvereinError: The event names a booking project that EasyVerein does not have.

    """
    event_id = get_run_basic_cache(registration.run_id)["event_id"]
    short = str(get_event_config(event_id, "easyverein_project") or "").strip()
    if not short:
        return None
    project_id = find_booking_project_id(client, short)
    if not project_id:
        msg = f"EasyVerein booking project {short} not found"
        raise EasyvereinError(msg)
    return project_id


def _assign_booking_project(client: EasyvereinClient, registration: Registration, bookings: list[dict]) -> None:
    """Assign the booking project of the event to the bookings of the registration that have none.

    Also the bookings without amount, e.g. of cancellations, get it. A project chosen in EasyVerein is kept.
    """
    unassigned = [booking for booking in bookings if not booking.get("bookingProject")]
    if not unassigned:
        return
    project_id = _event_booking_project_id(client, registration)
    if not project_id:
        return
    for booking in unassigned:
        client.patch(f"booking/{booking['id']}", {"bookingProject": project_id})


def queue_registration_invoice(registration: Registration) -> None:
    """Schedule the EasyVerein invoice sync of a registration once the transaction is committed."""
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        return
    registration_id = registration.id
    transaction.on_commit(lambda: sync_registration_invoice(registration_id))


def _book_payments(registration: Registration, state: dict, booked: Decimal) -> bool:
    """Book as registration payment (or refund, if negative) what was newly booked in EasyVerein.

    Returns:
        Whether a payment or refund was booked.

    """
    delta = booked - _decimal(state.get("booked"))
    if not delta:
        return False
    numbers = ", ".join(document["number"] for document in _active_documents(state))
    AccountingItemPayment.objects.create(
        member_id=registration.member_id,
        registration=registration,
        value=delta,
        pay=PaymentChoices.MONEY,
        info=f"EasyVerein {numbers}"[:150],
        association_id=state["association_id"],
    )
    state["booked"] = float(booked)
    return True


def sync_easyverein_payments() -> int:
    """Book the payments reconciled in EasyVerein on the tracked registration invoices not closed yet.

    Returns:
        Number of registrations with new payments.

    """
    records = EasyvereinRegistration.objects.filter(closed=False).values_list("registration_id", flat=True)
    registrations = Registration.objects.filter(pk__in=list(records)).select_related("run")

    by_association: dict[int, list[Registration]] = {}
    for registration in registrations:
        association_id = get_run_basic_cache(registration.run_id)["association_id"]
        by_association.setdefault(association_id, []).append(registration)

    updated = 0
    for association_id, association_registrations in by_association.items():
        if not is_easyverein_invoicing(association_id):
            continue
        try:
            client = EasyvereinClient(association_id)
        except EasyvereinError:
            logger.exception("EasyVerein client of association %s not usable", association_id)
            continue
        for registration in association_registrations:
            if _sync_registration_payments(client, registration, association_id):
                updated += 1
    return updated


def _sync_registration_payments(
    client: EasyvereinClient, registration: Registration, association_id: int, *, skip_locked: bool = False
) -> bool:
    """Book the payments reconciled in EasyVerein on the invoices of a registration; return whether any was booked.

    With skip_locked, nothing is done while another sync of the registration is running.
    """
    if not get_invoice_state(registration)["invoices"]:
        return False
    with locked_invoice_state(registration, skip_locked=skip_locked) as state:
        if state is None or not state["invoices"]:
            return False
        state.setdefault("association_id", association_id)
        try:
            reconciled = _reconcile_documents(client, state)
            bookings = _related_bookings(client, state)
        except EasyvereinError:
            logger.exception("EasyVerein payment sync failed for registration %s", registration.id)
            return False
        booked, _booking_ids = _paid_bookings(state, bookings)
        try:
            _assign_booking_project(client, registration, bookings)
        except EasyvereinError:
            # The payments are booked anyway: the project is assigned on the next sync
            logger.exception("EasyVerein booking project not assigned for registration %s", registration.id)
        changed = _book_payments(registration, state, booked)
        state["closed"] = not reconciled and _is_settled(registration)
    if reconciled:
        # Documents were deleted or their cancellation undone in EasyVerein: bring them in line again
        sync_registration_invoice(registration.id)
    return changed


def _is_settled(registration: Registration) -> bool:
    """Return whether nothing changes anymore on a registration: its run ended a while ago and nothing is open."""
    end = registration.run.end or registration.run.start
    if not end or end + timedelta(days=CLOSE_AFTER_DAYS) >= timezone.localdate():
        return False
    fresh = Registration.all_objects.filter(pk=registration.pk).values_list("tot_iscr", "tot_payed").first()
    return bool(fresh) and _decimal(fresh[1]) >= _decimal(fresh[0])


def _reconcile_documents(client: EasyvereinClient, state: dict) -> bool:
    """Follow in the tracked documents what was done on them in EasyVerein; return whether any changed.

    A document deleted in EasyVerein does not count anymore; an invoice whose
    cancellation was deleted counts again.
    """
    ids = [str(document["id"]) for document in state["invoices"] if not document.get("deleted")]
    if not ids:
        return False
    found = {
        str(invoice["id"]): invoice
        for invoice in client.get_all("invoice", {"id__in": ",".join(ids), "query": "{id,cancelInvoice}"})
    }
    changed = False
    for document in state["invoices"]:
        if document.get("deleted"):
            continue
        invoice = found.get(str(document["id"]))
        if invoice is None:
            document.update({"cancelled": True, "deleted": True})
            changed = True
        elif document.get("cancelled") and not invoice.get("cancelInvoice"):
            document["cancelled"] = False
            document.pop("cancel_id", None)
            changed = True
    return changed


def refresh_registration_payments(registration: Registration) -> bool:
    """Book right away the payments reconciled in EasyVerein on a registration (e.g. on its payment page).

    Runs at most every PAGE_REFRESH_SECONDS for a registration, with a short timeout and
    without waiting for rate limits or for another sync of the registration.
    """
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        return False
    if not cache.add(f"easyverein_payments_refresh_{registration.id}", 1, PAGE_REFRESH_SECONDS):
        return False
    try:
        client = EasyvereinClient(association_id, interactive=True)
    except EasyvereinError:
        return False
    return _sync_registration_payments(client, registration, association_id, skip_locked=True)


def _missing_invoice_registrations(registrations: Any) -> Any:
    """Restrict registrations to the active ones with something left to pay, of runs not ended."""
    today = timezone.localdate()
    return (
        registrations.filter(cancellation_date__isnull=True, tot_iscr__gt=0, tot_payed__lt=models.F("tot_iscr"))
        .filter(models.Q(run__end__gte=today) | models.Q(run__end__isnull=True, run__start__gte=today))
        .select_related("run")
    )


def _schedule_missing_invoice(registration: Registration, association_id: int) -> bool:
    """Schedule the first invoice of a registration that has none and may get it; return whether scheduled."""
    if not is_easyverein_invoicing(association_id) or get_current_invoice(registration) is not None:
        return False
    if not may_issue_first_invoice(registration, _expected_items(registration, association_id)):
        return False
    sync_registration_invoice(registration.id)
    return True


def sync_member_missing_invoices(member_id: int) -> int:
    """Issue the EasyVerein invoices missing on the registrations of a member that may get one."""
    scheduled = 0
    for registration in _missing_invoice_registrations(Registration.objects.filter(member_id=member_id)):
        association_id = get_run_basic_cache(registration.run_id)["association_id"]
        scheduled += _schedule_missing_invoice(registration, association_id)
    return scheduled


def sync_missing_invoices() -> int:
    """Issue the EasyVerein invoices missing on registrations that may get one (e.g. after an API failure).

    Returns:
        Number of registrations scheduled.

    """
    scheduled = 0
    association_ids = (
        _missing_invoice_registrations(Registration.objects.all())
        .values_list("run__event__association_id", flat=True)
        .distinct()
    )
    for association_id in association_ids:
        if not is_easyverein_invoicing(association_id):
            continue
        since = get_invoices_since(association_id)
        registrations = _missing_invoice_registrations(
            Registration.objects.filter(run__event__association_id=association_id, created__date__gte=since)
        )
        for registration in registrations:
            scheduled += _schedule_missing_invoice(registration, association_id)
    return scheduled


def get_invoice_display(registration: Registration) -> dict | None:
    """Return the data shown to the participant about the EasyVerein documents of a registration.

    Right after a registration is saved its documents are still being issued in the
    background: until then they are shown as pending, not the previous ones.
    """
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        return None
    state = get_invoice_state(registration)
    items = _expected_items(registration, association_id)
    active = _active_documents(state)
    pending = (
        not active
        or state["member_id"] != registration.member_id
        or bool(_differences(_amounts_by_key(items), _issued_amounts(state)))
    )
    if pending and (not items or _items_total(items) <= 0):
        return None
    open_amount = max(Decimal(0), _decimal(registration.tot_iscr) - _decimal(registration.tot_payed))
    if pending:
        return {
            "pending": True,
            "number": "",
            "documents": [],
            "total": _items_total(items),
            "open": open_amount,
            "payment_info": "",
        }
    documents = [
        {
            "id": document["id"],
            "number": document["number"],
            "refund": document.get("kind") == KIND_EXPENSE,
            "items": [
                {
                    "title": item["title"],
                    "quantity": item["quantity"],
                    "price": _decimal(item["unitPrice"]),
                    "total": _item_amount(item),
                }
                for item in document.get("items", [])
            ],
            "total": _decimal(document["total"]),
        }
        for document in active
    ]
    number = active[-1]["number"]
    payment_info = get_association_config(association_id, "easyverein_payment_info") or ""
    return {
        "pending": False,
        "number": number,
        "documents": documents,
        "total": _items_total(items),
        "open": open_amount,
        "payment_info": _render_payment_info(payment_info, association_id, number, open_amount),
    }


def _render_payment_info(text: str, association_id: int, number: str, amount: Decimal) -> str:
    """Render the formatted payment instructions, filling in the placeholders.

    {number} is the invoice number, {amount} the amount to pay, {iban}, {bic} and
    {account_holder} the configured bank account and {epc_qr} the EPC QR code
    (GiroCode) that banking apps scan to fill in the transfer.
    """
    if not text:
        return ""
    if not re.search(r"<[a-zA-Z/][^>]*>", text):
        # Plain text from before the rich text editor: keep its line breaks
        text = linebreaks(escape(text))
    html = _sanitize_html(text, PAYMENT_INFO_EXTRA_ATTRS)
    values = {"{number}": number, "{amount}": f"{amount:.2f}"}
    if any(key in html for key in BANK_ACCOUNT_PLACEHOLDERS) or EPC_QR_PLACEHOLDER in html:
        details = get_configured_bank_account(association_id)
        values.update(
            {
                "{iban}": _format_iban(details.get("IBAN") or ""),
                "{bic}": details.get("BIC") or "",
                "{account_holder}": details.get("accountHolder") or details.get("name") or "",
            }
        )
        if EPC_QR_PLACEHOLDER in html:
            html = html.replace(EPC_QR_PLACEHOLDER, epc_qr_image(details, number, amount))
    for key, value in values.items():
        html = html.replace(key, str(escape(value)))
    return mark_safe(html)  # noqa: S308  # user html sanitized above, values escaped, image built here


def _format_iban(iban: str) -> str:
    """Format an IBAN in groups of four characters."""
    compact = re.sub(r"\s+", "", iban).upper()
    return " ".join(compact[i : i + 4] for i in range(0, len(compact), 4))


def get_configured_bank_account(association_id: int) -> dict:
    """Return IBAN, BIC and holder of the bank account configured for the invoices, or {}."""
    try:
        client = EasyvereinClient(association_id, interactive=True)
        account_id = get_bank_account_id(
            client, str(get_association_config(association_id, "easyverein_bank_account") or "")
        )
        return get_bank_account_details(client, account_id) if account_id else {}
    except EasyvereinError:
        logger.warning("Cannot load the EasyVerein bank account of association %s", association_id)
        return {}


def get_bank_account_details(client: EasyvereinClient, account_id: int) -> dict:
    """Return IBAN, BIC and holder of an EasyVerein bank account (cached for a day)."""
    cache_key = f"easyverein_bank_account_details_{client.association_id}_{account_id}"
    details = cache.get(cache_key)
    if details is None:
        details = client.get(f"bank-account/{account_id}", {"query": "{IBAN,BIC,accountHolder,name}"}) or {}
        cache.set(cache_key, details, BILLING_ACCOUNT_CACHE_SECONDS)
    return details


def epc_qr_payload(holder: str, iban: str, bic: str, amount: Decimal, reference: str) -> str:
    """Build the EPC069-12 payload (GiroCode) of a SEPA credit transfer."""
    lines = [
        "BCD",
        "002",
        "1",
        "SCT",
        re.sub(r"\s+", "", bic or "").upper(),
        (holder or "")[:70],
        re.sub(r"\s+", "", iban or "").upper(),
        f"EUR{amount:.2f}" if amount > 0 else "",
        "",
        "",
        reference[:140],
    ]
    return "\n".join(lines)


def epc_qr_image(details: dict, number: str, amount: Decimal) -> str:
    """Return an <img> with the EPC QR code to pay an invoice, or "" if the bank account is unknown."""
    if not details.get("IBAN"):
        return ""
    holder = details.get("accountHolder") or details.get("name") or ""
    payload = epc_qr_payload(holder, details["IBAN"], details.get("BIC") or "", amount, number)
    image = qrcode.make(payload, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=6, border=2)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    data = base64.b64encode(buffer.getvalue()).decode()
    return format_html('<img class="epc-qr" src="data:image/png;base64,{}" alt="EPC QR code" />', data)


def safe_document_filename(number: str) -> str:
    """Return the file name of the PDF of a document: its number reduced to letters, digits, dots and dashes."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(number or "")).strip("._")
    return f"{name or 'invoice'}.pdf"


def get_invoice_pdf(registration: Registration, document_id: int | None = None) -> tuple[str, bytes] | None:
    """Return file name and content of the PDF of an EasyVerein document of a registration (by default the last).

    EasyVerein serves the PDF only with an API token, so it is downloaded here and
    passed on to the participant. None if there is no such document or no PDF yet.
    """
    display = get_invoice_display(registration)
    if not display or display["pending"]:
        return None
    active = _active_documents(get_invoice_state(registration))
    if document_id is not None:
        active = [document for document in active if str(document["id"]) == str(document_id)]
    if not active:
        return None
    document = active[-1]
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    try:
        content = _download_pdf(EasyvereinClient(association_id), document["id"])
    except (EasyvereinError, requests.RequestException):
        logger.exception("Cannot download the EasyVerein invoice of registration %s", registration.id)
        return None
    return (safe_document_filename(document["number"]), content) if content else None


def _download_pdf(client: EasyvereinClient, invoice_id: int) -> bytes | None:
    """Download the PDF of an EasyVerein invoice, only from EasyVerein itself and within the size limit."""
    data = client.get(f"invoice/{invoice_id}", {"query": "{path}"}) or {}
    url = data.get("path") or ""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != urlparse(client.base_url).netloc:
        return None
    response = client.session.get(
        url, headers={"Authorization": f"Bearer {client.token}"}, timeout=INVOICE_PDF_TIMEOUT, stream=True
    )
    response.raise_for_status()
    if not response.headers.get("Content-Type", "").startswith("application/pdf"):
        return None
    content = response.raw.read(INVOICE_PDF_MAX_SIZE + 1, decode_content=True)
    return content if len(content) <= INVOICE_PDF_MAX_SIZE else None
