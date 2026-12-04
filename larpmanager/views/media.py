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

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django.views.static import serve

from larpmanager.models.accounting import (
    AccountingItemExpense,
    AccountingItemInflow,
    AccountingItemOutflow,
    PaymentInvoice,
    PaymentType,
)
from larpmanager.models.association import Association
from larpmanager.models.member import Membership
from larpmanager.models.registration import Registration
from larpmanager.utils.auth.admin import is_lm_admin
from larpmanager.utils.auth.permission import has_association_permission, has_event_permission
from larpmanager.utils.core.base import get_context
from larpmanager.views.exe.accounting import INVOICE_DEFAULT_PAGE, INVOICE_PAGES

if TYPE_CHECKING:
    from django.db.models.fields.files import FieldFile

    from larpmanager.models.event import Run

MEMBERSHIP_FIELDS = {"request", "document"}
INLINE_DOCUMENT_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
ACCOUNTING_FILES = {
    "invoice": ((AccountingItemExpense, "exe_expenses", "orga_expenses"),),
    "invoice_outflow": (
        (AccountingItemOutflow, "exe_outflows", "orga_outflows"),
        (AccountingItemInflow, "exe_inflows", "orga_inflows"),
    ),
}
PRIVATE_DIRECTORIES = MEMBERSHIP_FIELDS | ACCOUNTING_FILES.keys() | {"wire"}
# Served only through their own views (or never), so never reachable by path
BLOCKED_DIRECTORIES = {
    "attachment",
    "bkp",
    "onetime_content",
    "receipts",
    "tmp_restore",
    "volunteer_registry",
}


@require_safe
def serve_media(request: HttpRequest, path: str) -> HttpResponse:
    """Authorize private files and serve public media in development."""
    path = posixpath.normpath("/" + path).lstrip("/")
    directory = path.split("/", 1)[0]
    if directory in BLOCKED_DIRECTORIES or path.startswith("pdf/members/"):
        raise Http404
    if directory in PRIVATE_DIRECTORIES or path.startswith("contract/gdpr/"):
        return serve_private_media(request, path, directory)
    if not settings.DEBUG:
        raise Http404
    return serve(request, path, document_root=settings.MEDIA_ROOT)


@never_cache
@login_required
def serve_private_media(request: HttpRequest, path: str, directory: str) -> FileResponse:
    """Serve the current file only after authorizing access to its owning record."""
    file = _authorized_file(request, path, directory)
    if file is None:
        raise Http404
    try:
        stream = file.open("rb")
    except FileNotFoundError as error:
        raise Http404 from error
    extension = posixpath.splitext(path)[1].lower()
    inline = directory in MEMBERSHIP_FIELDS and extension in INLINE_DOCUMENT_EXTENSIONS
    response = FileResponse(stream, as_attachment=not inline)
    response["X-Content-Type-Options"] = "nosniff"
    if not inline:
        # Inline documents are embedded in iframes, where a sandbox blocks the PDF viewer
        response["Content-Security-Policy"] = "sandbox"
    return response


def _authorized_file(request: HttpRequest, path: str, directory: str) -> FieldFile | None:
    if directory == "contract":
        if is_lm_admin(request):
            association = Association.objects.filter(gdpr_contract=path).first()
            return association.gdpr_contract if association else None
        return None

    association_id = getattr(request, "association", {}).get("id")
    is_admin = is_lm_admin(request)
    scope = {} if is_admin else {"association_id": association_id}
    member_id = getattr(getattr(request.user, "member", None), "pk", None)

    if directory in MEMBERSHIP_FIELDS:
        membership = Membership.objects.filter(**scope, **{directory: path}).first()
        if membership and (
            is_admin
            or membership.member_id == member_id
            or has_association_permission(request, get_context(request), "exe_membership")
        ):
            return getattr(membership, directory)
        raise Http404

    if directory == "wire":
        invoice = PaymentInvoice.objects.filter(invoice=path, **scope).select_related("registration__run").first()
        if invoice and (is_admin or invoice.member_id == member_id or _can_read_payment(request, invoice)):
            return invoice.invoice
        raise Http404

    for model, association_permission, event_permission in ACCOUNTING_FILES[directory]:
        item = model.objects.filter(invoice=path, **scope).select_related("run").first()
        if item and (
            is_admin
            or (member_id is not None and item.member_id == member_id and model is AccountingItemExpense)
            or _can_read_accounting(request, item.run, association_permission, event_permission)
        ):
            return item.invoice
    return None


def _can_read_payment(request: HttpRequest, invoice: PaymentInvoice) -> bool:
    permission = INVOICE_PAGES.get(invoice.typ, INVOICE_DEFAULT_PAGE)
    registration = invoice.registration
    if registration is None and invoice.typ == PaymentType.REGISTRATION:
        # Older invoices can use idx instead of the foreign key.
        registration = (
            Registration.objects.filter(
                pk=invoice.idx,
                run__event__association_id=invoice.association_id,
            )
            .select_related("run")
            .first()
        )
    run = registration.run if registration else None
    return _can_read_accounting(request, run, [permission, "exe_verification"], "orga_payments")


def _can_read_accounting(
    request: HttpRequest,
    run: Run | None,
    association_permission: str | list[str],
    event_permission: str,
) -> bool:
    context = get_context(request)
    return has_association_permission(request, context, association_permission) or (
        run is not None
        and run.event.association_id == context["association_id"]
        and has_event_permission(request, context, run.get_slug(), event_permission)
    )
