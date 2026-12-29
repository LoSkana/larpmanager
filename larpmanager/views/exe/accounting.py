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

from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from larpmanager.accounting.balance import (
    association_accounting,
    association_accounting_data,
    check_accounting,
    get_run_accounting,
)
from larpmanager.accounting.gateway.registry import PAYMENT_GATEWAYS
from larpmanager.accounting.invoice import confirm_invoice, get_invoice_page, invoice_verify
from larpmanager.cache.basic import get_run_association_id
from larpmanager.forms.accounting import ExePaymentForm
from larpmanager.forms.writing import UploadElementsForm
from larpmanager.models.accounting import (
    AccountingItemDonation,
    AccountingItemExpense,
    AccountingItemInflow,
    AccountingItemMembership,
    AccountingItemOther,
    AccountingItemOutflow,
    AccountingItemPayment,
    AccountingItemTransaction,
    BalanceChoices,
    Collection,
    OtherChoices,
    PaymentChoices,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
    RecordAccounting,
    RefundRequest,
    RefundStatus,
)
from larpmanager.models.association import Association
from larpmanager.models.event import Run
from larpmanager.models.member import LogOperationType
from larpmanager.models.registration import Registration
from larpmanager.models.utils import get_sum
from larpmanager.templatetags.show_tags import format_decimal
from larpmanager.utils.core.checks import check_association_context
from larpmanager.utils.core.common import get_object_uuid, local_day_start
from larpmanager.utils.core.paginate import exe_paginate
from larpmanager.utils.edit.backend import backend_delete, backend_delete_frame, backend_get, save_log
from larpmanager.utils.edit.exe import ExeAction, exe_delete, exe_edit, exe_new
from larpmanager.utils.security.confirm import confirm_post
from larpmanager.utils.users.member_flags import (
    get_member_flags_eye_html,
    get_member_flags_html,
    get_member_in_association,
    member_flags_active,
)
from larpmanager.views.orga.accounting import payment_edit


def invoice_page(request: HttpRequest, invoice_uuid: str) -> str:
    """Return the accounting page owning the invoice, by its payment type."""
    invoice_type = (
        PaymentInvoice.objects.filter(uuid=invoice_uuid, association_id=request.association["id"])
        .values_list("typ", flat=True)
        .first()
    )
    return get_invoice_page(invoice_type)


@login_required
def exe_outflows(request: HttpRequest) -> HttpResponse:
    """Display paginated list of accounting outflows for association.

    This view function retrieves and displays a paginated list of accounting outflows
    for the current association. It requires proper association permissions and
    configures field display with custom callbacks for formatting.

    Args:
        request: Django HTTP request object containing user authentication and session data.
        Must be from an authenticated user with appropriate association permissions.

    Returns:
        HttpResponse: Rendered HTTP response containing the outflows list template with pagination
        and configured field display options.

    Notes:
        The function uses exe_paginate for consistent pagination behavior and applies
        custom formatting callbacks for statement downloads and expense type display.

    """
    # Check user permissions and get base context for association
    context = check_association_context(request, "exe_outflows")

    # Configure context with field definitions and display options
    context.update(
        {
            # Define related fields for efficient database queries
            "selrel": ("run", "run__event"),
            # Configure visible fields with localized headers
            "fields": [
                ("run", _("Event")),
                ("type", _("Type")),
                ("descr", _("Description")),
                ("value", _("Value")),
                ("payment_date", _("Date")),
                ("statement", _("Receipt")),
            ],
            # Define custom display callbacks for specific fields
            "callbacks": {
                "statement": lambda el: format_html("<a href='{}'>Download</a>", el.download()),
                "type": lambda el: el.get_exp_display(),
            },
            # DB paths for callback fields, enabling sort and search on these columns
            "field_db_paths": {"type": ["exp"]},
            # Add delete view name for delete button
            "delete_view": "exe_outflows_delete",
        },
    )

    # Return paginated view with configured context and template
    return exe_paginate(
        request,
        context,
        AccountingItemOutflow,
        "larpmanager/exe/accounting/outflows.html",
        "exe_outflows_edit",
    )


@login_required
def exe_outflows_new(request: HttpRequest) -> HttpResponse:
    """Create a new accounting outflow record."""
    return exe_new(request, ExeAction.OUTFLOWS)


@login_required
def exe_outflows_edit(request: HttpRequest, outflow_uuid: str) -> HttpResponse:
    """Edit accounting outflow record."""
    # Delegate to generic edit handler with outflow-specific form and redirect
    return exe_edit(request, ExeAction.OUTFLOWS, outflow_uuid)


@login_required
def exe_outflows_delete(request: HttpRequest, outflow_uuid: str) -> HttpResponse:
    """Delete outflow."""
    return exe_delete(request, ExeAction.OUTFLOWS, outflow_uuid)


