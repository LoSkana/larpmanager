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

The invoices of a registration are tracked in its EasyvereinRegistration. Only one sync
of a registration runs at a time (exclusive_lock), so that a payment is never booked twice.
No row is locked during the requests to EasyVerein; where rows are locked, the registration
always comes before its EasyvereinRegistration, as the accounting locks it first.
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
import urllib3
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
from larpmanager.cache.feature import get_event_features
from larpmanager.models.accounting import (
    AccountingItemDiscount,
    AccountingItemPayment,
    AccountingItemTransaction,
    PaymentChoices,
)
from larpmanager.models.association import Association, AssociationConfig
from larpmanager.models.form import BaseQuestionType, RegistrationChoice
from larpmanager.models.member import Member, Membership
from larpmanager.models.miscellanea import EasyvereinRegistration
from larpmanager.models.registration import Registration
from larpmanager.utils.core.sanitize import _sanitize_html
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.services.easyverein.client import (
    EasyvereinBusyError,
    EasyvereinClient,
    EasyvereinError,
    exclusive_lock,
    get_easyverein_orgs,
    is_easyverein_active,
)
from larpmanager.utils.services.easyverein.member import (
    contact_config_name,
    country_name,
    is_easyverein_association_member,
    is_easyverein_department_member,
    is_linked_to_association,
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
# Numbers found already used by others in EasyVerein that one sync skips at most
NUMBER_ATTEMPTS = 50
# Name of the lock of the syncs of a registration; a sync finding it taken is tried again later, at most this often
INVOICE_LOCK = "invoice"
BUSY_RETRY_SECONDS = 30
BUSY_RETRY_ATTEMPTS = 20
# Key of the tracked state set while an invoice is still to be mailed, the mail of its change being already sent
INVOICE_MAIL_KEY = "invoice_mail"
# A failed sync is tried again after this delay, doubled each time, at most this often; then once a day
FAILED_RETRY_SECONDS = 5 * 60
FAILED_RETRY_ATTEMPTS = 3
PAYMENT_DEBIT = "debit"
PAYMENT_TRANSFER = "account"
# Start of the description of the payments booked from EasyVerein
BOOKING_INFO_PREFIX = "EasyVerein "
# Ids of invoices asked to EasyVerein in one request at most
INVOICE_IDS_CHUNK = 50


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
    for document in state["invoices"]:
        # Documents tracked without the member they were issued to belong to the last synchronized one
        document.setdefault("member_id", state["member_id"])
    return state


def get_invoice_state(registration: Registration) -> dict:
    """Return the tracked EasyVerein documents of a registration, to read: changes go through locked_invoice_state."""
    # The record is deleted along with its registration, but its documents are still to cancel
    records = EasyvereinRegistration.all_objects.filter(registration_id=registration.id)
    raw = records.values_list("state", flat=True).first()
    return _normalize_state(raw, registration)


def lock_invoice_record(registration: Registration) -> EasyvereinRegistration:
    """Lock and return the EasyVerein record of a registration, inside a transaction kept short.

    The registration is locked first, as the accounting does: the opposite order would deadlock with it.
    The record of a deleted registration is used too, as its invoices are to cancel.
    """
    Registration.all_objects.select_for_update().filter(pk=registration.id).values_list("pk", flat=True).first()
    EasyvereinRegistration.all_objects.get_or_create(registration_id=registration.id)
    return EasyvereinRegistration.all_objects.select_for_update().get(registration_id=registration.id)


def _save_record(record: EasyvereinRegistration, state: dict) -> None:
    """Save the state in the locked record of a registration; the one of a deleted registration stays deleted."""
    record.state = state
    record.closed = bool(state.get("closed"))
    record.save(keep_deleted=True, update_fields=["state", "closed", "updated"])


@contextmanager
def locked_invoice_state(registration: Registration) -> Iterator[dict]:
    """Yield the tracked state of a registration, its rows locked, and save it on exit.

    For quick changes only: no request to EasyVerein is made while the rows are locked.
    An exception discards the changes to the state.
    """
    with transaction.atomic():
        record = lock_invoice_record(registration)
        state = _normalize_state(record.state, registration)
        yield state
        _save_record(record, state)


def store_invoice_state(registration: Registration, state: dict) -> None:
    """Save the state changed by the running sync of a registration, keeping what the mails changed meanwhile."""
    with transaction.atomic():
        record = lock_invoice_record(registration)
        current = _normalize_state(record.state, registration)
        mailed = {document["id"] for document in current["invoices"] if document.get("mailed")}
        for document in state["invoices"]:
            if document["id"] in mailed:
                document["mailed"] = True
        state.pop(INVOICE_MAIL_KEY, None)
        if current.get(INVOICE_MAIL_KEY):
            state[INVOICE_MAIL_KEY] = True
        _save_record(record, state)


def _active_documents(state: dict) -> list[dict]:
    """Return the documents of a tracked state that are not cancelled: invoices and corrections."""
    return [document for document in state["invoices"] if not document.get("cancelled")]


def _member_documents(registration: Registration, documents: list[dict]) -> list[dict]:
    """Return the documents issued to the current member of a registration.

    Those issued to a previous one (e.g. who bought a gift) carry their name and address.
    """
    return [document for document in documents if document.get("member_id") == registration.member_id]


def has_member_documents(registration: Registration) -> bool:
    """Return whether there are EasyVerein documents to show to the current member of a registration."""
    return bool(_member_documents(registration, _active_documents(get_invoice_state(registration))))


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
    """Build the invoice items of a registration; their total is the fee minus what was paid in LarpManager.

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

    choices = (
        RegistrationChoice.objects.filter(
            registration=registration,
            question__typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE],
        )
        .exclude(option__price=0)
        .select_related("question", "option")
    )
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

    items = _cap_option_discounts(items, _decimal(registration.surcharge))

    if not registration.redeem_code:
        # As the registration fee, the total is never negative: discounts deduct at most what is left
        remaining = _items_total(items) + _decimal(registration.surcharge)
        discounts = AccountingItemDiscount.objects.filter(registration=registration).select_related("disc")
        for item in discounts.order_by("id"):
            deducted = min(_decimal(item.deducted), remaining)
            if not deducted:
                continue
            remaining -= deducted
            items.append(
                {
                    "key": f"discount:{item.disc_id}",
                    "title": (_("Discount") + f": {item.disc.name}")[:300],
                    "quantity": 1,
                    "unitPrice": -float(deducted),
                }
            )

    if registration.surcharge:
        items.append(
            {"key": "surcharge", "title": _("Surcharge"), "quantity": 1, "unitPrice": float(registration.surcharge)}
        )

    items.extend(_balance_items(registration, association_id, _items_total(items)))

    return [{**defaults, **item} for item in items]


def _cap_option_discounts(items: list[dict], surcharge: Decimal) -> list[dict]:
    """Keep option discounts from reducing the invoice below zero."""
    available = sum((_item_amount(item) for item in items if item["unitPrice"] > 0), surcharge)
    capped = []
    for item in items:
        amount = _item_amount(item)
        if amount < 0:
            deduction = min(-amount, max(available, Decimal(0)))
            if not deduction:
                continue
            available -= deduction
            if deduction < -amount:
                item["quantity"] = 1
                item["unitPrice"] = -float(deduction)
        capped.append(item)
    return capped


def _balance_items(registration: Registration, association_id: int, remaining: Decimal) -> list[dict]:
    """Return the items deducting what was already paid in LarpManager: tokens, credits and other money.

    The money booked from EasyVerein pays the invoices, so it is not deducted from them.
    """
    payments = AccountingItemPayment.objects.filter(registration=registration)
    money = payments.filter(pay=PaymentChoices.MONEY).exclude(info__startswith=BOOKING_INFO_PREFIX)
    # The fees charged to the participant do not pay the registration
    transactions = AccountingItemTransaction.objects.filter(registration=registration, user_burden=True)
    balances = (
        (
            "tokens",
            get_association_config(association_id, "tokens_name") or _("Tokens"),
            _values_sum(payments.filter(pay=PaymentChoices.TOKEN)),
        ),
        (
            "credits",
            get_association_config(association_id, "credits_name") or _("Credits"),
            _values_sum(payments.filter(pay=PaymentChoices.CREDIT)),
        ),
        ("money", _("Payments received"), _values_sum(money) - _values_sum(transactions)),
    )
    items = []
    for key, name, paid in balances:
        used = min(paid, remaining)
        if used <= 0:
            continue
        remaining -= used
        items.append({"key": key, "title": str(name)[:300], "quantity": 1, "unitPrice": -float(used)})
    return items


def _values_sum(accounting_items: models.QuerySet) -> Decimal:
    """Return the sum of the values of accounting items."""
    return _decimal(accounting_items.aggregate(total=models.Sum("value"))["total"])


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
        return PAYMENT_DEBIT
    return PAYMENT_TRANSFER


def _is_debit(registration: Registration, active: list[dict]) -> bool:
    """Return whether the last invoice among the active documents, or the one to issue, is paid by direct debit."""
    invoices = [document for document in active if document.get("kind") != KIND_EXPENSE]
    payment = invoices[-1].get("payment") if invoices else None
    return (payment or _payment_information(registration)) == PAYMENT_DEBIT


def is_collected_by_debit(registration: Registration) -> bool:
    """Return whether the organization collects the fee of a registration, so that the participant pays nothing."""
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        return False
    active = _active_documents(get_invoice_state(registration))
    if not active and is_first_invoice_excluded(registration):
        # Not invoiced in EasyVerein: paid as usual
        return False
    return _is_debit(registration, active)


def _refund_text(refund: Decimal, total: Decimal) -> str:
    """Return the text of an expense invoice telling how much of its total is paid back."""
    if refund >= total:
        return _("We will transfer the amount back to you.")
    if refund > 0:
        text = _("We will transfer %(amount)s EUR back to you; the rest was not paid yet and is no longer due.")
        return text % {"amount": f"{refund:.2f}"}
    return _("The amount is deducted from what is still to pay: nothing is refunded.")


@translation.override(INVOICE_LANGUAGE)
def _invoice_payload(
    registration: Registration,
    contact_id: int,
    number: str,
    items: list[dict],
    bank_account_id: int | None,
    kind: str = KIND_REVENUE,
    corrected: list[str] | None = None,
    refund: Decimal | None = None,
) -> dict:
    """Build the create-invoice payload of a registration invoice, or of a correction of its invoices.

    The refund is the part of an expense invoice to pay back: the rest is taken off what is still to pay.
    """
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
        # Nothing to transfer for the participant: a closing text tells what is paid back
        payload["paymentInformation"] = "nothing"
        payload["closingDescription"] = _refund_text(refund or Decimal(0), _items_total(items))
    return payload


def get_easyverein_contact_id(client: EasyvereinClient, member: Member) -> int:
    """Return the EasyVerein contact of a member, creating one for external guests.

    Linked members use the contact of their EasyVerein membership; guests are
    matched by email, or created from their profile.
    """
    org = client.require_org()
    stored = _contact_config(member, org, "id")
    if stored:
        if _contact_exists(client, stored):
            return int(stored)
        # Deleted or merged in EasyVerein: look it up again, or create it
        for suffix in ("id", "owned", "hash"):
            save_single_config(member, contact_config_name(org, suffix), "")

    contact_id = None
    # Member ids belong to one EasyVerein organization: those of others are not readable with this token
    if is_linked_to_association(member.id, client.association_id):
        easyverein_member_id = get_member_config(member.id, "easyverein_member_id")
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


def _contact_exists(client: EasyvereinClient, contact_id: str) -> bool:
    """Return whether a contact still exists in EasyVerein."""
    try:
        client.get(f"contact-details/{contact_id}", {"query": "{id}"})
    except EasyvereinError as err:
        if err.is_not_found:
            return False
        raise
    return True


def _contact_config(member: Member, org: str, suffix: str) -> str:
    """Return a config of the EasyVerein contact of a member in an organization."""
    return get_member_config(member.id, contact_config_name(org, suffix))


def waits_for_profile(member_id: int, association_id: int) -> bool:
    """Return whether the first invoice of a guest waits for the personal profile, so that it carries the address.

    Members of the EasyVerein organization already have a contact with their address.
    """
    if is_linked_to_association(member_id, association_id):
        return False
    return not Membership.objects.filter(member_id=member_id, association_id=association_id, compiled=True).exists()


def queue_profile_invoices(member: Member, association_id: int) -> None:
    """Once committed, push the saved profile to the guest contact and issue the invoices that waited for it."""
    if not is_easyverein_invoicing(association_id):
        return
    member_id = member.id
    transaction.on_commit(lambda: _sync_profile_invoices(member_id, association_id))


@background_auto(queue="easyverein", skip_duplicates=True, requeue_running=True)
def _sync_profile_invoices(member_id: int, association_id: int) -> None:
    """Update the guest contact of a member and issue the missing invoices of the member."""
    member = Member.objects.filter(pk=member_id).first()
    if not member:
        return
    try:
        client = EasyvereinClient(association_id)
        client.require_org()
        update_guest_contact(client, member)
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
    if is_linked_to_association(member.id, client.association_id):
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
        "invoice", {"id__in": str(invoice["id"]), "query": "{id,cancelInvoice,receiver,bankAccount,relatedAddress}"}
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
            # Of who got the invoice, also if the registration has another member now
            "relatedAddress": _reference_id(found[0].get("relatedAddress")) or contact_id,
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
    # Items are posted in order: those a previous attempt already posted are skipped
    posted = len(draft.get("invoiceItems") or [])
    for item in _strip_keys(invoice.get("items", []))[posted:]:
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
    query = "{id,invNumber,invoiceItems,relatedAddress,totalPrice}"
    found = client.get_all("invoice", {"invNumber__in": number, "query": query})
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


@background_auto(queue="easyverein", skip_duplicates=True, requeue_running=True)
def sync_registration_invoice(registration_id: int, attempt: int = 0, failures: int = 0) -> None:
    """Bring the EasyVerein documents of a registration in line with its fee, then send the mails waiting for them.

    A failed sync is tried again some times. Then the organization is told, and the mails go without documents.
    """
    error = _sync_registration_invoice(registration_id)
    if isinstance(error, EasyvereinBusyError):
        if attempt < BUSY_RETRY_ATTEMPTS:
            sync_registration_invoice(registration_id, attempt + 1, failures, schedule=BUSY_RETRY_SECONDS)
        else:
            logger.error("EasyVerein sync of registration %s given up: another one is still running", registration_id)
        return
    if error and failures < FAILED_RETRY_ATTEMPTS:
        sync_registration_invoice(registration_id, 0, failures + 1, schedule=FAILED_RETRY_SECONDS * 2**failures)
        return
    # Circular: easyverein.mail imports this module
    from larpmanager.utils.services.easyverein.mail import (  # noqa: PLC0415
        notify_invoice_failure,
        send_waiting_registration_mails,
    )

    if error:
        notify_invoice_failure(registration_id, error)
    send_waiting_registration_mails(registration_id, give_up=bool(error))


def _load_registration(registration_id: int) -> Registration | None:
    """Return a registration as currently saved, also if deleted."""
    registrations = Registration.all_objects.select_related("ticket", "run", "run__event")
    return registrations.filter(pk=registration_id).first()


def _sync_registration_invoice(registration_id: int) -> EasyvereinError | None:
    """Bring the EasyVerein documents of a registration in line with its current fee.

    All the documents of the registration are taken together. While nothing is paid,
    a change cancels them and issues a new invoice. Once something is paid, invoices
    cannot change anymore: the difference is issued as a correction, a revenue
    invoice if positive or an expense invoice if negative, linked to the payments of
    the registration so that EasyVerein computes the open amount on all of them.
    The first invoice is issued only to registrations allowed by may_issue_first_invoice.

    Returns:
        The error that stopped the sync, if any: an EasyvereinBusyError if another sync is running.

    """
    busy = EasyvereinBusyError(f"EasyVerein sync of registration {registration_id} already running")
    with exclusive_lock(INVOICE_LOCK, registration_id) as acquired:
        if not acquired:
            return busy
        registration = _load_registration(registration_id)
        if not registration:
            return None
        association_id = get_run_basic_cache(registration.run_id)["association_id"]
        if not is_easyverein_invoicing(association_id):
            return None
        # Asked patiently before anything depends on who is a member; then it is stored
        get_easyverein_orgs(association_id, interactive=False)
        active = not registration.deleted and not registration.cancellation_date
        if active and not _take_over_cancelled_states(registration):
            return busy
        state = get_invoice_state(registration)
        items = _expected_items(registration, association_id)
        tracked = state["invoices"] or state.get("pending_number")
        if tracked or may_issue_first_invoice(registration, items):
            return _sync_invoice_state(registration, association_id, state, items)
        if state.get("resync"):
            with locked_invoice_state(registration) as current:
                current.pop("resync", None)
    return None


def _take_over_cancelled_states(registration: Registration) -> bool:
    """Move to a registration the documents of the cancelled ones whose payments were moved to it.

    When a participant registers again, the accounting moves the payments of the cancelled registrations
    of the run to the new one. Their documents and bookings follow, so that both systems agree on what is paid.

    Returns:
        False if one of the cancelled registrations is being synchronized, so that it is to be tried again.

    """
    payments = AccountingItemPayment.objects
    if not payments.filter(registration=registration).exists():
        return True
    cancelled = Registration.objects.filter(
        run_id=registration.run_id, member_id=registration.member_id, cancellation_date__isnull=False
    ).exclude(pk=registration.pk)
    for source in cancelled.order_by("pk"):
        # Payments still on the cancelled registration were not moved: its documents stay too
        if not get_invoice_state(source).get("booking_ids") or payments.filter(registration=source).exists():
            continue
        with exclusive_lock(INVOICE_LOCK, source.id) as acquired:
            if not acquired:
                return False
            # Saved together, or not at all
            with (
                transaction.atomic(),
                locked_invoice_state(source) as source_state,
                locked_invoice_state(registration) as state,
            ):
                _merge_state(source_state, state)
    return True


def _merge_state(source: dict, target: dict) -> None:
    """Move documents, bookings and booked amount from a tracked state to another."""
    if not source.get("booking_ids"):
        return
    target["invoices"] = source["invoices"] + target["invoices"]
    target["booking_shares"] = {**source.get("booking_shares", {}), **target.get("booking_shares", {})}
    target["booking_ids"] = sorted({*source["booking_ids"], *target.get("booking_ids", [])})
    target["booked"] = float(_decimal(source["booked"]) + _decimal(target["booked"]))
    if "association_id" in source:
        target.setdefault("association_id", source["association_id"])
    target["closed"] = False
    source.update({"invoices": [], "booking_ids": [], "booking_shares": {}, "booked": 0.0})


def _sync_invoice_state(
    registration: Registration, association_id: int, state: dict, items: list[dict]
) -> EasyvereinError | None:
    """Bring the documents of the state of a registration in line with its fee, and save it; return the error, if any.

    An unfinished sync stays marked in the state, so that the daily payment sync runs it again.
    """
    state["association_id"] = association_id
    # A changed registration is synchronized again, also after its run ended
    state["closed"] = False
    state["resync"] = True
    store_invoice_state(registration, state)
    try:
        client = EasyvereinClient(association_id)
        client.require_org()
        if state["invoices"] or state.get("pending_number"):
            # Follow first what was deleted or undone in EasyVerein, and complete what was interrupted
            _recover_pending_document(client, state)
            _reconcile_documents(client, state)
            if _unlinked_documents(state):
                _link_documents(client, state, _group_bookings(client, state)[1])
        differences = _differences(_amounts_by_key(items), _issued_amounts(state))
        changed = bool(differences) or state["member_id"] != registration.member_id
        if changed and (_active_documents(state) or may_issue_first_invoice(registration, items)):
            _apply_changes(client, state, registration, items, differences)
            state["member_id"] = registration.member_id
        state.pop("resync")
    except EasyvereinError as err:
        logger.exception("EasyVerein invoice sync failed for registration %s", registration.id)
        return err
    finally:
        # Also after an unexpected error: the documents issued so far exist in EasyVerein
        store_invoice_state(registration, state)
    return None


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


def waits_for_approval(registration: Registration) -> bool:
    """Return whether the participant cannot pay yet, as the membership application is not approved."""
    run_cache = get_run_basic_cache(registration.run_id)
    if "membership" not in get_event_features(run_cache["event_id"]):
        return False
    return not Membership.objects.filter(
        member_id=registration.member_id, association_id=run_cache["association_id"], date__isnull=False
    ).exists()


def is_first_invoice_excluded(registration: Registration) -> bool:
    """Return whether a registration without documents gets no first invoice, whatever its amount and profile.

    It must date from invoicing on, its run must not have ended and the membership must be approved, if required.
    """
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if timezone.localdate(registration.created) < get_invoices_since(association_id):
        return True
    end = registration.run.end or registration.run.start
    if end and end < timezone.localdate():
        return True
    return waits_for_approval(registration)


def may_issue_first_invoice(registration: Registration, items: list[dict]) -> bool:
    """Return whether a registration without documents gets its first invoice.

    It needs an amount to pay, a guest the filled in profile, and not to be excluded (see is_first_invoice_excluded).
    """
    if not items or _items_total(items) <= 0:
        return False
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if waits_for_profile(registration.member_id, association_id):
        return False
    return not is_first_invoice_excluded(registration)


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
        overpaid = max(Decimal(0), booked - _items_total(items))
        _issue_correction(client, state, registration, contact_id, differences, items, booking_ids, overpaid)


def _is_own_invoice(found: dict, contact_id: int, total: float) -> bool:
    """Return whether an invoice found in EasyVerein is the one requested, by its contact and total.

    Invoice numbers alone do not tell: other sources of the same EasyVerein organization may use them too.
    """
    same_total = abs(_decimal(found.get("totalPrice"))) == abs(_decimal(total))
    return same_total and _reference_id(found.get("relatedAddress")) == int(contact_id)


def _recover_pending_document(client: EasyvereinClient, state: dict) -> None:
    """Track the document whose creation got no reply, if EasyVerein created it.

    It is tracked with the items it was requested with: later changes of the registration are then issued as usual.
    A number used in EasyVerein by another invoice is given up.
    """
    number = state.get("pending_number")
    found = _find_invoice(client, number) if number else None
    if not found:
        return
    request = state.pop("pending_document", None)
    state.pop("pending_number")
    if request and _is_own_invoice(found, request["contact_id"], request["document"]["total"]):
        state["invoices"].append({**request["document"], "id": found["id"], "number": number})
    else:
        logger.warning("EasyVerein invoice number %s is already used by another invoice", number)


def _reserve_number(client: EasyvereinClient, state: dict, association_id: int) -> str:
    """Return the number of the next document: the one of a failed request, or a new one not used in EasyVerein."""
    if state.get("pending_number"):
        return state["pending_number"]
    prefix = get_association_config(association_id, "easyverein_invoice_prefix")
    for _attempt in range(NUMBER_ATTEMPTS):
        number = next_invoice_number(association_id, prefix)
        if not _find_invoice(client, number):
            return number
    msg = f"No free EasyVerein invoice number with prefix {prefix!r} found: the prefix must be unique"
    raise EasyvereinError(msg)


def _issue_document(
    client: EasyvereinClient,
    state: dict,
    registration: Registration,
    contact_id: int,
    kind: str,
    items: list[dict],
    corrected: list[str] | None = None,
    refund: Decimal | None = None,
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
    # Reserve the number first, so a failed request retries with it and leaves no gap
    number = _reserve_number(client, state, association_id)
    document = {
        "number": number,
        "kind": kind,
        "member_id": registration.member_id,
        "payment": _payment_information(registration),
        "total": float(_items_total(items)),
        "items": [{**item, "billingAccount": account_id} if account_id else dict(item) for item in items],
        "amounts": {key: str(amount) for key, amount in _amounts_by_key(items).items()},
        # Not yet sent to the participant (documents tracked before have no flag and count as sent)
        "mailed": False,
    }
    if state.get("booking_ids"):
        # To link to the payments of the registration (see _link_documents)
        document["unlinked"] = True
    # Kept until EasyVerein replies, to recognize the document if the reply is lost
    state["pending_number"] = number
    state["pending_document"] = {"contact_id": int(contact_id), "document": document}
    store_invoice_state(registration, state)
    created = client.post(
        "invoice/create-invoice",
        _invoice_payload(registration, contact_id, number, sent_items, bank_account_id, kind, corrected, refund),
    )
    document.update({"id": created["id"], "number": created.get("invNumber") or number})
    state["invoices"].append(document)
    del state["pending_number"], state["pending_document"]
    return document


def _issue_correction(
    client: EasyvereinClient,
    state: dict,
    registration: Registration,
    contact_id: int,
    differences: dict[str, Decimal],
    items: list[dict],
    booking_ids: list[int],
    overpaid: Decimal,
) -> None:
    """Issue the difference to the paid documents: a revenue invoice if positive, an expense invoice if negative.

    An expense invoice pays back at most what was overpaid.
    """
    total = sum(differences.values(), Decimal(0))
    kind = KIND_EXPENSE if total < 0 else KIND_REVENUE
    sign = -1 if kind == KIND_EXPENSE else 1
    corrected = [document["number"] for document in _active_documents(state)]
    lines = _difference_items(differences, items, state, sign)
    _issue_document(client, state, registration, contact_id, kind, lines, corrected, min(overpaid, abs(total)))
    _link_documents(client, state, booking_ids)


def _unlinked_documents(state: dict) -> list[dict]:
    """Return the active documents issued after a payment and not linked to the payments yet."""
    return [document for document in _active_documents(state) if document.get("unlinked")]


def _link_documents(client: EasyvereinClient, state: dict, booking_ids: list[int]) -> None:
    """Link the corrections to the payments, so that the open amount is computed on all the documents.

    A document stays flagged until EasyVerein accepts the link, so that a failed one is tried again.
    """
    for document in _unlinked_documents(state):
        if booking_ids:
            client.patch(f"invoice/{document['id']}", {"relatedBookings": booking_ids})
            # Not paid by those bookings, which were made before it
            document["linked"] = booking_ids
        del document["unlinked"]


def _reference_id(value: Any) -> int | None:
    """Return the id of an EasyVerein reference, given as id, as URL or as object."""
    if isinstance(value, dict):
        value = value.get("id")
    match = re.search(r"(\d+)/?$", str(value or ""))
    return int(match.group(1)) if match else None


def _group_bookings(client: EasyvereinClient, state: dict) -> tuple[Decimal, list[int]]:
    """Return the net amount booked in EasyVerein on the documents of a registration, and those bookings."""
    return _paid_bookings(state, _related_bookings(client, state))


def _related_bookings(client: EasyvereinClient, state: dict) -> list[dict]:
    """Return the EasyVerein bookings on the documents of a registration, also those without amount.

    Bookings taken off its documents, that do not pay it anymore, are left out.
    The "share" of each booking is the part of its amount that pays the registration.
    """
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
    bookings = client.get_all(
        "booking",
        {
            "id__in": ",".join(str(booking_id) for booking_id in sorted(booking_ids)),
            "query": "{id,amount,bookingProject,relatedInvoice}",
        },
    )
    return _set_booking_shares(client, state, bookings)


def _set_booking_shares(client: EasyvereinClient, state: dict, bookings: list[dict]) -> list[dict]:
    """Set the part of each booking that pays the registration, as a booking may pay several ones.

    A booking also on invoices of others (e.g. one transfer for a family, or a collective direct
    debit) is split by the amounts of its invoices. The part is tracked with the invoices it was
    computed on, and kept when some of them are deleted: the others are not paid more for that.

    Returns:
        The bookings that still pay the registration, or have no amount.

    """
    own = {int(document["id"]) for document in state["invoices"]}
    own |= {int(document["cancel_id"]) for document in state["invoices"] if document.get("cancel_id")}
    related: dict[int, set[int]] = {}
    for booking in bookings:
        references = (_reference_id(reference) for reference in booking.get("relatedInvoice") or [])
        related[int(booking["id"])] = {reference for reference in references if reference}

    paid = {int(booking["id"]) for booking in bookings if _decimal(booking.get("amount"))}
    weights = _invoice_weights(client, state, {key: related[key] for key in paid if related[key] - own})
    known = state.get("booking_shares") or {}
    shares = {}
    kept = []
    for booking in bookings:
        booking_id = int(booking["id"])
        amount = booking["share"] = _decimal(booking.get("amount"))
        if booking_id not in paid:
            kept.append(booking)
            continue
        # Own corrections made after the payment are linked to it, but not paid by it
        linked = {int(document["id"]) for document in state["invoices"] if booking_id in document.get("linked", [])}
        booking_weights = weights.get(booking_id) or dict.fromkeys(related[booking_id] - linked, Decimal(1))
        payers = {invoice_id for invoice_id, weight in booking_weights.items() if weight}
        previous = known.get(str(booking_id))
        if previous and _is_share_kept(client, previous, amount, payers, related[booking_id]):
            booking["share"] = _decimal(previous["share"])
            shares[str(booking_id)] = previous
            kept.append(booking)
            continue
        if _is_taken_off(client, previous, related[booking_id], own):
            continue
        if related[booking_id] - own:
            booking["share"] = _split_amount(amount, booking_weights, own)
        shares[str(booking_id)] = {"share": str(booking["share"]), "amount": str(amount), "payers": sorted(payers)}
        kept.append(booking)
    state["booking_shares"] = shares
    return kept


def _is_taken_off(client: EasyvereinClient, previous: dict | None, related: set[int], own: set[int]) -> bool:
    """Return whether a booking was taken off the documents of the registration, that still exist."""
    if related & own:
        return False
    if not previous:
        return bool(related)
    payers = set(previous["payers"]) & own
    return not payers or bool(_fetch_invoices(client, payers))


def _is_share_kept(
    client: EasyvereinClient, previous: dict, amount: Decimal, payers: set[int], related: set[int]
) -> bool:
    """Return whether the tracked part of a booking still holds: same amount, and at most some invoices deleted."""
    if _decimal(previous["amount"]) != amount or payers - set(previous["payers"]):
        return False
    missing = set(previous["payers"]) - related
    if not missing:
        return True
    # Taken off the booking, but not deleted: the booking does not pay them anymore
    return not _fetch_invoices(client, missing)


def _fetch_invoices(client: EasyvereinClient, invoice_ids: set[int]) -> list[dict]:
    """Return amount and kind of the EasyVerein invoices with the given ids, those that still exist."""
    ordered = sorted(invoice_ids)
    found: list[dict] = []
    for start in range(0, len(ordered), INVOICE_IDS_CHUNK):
        chunk = ",".join(str(invoice_id) for invoice_id in ordered[start : start + INVOICE_IDS_CHUNK])
        found.extend(client.get_all("invoice", {"id__in": chunk, "query": "{id,totalPrice,kind}"}))
    return found


def _invoice_weights(
    client: EasyvereinClient, state: dict, related: dict[int, set[int]]
) -> dict[int, dict[int, Decimal]]:
    """Return by booking the amounts its invoices ask for: what each one counts in the split of the booking.

    Cancellations, and corrections linked to a payment made before them, are not paid by it.
    """
    invoice_ids = set().union(*related.values())
    if not invoice_ids:
        return {}
    totals = {
        int(invoice["id"]): _decimal(invoice.get("totalPrice")) * _document_sign(invoice)
        for invoice in _fetch_invoices(client, invoice_ids)
        if invoice.get("kind") != "cancel"
    }

    tracked = models.Q()
    for invoice_id in sorted(invoice_ids):
        tracked |= models.Q(state__invoices__contains=[{"id": invoice_id}])
    states = [state, *EasyvereinRegistration.all_objects.filter(tracked).values_list("state", flat=True)]
    linked = {
        (int(booking_id), int(document["id"]))
        for tracked_state in states
        for document in tracked_state["invoices"]
        for booking_id in document.get("linked") or []
    }
    return {
        booking_id: {
            invoice_id: Decimal(0) if (booking_id, invoice_id) in linked else totals.get(invoice_id, Decimal(0))
            for invoice_id in booking_invoices
        }
        for booking_id, booking_invoices in related.items()
    }


def _split_amount(amount: Decimal, weights: dict[int, Decimal], own: set[int]) -> Decimal:
    """Return the part of an amount split by weight that goes to the own invoices.

    Rounded on the running total in a fixed order, so the parts of all the invoices add up to the amount.
    """
    total = sum(weights.values(), Decimal(0))
    if not total:
        weights = dict.fromkeys(weights, Decimal(1))
        total = Decimal(len(weights))
    share = running = previous = Decimal(0)
    for invoice_id in sorted(weights):
        running += weights[invoice_id]
        reached = (amount * running / total).quantize(Decimal("0.01"))
        if invoice_id in own:
            share += reached - previous
        previous = reached
    return share


def _paid_bookings(state: dict, bookings: list[dict]) -> tuple[Decimal, list[int]]:
    """Return the net amount the bookings pay for the registration and their ids, tracked in the state.

    Bookings without amount (exclusions from booking) are not counted.
    """
    paid = [booking for booking in bookings if _decimal(booking.get("amount"))]
    state["booking_ids"] = sorted(int(booking["id"]) for booking in paid)
    return sum((booking["share"] for booking in paid), Decimal(0)), state["booking_ids"]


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
        info=f"{BOOKING_INFO_PREFIX}{numbers}"[:150],
        association_id=state["association_id"],
    )
    state["booked"] = float(booked)
    return True


def is_easyverein_booking(payment: AccountingItemPayment) -> bool:
    """Return whether a payment was booked from EasyVerein: by its description, on a registration tracked there."""
    return (payment.info or "").startswith(BOOKING_INFO_PREFIX) and EasyvereinRegistration.all_objects.filter(
        registration_id=payment.registration_id
    ).exists()


def has_easyverein_payments(registration: Registration) -> bool:
    """Return whether payments booked from EasyVerein exist on a registration."""
    return AccountingItemPayment.objects.filter(
        registration=registration, info__startswith=BOOKING_INFO_PREFIX
    ).exists()


def has_issued_invoice(registration: Registration) -> bool:
    """Return whether the participant ever got an EasyVerein invoice for the registration, also cancelled since."""
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    return is_easyverein_invoicing(association_id) and bool(get_invoice_state(registration)["invoices"])


def get_easyverein_booked(registrations: Any, association_id: int) -> dict[int, Decimal]:
    """Return by registration id the amounts paid in EasyVerein, which are paid back there if they are cancelled."""
    if not is_easyverein_invoicing(association_id):
        return {}
    records = EasyvereinRegistration.objects.filter(registration__in=registrations).values_list(
        "registration_id", "state"
    )
    amounts = {registration_id: _decimal((state or {}).get("booked")) for registration_id, state in records}
    return {registration_id: amount for registration_id, amount in amounts.items() if amount}


def sync_easyverein_payments() -> int:
    """Book the payments reconciled in EasyVerein on the tracked registration invoices not closed yet.

    Returns:
        Number of registrations with new payments.

    """
    _resync_deleted_registrations()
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


def _resync_deleted_registrations() -> None:
    """Run again the unfinished syncs of the deleted registrations, whose documents are still to cancel."""
    records = EasyvereinRegistration.all_objects.filter(registration__deleted__isnull=False, state__resync=True)
    for registration_id in list(records.values_list("registration_id", flat=True)):
        sync_registration_invoice(registration_id)


def _sync_registration_payments(client: EasyvereinClient, registration: Registration, association_id: int) -> bool:
    """Book the payments reconciled in EasyVerein on the invoices of a registration; return whether any was booked.

    Nothing is done while another sync of the registration is running.
    """
    state = get_invoice_state(registration)
    if not state["invoices"] and not state.get("pending_number"):
        return False
    with exclusive_lock(INVOICE_LOCK, registration.id) as acquired:
        if not acquired:
            return False
        state = get_invoice_state(registration)
        state.setdefault("association_id", association_id)
        try:
            if _reconcile_documents(client, state):
                # Documents were deleted or their cancellation undone in EasyVerein: to bring in line again
                state["resync"] = True
            bookings = _related_bookings(client, state)
        except EasyvereinError:
            logger.exception("EasyVerein payment sync failed for registration %s", registration.id)
            return False
        booked, booking_ids = _paid_bookings(state, bookings)
        try:
            _link_documents(client, state, booking_ids)
        except EasyvereinError:
            # Tried again on the next sync
            logger.exception("EasyVerein payments not linked for registration %s", registration.id)
        try:
            _assign_booking_project(client, registration, bookings)
        except EasyvereinError:
            # The payments are booked anyway: the project is assigned on the next sync
            logger.exception("EasyVerein booking project not assigned for registration %s", registration.id)
        # The payment and the amount booked are saved together
        with transaction.atomic():
            lock_invoice_record(registration)
            changed = _book_payments(registration, state, booked)
            unfinished = state.get("resync") or _unlinked_documents(state)
            state["closed"] = not unfinished and _is_settled(registration, booked)
            store_invoice_state(registration, state)
    if state.get("resync"):
        sync_registration_invoice(registration.id)
    return changed


def _is_settled(registration: Registration, booked: Decimal) -> bool:
    """Return whether nothing changes anymore on a registration: its run ended a while ago and nothing is open.

    A cancelled registration has nothing to pay, but what was paid for it in EasyVerein is to pay back.
    """
    end = registration.run.end or registration.run.start
    if not end or end + timedelta(days=CLOSE_AFTER_DAYS) >= timezone.localdate():
        return False
    fresh = Registration.all_objects.filter(pk=registration.pk).first()
    if not fresh:
        return False
    if fresh.cancellation_date:
        return not booked
    return _decimal(fresh.tot_payed) >= _decimal(fresh.tot_iscr)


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
    return _sync_registration_payments(client, registration, association_id)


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
    background: until then they are shown as pending, not the previous ones. None if the
    registration has no documents and gets none.
    """
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        return None
    state = get_invoice_state(registration)
    items = _expected_items(registration, association_id)
    active = _active_documents(state)
    if not active and is_first_invoice_excluded(registration):
        return None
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
        for document in _member_documents(registration, active)
    ]
    number = active[-1]["number"]
    # Collected by the organization: instructions for a transfer would have it paid twice
    debit = _is_debit(registration, active)
    payment_info = "" if debit else get_association_config(association_id, "easyverein_payment_info") or ""
    return {
        "pending": False,
        "number": number,
        "documents": documents,
        "total": _items_total(items),
        "open": open_amount,
        "debit": debit,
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

    Only the documents issued to the current member of the registration are served.
    EasyVerein serves the PDF only with an API token, so it is downloaded here and
    passed on to the participant. None if there is no such document or no PDF yet.
    """
    display = get_invoice_display(registration)
    if not display or display["pending"]:
        return None
    active = _member_documents(registration, _active_documents(get_invoice_state(registration)))
    if document_id is not None:
        active = [document for document in active if str(document["id"]) == str(document_id)]
    if not active:
        return None
    document = active[-1]
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    try:
        content = _download_pdf(EasyvereinClient(association_id, interactive=True), document["id"])
    except EasyvereinError:
        logger.exception("Cannot download the EasyVerein invoice of registration %s", registration.id)
        return None
    return (safe_document_filename(document["number"]), content) if content else None


def _download_pdf(client: EasyvereinClient, invoice_id: int) -> bytes | None:
    """Download the PDF of an EasyVerein invoice, only from EasyVerein itself and within the size limit.

    Raises:
        EasyvereinError: EasyVerein cannot be reached or returned an error.

    """
    data = client.get(f"invoice/{invoice_id}", {"query": "{path}"}) or {}
    url = data.get("path") or ""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != urlparse(client.base_url).netloc:
        return None
    try:
        response = client.session.get(
            url, headers={"Authorization": f"Bearer {client.token}"}, timeout=INVOICE_PDF_TIMEOUT, stream=True
        )
        response.raise_for_status()
        if not response.headers.get("Content-Type", "").startswith("application/pdf"):
            return None
        content = response.raw.read(INVOICE_PDF_MAX_SIZE + 1, decode_content=True)
    except (requests.RequestException, urllib3.exceptions.HTTPError) as err:
        # Reading the raw body raises the errors of urllib3
        msg = f"EasyVerein PDF of invoice {invoice_id} not downloaded: {err}"
        raise EasyvereinError(msg) from err
    return content if len(content) <= INVOICE_PDF_MAX_SIZE else None
