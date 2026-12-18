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

"""Mails to the participants of organizations with EasyVerein invoices, sent with the invoices attached.

The mail of a new, updated or cancelled registration waits until the EasyVerein documents of the change
(invoice, correction or cancellation) are issued and their PDFs available, which can take a while, or
until a guest has filled in the profile the first invoice waits for. It is then sent with the documents
the participant did not get yet, and their date of sending is set in EasyVerein. A change that issues no
document sends the mail right away. Without EasyVerein invoices nothing of this applies.
"""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import requests
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from larpmanager.cache.basic import get_run_basic_cache
from larpmanager.cache.config import get_member_config, save_single_config
from larpmanager.models.member import Member, MemberConfig
from larpmanager.models.registration import Registration
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.services.easyverein import EasyvereinClient, EasyvereinError
from larpmanager.utils.services.easyverein_invoice import (
    _active_documents,
    _amounts_by_key,
    _differences,
    _download_pdf,
    _expected_items,
    _issued_amounts,
    _items_total,
    _save_invoice_state,
    get_invoice_state,
    is_easyverein_invoicing,
    sync_registration_invoice,
    waits_for_profile,
)

logger = logging.getLogger(__name__)

# Member config of a registration listing the kinds of the mails waiting for its documents
MAIL_CONFIG_PREFIX = "easyverein_mails_"

# A missing PDF is asked again after this delay, at most this many times; then once a day
PDF_RETRY_SECONDS = 10 * 60
PDF_RETRY_ATTEMPTS = 36

# Folder of the downloaded documents attached to the queued mails, kept for this many days
ATTACHMENT_DIR = "larpmanager-easyverein"
ATTACHMENT_RETENTION_DAYS = 7

LOCK_SECONDS = 5 * 60


def _mail_config_name(registration: Registration) -> str:
    """Return the member config name listing the mails waiting for the documents of a registration."""
    return f"{MAIL_CONFIG_PREFIX}{registration.uuid}"


def _waiting_mails(registration: Registration) -> list[str]:
    """Return the kinds of the mails of the registration waiting for its documents, oldest first."""
    raw = get_member_config(registration.member_id, _mail_config_name(registration), bypass_cache=True)
    try:
        kinds = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        kinds = []
    return [str(kind) for kind in kinds] if isinstance(kinds, list) else []


def _save_waiting_mails(registration: Registration, kinds: list[str]) -> None:
    """Store the kinds of the mails of the registration waiting for its documents."""
    member = Member.objects.get(pk=registration.member_id)
    save_single_config(member, _mail_config_name(registration), json.dumps(kinds))


def defer_registration_mail(registration: Registration, kind: str) -> bool:
    """Make the mail to the participant wait for the EasyVerein documents of the change; False if not invoicing.

    The check runs once the change is committed, so that it sees the registration as saved.
    """
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        return False
    _save_waiting_mails(registration, [*_waiting_mails(registration), kind])
    registration_id = registration.id
    transaction.on_commit(lambda: send_waiting_registration_mails(registration_id))
    return True


def _documents_settled(registration: Registration, state: dict, association_id: int) -> bool:
    """Return whether the documents of the registration match its fee, so that no new one is coming.

    A guest whose first invoice waits for the profile is not settled; a fee without any amount is.
    """
    items = _expected_items(registration, association_id)
    changed = _differences(_amounts_by_key(items), _issued_amounts(state)) or (
        state["invoices"] and state["member_id"] != registration.member_id
    )
    return not changed or (not _active_documents(state) and _items_total(items) <= 0)


def _unmailed_documents(state: dict) -> list[tuple[dict, str, str, str]]:
    """Return the documents not yet sent to the participant, as (document, id key, number, mailed flag)."""
    documents = []
    for document in state["invoices"]:
        if document.get("mailed") is False and not document.get("deleted"):
            documents.append((document, "id", document["number"], "mailed"))
        if document.get("cancel_id") and document.get("cancel_mailed") is False:
            number = document.get("cancel_number") or f"{document['number']}-S"
            documents.append((document, "cancel_id", number, "cancel_mailed"))
    return documents


def send_waiting_registration_mails(registration_id: int, attempt: int = 0) -> None:
    """Send the mails of the registration waiting for its EasyVerein documents, once they are available."""
    registration = Registration.all_objects.select_related("run", "member").filter(pk=registration_id).first()
    if not registration or not _waiting_mails(registration):
        return
    lock = f"easyverein_mails_lock_{registration_id}"
    if not cache.add(lock, 1, LOCK_SECONDS):
        # Another worker sends them: it reads the waiting mails again when done
        return
    try:
        # Mails added while sending are sent in the next round
        while _send_round(registration, attempt):
            pass
    finally:
        cache.delete(lock)