@login_required
def exe_inflows(request: HttpRequest) -> HttpResponse:
    """Display paginated list of accounting inflows for association.

    Args:
        request: Django HTTP request object. Must be authenticated and have
            appropriate association permissions for viewing accounting inflows.

    Returns:
        HttpResponse: Rendered template response containing paginated list of
            accounting inflows with download links for statements.

    Raises:
        PermissionDenied: If user lacks required association permissions.

    """
    # Check user permissions for association accounting inflows access
    context = check_association_context(request, "exe_inflows")

    # Configure pagination context with related field optimization
    # and display field definitions for inflow data
    context.update(
        {
            # Optimize database queries by selecting related event data
            "selrel": ("run", "run__event"),
            # Define display fields with localized headers
            "fields": [
                ("run", _("Event")),
                ("descr", _("Description")),
                ("value", _("Value")),
                ("payment_date", _("Date")),
                ("statement", _("Receipt")),
            ],
            # Configure custom rendering callbacks for special fields
            "callbacks": {
                "statement": lambda el: format_html("<a href='{}'>Download</a>", el.download()),
            },
            "delete_view": "exe_inflows_delete",
        },
    )

    # Render paginated inflows list with edit functionality
    return exe_paginate(
        request,
        context,
        AccountingItemInflow,
        "larpmanager/exe/accounting/inflows.html",
        "exe_inflows_edit",
    )


@login_required
def exe_inflows_new(request: HttpRequest) -> HttpResponse:
    """Create a new inflow entry for the association."""
    return exe_new(request, ExeAction.INFLOWS)


@login_required
def exe_inflows_edit(request: HttpRequest, inflow_uuid: str) -> HttpResponse:
    """Edit an inflow entry for the association."""
    return exe_edit(request, ExeAction.INFLOWS, inflow_uuid)


@login_required
def exe_inflows_delete(request: HttpRequest, inflow_uuid: str) -> HttpResponse:
    """Delete inflow."""
    return exe_delete(request, ExeAction.INFLOWS, inflow_uuid)


@login_required
def exe_donations(request: HttpRequest) -> HttpResponse:
    """Display paginated list of donations for association.

    Renders a paginated table showing all donations made to the association,
    including member information, description, value, and creation date.

    Args:
        request (HttpRequest): Django HTTP request object. Must be from an
            authenticated user with appropriate association permissions.

    Returns:
        HttpResponse: Rendered template displaying the donations list with
            pagination controls and table headers for member, description,
            value, and date columns.

    Raises:
        PermissionDenied: If user lacks required association permissions.

    """
    # Check user has permission to view donations for this association
    context = check_association_context(request, "exe_donations")

    # Pending donation invoice approvals requiring confirmation
    context["pending_invoices"] = (
        PaymentInvoice.objects.filter(
            association_id=context["association_id"],
            status=PaymentStatus.SUBMITTED,
            typ=PaymentType.DONATE,
        )
        .select_related("member", "method")
        .order_by("-created")
    )

    # Define table column headers and their corresponding field names
    # These will be displayed in the donations list template
    context.update(
        {
            "fields": [
                ("member", _("User")),  # Donation maker
                ("descr", _("Description")),  # Donation description/purpose
                ("value", _("Value")),  # Monetary amount
                ("created", _("Date")),  # When donation was created
            ],
            "delete_view": "exe_donations_delete",
        },
    )

    # Render paginated donations list using the accounting template
    return exe_paginate(
        request,
        context,
        AccountingItemDonation,
        "larpmanager/exe/accounting/donations.html",
        "exe_donations_edit",
    )


@login_required
def exe_donations_new(request: HttpRequest) -> HttpResponse:
    """Create a new organization-wide donation entry."""
    return exe_new(request, ExeAction.DONATIONS)


@login_required
def exe_donations_edit(request: HttpRequest, donation_uuid: str) -> HttpResponse:
    """Edit an organization-wide donation entry."""
    return exe_edit(request, ExeAction.DONATIONS, donation_uuid)


@login_required
def exe_donations_delete(request: HttpRequest, donation_uuid: str) -> HttpResponse:
    """Delete donation."""
    return exe_delete(request, ExeAction.DONATIONS, donation_uuid)


@login_required
def exe_credits(request: HttpRequest) -> HttpResponse:
    """Display and manage credits for an association.

    This view function handles the display of accounting credits for an organization,
    providing a paginated list with filtering and editing capabilities.

    Args:
        request: The HTTP request object containing user session and parameters.

    Returns:
        HttpResponse: The rendered HTML response with credits data and pagination controls.

    """
    # Check user permissions for credits management
    context = check_association_context(request, "exe_credits")

    # Configure display context with relationship selections and field definitions
    context.update(
        {
            # Define related model fields for efficient database queries
            "selrel": ("run", "run__event"),
            "subtype": "credits",
            # Define table columns for credits display
            "fields": [
                ("member", _("User")),
                ("run", _("Event")),
                ("descr", _("Description")),
                ("value", _("Value")),
                ("created", _("Date")),
            ],
            "delete_view": "exe_credits_delete",
        },
    )

    # Render paginated credits list with editing capabilities
    return exe_paginate(
        request,
        context,
        AccountingItemOther,
        "larpmanager/exe/accounting/credits.html",
        "exe_credits_edit",
    )


@login_required
def exe_credits_new(request: HttpRequest) -> HttpResponse:
    """Create a new credit entry."""
    return exe_new(request, ExeAction.CREDITS)


