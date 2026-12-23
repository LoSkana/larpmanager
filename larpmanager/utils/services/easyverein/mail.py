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
are issued and the PDFs of its invoices (also corrections) available, which can take a while, or until a
guest has filled in the profile the first invoice waits for. It is then sent with the invoices the
participant did not get yet; cancellation invoices are not attached. A change that issues no invoice
sends the mail without attachment. Without EasyVerein invoices nothing of this applies.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import requests
from django.core.cache import cache
from django.db import transaction

from larpmanager.cache.basic import get_run_basic_cache
from larpmanager.models.miscellanea import EasyvereinRegistration
from larpmanager.models.registration import Registration
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.services.easyverein.client import EasyvereinClient, EasyvereinError
from larpmanager.utils.services.easyverein.invoice import (
    _active_documents,
    _amounts_by_key,
    _differences,
    _download_pdf,
    _expected_items,
    _issued_amounts,
    _items_total,
    get_invoice_state,
    is_easyverein_invoicing,
    locked_invoice_state,
    safe_document_filename,
    sync_registration_invoice,
    waits_for_profile,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

# A missing PDF is asked again after this delay, at most this many times; then once a day
PDF_RETRY_SECONDS = 10 * 60
PDF_RETRY_ATTEMPTS = 36

# Folder of the downloaded documents attached to the queued mails, kept for this many days
ATTACHMENT_DIR = "larpmanager-easyverein"
ATTACHMENT_RETENTION_DAYS = 7

LOCK_SECONDS = 5 * 60


def _waiting_mails(registration: Registration) -> list[str]:
    """Return the kinds of the mails of the registration waiting for its documents, oldest first."""
    raw = EasyvereinRegistration.objects.filter(registration_id=registration.id).values_list("mails", flat=True).first()
    return [str(kind) for kind in raw] if isinstance(raw, list) else []


def _change_waiting_mails(registration: Registration, change: Callable[[list[str]], list[str]]) -> list[str]:
    """Change the waiting mails of a registration under lock; return the new list."""
    with transaction.atomic():
        EasyvereinRegistration.objects.get_or_create(registration_id=registration.id)
        record = EasyvereinRegistration.objects.select_for_update().get(registration_id=registration.id)
        kinds = change([str(kind) for kind in record.mails] if isinstance(record.mails, list) else [])
        record.mails = kinds
        record.save(update_fields=["mails", "updated"])
    return kinds


def defer_registration_mail(registration: Registration, kind: str) -> bool:
    """Make the mail to the participant wait for the EasyVerein documents of the change; False if not invoicing.

    The check runs once the change is committed, so that it sees the registration as saved.
    """
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if not is_easyverein_invoicing(association_id):
        return False
    _change_waiting_mails(registration, lambda kinds: [*kinds, kind])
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
    """Return the invoices not yet sent to the participant, as (document, id key, number, mailed flag).

    Cancellation invoices are not sent (the organization sends them from EasyVerein if wanted),
    and neither are invoices cancelled before they were sent.
    """
    return [
        (document, "id", document["number"], "mailed")
        for document in state["invoices"]
        if document.get("mailed") is False and not document.get("deleted") and not document.get("cancelled")
    ]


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
    sent_ids = {document["id"] for document, _id_key, _number, _flag in documents}
    if sent_ids:
        # Flagged on the current state, so that changes made meanwhile by other syncs are kept
        with locked_invoice_state(registration) as current:
            for document in current["invoices"]:
                if document.get("id") in sent_ids:
                    document["mailed"] = True
    return _done(registration, kinds)


def _done(registration: Registration, sent: list[str]) -> bool:
    """Remove the sent mails from the waiting ones; return whether others were added meanwhile."""
    remaining = _change_waiting_mails(registration, lambda kinds: kinds[len(sent) :])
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
        path = folder / safe_document_filename(number)
        path.write_bytes(content)
        attachments.append([str(path), path.name])
    return attachments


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
    waiting_ids = [
        registration_id
        for registration_id, mails in EasyvereinRegistration.objects.values_list("registration_id", "mails")
        if mails
    ]
    waiting = 0
    for registration in Registration.all_objects.filter(pk__in=waiting_ids).select_related("run"):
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