def _send_round(registration: Registration, attempt: int) -> bool:
    """Send the waiting mails if their documents are available; return whether others were added meanwhile."""
    kinds = _waiting_mails(registration)
    if not kinds:
        return False
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        # Invoices turned off meanwhile: the mails go without documents
        _deliver(registration, kinds, [])
        return _done(registration, kinds)

    state = get_invoice_state(registration)
    if not _documents_settled(registration, state, association_id):
        # The sync of the change sends them when done
        return False

    documents = _unmailed_documents(state)
    attachments = _download_documents(registration, association_id, documents) if documents else []
    if attachments is None:
        if attempt < PDF_RETRY_ATTEMPTS:
            _retry_waiting_mails(registration.id, attempt + 1)
        return False

    _deliver(registration, kinds, attachments)
    client = EasyvereinClient(association_id) if documents else None
    for document, id_key, _number, flag in documents:
        document[flag] = True
        _set_date_sent(client, document[id_key])
    if documents:
        _save_invoice_state(registration, state)
    return _done(registration, kinds)


def _done(registration: Registration, sent: list[str]) -> bool:
    """Remove the sent mails from the waiting ones; return whether others were added meanwhile."""
    remaining = _waiting_mails(registration)[len(sent) :]
    _save_waiting_mails(registration, remaining)
    return bool(remaining)


def _deliver(registration: Registration, kinds: list[str], attachments: list[list[str]]) -> None:
    """Send the waiting mails, the documents attached to the last one, which tells the current state."""
    # Imported here: the mails of the registrations import these services
    from larpmanager.mail.registration import send_registration_status_mail  # noqa: PLC0415

    for index, kind in enumerate(kinds):
        last = index == len(kinds) - 1
        send_registration_status_mail(registration, kind, attachments if last else None)


def _download_documents(
    registration: Registration, association_id: int, documents: list[tuple[dict, str, str, str]]
) -> list[list[str]] | None:
    """Download the PDFs of the documents to attach them; None if one is not available yet."""
    try:
        client = EasyvereinClient(association_id)
    except EasyvereinError:
        logger.exception("EasyVerein client of association %s not usable", association_id)
        return None
    folder = Path(tempfile.gettempdir()) / ATTACHMENT_DIR / uuid4().hex
    attachments = []
    for document, id_key, number, _flag in documents:
        try:
            content = _download_pdf(client, document[id_key])
        except (EasyvereinError, requests.RequestException):
            logger.warning("EasyVerein PDF of %s not available yet (registration %s)", number, registration.id)
            content = None
        if not content:
            shutil.rmtree(folder, ignore_errors=True)
            return None
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{number}.pdf"
        path.write_bytes(content)
        attachments.append([str(path), path.name])
    return attachments


def _set_date_sent(client: EasyvereinClient | None, invoice_id: int) -> None:
    """Record in EasyVerein that the document was sent to the participant today."""
    if client is None:
        return
    try:
        client.patch(f"invoice/{invoice_id}", {"dateSent": timezone.localdate().isoformat()})
    except EasyvereinError:
        logger.warning("Cannot set the date of sending of the EasyVerein invoice %s", invoice_id)


@background_auto(queue="easyverein", schedule=PDF_RETRY_SECONDS, skip_duplicates=True)
def _retry_waiting_mails(registration_id: int, attempt: int) -> None:
    """Try again to send the mails of a registration whose documents had no PDF yet."""
    send_waiting_registration_mails(registration_id, attempt)


def send_all_waiting_mails() -> int:
    """Send the waiting mails of all registrations whose documents are available, retrying their sync if needed.

    Run daily; also deletes the downloaded documents of the mails sent before.

    Returns:
        Number of registrations with waiting mails.

    """
    _delete_old_attachments()
    configs = MemberConfig.objects.filter(name__startswith=MAIL_CONFIG_PREFIX).exclude(value__in=["", "[]"])
    uuids = [name.removeprefix(MAIL_CONFIG_PREFIX) for name in configs.values_list("name", flat=True)]
    waiting = 0
    for registration in Registration.all_objects.filter(uuid__in=uuids).select_related("run"):
        waiting += 1
        association_id = get_run_basic_cache(registration.run_id)["association_id"]
        state = get_invoice_state(registration)
        if is_easyverein_invoicing(association_id) and not _documents_settled(registration, state, association_id):
            if not waits_for_profile(registration.member_id, association_id):
                # The sync failed before: try it again, it sends the mails when done
                sync_registration_invoice(registration.id)
            continue
        send_waiting_registration_mails(registration.id)
    return waiting


def _delete_old_attachments() -> None:
    """Delete the folders of downloaded documents older than ATTACHMENT_RETENTION_DAYS."""
    root = Path(tempfile.gettempdir()) / ATTACHMENT_DIR
    if not root.is_dir():
        return
    threshold = time.time() - ATTACHMENT_RETENTION_DAYS * 24 * 60 * 60
    for folder in root.iterdir():
        if folder.is_dir() and folder.stat().st_mtime < threshold:
            shutil.rmtree(folder, ignore_errors=True)
