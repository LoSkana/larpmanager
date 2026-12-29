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

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from larpmanager.accounting.balance import get_run_accounting
from larpmanager.cache.basic import get_run_event_id
from larpmanager.cache.config import get_association_config
from larpmanager.forms.accounting import (
    ExeInvoiceForm,
    OrgaPaymentForm,
    OrgaPersonalExpenseForm,
)
from larpmanager.models.accounting import (
    AccountingItemExpense,
    AccountingItemInflow,
    AccountingItemOther,
    AccountingItemOutflow,
    AccountingItemPayment,
    Discount,
    PaymentChoices,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
)
from larpmanager.models.member import LogOperationType
from larpmanager.templatetags.show_tags import format_decimal
from larpmanager.utils.core.checks import check_event_context
from larpmanager.utils.core.common import get_object_uuid
from larpmanager.utils.core.exceptions import UserPermissionError
from larpmanager.utils.core.paginate import orga_paginate
from larpmanager.utils.edit.backend import backend_delete, backend_delete_frame, backend_get, save_log
from larpmanager.utils.edit.base import render_frame_or_fallback
from larpmanager.utils.edit.orga import OrgaAction, orga_delete, orga_edit, orga_new
from larpmanager.utils.users.member_flags import (
    get_member_flags_eye_html,
    get_member_flags_html,
    get_member_in_association,
    member_flags_active,
)