@login_required
def exe_credits_edit(request: HttpRequest, credit_uuid: str) -> HttpResponse:
    """Simple edit view wrapper for credit management."""
    return exe_edit(request, ExeAction.CREDITS, credit_uuid)


@login_required
def exe_credits_delete(request: HttpRequest, credit_uuid: str) -> HttpResponse:
    """Delete credit."""
    return exe_delete(request, ExeAction.CREDITS, credit_uuid)


@login_required
def exe_tokens(request: HttpRequest) -> HttpResponse:
    """Display paginated list of accounting tokens for organization executives.

    This view handles the display of token-based accounting items with filtering
    and pagination capabilities for organization-level administrators.

    Args:
        request: The HTTP request object containing user and session data.

    Returns:
        HttpResponse: Rendered template with paginated token data and context.

    Raises:
        PermissionDenied: If user lacks 'exe_tokens' permission for the association.

    """
    # Check user permissions for token management at organization level
    context = check_association_context(request, "exe_tokens")

    # Configure context with table display settings and field definitions
    context.update(
        {
            # Define related field selections for optimized database queries
            "selrel": ("run", "run__event"),
            # Set subtype identifier for template rendering
            "subtype": "tokens",
            # Define table columns with localized headers
            "fields": [
                ("member", _("User")),
                ("run", _("Event")),
                ("descr", _("Description")),
                ("value", _("Value")),
                ("created", _("Date")),
            ],
            "delete_view": "exe_tokens_delete",
        },
    )
    # Render paginated view with AccountingItemOther model data
    return exe_paginate(
        request,
        context,
        AccountingItemOther,
        "larpmanager/exe/accounting/tokens.html",
        "exe_tokens_edit",
    )


@login_required
def exe_tokens_new(request: HttpRequest) -> HttpResponse:
    """Create a new registration token."""
    return exe_new(request, ExeAction.TOKENS)


@login_required
def exe_tokens_edit(request: HttpRequest, token_uuid: str) -> HttpResponse:
    """Edit an existing registration token."""
    return exe_edit(request, ExeAction.TOKENS, token_uuid)


@login_required
def exe_tokens_delete(request: HttpRequest, token_uuid: str) -> HttpResponse:
    """Delete token."""
    return exe_delete(request, ExeAction.TOKENS, token_uuid)


@login_required
def exe_expenses(request: HttpRequest) -> HttpResponse:
    """Handle expense management for organization executives.

    Displays a paginated list of accounting expense items with approval functionality.
    Only users with 'exe_expenses' permission can access this view.

    Args:
        request: HTTP request object containing user and session data

    Returns:
        HttpResponse: Rendered expenses page with paginated expense items

    """
    # Check user permissions for expense management
    context = check_association_context(request, "exe_expenses")
    approve = _("Approve")

    # Configure table display settings and field definitions
    context.update(
        {
            # Define related field selection for optimization
            "selrel": ("run", "run__event"),
            # Define table columns with display names
            "fields": [
                ("member", _("User")),
                ("type", _("Type")),
                ("action", _("Action")),
                ("run", _("Event")),
                ("descr", _("Description")),
                ("statement", _("Receipt")),
                ("value", _("Value")),
                ("created", _("Date")),
            ],
            # Define custom rendering callbacks for specific fields
            "callbacks": {
                # Render statement as downloadable link
                "statement": lambda el: format_html("<a href='{}'>Download</a>", el.download()),
                # Show approve button only for non-approved expenses
                "action": lambda el: (
                    format_html(
                        "<a href='{}' class='frame-confirm'>{}</a>",
                        reverse("exe_expenses_approve", args=[el.uuid]),
                        approve,
                    )
                    if not el.is_approved
                    else ""
                ),
                # Display human-readable expense type
                "type": lambda el: el.get_exp_display(),
            },
            # DB paths for callback fields, enabling sort and search on these columns
            "field_db_paths": {"type": ["exp"]},
            "delete_view": "exe_expenses_delete",
        },
    )

    # Return paginated expense list with edit functionality
    return exe_paginate(
        request,
        context,
        AccountingItemExpense,
        "larpmanager/exe/accounting/expenses.html",
        "exe_expenses_edit",
    )


@login_required
def exe_expenses_new(request: HttpRequest) -> HttpResponse:
    """Create a new expense for an association."""
    return exe_new(request, ExeAction.EXPENSES)


@login_required
def exe_expenses_edit(request: HttpRequest, expense_uuid: str) -> HttpResponse:
    """Edit an expense for an association."""
    return exe_edit(request, ExeAction.EXPENSES, expense_uuid)


@login_required
def exe_expenses_delete(request: HttpRequest, expense_uuid: str) -> HttpResponse:
    """Delete expense."""
    return exe_delete(request, ExeAction.EXPENSES, expense_uuid)


