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
sends the mail without attachment, and so does a registration whose participant is still to approve: the
first invoice follows in its own mail once issued. If the invoice cannot be issued, the organization is told
and the mails go without it; it follows once issued. Without EasyVerein invoices nothing of this applies.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from django.core.cache import cache
from django.db import transaction
from django.utils.html import escape
from django.utils.translation import get_language, gettext as _, override

from larpmanager.cache.basic import get_run_basic_cache
from larpmanager.models.access import get_association_executives
from larpmanager.models.association import Association
from larpmanager.models.miscellanea import EasyvereinRegistration
from larpmanager.models.registration import Registration
from larpmanager.utils.larpmanager.tasks import background_auto, my_send_mail
from larpmanager.utils.services.easyverein.client import EasyvereinClient, EasyvereinError
from larpmanager.utils.services.easyverein.invoice import (
    BUSY_RETRY_SECONDS,
    INVOICE_MAIL_KEY,
    _active_documents,
    _amounts_by_key,
    _differences,
    _download_pdf,
    _expected_items,
    _issued_amounts,
    _items_total,
    _member_documents,
    _normalize_state,
    get_invoice_state,
    is_easyverein_invoicing,
    is_first_invoice_excluded,
    lock_invoice_record,
    locked_invoice_state,
    safe_document_filename,
    sync_registration_invoice,
    waits_for_approval,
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

# An organization is told about invoices that cannot be issued at most once in this time
FAILURE_NOTICE_SECONDS = 24 * 60 * 60


def _waiting_mails(registration: Registration) -> list[str]:
    """Return the kinds of the mails of the registration waiting for its documents, oldest first."""
    raw = EasyvereinRegistration.objects.filter(registration_id=registration.id).values_list("mails", flat=True).first()
    return [str(kind) for kind in raw] if isinstance(raw, list) else []


def _change_waiting_mails(registration: Registration, change: Callable[[list[str]], list[str]]) -> list[str]:
    """Change the waiting mails of a registration under lock; return the new list."""
    with transaction.atomic():
        record = lock_invoice_record(registration)
        kinds = change([str(kind) for kind in record.mails] if isinstance(record.mails, list) else [])
        record.mails = kinds
        record.save(keep_deleted=True, update_fields=["mails", "updated"])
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

    A guest whose first invoice waits for the profile is not settled; a fee without any amount is, and so is
    a registration without documents that gets none.
    """
    if not _active_documents(state) and is_first_invoice_excluded(registration):
        return True
    items = _expected_items(registration, association_id)
    changed = _differences(_amounts_by_key(items), _issued_amounts(state)) or (
        state["invoices"] and state["member_id"] != registration.member_id
    )
    return not changed or (not _active_documents(state) and _items_total(items) <= 0)


def _unmailed_documents(registration: Registration, state: dict) -> list[tuple[dict, str, str, str]]:
    """Return the invoices not yet sent to the participant, as (document, id key, number, mailed flag).

    Those issued to a previous member of the registration are never sent to the current one.

    Cancellation invoices are not sent (the organization sends them from EasyVerein if wanted),
    and neither are invoices cancelled before they were sent.
    """
    return [
        (document, "id", document["number"], "mailed")
        for document in _member_documents(registration, state["invoices"])
        if document.get("mailed") is False and not document.get("deleted") and not document.get("cancelled")
    ]


def _waits_for_approved_invoice(registration: Registration, state: dict, association_id: int) -> bool:
    """Return whether the first invoice of the registration is only issued once its participant is approved."""
    return (
        not _active_documents(state)
        and waits_for_approval(registration)
        and _items_total(_expected_items(registration, association_id)) > 0
    )


def _queue_invoice_mail(registration: Registration) -> None:
    """Make a mail wait for the invoice issued after the mail it belonged to was sent."""
    # Imported here: the mails of the registrations import these services
    from larpmanager.mail.registration import REGISTRATION_MAIL_INVOICE  # noqa: PLC0415

    if not get_invoice_state(registration).get(INVOICE_MAIL_KEY):
        return
    with transaction.atomic():
        record = lock_invoice_record(registration)
        if (
            record.deleted
            or record.mails
            or not _unmailed_documents(registration, _normalize_state(record.state, registration))
        ):
            return
        record.mails = [REGISTRATION_MAIL_INVOICE]
        record.save(update_fields=["mails", "updated"])


def notify_invoice_failure(registration_id: int, error: EasyvereinError) -> None:
    """Tell the organization that the invoice of a registration cannot be issued, at most once a day."""
    registration = Registration.all_objects.select_related("run", "member").filter(pk=registration_id).first()
    if not registration:
        return
    association = Association.objects.get(pk=get_run_basic_cache(registration.run_id)["association_id"])
    if not cache.add(f"easyverein_invoice_failure_{association.id}", 1, FAILURE_NOTICE_SECONDS):
        return
    recipients = [association.main_mail] if association.main_mail else get_association_executives(association)
    for recipient in recipients:
        with override(getattr(recipient, "language", None) or get_language()):
            subject = f"[{association.name}] " + _("EasyVerein invoice not issued")
            body = _(
                "The EasyVerein invoice of the registration of %(member)s to %(event)s could not be issued or "
                "updated. Please check the EasyVerein configuration; other registrations may be affected."
            ) % {"member": escape(registration.member), "event": escape(registration.run)}
            body += "<br /><br />" + _("Error") + f": {escape(error)}"
        my_send_mail(subject, body, recipient, association)


def send_waiting_registration_mails(registration_id: int, attempt: int = 0, *, give_up: bool = False) -> None:
    """Send the mails of the registration waiting for its EasyVerein documents, once they are available.

    Giving up on documents that cannot be issued, the mails go without; the invoice follows if issued later.
    """
    registration = Registration.all_objects.select_related("run", "member").filter(pk=registration_id).first()
    if not registration:
        return
    _queue_invoice_mail(registration)
    if not _waiting_mails(registration):
        return
    lock = f"easyverein_mails_lock_{registration_id}"
    if not cache.add(lock, 1, LOCK_SECONDS):
        # The worker holding the lock may have read the documents before their last change: check again later
        if attempt < PDF_RETRY_ATTEMPTS:
            _retry_waiting_mails(registration_id, attempt + 1, schedule=BUSY_RETRY_SECONDS)
        return
    try:
        # Mails added while sending are sent in the next round
        while _send_round(registration, attempt, give_up=give_up):
            pass
    finally:
        cache.delete(lock)


def _send_round(registration: Registration, attempt: int, *, give_up: bool = False) -> bool:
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
        return _send_without_documents(registration, kinds) if give_up else False

    documents = _unmailed_documents(registration, state)
    attachments = _download_documents(registration, association_id, documents) if documents else []
    if attachments is None:
        if attempt < PDF_RETRY_ATTEMPTS:
            _retry_waiting_mails(registration.id, attempt + 1)
            return False
        return _send_without_documents(registration, kinds)

    _deliver(registration, kinds, attachments)
    sent_ids = {document["id"] for document, _id_key, _number, _flag in documents}
    invoice_due = _waits_for_approved_invoice(registration, state, association_id)
    if sent_ids or invoice_due:
        # Flagged on the current state, so that changes made meanwhile by other syncs are kept
        with locked_invoice_state(registration) as current:
            for document in current["invoices"]:
                if document.get("id") in sent_ids:
                    document["mailed"] = True
            if invoice_due:
                current[INVOICE_MAIL_KEY] = True
            else:
                current.pop(INVOICE_MAIL_KEY, None)
    return _done(registration, kinds)


def _send_without_documents(registration: Registration, kinds: list[str]) -> bool:
    """Send the waiting mails without documents, that follow later; return whether others were added meanwhile."""
    _deliver(registration, kinds, [])
    if not registration.cancellation_date:
        with locked_invoice_state(registration) as current:
            current[INVOICE_MAIL_KEY] = True
    return _done(registration, kinds)


def _done(registration: Registration, sent: list[str]) -> bool:
    """Remove the sent mails from the waiting ones; return whether others were added meanwhile."""
    remaining = _change_waiting_mails(registration, lambda kinds: kinds[len(sent) :])
    return bool(remaining)


def _deliver(registration: Registration, kinds: list[str], attachments: list[list[str]]) -> None:
    """Send the waiting mails, the documents attached to the last one, which tells the current state.

    The mail that only brings the invoice is left out if it has none to bring.
    """
    # Imported here: the mails of the registrations import these services
    from larpmanager.mail.registration import (  # noqa: PLC0415
        REGISTRATION_MAIL_INVOICE,
        send_registration_status_mail,
    )

    for index, kind in enumerate(kinds):
        last = index == len(kinds) - 1
        if kind == REGISTRATION_MAIL_INVOICE and not (last and attachments):
            continue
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
        except EasyvereinError:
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
    """Try again to send the mails of a registration that could not be sent yet."""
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
        for registration_id, mails, invoice_due in EasyvereinRegistration.objects.values_list(
            "registration_id", "mails", f"state__{INVOICE_MAIL_KEY}"
        )
        if mails or invoice_due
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