@login_required
def orga_discounts(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display and manage discounts for an event."""
    # Check permissions and get event context
    context = check_event_context(request, event_slug, "orga_discounts")

    # Get all discounts for the event ordered by number
    context["list"] = Discount.objects.filter(event=context["event"]).order_by("order")

    return render(request, "larpmanager/orga/accounting/discounts.html", context)


@login_required
def orga_discounts_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create a new discount for event."""
    return orga_new(request, event_slug, OrgaAction.DISCOUNTS)


@login_required
def orga_discounts_edit(request: HttpRequest, event_slug: str, discount_uuid: str) -> HttpResponse:
    """Edit discount for event."""
    return orga_edit(request, event_slug, OrgaAction.DISCOUNTS, discount_uuid)


@login_required
def orga_discounts_delete(request: HttpRequest, event_slug: str, discount_uuid: str) -> HttpResponse:
    """Delete discount for event."""
    return orga_delete(request, event_slug, OrgaAction.DISCOUNTS, discount_uuid)


@login_required
def orga_expenses_my(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display user's personal expenses for an event run."""
    context = check_event_context(request, event_slug, "orga_expenses_my")
    context["list"] = AccountingItemExpense.objects.filter(run=context["run"], member=context["member"]).order_by(
        "-created",
    )
    return render(request, "larpmanager/orga/accounting/expenses_my.html", context)


@login_required
def orga_expenses_my_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create a new personal expense reimbursement request.

    This view handles both GET and POST requests for creating new personal
    expense reimbursement items. On GET, it displays an empty form. On POST,
    it validates and saves the expense, then redirects appropriately.

    Args:
        request: Django HTTP request object containing user data and form submission
        event_slug: Event slug identifier used to identify the specific event/run

    Returns:
        HttpResponse: Rendered form template for GET requests or redirect response
        for successful POST requests. Returns form with validation errors on
        invalid POST submissions.

    Raises:
        PermissionDenied: If user lacks required permissions for the event

    """
    # Check user permissions and get event context
    context = check_event_context(request, event_slug, "orga_expenses_my")

    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    if request.method == "POST":
        # Process form submission with uploaded files
        form = OrgaPersonalExpenseForm(request.POST, request.FILES, context=context)

        if form.is_valid():
            # Save expense without committing to add additional fields
            exp = form.save(commit=False)

            # Set required relationship fields from context and user
            exp.run = context["run"]
            exp.member = context["member"]
            exp.association_id = context["association_id"]
            exp.save()
            save_log(context, AccountingItemExpense, exp, None)

            # Show success message to user
            messages.success(request, _("Reimbursement request item added"))

            if is_frame:
                return render(request, "elements/dashboard/form_success.html", context)

            # Redirect based on user's choice to continue or finish
            if "continue" in request.POST:
                return redirect("orga_expenses_my_new", event_slug=context["run"].get_slug())
            return redirect("orga_expenses_my", event_slug=context["run"].get_slug())
    else:
        # Create empty form for GET request
        form = OrgaPersonalExpenseForm(context=context)

    # Add form to context and render template
    context["form"] = form
    context["add_another"] = True
    return render_frame_or_fallback(request, context, is_frame, "larpmanager/orga/accounting/expenses_my_new.html")


@login_required
def orga_invoices_confirm(request: HttpRequest, event_slug: str, invoice_uuid: str) -> HttpResponse:
    """Confirm a payment invoice for an organization event.

    This function allows organizers to confirm payment invoices that are in
    CREATED or SUBMITTED status. Once confirmed, the invoice status is updated
    to CONFIRMED and the user is redirected back to the payments list.

    Args:
        request: The HTTP request object containing user and session data
        event_slug: Event identifier string for URL routing
        invoice_uuid: The uuid of invoice to confirm

    Returns:
        HttpResponse: Redirect to the payments list page with success/warning message

    Raises:
        Http404: If the invoice doesn't belong to the current event
        PermissionDenied: If user lacks orga_payments permission (via check_event_context)

    """
    # Check user permissions and get event context
    context = check_event_context(request, event_slug, "orga_payments")

    # Retrieve the payment invoice by number
    backend_get(context, PaymentInvoice, invoice_uuid)

    # Verify invoice belongs to the current event run
    if context["el"].registration.run_id != context["run"].id:
        msg = "i'm sorry, what?"
        raise Http404(msg)

    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    # Show a confirmation page before applying the change: bare frame popup when
    # opened via the iframe modal, full-chrome confirm page on a direct GET otherwise
    if request.method != "POST":
        context["frame"] = is_frame
        context["el_name"] = str(context["el"])
        template = "elements/dashboard/approve_confirm.html" if is_frame else "elements/confirm_action.html"
        return render(request, template, context)

    # Check if invoice can be confirmed (must be CREATED or SUBMITTED)
    if context["el"].status == PaymentStatus.CREATED or context["el"].status == PaymentStatus.SUBMITTED:
        # Update status to confirmed and save
        context["el"].status = PaymentStatus.CONFIRMED
    else:
        # Invoice already processed - show warning and redirect
        messages.warning(request, _("Receipt already confirmed."))
        if is_frame:
            return render(request, "elements/dashboard/form_success.html", context)
        return redirect("orga_payments", event_slug=context["run"].get_slug())

    # Save the updated invoice status
    context["el"].save()
    save_log(context, PaymentInvoice, context["el"], context["el"].uuid, operation_type=LogOperationType.UPDATE)

    # Show success message and redirect to invoices list
    messages.success(request, _("Element approved!"))
    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)
    return redirect("orga_payments", event_slug=context["run"].get_slug())


@login_required
def orga_invoices_delete(request: HttpRequest, event_slug: str, invoice_uuid: str) -> HttpResponse:
    """Delete a payment invoice and redirect to payments."""
    context = check_event_context(request, event_slug, "orga_payments")
    if request.GET.get("frame") == "1" or request.POST.get("frame") == "1":
        context["frame"] = True
        return backend_delete_frame(request, context, PaymentInvoice, invoice_uuid)
    if request.method != "POST":
        backend_get(context, PaymentInvoice, invoice_uuid)
        context["el_name"] = str(context["el"])
        return render(request, "elements/confirm_action.html", context)
    backend_delete(request, context, PaymentInvoice, invoice_uuid)
    return redirect("orga_payments", event_slug=context["run"].get_slug())


@login_required
def orga_accounting(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display accounting overview for an event run."""
    # Check permissions and retrieve event context
    context = check_event_context(request, event_slug, "orga_accounting")

    # Get accounting data for the run
    context["summary"], context["details"] = get_run_accounting(context["run"], context)

    return render(request, "larpmanager/orga/accounting/accounting.html", context)


@login_required
def orga_tokens(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display and manage accounting tokens for an organization's events.

    This view handles the display of accounting tokens (credits/debits) for events
    within an organization, providing a paginated interface for token management.

    Args:
        request: The HTTP request object containing user and session data
        event_slug: The event slug identifier for context resolution

    Returns:
        dict: Rendered response containing the tokens page with pagination

    Raises:
        PermissionDenied: If user lacks 'orga_tokens' permission for the event

    """
    # Check user permissions for token management in the specified event
    context = check_event_context(request, event_slug, "orga_tokens")

    # Configure context with relationship selectors and display metadata
    # 'selrel' defines the database relationships to follow for data retrieval
    # 'subtype' categorizes this view as a token management interface
    context.update(
        {
            "selrel": ("run", "run__event"),  # Follow run -> event relationships
            "subtype": "tokens",  # Mark as token management subtype
            # Define table columns with localized headers for the token list
            "fields": [
                ("member", _("User")),  # Token holder/user
                ("run", _("Event")),  # Associated event run
                ("descr", _("Description")),  # Token description/purpose
                ("value", _("Value")),  # Token monetary value
                ("created", _("Date")),  # Token creation timestamp
            ],
            "delete_view": "orga_tokens_delete",
        },
    )

    # Return paginated view of AccountingItemOther objects (tokens)
    # Uses the organization accounting tokens template and edit route
    return orga_paginate(
        request,
        context,
        AccountingItemOther,
        "larpmanager/orga/accounting/tokens.html",
        "orga_tokens_edit",
    )


@login_required
def orga_tokens_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create a new organization token for a specific event."""
    return orga_new(request, event_slug, OrgaAction.TOKENS)


@login_required
def orga_tokens_edit(request: HttpRequest, event_slug: str, token_uuid: str) -> HttpResponse:
    """Edit an organization token for a specific event."""
    return orga_edit(request, event_slug, OrgaAction.TOKENS, token_uuid)


@login_required
def orga_tokens_delete(request: HttpRequest, event_slug: str, token_uuid: str) -> HttpResponse:
    """Delete token for event."""
    return orga_delete(request, event_slug, OrgaAction.TOKENS, token_uuid)


@login_required
def orga_credits(request: HttpRequest, event_slug: str) -> HttpResponse:
    """View for displaying and managing organization credits.

    Args:
        request: The HTTP request object containing user information and parameters
        event_slug: The event slug identifier for permission checking

    Returns:
        HttpResponse: Rendered paginated credits page with accounting items

    """
    # Check user permissions for accessing organization credits functionality
    context = check_event_context(request, event_slug, "orga_credits")

    # Determine if page must be readonly in events
    context["readonly_event"] = _is_credit_readonly(context)

    # Configure context with relationship selectors and field definitions
    context.update(
        {
            "selrel": ("run", "run__event"),  # Database relationship path for filtering
            "subtype": "credits",  # Accounting item subtype identifier
            # Define display fields with their localized labels
            "fields": [
                ("member", _("User")),
                ("run", _("Event")),
                ("descr", _("Description")),
                ("value", _("Value")),
                ("created", _("Date")),
            ],
            "delete_view": "orga_credits_delete",
        },
    )

    # Return paginated view of accounting items using the configured context
    return orga_paginate(
        request,
        context,
        AccountingItemOther,
        "larpmanager/orga/accounting/credits.html",
        "orga_credits_edit",
    )


def _is_credit_readonly(context: dict) -> bool:
    """Check if credits cannot be edited in orga pages."""
    return get_association_config(
        context["event"].association_id,
        "credit_readonly_event",
        context=context,
    )


@login_required
def orga_credits_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create new organization credits."""
    # Check user permissions for accessing organization credits functionality
    context = check_event_context(request, event_slug, "orga_credits")

    # Check if user is allowed
    if _is_credit_readonly(context):
        raise UserPermissionError

    return orga_new(request, event_slug, OrgaAction.CREDITS)


@login_required
def orga_credits_edit(request: HttpRequest, event_slug: str, credit_uuid: str) -> HttpResponse:
    """Edit organization credits."""
    # Check user permissions for accessing organization credits functionality
    context = check_event_context(request, event_slug, "orga_credits")

    # Check if user is allowed
    if _is_credit_readonly(context):
        raise UserPermissionError

    return orga_edit(request, event_slug, OrgaAction.CREDITS, credit_uuid)


@login_required
def orga_credits_delete(request: HttpRequest, event_slug: str, credit_uuid: str) -> HttpResponse:
    """Delete credit for event."""
    # Check user permissions for accessing organization credits functionality
    context = check_event_context(request, event_slug, "orga_credits")

    # Check if user is allowed
    if _is_credit_readonly(context):
        raise UserPermissionError

    return orga_delete(request, event_slug, OrgaAction.CREDITS, credit_uuid)


@login_required
def orga_payments(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display organization payments page with filterable payment data.

    Args:
        request: HTTP request object containing user session and form data
        event_slug: Event slug identifier for permission checking and context

    Returns:
        HttpResponse: Rendered payments page with paginated payment data

    """
    # Check user permissions for accessing organization payments
    context = check_event_context(request, event_slug, "orga_payments")

    # Show member status flags read-only, if the pseudo-feature is active for the association
    show_flags_eye = member_flags_active(context["association_id"], context)
    flags_url = reverse("orga_payment_member_flags", args=[event_slug]) if show_flags_eye else None
    context["flags_url"] = flags_url

    # Pending registration invoice approvals for this run
    context["pending_invoices"] = (
        PaymentInvoice.objects.filter(
            registration__run=context["run"],
            status=PaymentStatus.SUBMITTED,
            typ=PaymentType.REGISTRATION,
        )
        .select_related("member", "method")
        .order_by("-created")
    )

    # Define base table fields for payment display
    fields = [
        ("member", _("User")),
        ("method", _("Method")),
        ("type", _("Type")),
        ("status", _("Status")),
        ("net", _("Net")),
        ("trans", _("Fee")),
        ("created", _("Date")),
        ("receipt", _("Receipt")),
    ]

    # Add VAT fields if VAT feature is enabled
    if "vat" in context["features"]:
        fields.append(("vat_ticket", _("VAT (Ticket)")))
        fields.append(("vat_options", _("VAT (Options)")))

    def _member_cell(row: AccountingItemPayment) -> str:
        member = row.registration.member if row.registration else None
        if not member:
            return ""
        eye = get_member_flags_eye_html(member.uuid, flags_url) if show_flags_eye else ""
        return format_html("{}{}", member, eye)

    # Configure context with database relations and field callbacks
    context.update(
        {
            # Define select_related fields for efficient database queries
            "selrel": ("registration__member", "registration__run", "inv", "inv__method"),
            "afield": "registration",
            "fields": fields,
            # Define callback functions for data formatting
            "callbacks": {
                "member": _member_cell,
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
            "delete_view": "orga_payments_delete",
            # DB paths for callback fields, enabling sort and search on these columns
            "field_db_paths": {
                "member": ["registration__member__surname", "registration__member__name"],
                "method": ["inv__method__name"],
                "net": ["net"],
                "trans": ["trans"],
                "type": ["pay"],
                "status": ["inv__status"],
            },
        },
    )

    # Return paginated payment data with configured template
    return orga_paginate(
        request,
        context,
        AccountingItemPayment,
        "larpmanager/orga/accounting/payments.html",
        "orga_payments_edit",
    )


@login_required
def orga_payment_member_flags(request: HttpRequest, event_slug: str) -> JsonResponse:
    """Return a member's status flags as read-only HTML for the payments page eye popup (AJAX POST)."""
    context = check_event_context(request, event_slug, "orga_payments")

    if not member_flags_active(context["association_id"], context):
        return JsonResponse({"k": 0})

    try:
        member = get_member_in_association(context["association_id"], request.POST["mid"])
    except (ObjectDoesNotExist, KeyError):
        return JsonResponse({"k": 0})

    message = format_html("<h2>{}</h2>{}", member, get_member_flags_html(member, context["association_id"]))
    return JsonResponse({"k": 1, "v": message})


@login_required
def orga_payments_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create a new payment for an event."""
    return orga_new(request, event_slug, OrgaAction.PAYMENTS)


def payment_edit(
    request: HttpRequest,
    context: dict,
    payment_uuid: str,
    payment_form_class: type,
    redirect_fn: callable,
) -> HttpResponse:
    """Edit payment and its linked invoice in a combined form.

    Args:
        request: HTTP request object
        context: Context dictionary (already initialized with permission check)
        payment_uuid: UUID of the payment to edit
        payment_form_class: Form class to use for the payment (ExePaymentForm or OrgaPaymentForm)
        redirect_fn: Callable returning the redirect response on success

    Returns:
        HttpResponse with the edit form or redirect on success

    """
    backend_get(context, AccountingItemPayment, payment_uuid)
    el = context["el"]
    invoice = el.inv

    if request.method == "POST":
        payment_form = payment_form_class(request.POST, request.FILES, instance=el, context=context)
        invoice_form = (
            ExeInvoiceForm(request.POST, request.FILES, instance=invoice, context=context) if invoice else None
        )

        payment_valid = payment_form.is_valid()
        invoice_valid = invoice_form.is_valid() if invoice_form else True

        if payment_valid and invoice_valid:
            saved_payment = payment_form.save()
            save_log(context, AccountingItemPayment, saved_payment, el.uuid)
            if invoice_form:
                saved_invoice = invoice_form.save()
                save_log(context, type(saved_invoice), saved_invoice, None, operation_type=LogOperationType.UPDATE)
            messages.success(request, _("Element saved!"))
            return redirect_fn()

        context["form1"] = payment_form
        context["form2"] = invoice_form
    else:
        context["form1"] = payment_form_class(instance=el, context=context)
        context["form2"] = ExeInvoiceForm(instance=invoice, context=context) if invoice else None

    return render(request, "larpmanager/orga/edit_multi.html", context)


@login_required
def orga_payments_edit(request: HttpRequest, event_slug: str, payment_uuid: str) -> HttpResponse:
    """Edit payment and its linked invoice (if present) in a combined form."""
    context = check_event_context(request, event_slug, "orga_payments")
    return payment_edit(
        request,
        context,
        payment_uuid,
        OrgaPaymentForm,
        lambda: redirect("orga_payments", context["run"].get_slug()),
    )


@login_required
def orga_payments_delete(request: HttpRequest, event_slug: str, payment_uuid: str) -> HttpResponse:
    """Delete payment for event."""
    return orga_delete(request, event_slug, OrgaAction.PAYMENTS, payment_uuid)


@login_required
def orga_outflows(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display paginated outflow accounting items for event organizers.

    Args:
        request: HTTP request object containing user authentication and parameters
        event_slug: Event slug identifier for permission checking and data filtering

    Returns:
        HTTP response with rendered outflows template and pagination context

    Raises:
        PermissionDenied: If user lacks 'orga_outflows' permission for the event

    """
    # Check user permissions for accessing outflow data in the specified event
    context = check_event_context(request, event_slug, "orga_outflows")

    # Configure context with table display settings and field definitions
    context.update(
        {
            # Define related fields for database query optimization
            "selrel": ("run", "run__event"),
            # Configure table columns with localized headers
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
                # Create download link for statement documents
                "statement": lambda el: format_html(
                    "<a href='{}' target='_blank' download>Download</a>", el.download()
                ),
                # Display human-readable type labels
                "type": lambda el: el.get_exp_display(),
            },
            # DB paths for callback fields, enabling sort and search on these columns
            "field_db_paths": {"type": ["exp"]},
            "delete_view": "orga_outflows_delete",
        },
    )

    # Render paginated table with outflow data and edit functionality
    return orga_paginate(
        request,
        context,
        AccountingItemOutflow,
        "larpmanager/orga/accounting/outflows.html",
        "orga_outflows_edit",
    )


@login_required
def orga_outflows_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create a new outflow entry for an event."""
    return orga_new(request, event_slug, OrgaAction.OUTFLOWS)


@login_required
def orga_outflows_edit(request: HttpRequest, event_slug: str, outflow_uuid: str) -> HttpResponse:
    """Edit an outflow entry for an event."""
    return orga_edit(request, event_slug, OrgaAction.OUTFLOWS, outflow_uuid)


@login_required
def orga_outflows_delete(request: HttpRequest, event_slug: str, outflow_uuid: str) -> HttpResponse:
    """Delete outflow for event."""
    return orga_delete(request, event_slug, OrgaAction.OUTFLOWS, outflow_uuid)


@login_required
def orga_inflows(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display paginated list of accounting inflows for organization event management.

    This function handles the organization view for accounting inflows, providing
    a paginated table with download links for statements and proper permission checking.

    Args:
        request: Django HTTP request object containing user session and data
        event_slug: event slug identifier used for permission checking

    Returns:
        dict: Rendered HTTP response with paginated inflows table and context data

    """
    # Check user permissions for accessing organization inflow data
    context = check_event_context(request, event_slug, "orga_inflows")

    # Configure context with table display settings and field definitions
    context.update(
        {
            # Define related model relationships for efficient database queries
            "selrel": ("run", "run__event"),
            # Configure table columns with localized headers for display
            "fields": [
                ("run", _("Event")),
                ("descr", _("Description")),
                ("value", _("Value")),
                ("payment_date", _("Date")),
                ("statement", _("Receipt")),
            ],
            # Define custom callback functions for rendering specific table cells
            "callbacks": {
                "statement": lambda el: format_html(
                    "<a href='{}' target='_blank' download>Download</a>", el.download()
                ),
            },
            "delete_view": "orga_inflows_delete",
        },
    )

    # Return paginated view with configured context and template rendering
    return orga_paginate(
        request,
        context,
        AccountingItemInflow,
        "larpmanager/orga/accounting/inflows.html",
        "orga_inflows_edit",
    )


@login_required
def orga_inflows_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create a new inflow entry for an event."""
    return orga_new(request, event_slug, OrgaAction.INFLOWS)


@login_required
def orga_inflows_edit(request: HttpRequest, event_slug: str, inflow_uuid: str) -> HttpResponse:
    """Edit an existing inflow entry for an event."""
    return orga_edit(request, event_slug, OrgaAction.INFLOWS, inflow_uuid)


@login_required
def orga_inflows_delete(request: HttpRequest, event_slug: str, inflow_uuid: str) -> HttpResponse:
    """Delete inflow for event."""
    return orga_delete(request, event_slug, OrgaAction.INFLOWS, inflow_uuid)


@login_required
def orga_expenses(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display and manage organization expenses for a specific event.

    This view provides paginated expense management functionality for event organizers,
    including approval actions and statement downloads when permissions allow.

    Args:
        request: The HTTP request object containing user and session data
        event_slug: Event identifier string used for URL routing and permission checks

    Returns:
        HttpResponse: Rendered template with expense data and pagination controls

    """
    # Check user permissions for expense management and initialize context
    context = check_event_context(request, event_slug, "orga_expenses")

    # Determine if approval functionality should be disabled for this organization
    context["disable_approval"] = get_association_config(
        context["event"].association_id,
        "expense_disable_orga",
        context=context,
    )

    # Cache the translated approval text for callback usage
    approve = _("Approve")

    # Configure table display settings including related field prefetching
    # and column definitions with their respective labels
    context.update(
        {
            "selrel": ("run", "run__event"),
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
            # Define callback functions for custom column rendering
            "callbacks": {
                # Generate download link for expense statement documents
                "statement": lambda el: format_html(
                    "<a href='{}' target='_blank' download>Download</a>", el.download()
                ),
                # Show approval link only for unapproved items when approval is enabled
                "action": lambda el: (
                    format_html(
                        "<a href='{}' class='frame-confirm'>{}</a>",
                        reverse("orga_expenses_approve", args=[context["run"].get_slug(), el.uuid]),
                        approve,
                    )
                    if not el.is_approved and not context["disable_approval"]
                    else ""
                ),
                # Display human-readable expense type from model choices
                "type": lambda el: el.get_exp_display(),
            },
            # DB paths for callback fields, enabling sort and search on these columns
            "field_db_paths": {"type": ["exp"]},
            "delete_view": "orga_expenses_delete",
        },
    )

    # Render paginated expense list using the organization template
    return orga_paginate(
        request,
        context,
        AccountingItemExpense,
        "larpmanager/orga/accounting/expenses.html",
        "orga_expenses_edit",
    )


@login_required
def orga_expenses_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create a new expense for an event."""
    return orga_new(request, event_slug, OrgaAction.EXPENSES)


@login_required
def orga_expenses_edit(request: HttpRequest, event_slug: str, expense_uuid: str) -> HttpResponse:
    """Edit an expense for an event."""
    return orga_edit(request, event_slug, OrgaAction.EXPENSES, expense_uuid)


@login_required
def orga_expenses_delete(request: HttpRequest, event_slug: str, expense_uuid: str) -> HttpResponse:
    """Delete expense for event."""
    return orga_delete(request, event_slug, OrgaAction.EXPENSES, expense_uuid)


@login_required
def orga_expenses_approve(request: HttpRequest, event_slug: str, expense_uuid: str) -> HttpResponseRedirect:
    """Approve an expense request for an event.

    This function handles the approval of expense requests by organization
    administrators. It validates permissions, checks if expenses are enabled,
    and updates the expense approval status.

    Args:
        request: The HTTP request object containing user and session data
        event_slug: Event identifier string used for URL routing
        expense_uuid: The UUID of the expense to be approved

    Returns:
        HttpResponseRedirect: Redirect response to the expenses list page

    Raises:
        Http404: If expenses are disabled, expense doesn't exist, or user
                lacks permission for the event

    """
    # Check user permissions for expense management on this event
    context = check_event_context(request, event_slug, "orga_expenses")

    # Verify that expense functionality is enabled for this association
    if get_association_config(context["event"].association_id, "expense_disable_orga", context=context):
        msg = "eh no caro mio"
        raise Http404(msg)

    # Retrieve the expense object or raise 404 if not found
    exp = get_object_uuid(AccountingItemExpense, expense_uuid)

    # Ensure the expense belongs to the current event
    if get_run_event_id(exp.run_id, context=context) != context["event"].id:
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

    # Update expense approval status and save to database
    exp.is_approved = True
    exp.save()
    save_log(context, AccountingItemExpense, exp, exp.uuid, operation_type=LogOperationType.UPDATE)

    # Display success message and redirect to expenses list
    messages.success(request, _("Request approved"))
    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)
    return redirect("orga_expenses", event_slug=context["run"].get_slug())