@login_required
def exe_expenses_approve(request: HttpRequest, expense_uuid: str) -> HttpResponse:
    """Approve an expense request for the current organization."""
    # Check user has permission to manage expenses
    context = check_association_context(request, "exe_expenses")

    # Retrieve the expense object, raise 404 if not found
    exp = get_object_uuid(AccountingItemExpense, expense_uuid)

    # Verify expense belongs to current organization
    if exp.association_id != context["association_id"]:
        msg = "not your orga"
        raise Http404(msg)

    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    # Show a confirmation page before applying the change: bare frame popup when
    # opened via the iframe modal, full-chrome confirm page on a direct GET otherwise
    if request.method != "POST":
        context["frame"] = is_frame
        context["el_name"] = str(exp)
        template = "elements/dashboard/approve_confirm.html" if is_frame else "elements/confirm_action.html"
        return render(request, template, context)

    # Mark expense as approved and save changes
    exp.is_approved = True
    exp.save()
    save_log(context, AccountingItemExpense, exp, exp.uuid, operation_type=LogOperationType.UPDATE)

    # Show success message and redirect to expenses list
    messages.success(request, _("Request approved"))
    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)
    return redirect("exe_expenses")


@login_required
def exe_payments(request: HttpRequest) -> HttpResponse:
    """Display paginated list of accounting payments for organization executives.

    Shows payment records with configurable fields including member info, payment method,
    type, status, event details, amounts, and VAT information (if VAT feature enabled).

    Args:
        request: Django HTTP request object containing user session and parameters

    Returns:
        HttpResponse: Rendered template with paginated payment data and context

    """
    # Check user permissions for accessing payments section
    context = check_association_context(request, "exe_payments")

    # Hide "New" button when association has no registrations to attach a payment to
    if not Registration.objects.filter(run__event__association_id=context["association_id"]).exists():
        context["hide_new"] = True

    # Show member status flags read-only, if the pseudo-feature is active for the association
    show_flags_eye = member_flags_active(context["association_id"], context)
    flags_url = reverse("exe_payment_member_flags") if show_flags_eye else None
    context["flags_url"] = flags_url

    # Pending registration invoice approvals requiring confirmation
    context["pending_invoices"] = (
        PaymentInvoice.objects.filter(
            association_id=context["association_id"],
            status=PaymentStatus.SUBMITTED,
            typ=PaymentType.REGISTRATION,
        )
        .select_related("member", "method")
        .order_by("-created")
    )

    # Define base fields to display in payments table
    fields = [
        ("member", _("User")),
        ("method", _("Method")),
        ("type", _("Type")),
        ("status", _("Status")),
        ("run", _("Event")),
        ("net", _("Net")),
        ("trans", _("Fee")),
        ("created", _("Date")),
        ("info", _("Info")),
        ("receipt", _("Receipt")),
    ]

    # Add VAT-related fields if VAT feature is enabled for this organization
    if "vat" in context["features"]:
        fields.append(("vat_ticket", _("VAT (Ticket)")))
        fields.append(("vat_options", _("VAT (Options)")))

    def _member_cell(row: AccountingItemPayment) -> str:
        if not row.member:
            return ""
        eye = get_member_flags_eye_html(row.member.uuid, flags_url) if show_flags_eye else ""
        return format_html("{}{}", row.member, eye)

    # Configure pagination context with field definitions and data callbacks
    context.update(
        {
            "selrel": ("registration__member", "registration__run", "inv", "inv__method"),  # Related fields to select
            "afield": "registration",  # Main field for filtering
            "fields": fields,  # Table column definitions
            # Callbacks for formatting display values in each column
            "callbacks": {
                "member": _member_cell,
                "run": lambda row: str(row.registration.run) if row.registration and row.registration.run else "",
                "method": lambda el: str(el.inv.method) if el.inv else "",
                "type": lambda el: el.get_pay_display(),
                "status": lambda el: el.inv.get_status_display() if el.inv else "",
                "net": lambda el: format_decimal(el.net),
                "trans": lambda el: format_decimal(el.trans) if el.trans else "",
                "receipt": lambda el: (
                    format_html("<a href='{}' target='_blank' download>{}</a>", el.inv.download(), _("Download"))
                    if el.inv and el.inv.invoice and el.pay == PaymentChoices.MONEY
                    else ""
                ),
            },
            # DB paths for callback fields, enabling sort and search on these columns
            "field_db_paths": {
                "member": ["registration__member__surname", "registration__member__name"],
                "method": ["inv__method__name"],
                "run": ["registration__run__search"],
                "type": ["pay"],
                "status": ["inv__status"],
                "net": ["net"],
                "trans": ["trans"],
            },
            "delete_view": "exe_payments_delete",
        },
    )

    # Return paginated view of AccountingItemPayment records
    return exe_paginate(
        request,
        context,
        AccountingItemPayment,
        "larpmanager/exe/accounting/payments.html",
        "exe_payments_edit",
    )


@login_required
def exe_payment_member_flags(request: HttpRequest) -> JsonResponse:
    """Return a member's status flags as read-only HTML for the payments page eye popup (AJAX POST)."""
    context = check_association_context(request, "exe_payments")

    if not member_flags_active(context["association_id"], context):
        return JsonResponse({"k": 0})

    try:
        member = get_member_in_association(context["association_id"], request.POST["mid"])
    except (ObjectDoesNotExist, KeyError):
        return JsonResponse({"k": 0})

    message = format_html("<h2>{}</h2>{}", member, get_member_flags_html(member, context["association_id"]))
    return JsonResponse({"k": 1, "v": message})


@login_required
def exe_payments_new(request: HttpRequest) -> HttpResponse:
    """Create a new organization-wide payment method."""
    return exe_new(request, ExeAction.PAYMENTS)


@login_required
def exe_payments_edit(request: HttpRequest, payment_uuid: str) -> HttpResponse:
    """Edit payment and its linked invoice (if present) in a combined form."""
    context = check_association_context(request, "exe_payments")
    context["exe"] = True
    return payment_edit(
        request,
        context,
        payment_uuid,
        ExePaymentForm,
        lambda: redirect("exe_payments"),
    )


@login_required
def exe_payments_delete(request: HttpRequest, payment_uuid: str) -> HttpResponse:
    """Delete payment."""
    return exe_delete(request, ExeAction.PAYMENTS, payment_uuid)


@login_required
def exe_invoices_delete(request: HttpRequest, invoice_uuid: str) -> HttpResponse:
    """Delete a payment invoice and redirect to the page listing invoices of its type."""
    page = invoice_page(request, invoice_uuid)
    context = check_association_context(request, page)
    if request.GET.get("frame") == "1" or request.POST.get("frame") == "1":
        context["frame"] = True
        return backend_delete_frame(request, context, PaymentInvoice, invoice_uuid)
    if request.method != "POST":
        backend_get(context, PaymentInvoice, invoice_uuid)
        context["el_name"] = str(context["el"])
        return render(request, "elements/confirm_action.html", context)
    backend_delete(request, context, PaymentInvoice, invoice_uuid)
    return redirect(page)


@login_required
def exe_invoices_confirm(request: HttpRequest, invoice_uuid: str) -> HttpResponse:
    """Confirm a payment invoice by updating its status.

    Changes invoice status from CREATED or SUBMITTED to CONFIRMED.
    A GET request only shows a confirmation page, the change requires a POST.
    Only invoices in CREATED or SUBMITTED status can be confirmed.

    Args:
        request: The HTTP request object containing user and session data
        invoice_uuid: The invoice uuid

    Returns:
        HttpResponse: Confirmation page, or redirect to the accounting page listing invoices of that type

    Raises:
        Http404: If invoice is already confirmed or in invalid status

    """
    # Check user permissions on the accounting page owning invoices of this type
    page = invoice_page(request, invoice_uuid)
    context = check_association_context(request, page)

    # Retrieve the specific invoice by number
    backend_get(context, PaymentInvoice, invoice_uuid)

    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    # Show a confirmation page before applying the change
    if request.method != "POST":
        context["frame"] = is_frame
        context["el_name"] = str(context["el"])
        template = "elements/dashboard/approve_confirm.html" if is_frame else "elements/confirm_action.html"
        return render(request, template, context)

    try:
        confirmed_invoice = confirm_invoice(context["el"], (PaymentStatus.CREATED, PaymentStatus.SUBMITTED))
    except ValidationError as exc:
        error_message = "; ".join(exc.messages)
        if is_frame:
            context["error_message"] = error_message
            return render(request, "elements/dashboard/approve_confirm.html", context)
        messages.error(request, error_message)
        return redirect(page)

    # Reject if invoice already processed
    if not confirmed_invoice:
        msg = "already done"
        raise Http404(msg)

    context["el"] = confirmed_invoice
    save_log(context, PaymentInvoice, context["el"], context["el"].uuid, operation_type=LogOperationType.UPDATE)

    # Show success message and redirect to the page listing invoices of that type
    messages.success(request, _("Element approved!"))
    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)
    return redirect(page)


@login_required
def exe_collections(request: HttpRequest) -> HttpResponse:
    """Display collections list for association executives."""
    # Check user permissions and get association context
    context = check_association_context(request, "exe_collections")

    # Pending collection invoice approvals requiring confirmation
    context["pending_invoices"] = (
        PaymentInvoice.objects.filter(
            association_id=context["association_id"],
            status=PaymentStatus.SUBMITTED,
            typ=PaymentType.COLLECTION,
        )
        .select_related("member", "method")
        .order_by("-created")
    )

    # Fetch collections with related data, ordered by creation date
    context["list"] = (
        Collection.objects.filter(association_id=context["association_id"])
        .select_related("member", "organizer")
        .order_by("-created")
    )

    return render(request, "larpmanager/exe/accounting/collections.html", context)


@login_required
def exe_collections_edit(request: HttpRequest, collection_uuid: str) -> HttpResponse:
    """Edit an existing collection."""
    return exe_edit(request, ExeAction.COLLECTIONS, collection_uuid)


@login_required
def exe_collections_delete(request: HttpRequest, collection_uuid: str) -> HttpResponse:
    """Delete collection."""
    return exe_delete(request, ExeAction.COLLECTIONS, collection_uuid)


@login_required
def exe_refunds(request: HttpRequest) -> HttpResponse:
    """Handle refund requests management for organization executives.

    This view displays a paginated list of refund requests with status information
    and action buttons for processing pending refunds.

    Args:
        request: HttpRequest object containing the user's request data

    Returns:
        HttpResponse: For rendering the refunds template with pagination

    Raises:
        PermissionDenied: If user lacks exe_refunds permission

    """
    # Check user permissions for refund management
    context = check_association_context(request, "exe_refunds")
    done = _("Done")

    # Define table column headers and their display names
    context.update(
        {
            "fields": [
                ("details", _("General information")),
                ("member", _("User")),
                ("value", _("Total required")),
                ("credits", _("Remaining credits")),
                ("status", _("Status")),
                ("action", _("Action")),
            ],
            # Configure column data transformation callbacks
            "callbacks": {
                # Display human-readable status text
                "status": lambda el: el.get_status_display(),
                # Show action button only for unpaid refunds
                "action": lambda el: (
                    format_html("<a href='{}'>{}</a>", reverse("exe_refunds_confirm", args=[el.uuid]), done)
                    if el.status != RefundStatus.PAYED
                    else ""
                ),
            },
            # DB paths for callback fields, enabling sort and search on these columns
            "field_db_paths": {"status": ["status"]},
            "delete_view": "exe_refunds_delete",
        },
    )

    # Return paginated refund requests with template context
    return exe_paginate(request, context, RefundRequest, "larpmanager/exe/accounting/refunds.html", "exe_refunds_edit")


@login_required
def exe_refunds_new(request: HttpRequest) -> HttpResponse:
    """Create a new refund request."""
    return exe_new(request, ExeAction.REFUNDS)


@login_required
def exe_refunds_edit(request: HttpRequest, refund_uuid: str) -> HttpResponse:
    """Single-line wrapper - delegates to exe_edit with refund form."""
    return exe_edit(request, ExeAction.REFUNDS, refund_uuid)


@login_required
def exe_refunds_delete(request: HttpRequest, refund_uuid: str) -> HttpResponse:
    """Delete refund."""
    return exe_delete(request, ExeAction.REFUNDS, refund_uuid)


@login_required
def exe_refunds_confirm(request: HttpRequest, refund_uuid: str) -> HttpResponse:
    """Confirm a refund request by changing its status to PAYED.

    This view handles the confirmation of refund requests by updating their status
    from REQUEST to PAYED. Only requests in REQUEST status can be confirmed.

    Args:
        request: The HTTP request object containing user authentication and permissions
        refund_uuid: The uuid of the refund request to confirm

    Returns:
        HttpResponse: Redirect to the refunds list page after successful confirmation

    Raises:
        Http404: If the refund request is not in REQUEST status (already processed)

    """
    # Check user permissions for accessing refund management
    context = check_association_context(request, "exe_refunds")

    # Retrieve the specific refund request by number
    backend_get(context, RefundRequest, refund_uuid)

    # Lock the request so concurrent confirmations cannot both deliver it
    with transaction.atomic():
        refund = RefundRequest.objects.select_for_update().get(pk=context["el"].pk)

        # Prevent duplicate processing of already confirmed requests
        if refund.status != RefundStatus.REQUEST:
            msg = "already done"
            raise Http404(msg)

        # Update status to indicate the refund has been paid
        refund.status = RefundStatus.PAYED
        refund.save()

    # Show success message to the user and redirect to refunds list
    messages.success(request, _("Element approved!"))
    return redirect("exe_refunds")


@login_required
def exe_accounting(request: HttpRequest) -> HttpResponse:
    """Render organization-wide accounting dashboard."""
    # Check user permissions for accounting access
    context = check_association_context(request, "exe_accounting")

    # Populate context with accounting data
    association_accounting(context)

    return render(request, "larpmanager/exe/accounting/accounting.html", context)


@login_required
def exe_year_accounting(request: HttpRequest) -> JsonResponse:
    """Get accounting data for a specific year."""
    # Check association permissions for accounting access
    context = check_association_context(request, "exe_accounting")

    # Parse and validate year parameter from POST data
    try:
        year = int(request.POST.get("year"))
    except (ValueError, TypeError):
        return JsonResponse({"error": "Invalid year parameter"}, status=400)

    # Build response with association ID and accounting data
    res = {"association_id": context["association_id"]}
    association_accounting_data(res, year)
    return JsonResponse({"res": res})


@login_required
def exe_run_accounting(request: HttpRequest, run_uuid: str) -> HttpResponse:
    """Display accounting information for a specific run.

    Args:
        request: The HTTP request object
        run_uuid: UUID of the run to display accounting for

    Returns:
        Rendered accounting template with run and accounting data

    Raises:
        Http404: If run doesn't belong to user's association

    """
    # Check user has accounting permissions for this association
    context = check_association_context(request, "exe_accounting")

    # Get the run and verify ownership
    context["run"] = get_object_uuid(Run, run_uuid)
    if get_run_association_id(context["run"].id) != context["association_id"]:
        msg = "not your run"
        raise Http404(msg)

    # Get accounting data for this run
    context["summary"], context["details"] = get_run_accounting(context["run"], context)
    return render(request, "larpmanager/orga/accounting/accounting.html", context)


@login_required
def exe_accounting_rec(request: HttpRequest) -> HttpResponse:
    """Display accounting records for the organization."""
    context = check_association_context(request, "exe_accounting_rec")

    # Get accounting records for the organization (not tied to specific runs)
    context["list"] = RecordAccounting.objects.filter(
        association_id=context["association_id"],
        run__isnull=True,
    ).order_by("created")

    # If no records exist, create them and redirect
    if len(context["list"]) == 0:
        check_accounting(context["association_id"])
        return redirect("exe_accounting_rec")

    # Set date range based on first and last records
    context["start"] = context["list"].first().created
    context["end"] = context["list"].last().created

    return render(request, "larpmanager/exe/accounting/accounting_rec.html", context)


def check_year(request: HttpRequest, context: dict) -> int:
    """Check and validate the year parameter from request data.

    Retrieves the association from context, generates a list of valid years
    from the association's creation year to the current year, and validates
    the year parameter from POST data if present.

    Args:
        request: The HTTP request object containing POST data
        context: Context dictionary containing association ID and other data

    Returns:
        int: The validated year value, defaults to current year if invalid

    Raises:
        ObjectDoesNotExist: If association with given ID doesn't exist

    """
    # Get association and generate valid years range
    association = Association.objects.get(pk=context["association_id"])
    context["years"] = list(range(timezone.localdate().year, timezone.localtime(association.created).year - 1, -1))

    if not context["years"]:
        context["years"] = [timezone.localdate().year]

    # Process POST data if present
    if request.POST:
        try:
            # Attempt to parse year from POST data
            context["year"] = int(request.POST.get("year"))
        except (ValueError, TypeError):
            # Fall back to current year if parsing fails
            context["year"] = context["years"][0]
    else:
        # Default to current year if no POST data
        context["year"] = context["years"][0]

    return context["year"]


@login_required
def exe_balance(request: HttpRequest) -> HttpResponse:
    """Display association balance sheet for a specific year.

    Calculates totals for memberships, donations, tickets, and expenses from
    various accounting models to generate comprehensive financial reporting.
    Proportionally distributes reimbursements across expense categories.

    Args:
        request: Django HTTP request object with user authentication and year parameter

    Returns:
        HttpResponse: Rendered balance sheet template with financial data including:
            - memberships: Total membership fees
            - donations: Total donations
            - tickets: Net ticket revenue (payments - transaction fees)
            - inflows: Total inflows
            - expenditure: Dict of expenses by category
            - in: Total incoming funds
            - out: Total outgoing funds
            - bal: Balance (in - out)

    Raises:
        PermissionDenied: If user lacks exe_balance permission

    """
    # Verify user has executive balance permission
    context = check_association_context(request, "exe_balance")
    year = check_year(request, context)

    # Define date range for the selected year
    start = date(year, 1, 1)
    end = date(year + 1, 1, 1)
    start_datetime = local_day_start(start)
    end_datetime = local_day_start(end)

    # Calculate total membership fees for the year
    context["memberships"] = get_sum(
        AccountingItemMembership.objects.filter(association_id=context["association_id"], year=year),
    )

    # Membership fees collected this year but attributed to next year (advance payments)
    context["membership_advances"] = get_sum(
        AccountingItemMembership.objects.filter(
            association_id=context["association_id"],
            year=year + 1,
            created__gte=start_datetime,
            created__lt=end_datetime,
        ),
    )

    # Calculate total donations received in the year
    context["donations"] = get_sum(
        AccountingItemDonation.objects.filter(
            association_id=context["association_id"],
            created__gte=start_datetime,
            created__lt=end_datetime,
        ),
    )

    # Calculate net ticket revenue (cash payments minus transaction fees)
    context["tickets"] = get_sum(
        AccountingItemPayment.objects.filter(
            association_id=context["association_id"],
            pay=PaymentChoices.MONEY,
            created__gte=start_datetime,
            created__lt=end_datetime,
        ),
    ) - get_sum(
        AccountingItemTransaction.objects.filter(
            association_id=context["association_id"],
            created__gte=start_datetime,
            created__lt=end_datetime,
        ),
    )

    # Calculate total inflows for the year
    context["inflows"] = get_sum(
        AccountingItemInflow.objects.filter(
            association_id=context["association_id"],
            payment_date__gte=start,
            payment_date__lt=end,
        ),
    )

    # Sum all incoming funds (advances for next year are cash received this year)
    context["in"] = (
        context["memberships"]
        + context["membership_advances"]
        + context["donations"]
        + context["tickets"]
        + context["inflows"]
    )

    # Initialize expenditure tracking
    context["expenditure"] = {}
    context["out"] = 0

    # Calculate total refunds/reimbursements for proportional distribution
    context["rimb"] = get_sum(
        AccountingItemOther.objects.filter(
            association_id=context["association_id"],
            created__gte=start_datetime,
            created__lt=end_datetime,
            oth=OtherChoices.REFUND,
        ),
    )

    # Initialize expenditure categories with zero values
    for value, label in BalanceChoices.choices:
        context["expenditure"][value] = {"name": label, "value": 0}

    # Bucket for expenses without a balance category
    context["expenditure"][None] = {"name": _("Not specified"), "value": 0}

    # Aggregate approved personal expenses by balance category
    for el in (
        AccountingItemExpense.objects.filter(
            association_id=context["association_id"],
            created__gte=start_datetime,
            created__lt=end_datetime,
            is_approved=True,
        )
        .values("balance")
        .annotate(Sum("value"))
    ):
        value = el["value__sum"]
        bl = el["balance"]
        context["expenditure"][bl]["value"] = value
        context["out"] += value

    # Proportionally distribute reimbursements across expense categories
    tot = context["out"]
    context["out"] = 0
    if tot:
        # Recalculate each category's value based on proportion of total reimbursed
        for bl in context["expenditure"]:
            v = context["expenditure"][bl]["value"]
            # Resample value based on actual reimbursements issued
            v = (v / tot) * context["rimb"]
            context["out"] += v
            context["expenditure"][bl]["value"] = v

    # Add association-level outflows to expenditure categories
    for el in (
        AccountingItemOutflow.objects.filter(
            association_id=context["association_id"],
            payment_date__gte=start,
            payment_date__lt=end,
        )
        .values("balance")
        .annotate(Sum("value"))
    ):
        value = el["value__sum"]
        bl = el["balance"]
        context["expenditure"][bl]["value"] += value
        context["out"] += value

    # Hide the unspecified bucket when empty
    if not context["expenditure"][None]["value"]:
        del context["expenditure"][None]

    # Calculate final balance
    context["bal"] = context["in"] - context["out"]

    return render(request, "larpmanager/exe/accounting/balance.html", context)


@login_required
def exe_verification(request: HttpRequest) -> HttpResponse:
    """Handle payment verification process with invoice upload and processing.

    This function manages the verification of payment invoices by allowing users to
    view pending payments and upload verification documents. It excludes automated
    payment methods and processes manual verification uploads.

    Args:
        request: HTTP request object containing user data and potentially uploaded files
            for payment verification processing

    Returns:
        HttpResponse: Rendered verification template containing pending payments list
            and file upload form for verification documents

    Raises:
        PermissionError: If user lacks required association permissions for verification

    """
    # Check user permissions and get association context
    context = check_association_context(request, "exe_verification")

    # Query pending payment invoices excluding automated payment methods
    # Filter out created status and electronic payment methods that auto-verify
    context["todo"] = (
        PaymentInvoice.objects.filter(association_id=context["association_id"], verified=False)
        .exclude(status=PaymentStatus.CREATED)
        .exclude(method__slug__in=PAYMENT_GATEWAYS)
        .select_related("method")
    )

    # Extract registration payment IDs for further processing
    check = [el.id for el in context["todo"] if el.typ == PaymentType.REGISTRATION]

    # Get accounting payment records for registration payments
    payments = AccountingItemPayment.objects.filter(inv_id__in=check)

    # Create mapping from invoice ID to run-member identifier
    # Build sets of unique run and member IDs for efficient querying
    aux = {acc.inv_id: f"{acc.registration.run_id}-{acc.member_id}" for acc in payments}
    run_ids = {acc.registration.run_id for acc in payments}
    member_ids = {acc.member_id for acc in payments}

    # Cache registration special codes using run-member composite key
    # This avoids N+1 queries when displaying registration codes
    cache = {
        f"{registration.run_id}-{registration.member_id}": registration.uuid
        for registration in Registration.objects.filter(run_id__in=run_ids, member_id__in=member_ids)
    }

    # Attach registration codes to payment invoice objects
    for el in context["todo"]:
        el.reg_cod = cache.get(aux.get(el.id))

    # Handle file upload for payment verification
    if request.method == "POST":
        form = UploadElementsForm(request.POST, request.FILES, only_one=True)
        if form.is_valid() and "first" in request.FILES:
            # Process uploaded verification file and count verified payments
            counter = invoice_verify(context, request.FILES["first"])
            messages.success(request, _("Verified payments!") + " " + str(counter))
            return redirect("exe_verification")

    else:
        # Initialize empty form for GET requests
        form = UploadElementsForm(only_one=True)

    context["form"] = form

    return render(request, "larpmanager/exe/verification.html", context)


@login_required
@confirm_post
def exe_verification_manual(request: HttpRequest, invoice_uuid: str) -> HttpResponse:
    """Manually verify a payment invoice for an organization.

    This view allows organization executives to manually confirm payment invoices
    that belong to their organization. It checks permissions, validates ownership,
    and prevents duplicate verification.

    Args:
        request: The HTTP request object containing user and session data
        invoice_uuid: The primary key of the PaymentInvoice to verify

    Returns:
        HttpResponse: Redirect to the verification list page

    Raises:
        Http404: If the invoice doesn't belong to the user's organization

    """
    # Check user has permission to access manual verification
    context = check_association_context(request, "exe_verification")

    # Retrieve the invoice to verify
    invoice = get_object_uuid(PaymentInvoice, invoice_uuid)

    # Ensure invoice belongs to user's organization
    if invoice.association_id != context["association_id"]:
        msg = "not your association!"
        raise Http404(msg)

    # Check if payment is already verified to prevent duplicates
    if invoice.verified:
        messages.warning(request, _("Payment already confirmed"))
        return redirect("exe_verification")

    # Mark invoice as verified and save changes
    invoice.verified = True
    invoice.save()

    # Notify user of successful verification
    messages.success(request, _("Payment confirmed"))
    return redirect("exe_verification")
