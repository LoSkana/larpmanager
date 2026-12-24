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

import logging
import uuid
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from httpx import HTTPError

from larpmanager.accounting.base import get_installment_extras_note
from larpmanager.accounting.gateway import GatewayError, payment_error_info
from larpmanager.accounting.gateway.paypal_v2 import (
    PAYPAL_V2_COMPLETED,
    PAYPAL_V2_PENDING,
    PaypalV2AlreadyPaidError,
    PaypalV2CaptureRejectedError,
    is_paypal_v2_order_id,
    is_paypal_v2_pending,
    paypal_v2_capture,
    paypal_v2_redirect_url,
    paypal_v2_webhook,
)
from larpmanager.accounting.gateway.redsys import redsys_webhook
from larpmanager.accounting.gateway.registry import PAYMENT_GATEWAYS
from larpmanager.accounting.gateway.satispay import satispay_verify, satispay_webhook
from larpmanager.accounting.gateway.stripe import stripe_webhook
from larpmanager.accounting.gateway.sumup import sumup_webhook
from larpmanager.accounting.invoice import confirm_invoice, get_invoice_page
from larpmanager.accounting.member import (
    get_membership_fee_for_reg,
    info_accounting,
    is_membership_fee_payable,
    is_membership_fee_reserved,
)
from larpmanager.accounting.payment import auto_process_single_method, get_payment_form
from larpmanager.accounting.registration import get_installment_schedule, get_quota_schedule
from larpmanager.cache.association_text import get_association_text
from larpmanager.cache.config import get_association_config
from larpmanager.cache.event_text import get_event_text
from larpmanager.cache.run import get_event_runs
from larpmanager.forms.accounting import (
    AnyInvoiceSubmitForm,
    CollectionForm,
    CollectionNewForm,
    DonateForm,
    PaymentForm,
    RefundRequestForm,
    WireInvoiceSubmitForm,
)
from larpmanager.forms.member import MembershipForm
from larpmanager.mail.accounting import notify_invoice_check
from larpmanager.mail.base import notify_organization_exe
from larpmanager.models.accounting import (
    AccountingItemCollection,
    AccountingItemExpense,
    AccountingItemMembership,
    AccountingItemOther,
    AccountingItemPayment,
    Collection,
    CollectionStatus,
    OtherChoices,
    PaymentChoices,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
    RefundRequest,
)
from larpmanager.models.association import Association, AssociationTextType
from larpmanager.models.event import EventTextType
from larpmanager.models.member import (
    LogOperationType,
    Member,
    MembershipStatus,
    NotificationType,
    get_user_membership,
)
from larpmanager.models.registration import Registration
from larpmanager.utils.auth.permission import has_association_permission
from larpmanager.utils.core.base import (
    fetch_payment_details,
    get_context,
    get_event_context,
    update_payment_details,
)
from larpmanager.utils.core.checks import check_association_context, check_event_context
from larpmanager.utils.core.common import (
    get_collection_partecipate,
    get_collection_redeem,
)
from larpmanager.utils.core.exceptions import RedirectError, check_association_feature
from larpmanager.utils.edit.backend import save_log
from larpmanager.utils.larpmanager.tasks import notify_admins
from larpmanager.utils.registrations.status import _status_payment, registration_status
from larpmanager.utils.services.easyverein.invoice import (
    get_invoice_display,
    get_invoice_pdf,
    has_member_documents,
    refresh_registration_payments,
    sync_registration_invoice,
    waits_for_approval,
    waits_for_profile,
)
from larpmanager.utils.users.fiscal_code import calculate_fiscal_code

logger = logging.getLogger(__name__)

# Minimum interval between two admin notifications of payment errors on the same invoice
PAYMENT_ERROR_NOTIFY_SECONDS = 3600


@login_required
def accounting(request: HttpRequest) -> HttpResponse:
    """Display user accounting information including balances and payment status.

    This view renders the user's accounting page showing their balance, payment history,
    and status. If delegated members feature is enabled, it also displays accounting
    information for all delegated members.

    Args:
        request: HTTP request object from authenticated user. Must contain an
                authenticated user with associated member and organization.

    Returns:
        HttpResponse: Rendered accounting page template with context containing:
            - User balance and payment information
            - Delegated members' accounting data (if feature enabled)
            - Organization terms and conditions
            - Payment todo status flags

    Note:
        Redirects to home page if user has no associated organization (a_id == 0).

    """
    # Initialize base context and check for valid association
    context = get_context(request)
    if context["association_id"] == 0:
        return redirect("home")

    # Populate main user's accounting information
    info_accounting(context)

    # Initialize delegated members tracking
    context["delegated_todo"] = False

    # Process delegated members if feature is enabled
    if "delegated_members" in context["features"]:
        # Get all members delegated to current user
        context["delegated"] = Member.objects.filter(parent=context["member"])

        # Process accounting info for each delegated member
        for el in context["delegated"]:
            del_ctx = {
                "member": el,
                "association_id": context["association_id"],
                "features": context["features"],
            }
            info_accounting(del_ctx)

            # Attach context to member object for template access
            el.context = del_ctx
            # Track if any delegated member has pending payments
            context["delegated_todo"] = context["delegated_todo"] or del_ctx["payments_todo"]

    # Load organization terms and conditions for display
    context["association_terms_conditions"] = get_association_text(context["association_id"], AssociationTextType.TOC)
    context["custom_text"] = get_association_text(context["association_id"], AssociationTextType.PAYMENTS)

    return render(request, "larpmanager/member/accounting.html", context)


@login_required
def accounting_tokens(request: HttpRequest) -> HttpResponse:
    """Display user's token accounting information including given and used tokens.

    This view renders a page showing the authenticated user's token accounting
    information, including tokens they have been given and tokens they have used
    within their associated organization.

    Args:
        request (HttpRequest): HTTP request object from authenticated user

    Returns:
        HttpResponse: Rendered token accounting page with given/used token lists

    Note:
        Only shows accounting items for the user's current association.

    """
    # Initialize context with default user data
    context = get_context(request)

    # Query for tokens given to the user within current association
    given_tokens = AccountingItemOther.objects.filter(
        member=context["member"],
        oth=OtherChoices.TOKEN,
        association_id=context["association_id"],
    )

    # Query for tokens used by the user within current association
    used_tokens = AccountingItemPayment.objects.filter(
        member=context["member"],
        pay=PaymentChoices.TOKEN,
        association_id=context["association_id"],
    )

    # Update context with token data
    context.update(
        {
            "given": given_tokens,
            "used": used_tokens,
        },
    )

    # Render and return the token accounting template
    return render(request, "larpmanager/member/accounting_tokens.html", context)


@login_required
def accounting_credits(request: HttpRequest) -> HttpResponse:
    """Display user's accounting credits including expenses, credits given/used, and refunds.

    This view retrieves all accounting-related items for the current user within their
    associated organization, including approved expenses, credit transactions, payment
    records using credits, and refunds.

    Args:
        request (HttpRequest): The HTTP request object containing user session data
            and request metadata.

    Returns:
        HttpResponse: Rendered template displaying the user's accounting credits
            summary with expenses, given credits, used credits, and refunds.

    """
    # Get base user context with member and association info
    context = get_context(request)

    # Add accounting data to context with filtered queries for current user/association
    context.update(
        {
            # Approved expenses for the user in current association
            "exp": AccountingItemExpense.objects.filter(
                member=context["member"],
                is_approved=True,
                association_id=context["association_id"],
            ),
            # Credits given to the user in current association
            "given": AccountingItemOther.objects.filter(
                member=context["member"],
                oth=OtherChoices.CREDIT,
                association_id=context["association_id"],
            ),
            # Payments made using credits by the user in current association
            "used": AccountingItemPayment.objects.filter(
                member=context["member"],
                pay=PaymentChoices.CREDIT,
                association_id=context["association_id"],
            ),
            # Refunds issued to the user in current association
            "ref": AccountingItemOther.objects.filter(
                member=context["member"],
                oth=OtherChoices.REFUND,
                association_id=context["association_id"],
            ),
        },
    )

    # Render the accounting credits template with populated context
    return render(request, "larpmanager/member/accounting_credits.html", context)


@login_required
def accounting_refund(request: HttpRequest) -> HttpResponse:
    """Handle refund request form processing and notifications.

    Processes user refund requests by displaying a form for GET requests and
    handling form submission for POST requests. Creates refund records and
    sends notifications to administrators.

    Args:
        request: HTTP request object containing user data and form submission

    Returns:
        HttpResponse: Rendered refund form template for GET requests or
                     redirect to accounting page after successful POST submission

    Raises:
        PermissionDenied: If user lacks refund feature access

    """
    # Check user has permission to access refund functionality
    context = get_context(request)
    check_association_feature(request, context, "refund")
    context["show_accounting"] = True

    # Verify user membership in current association
    get_user_membership(context["member"], context["association_id"])

    if request.method == "POST":
        # Process refund request form submission
        form = RefundRequestForm(request.POST, context=context)

        if form.is_valid():
            # Save refund request with transaction safety
            with transaction.atomic():
                refund: RefundRequest = form.save(commit=False)
                refund.member = context["member"]
                refund.association_id = context["association_id"]
                refund.save()

            # Send notification to administrators about new refund request
            notify_organization_exe(refund.association, refund, notification_type=NotificationType.REFUND_REQUEST)

            # Show success message and redirect to accounting dashboard
            messages.success(
                request,
                _("Request for reimbursement entered! You will receive notice when it is processed.."),
            )
            return redirect("accounting")
    else:
        # Display empty form for GET request
        form = RefundRequestForm(context=context)

    # Add form to context and render template
    context["form"] = form
    return render(request, "larpmanager/member/accounting_refund.html", context)


@login_required
def accounting_payment(request: HttpRequest, event_slug: str, method: str | None = None) -> HttpResponse:
    """Handle payment redirection for event registration.

    Validates user permissions and registration status before redirecting to
    the appropriate payment processing page. Performs fiscal code validation
    if the feature is enabled for the association.

    Args:
        request: Django HTTP request object containing user session and data
        event_slug: Event slug string identifier for the specific event
        method: Optional payment method identifier (e.g., 'paypal', 'stripe')

    Returns:
        HttpResponse: Redirect response to payment page or error page

    Raises:
        PermissionDenied: If user lacks payment feature access
        Http404: If event or registration not found

    """
    # Get event context and validate user registration status
    context = get_event_context(request, event_slug, signup=True, include_status=True)

    # Check if user has permission to access payment features
    check_association_feature(request, context, "payment")

    # Verify user has valid registration for this event
    if not context["registration"]:
        messages.warning(
            request,
            _("We cannot find your registration for this event. Are you logged in as the correct user?"),
        )
        return redirect("accounting")

    return _redirect_registration_payment(event_slug, context["registration"].uuid, method)


@login_required
def accounting_registration(request: HttpRequest, registration_uuid: str, method: str | None = None) -> HttpResponse:
    """Redirect legacy registration payment URL to the event-scoped payment page.

    Args:
        request: HTTP request object with authenticated user
        registration_uuid: Registration UUID
        method: Optional payment method slug to pre-select

    Returns:
        HttpResponse: Redirect to the event payment registration page

    """
    context = get_context(request)
    registration = get_accounting_registration(request, context, registration_uuid)
    return _redirect_registration_payment(registration.run.get_slug(), registration_uuid, method)


def _get_payments_text(context: dict) -> str:
    """Return the event Payments text, falling back to the organization one."""
    return get_event_text(context["event"].id, EventTextType.PAYMENTS) or get_association_text(
        context["association_id"], AssociationTextType.PAYMENTS
    )


def _redirect_registration_payment(event_slug: str, registration_uuid: str, method: str | None) -> HttpResponse:
    """Redirect to the event-scoped registration payment page."""
    if method:
        return redirect(
            "event_payments_registration", event_slug=event_slug, registration_uuid=registration_uuid, method=method
        )
    return redirect("event_payments_registration", event_slug=event_slug, registration_uuid=registration_uuid)


@login_required
def event_payments_registration_invoice(request: HttpRequest, event_slug: str, registration_uuid: str) -> HttpResponse:
    """Download the PDF of the EasyVerein invoice of the user's registration."""
    context = get_context(request)
    check_association_feature(request, context, "payment")
    registration = get_accounting_registration(request, context, registration_uuid)
    if registration.run.get_slug() != event_slug:
        raise Http404
    document_id = request.GET.get("doc")
    pdf = get_invoice_pdf(registration, int(document_id) if document_id and document_id.isdigit() else None)
    if not pdf:
        messages.error(request, _("The invoice is not available yet, please try again later"))
        return _redirect_registration_payment(event_slug, registration_uuid, None)
    filename, content = pdf
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _get_payment_registration(request: HttpRequest, context: dict, registration_uuid: str) -> Registration:
    """Return the registration to pay, with the payments reconciled in EasyVerein since the last daily sync."""
    registration = get_accounting_registration(request, context, registration_uuid)
    if refresh_registration_payments(registration):
        registration = get_accounting_registration(request, context, registration_uuid)
    return registration


def _easyverein_payment_page(request: HttpRequest, context: dict, registration: Registration) -> HttpResponse | None:
    """Render the EasyVerein invoice of a registration, or None if it is not invoiced in EasyVerein."""
    context["easyverein_invoice"] = get_invoice_display(registration)
    if not context["easyverein_invoice"]:
        return None
    if context["easyverein_invoice"]["open"] and waits_for_approval(registration):
        return _redirect_membership_not_approved(request, registration)
    if context["easyverein_invoice"]["pending"] and waits_for_profile(
        registration.member_id, context["association_id"]
    ):
        messages.success(request, _("To receive the invoice, please fill in your personal profile."))
        return redirect("profile")
    # Issue the missing invoice (e.g. after a failed sync) once, not on every automatic reload
    if context["easyverein_invoice"]["pending"] and "invoice_wait" not in request.GET:
        sync_registration_invoice(registration.id)
    return render(request, "larpmanager/member/accounting_registration_easyverein.html", context)


@login_required
def event_payments_registration(
    request: HttpRequest, event_slug: str, registration_uuid: str, method: str | None = None
) -> HttpResponse:
    """Handle registration payment processing for event registrations.

    Manages payment flows, fee calculations, and transaction recording
    across different payment methods. Validates registration status,
    membership requirements, and outstanding payment amounts.

    Args:
        request: HTTP request object with authenticated user
        event_slug: Event slug of the registration run
        registration_uuid: Registration UUID
        method: Optional payment method slug to pre-select

    Returns:
        HttpResponse: Rendered payment form or redirect on validation failure/success

    Raises:
        Http404: If registration not found or invalid parameters

    """
    # Ensure payment feature is enabled for this association
    context = get_context(request)
    check_association_feature(request, context, "payment")

    # Get event context and mark as accounting page
    registration = _get_payment_registration(request, context, registration_uuid)
    if registration.run.get_slug() != event_slug:
        return _redirect_registration_payment(registration.run.get_slug(), registration_uuid, method)
    context = get_event_context(request, registration.run.get_slug())
    context["show_accounting"] = True
    context["registration"] = registration
    context["run_status"] = registration_status(context, registration.run, registration.member)
    context["payments_text"] = _get_payments_text(context)

    # Load membership status for permission checks
    registration.membership = get_user_membership(registration.member, context["association_id"])

    # Registrations invoiced in EasyVerein are paid there: their documents are shown even when all is paid
    easyverein_response = _easyverein_payment_page(request, context, registration)
    if easyverein_response:
        return easyverein_response

    # Check payment preconditions (already paid, pending verification, membership approval)
    precondition_redirect = _check_registration_payment_preconditions(request, context, registration)
    if precondition_redirect:
        return precondition_redirect

    # Calculate payment quota - use installment quota if set, otherwise full balance
    if registration.quota:
        context["quota"] = registration.quota
    else:
        context["quota"] = registration.tot_iscr - registration.tot_payed

    # Show the installments or quotas, so the player knows what is due and when
    context["payment_schedule"] = _get_payment_schedule(registration, context)

    # Explain the amount of the first installment
    context["installment_extras_note"] = get_installment_extras_note(
        registration, context["features"], context["currency_symbol"], context
    )

    # Membership fee is collected in the same payment
    context["membership_fee_bundled"] = get_membership_fee_for_reg(
        context["association_id"], registration.member_id, registration.run, registration
    )
    if context["membership_fee_bundled"]:
        context["quota"] += context["membership_fee_bundled"]
        context["year"] = registration.run.start.year
        context["fee"] = context["membership_fee_bundled"]

    # Generate unique key for payment tracking
    key = f"{registration.id}_{registration.num_payments}"

    # Load association configuration for payment display
    association_obj = Association.objects.get(pk=context["association_id"])
    context["hide_amount"] = association_obj.get_config("payment_hide_amount")

    # Pre-select payment method if specified
    if method:
        context["def_method"] = method

    # Handle payment form submission
    if request.method == "POST":
        form = PaymentForm(request.POST, registration=registration, context=context)
        if form.is_valid():
            # Process payment through selected gateway
            get_payment_form(request, form, PaymentType.REGISTRATION, context, key)
        context["form"] = form
    elif not auto_process_single_method(
        request,
        PaymentForm,
        PaymentType.REGISTRATION,
        context,
        context["quota"],
        invoice_key=key,
        extra_kwargs={"registration": registration},
    ):
        context["form"] = PaymentForm(registration=registration, context=context)

    return render(request, "larpmanager/member/accounting_registration.html", context)


def _get_payment_schedule(registration: Registration, context: dict) -> list[dict]:
    """Return the fixed installments or dynamic quotas of the registration, empty if neither is active."""
    if "reg_installments" in context["features"]:
        return get_installment_schedule(registration, context["association_id"], context)
    if "reg_quotas" in context["features"]:
        return get_quota_schedule(registration, context["association_id"])
    return []


def _redirect_membership_not_approved(request: HttpRequest, registration: Registration) -> HttpResponse:
    """Tell the participant that the payment waits for the approval of the membership."""
    messages.warning(request, _("To be able to pay, your membership application must be approved."))
    return redirect("event_payments", event_slug=registration.run.get_slug())


def _check_registration_payment_preconditions(
    request: HttpRequest, context: dict, registration: Registration
) -> HttpResponse | None:
    """Return a redirect response if the registration cannot be paid, otherwise None."""
    # Validate fiscal code if feature is enabled for this association
    if "fiscal_code_check" in context["features"]:
        result = calculate_fiscal_code(context["member"])
        if "error_cf" in result:
            messages.warning(
                request,
                _("Your tax code has a problem that we ask you to correct:") + " " + result["error_cf"],
            )
            return redirect("profile")

    # Check if registration is already fully paid
    if registration.tot_iscr == registration.tot_payed:
        messages.success(request, _("Payment for this event is complete and up to date!"))
        return redirect("event_payments", event_slug=registration.run.get_slug())

    # Check for pending payment verification
    pending = (
        PaymentInvoice.objects.filter(
            idx=registration.id,
            member_id=registration.member_id,
            status=PaymentStatus.SUBMITTED,
            typ=PaymentType.REGISTRATION,
        ).count()
        > 0
    )
    if pending:
        messages.success(request, _("You have already sent a payment pending verification"))
        return redirect("event_payments", event_slug=registration.run.get_slug())

    # Verify membership approval if membership feature is enabled
    if "membership" in context["features"] and not registration.membership.date:
        return _redirect_membership_not_approved(request, registration)

    return None


def get_accounting_registration(request: HttpRequest, context: dict, registration_uuid: str) -> Registration:
    """Get registration by UUID with member and association validation."""
    # Build base queryset with related data
    queryset = Registration.objects.select_related("run", "run__event")
    filters = {
        "member": context["member"],
        "cancellation_date__isnull": True,
        "run__event__association_id": context["association_id"],
    }

    # Check UUID lookup first
    try:
        return queryset.get(uuid=registration_uuid, **filters)
    except (ObjectDoesNotExist, ValueError, AttributeError):
        pass

    messages.error(
        request,
        _(
            "No registration found for this event, please ensure that you have accessed the platform using the correct account"
        ),
    )
    msg = "home"
    raise RedirectError(msg)


@login_required
def accounting_membership(request: HttpRequest, method: str | None = None) -> HttpResponse:
    """Process membership fee payment for the current year.

    This function handles the membership fee payment workflow, including validation
    of membership status, checking for existing payments, and processing payment forms.

    Args:
        request: HTTP request object containing user data and session information
        method: Optional payment method to use as default in the payment form

    Returns:
        HttpResponse: Rendered membership payment form template or redirect response

    Raises:
        PermissionDenied: If user lacks required association feature access

    """
    # Check if user has access to membership feature
    context = get_context(request)
    check_association_feature(request, context, "membership")
    context["show_accounting"] = True

    # Validate user membership status - must be accepted to pay dues
    memb = get_user_membership(context["member"], context["association_id"])
    if memb.status != MembershipStatus.ACCEPTED:
        messages.error(
            request,
            _(
                "No accepted membership found, please ensure that you have accessed the platform using the correct account"
            ),
        )
        return redirect("accounting")

    # Check if membership fee already paid for current year
    year = timezone.localdate().year
    try:
        AccountingItemMembership.objects.get(
            year=year,
            member=context["member"],
            association_id=context["association_id"],
        )
        messages.success(request, _("You have already paid this year's membership fee"))
        return redirect("accounting")
    except ObjectDoesNotExist as e:
        logger.debug("Membership fee not found for member=%s, year=%s: %s", context["member"].id, year, e)

    # Block if a registration invoice already bundles and reserves this year's fee (pending verification)
    if is_membership_fee_reserved(context["association_id"], context["member"].id, year):
        messages.warning(
            request,
            _(
                "Your membership fee for this year is already included in a pending event registration payment, "
                "awaiting verification"
            ),
        )
        return redirect("accounting")

    # Outside the standalone payment window the fee is paid only alongside a registration or a vote
    if not is_membership_fee_payable(context["member"], context["association_id"], context):
        messages.warning(
            request,
            _(
                "The annual fee can be paid on its own only at the start of the membership year: "
                "otherwise it is paid together with an event registration"
            ),
        )
        return redirect("accounting")

    # Set up context variables for template rendering
    context["year"] = year
    key = f"{context['member'].id}_{year}"

    # Check for pending payment verification
    pending = (
        PaymentInvoice.objects.filter(
            key=key,
            member_id=context["member"].id,
            status=PaymentStatus.SUBMITTED,
            typ=PaymentType.MEMBERSHIP,
        ).count()
        > 0
    )
    if pending:
        messages.success(request, _("You have already sent a payment pending verification"))
        return redirect("accounting")

    # Set default payment method if provided
    if method:
        context["def_method"] = method

    context["membership_fee"] = get_association_config(context["association_id"], "membership_fee")

    # Process form submission or render initial form
    if request.method == "POST":
        form = MembershipForm(request.POST, context=context)
        if form.is_valid():
            # Generate payment form for valid membership submission
            get_payment_form(request, form, PaymentType.MEMBERSHIP, context, key)
        context["form"] = form
    elif not auto_process_single_method(
        request,
        MembershipForm,
        PaymentType.MEMBERSHIP,
        context,
        context["membership_fee"],
        invoice_key=key,
    ):
        context["form"] = MembershipForm(context=context)

    return render(request, "larpmanager/member/accounting_membership.html", context)


@login_required
def accounting_donate(request: HttpRequest) -> HttpResponse:
    """Handle donation form display and processing for authenticated users.

    This view manages the donation workflow by displaying a donation form
    and processing payment requests when the form is submitted.

    Args:
        request: The HTTP request object containing user data and form submission

    Returns:
        HttpResponse: Rendered donation page with form and context data

    Raises:
        PermissionDenied: If user lacks 'donate' feature access

    """
    # Check if user has permission to access donation feature
    context = get_context(request)
    check_association_feature(request, context, "donate")
    context["show_accounting"] = True

    # Process form submission for donation payment
    if request.method == "POST":
        # Reuse the key from a resubmitted page (double-click, back button, retry)
        # so it maps to the same invoice instead of minting a new one
        key = request.POST.get("invoice_key") or uuid.uuid4().hex
        form = DonateForm(request.POST, context=context)
        if form.is_valid():
            # Generate payment form for valid donation request
            get_payment_form(request, form, PaymentType.DONATE, context, key)
    else:
        # Display empty donation form for GET requests
        form = DonateForm(context=context)
        key = uuid.uuid4().hex

    # Add form and donation flag to template context
    context["form"] = form
    context["donate"] = 1
    context["invoice_key"] = key

    return render(request, "larpmanager/member/accounting_donate.html", context)


@login_required
def accounting_collection(request: HttpRequest) -> HttpResponse:
    """Handle member collection creation and payment processing.

    This view function processes both GET and POST requests for creating
    new collections. On GET, it displays an empty form. On POST, it validates
    the form data and creates a new collection with the current user as organizer.

    Args:
        request (HttpRequest): The HTTP request object containing method,
            POST data, user information, and association context.

    Returns:
        HttpResponse: For GET requests, renders the collection form template.
            For successful POST requests, redirects to collection management page.
            For invalid POST requests, re-renders form with validation errors.

    Raises:
        DatabaseError: If the atomic transaction fails during collection creation.

    """
    # Initialize context with user defaults and enable accounting display
    context = get_context(request)
    context["show_accounting"] = True

    if request.method == "POST":
        # Process form submission for new collection
        form = CollectionNewForm(request.POST)

        if form.is_valid():
            # Create collection within atomic transaction to ensure data consistency
            with transaction.atomic():
                p: Collection = form.save(commit=False)
                p.organizer = context["member"]
                p.association_id = context["association_id"]
                p.save()

            # Show success message and redirect to collection management
            messages.success(request, _("The collection has been activated!"))
            return redirect("accounting_collection_manage", collection_code=p.contribute_code)
    else:
        # Initialize empty form for GET request
        form = CollectionNewForm()

    # Add form to context and render template
    context["form"] = form
    return render(request, "larpmanager/member/accounting_collection.html", context)


@login_required
def accounting_collection_manage(request: HttpRequest, collection_code: str) -> HttpResponse:
    """Manage accounting collection for the authenticated user.

    Args:
        request: HTTP request object containing user and association data
        collection_code: Code collection identifier

    Returns:
        HttpResponse: Rendered template with collection management interface

    Raises:
        Http404: If the collection doesn't belong to the requesting user

    """
    # Initialize base user context and enable accounting display
    context = get_context(request)
    context["show_accounting"] = True

    # Retrieve the collection the user participates in
    c = get_collection_partecipate(context, collection_code)

    # Verify user ownership of the collection
    if context["member"] != c.organizer:
        msg = "Collection not yours"
        raise Http404(msg)

    # Add collection data and filtered accounting items to context
    context.update(
        {
            "coll": c,
            "list": AccountingItemCollection.objects.filter(
                collection=c,
                collection__association_id=context["association_id"],
            ),
        },
    )

    # Render and return the collection management template
    return render(request, "larpmanager/member/accounting_collection_manage.html", context)


@login_required
def accounting_collection_participate(request: HttpRequest, collection_code: str) -> HttpResponse:
    """Handle user participation in a collection payment process.

    Args:
        request: The HTTP request object containing user session and POST data
        collection_code: Code collection identifier

    Returns:
        HttpResponse: Rendered template with collection participation form

    Raises:
        Http404: When the collection is not in OPEN status

    """
    # Initialize base context with user data and accounting flag
    context = get_context(request)
    context["show_accounting"] = True

    # Get the collection object and verify user permissions
    c = get_collection_partecipate(context, collection_code)
    context["coll"] = c

    # Validate collection is open for participation
    if c.status != CollectionStatus.OPEN:
        msg = "Collection not open"
        raise Http404(msg)

    # Handle form submission for collection participation
    if request.method == "POST":
        # Reuse the key from a resubmitted page (double-click, back button, retry)
        # so it maps to the same invoice instead of minting a new one
        key = request.POST.get("invoice_key") or uuid.uuid4().hex
        form = CollectionForm(request.POST, context=context)
        # Process valid form and setup payment gateway
        if form.is_valid():
            get_payment_form(request, form, PaymentType.COLLECTION, context, key)
    else:
        # Initialize empty form for GET requests
        form = CollectionForm(context=context)
        key = uuid.uuid4().hex

    # Add form to context and render participation template
    context["form"] = form
    context["invoice_key"] = key
    return render(request, "larpmanager/member/accounting_collection_participate.html", context)


@login_required
def accounting_collection_close(request: HttpRequest, collection_code: str) -> HttpResponse:
    """Close an open collection by changing its status to DONE.

    Args:
        request: The HTTP request object containing user information
        collection_code: Code collection identifier

    Returns:
        HttpResponse: Redirect to the collection management page

    Raises:
        Http404: If collection doesn't belong to user or isn't open

    """
    # Get the collection the user participates in
    context = get_context(request)
    c = get_collection_partecipate(context, collection_code)

    # Verify the current user is the organizer of this collection
    if context["member"] != c.organizer:
        msg = "Collection not yours"
        raise Http404(msg)

    # Ensure the collection is in an open state before closing
    if c.status != CollectionStatus.OPEN:
        msg = "Collection not open"
        raise Http404(msg)

    # Atomically update the collection status to prevent race conditions
    with transaction.atomic():
        c.status = CollectionStatus.DONE
        c.save()

    # Notify user of successful closure and redirect to management page
    messages.success(request, _("Collection closed"))
    return redirect("accounting_collection_manage", collection_code=collection_code)


@login_required
def accounting_collection_redeem(request: HttpRequest, collection_code: str) -> HttpResponseRedirect | HttpResponse:
    """Handle redemption of completed accounting collections.

    This function allows users to redeem completed accounting collections by changing
    their status from DONE to PAYED and assigning them to the requesting user.

    Args:
        request: The HTTP request object containing user and method information
        collection_code: Code collection identifier

    Returns:
        HttpResponseRedirect: Redirects to home page after successful POST redemption
        HttpResponse: Rendered template with collection details for GET requests

    Raises:
        Http404: If the collection is not found or status is not DONE

    """
    # Initialize the context with default user context and accounting flag
    context = get_context(request)
    context["show_accounting"] = True

    # Get the collection using the provided slug and validate access
    c = get_collection_redeem(context, collection_code)
    context["coll"] = c

    # Verify collection is in the correct status for redemption
    if c.status != CollectionStatus.DONE:
        messages.info(request, _("This collection has already been redeemed"))
        return redirect("home")

    # Handle POST request for collection redemption
    if request.method == "POST":
        # Use atomic transaction to ensure data consistency
        with transaction.atomic():
            locked = Collection.objects.select_for_update().get(pk=c.pk)
            if locked.status != CollectionStatus.DONE:
                messages.info(request, _("This collection has already been redeemed"))
                return redirect("home")
            locked.member = context["member"]
            locked.status = CollectionStatus.PAYED
            locked.save()

        # Display success message and redirect to home
        messages.success(request, _("The collection has been delivered!"))
        return redirect("home")

    # For GET requests, prepare collection items list for display
    context["list"] = AccountingItemCollection.objects.filter(
        collection=c,
        collection__association_id=context["association_id"],
    ).select_related("member", "collection")

    # Render the redemption template with collection data
    return render(request, "larpmanager/member/accounting_collection_redeem.html", context)


@csrf_exempt
def accounting_webhook_satispay(request: HttpRequest) -> JsonResponse:
    """Handle Satispay webhook callbacks and return success response."""
    # Process incoming Satispay webhook
    satispay_webhook(request)

    # Return success confirmation
    return JsonResponse({"res": "ok"})


@csrf_exempt
def accounting_webhook_stripe(request: HttpRequest) -> JsonResponse:
    """Handle Stripe webhook notifications."""
    # Process Stripe webhook event
    stripe_webhook(request)
    return JsonResponse({"res": "ok"})


@csrf_exempt
def accounting_webhook_paypal(request: HttpRequest) -> JsonResponse:
    """Handle PayPal webhook notifications, answering with an error to have PayPal retry failed ones."""
    if not paypal_v2_webhook(request):
        return JsonResponse({"res": "ko"}, status=400)
    return JsonResponse({"res": "ok"})


@login_required
def accounting_paypal_go(request: HttpRequest, invoice_uuid: str) -> HttpResponse:
    """Send the user to the PayPal page of the invoice order."""
    invoice = PaymentInvoice.objects.filter(
        uuid=invoice_uuid,
        member=request.user.member,
        association_id=request.association["id"],
        method__slug="paypal_v2",
        status=PaymentStatus.CREATED,
    ).first()
    if not invoice:
        raise Http404

    # A page opened before a capture went pending must not start a second payment
    if is_paypal_v2_pending(invoice):
        messages.warning(
            request,
            _("The payment has not been confirmed yet: it will be registered as soon as PayPal confirms it."),
        )
        return redirect("accounting")

    approve_url = paypal_v2_redirect_url(invoice.uuid)
    if not approve_url:
        messages.warning(request, _("The payment session has expired. Please start the payment again."))
        return redirect("accounting")

    return HttpResponseRedirect(approve_url)


@login_required
def accounting_paypal_return(request: HttpRequest, invoice_uuid: str) -> HttpResponse:
    """Capture the PayPal order the user has just approved, then complete the payment."""
    invoice = (
        PaymentInvoice.objects.filter(
            uuid=invoice_uuid,
            member=request.user.member,
            association_id=request.association["id"],
            method__slug="paypal_v2",
        )
        .select_related("method")
        .first()
    )
    if not invoice:
        raise Http404

    if invoice.status != PaymentStatus.CREATED:
        return redirect("accounting_payed", registration_uuid=invoice.uuid)

    context = get_context(request)
    update_payment_details(context)

    # PayPal appends the approved order id to the return url
    order_id = request.GET.get("token")
    if not is_paypal_v2_order_id(order_id):
        order_id = None

    try:
        capture_status = paypal_v2_capture(context, invoice, order_id)
    except PaypalV2AlreadyPaidError:
        logger.warning("PayPal order not captured, invoice key already paid - invoice %s", invoice.cod)
        messages.info(request, _("This payment has already been completed, you have not been charged again."))
        return redirect("accounting")
    except PaypalV2CaptureRejectedError as err:
        # PayPal holds the money: the payer must not retry, the organizers reconcile it by hand
        logger.exception("PayPal capture not accepted - invoice %s", invoice.cod)
        notify_admins(
            f"PayPal capture not accepted - {request.association['slug']} - {request.user}",
            payment_error_info(request, context, invoice, str(err)),
        )
        messages.warning(
            request,
            _(
                "The payment was received by PayPal but could not be registered automatically: "
                "the organizers will verify it. Please do not pay again."
            ),
        )
        return redirect("accounting")
    except GatewayError as err:
        logger.exception("PayPal capture failed - invoice %s", invoice.cod)
        notify_admins(
            f"PayPal capture failed - {request.association['slug']} - {request.user}",
            payment_error_info(request, context, invoice, str(err)),
        )
        capture_status = None

    # Declined or voided captures are not expected right after the approval
    if capture_status not in (PAYPAL_V2_COMPLETED, PAYPAL_V2_PENDING, None):
        notify_admins(
            f"PayPal capture {capture_status} - {request.association['slug']} - {request.user}",
            payment_error_info(request, context, invoice, f"Capture status: {capture_status}"),
        )

    if capture_status == PAYPAL_V2_COMPLETED:
        return redirect("accounting_payed", registration_uuid=invoice.uuid)

    if capture_status == PAYPAL_V2_PENDING:
        messages.warning(
            request,
            _("The payment has not been confirmed yet: it will be registered as soon as PayPal confirms it."),
        )
        return redirect("accounting")

    messages.warning(
        request, _("The payment was not completed. Please try again later or choose another payment method.")
    )
    return redirect("accounting")


@login_required
@require_POST
def accounting_sumup_error(request: HttpRequest, invoice_uuid: str) -> JsonResponse:
    """Notify admins of a payment error reported by the SumUp card widget."""
    invoice = (
        PaymentInvoice.objects.filter(
            uuid=invoice_uuid,
            member=request.user.member,
            association_id=request.association["id"],
        )
        .select_related("method")
        .first()
    )
    if not invoice:
        raise Http404

    # Notify at most once in a while for each invoice, the widget can report errors repeatedly
    if not cache.add(f"sumup_error_{invoice.uuid}", 1, timeout=PAYMENT_ERROR_NOTIFY_SECONDS):
        return JsonResponse({"res": "ok"})

    response_type = request.POST.get("type", "")[:50]
    response_body = request.POST.get("body", "")[:2000]
    notify_admins(
        f"SumUp payment {response_type} - {request.association['slug']} - {request.user}",
        payment_error_info(
            request,
            fetch_payment_details(request.association["id"]),
            invoice,
            f"{response_type}: {response_body}",
        ),
    )
    return JsonResponse({"res": "ok"})


@csrf_exempt
def accounting_webhook_sumup(request: HttpRequest) -> JsonResponse:
    """Process SumUp webhook and return success response."""
    sumup_webhook(request)
    return JsonResponse({"res": "ok"})


@csrf_exempt
def accounting_webhook_redsys(request: HttpRequest) -> JsonResponse:
    """Process Redsys payment gateway webhook and return confirmation response."""
    redsys_webhook(request)
    return JsonResponse({"res": "ok"})


@csrf_exempt
def accounting_redsys_ko(request: HttpRequest) -> HttpResponseRedirect:
    """Handle failed Redsys payment callback."""
    # Notify user about payment failure
    messages.error(request, _("The payment has not been completed"))
    return redirect("accounting")


@login_required
def accounting_wait(request: HttpRequest) -> HttpResponse:
    """Render the account waiting page."""
    return render(request, "larpmanager/member/accounting_wait.html", get_context(request))


def _get_cancelled_invoice(request: HttpRequest) -> PaymentInvoice | None:
    """Return the cancelled invoice named in the gateway url, if it belongs to the user."""
    invoice_uuid = request.GET.get("invoice")
    if not invoice_uuid:
        return None

    return (
        PaymentInvoice.objects.filter(
            uuid=invoice_uuid,
            member=request.user.member,
            association_id=request.association["id"],
        )
        .select_related("method")
        .first()
    )


@login_required
def accounting_cancelled(request: HttpRequest) -> HttpResponse:
    """Handle cancelled payment: notify admins on detected gateway errors and redirect to accounting page."""
    payment_details = fetch_payment_details(request.association["id"])
    invoice = _get_cancelled_invoice(request)

    # Only some gateways let us tell a user cancellation from a gateway error
    gateway_error = None
    if invoice and invoice.status == PaymentStatus.CREATED:
        gateway = PAYMENT_GATEWAYS.get(invoice.method.slug)
        if gateway and gateway.get_cancel_error and not gateway.missing_keys(payment_details):
            gateway_error = gateway.get_cancel_error(payment_details, invoice)

    if not gateway_error:
        messages.info(request, _("The payment was cancelled. You can try again whenever you want."))
        return redirect("accounting")

    # Notify at most once in a while for each invoice, the page can be reloaded
    if cache.add(f"payment_cancel_error_{invoice.uuid}", 1, timeout=PAYMENT_ERROR_NOTIFY_SECONDS):
        notify_admins(
            f"Payment cancelled - {request.association['slug']} - {request.user}",
            payment_error_info(request, payment_details, invoice, gateway_error),
        )

    mes = _("The payment was not completed. Please try again later or choose another payment method.")
    messages.warning(request, mes)
    return redirect("accounting")


def accounting_profile_check(request: HttpRequest, success_message: str, invoice: Any) -> HttpResponse:
    """Check if user profile is compiled and redirect appropriately.

    Validates that the user's membership profile is complete. If not compiled,
    adds a message prompting profile completion and redirects to profile page.
    Otherwise, displays success message and redirects to accounting page.

    Args:
        request: Django HTTP request object containing user information
        success_message: Success message string to display to user
        invoice: Invoice object for accounting redirect

    Returns:
        HttpResponse: Redirect to either profile page or accounting page

    """
    # Get current user's membership for this association
    context = get_context(request)
    membership = context["membership"]

    # Check if membership profile has been completed
    if not membership.compiled:
        # Add profile completion prompt to message and redirect to profile
        success_message += " " + _("As a final step, we ask you to complete your profile.")
        messages.success(request, success_message)
        return redirect("profile")

    # Profile is complete - show success message and proceed
    messages.success(request, success_message)

    # Redirect to event page if invoice is for registration
    if invoice.typ == PaymentType.REGISTRATION:
        registration = Registration.objects.get(id=invoice.idx)
        return redirect("event", event_slug=registration.run.get_slug())

    # Default redirect to accounting page
    return redirect("accounting")


@login_required
def accounting_payed(request: HttpRequest, registration_uuid: str | None = None) -> HttpResponse:
    """Handle payment completion and redirect to profile check.

    Args:
        request: The HTTP request object containing user and association data
        registration_uuid: Payment uuid. If 0, no specific invoice is processed

    Returns:
        HttpResponse from accounting_profile_check with success message and invoice

    Raises:
        Http404: If payment invoice with given pk doesn't exist or doesn't belong to user

    """
    # Check if a specific payment invoice ID was provided
    context = get_context(request)
    if registration_uuid:
        try:
            # Retrieve the payment invoice for the current user and association
            inv = PaymentInvoice.objects.get(
                uuid=registration_uuid,
                member=context["member"],
                association_id=context["association_id"],
            )
        except Exception as err:
            # Raise 404 if invoice not found or access denied
            msg = "eeeehm"
            raise Http404(msg) from err
    else:
        # No specific invoice to process
        inv = None

    # Satispay redirects here whatever the outcome, check the actual payment status
    if inv and inv.method.slug == "satispay" and inv.status == PaymentStatus.CREATED:
        update_payment_details(context)
        try:
            satispay_status = satispay_verify(context, inv.cod)
        except (KeyError, ValueError, HTTPError, OSError):
            logger.exception("Satispay status check failed - invoice %s", inv.cod)
            satispay_status = None

        if satispay_status == "CANCELED":
            messages.info(request, _("The payment was cancelled. You can try again whenever you want."))
            return redirect("accounting")

        # Not registered yet: still pending, status unreadable, or rejected by the checks
        inv.refresh_from_db(fields=["status"])
        if inv.status == PaymentStatus.CREATED:
            messages.warning(
                request,
                _("The payment has not been confirmed yet: it will be registered as soon as Satispay confirms it."),
            )
            return redirect("accounting")

    # Set success message for payment completion
    mes = _("You have completed the payment!")

    # Redirect to profile check with success message and invoice
    return accounting_profile_check(request, mes, inv)


@login_required
def accounting_submit(request: HttpRequest, payment_method: str, invoice_uuid: str, redirect_path: str) -> HttpResponse:
    """Handle payment submission and invoice upload for user accounts.

    Processes different payment types (wire transfer, PayPal, any) and handles
    file uploads with validation and status updates.

    Args:
        request: The HTTP request object containing POST data and files
        payment_method: Payment submission type ('wire', 'paypal_nf', or 'any')
        invoice_uuid: Invoice UUID from URL
        redirect_path: Redirect path for error cases

    Returns:
        HttpResponse: Redirect response to accounting page or profile check

    Raises:
        Http404: If payment submission type is unknown

    """
    context = get_context(request)
    # Only allow POST requests for security
    if request.method != "POST":
        messages.error(request, _("You can't access this way!"))
        return redirect("accounting")

    # Check if receipt is required for manual payments
    require_receipt = get_association_config(context["association_id"], "payment_require_receipt")

    # Select appropriate form based on payment type
    if payment_method in {"wire", "paypal_nf"}:
        form = WireInvoiceSubmitForm(request.POST, request.FILES, require_receipt=require_receipt)
    elif payment_method == "any":
        form = AnyInvoiceSubmitForm(request.POST, request.FILES)
    else:
        msg = "unknown value: " + payment_method
        raise Http404(msg)

    # Validate form data and uploaded files
    if not form.is_valid():
        mes = _("Error loading. Invalid file format (we accept only pdf or images).")
        messages.error(request, mes)
        return redirect("/" + redirect_path)

    # Update invoice with submitted data, only if owned by the member and still to be submitted
    with transaction.atomic():
        inv = (
            PaymentInvoice.objects.select_for_update()
            .filter(
                uuid=invoice_uuid,
                member=context["member"],
                association_id=context["association_id"],
                status=PaymentStatus.CREATED,
            )
            .first()
        )
        if inv:
            if payment_method == "any":
                inv.text = form.cleaned_data["text"]
            elif form.cleaned_data.get("invoice"):
                inv.invoice = form.cleaned_data["invoice"]

            # Mark as submitted and generate transaction ID
            inv.status = PaymentStatus.SUBMITTED
            inv.txn_id = timezone.now().timestamp()
            inv.save()

    if not inv:
        messages.error(request, _("Error processing payment, contact us"))
        return redirect("/" + redirect_path)

    # Send notification for invoice review
    notify_invoice_check(inv)

    # Display success message and redirect to profile check
    mes = _("We've received your payment! Your accounting will be updated once it is approved.")
    return accounting_profile_check(request, mes, inv)


def _is_treasurer(context: dict) -> bool:
    """Check if the current member is an appointed treasurer of the organization."""
    if "treasurer" not in context["features"]:
        return False
    appointees = get_association_config(context["association_id"], "treasurer_appointees")
    return str(context["member"].id) in [appointee.strip() for appointee in appointees.split(",")]


def _check_invoice_confirm_context(request: HttpRequest, context: dict, invoice: PaymentInvoice) -> dict:
    """Check that the user can confirm the invoice, and return the context to use.

    Allowed to appointed treasurers, to who manages invoices of that type for the organization,
    and, for registration payments, to who manages the payments of the event.

    Raises:
        UserPermissionError: If the user can't confirm the invoice

    """
    if _is_treasurer(context):
        return context

    page = get_invoice_page(invoice.typ)
    if invoice.typ == PaymentType.REGISTRATION and not has_association_permission(request, context, page):
        registration = Registration.objects.select_related("run").filter(pk=invoice.idx).first()
        if registration:
            return check_event_context(request, registration.run.get_slug(), "orga_payments")

    return check_association_context(request, page)


@login_required
def accounting_confirm(request: HttpRequest, invoice_cod: str) -> HttpResponse:
    """Confirm a submitted payment invoice, after showing a confirmation page.

    Args:
        request: HTTP request object with user authentication
        invoice_cod: Invoice confirmation code

    Returns:
        HttpResponse: Confirmation page on GET, redirect to home page with success/error message on POST

    Raises:
        UserPermissionError: When user lacks authorization to confirm invoice

    """
    # Retrieve invoice by confirmation code and association ID
    context = get_context(request)
    try:
        inv = PaymentInvoice.objects.get(cod=invoice_cod, association_id=context["association_id"])
    except ObjectDoesNotExist:
        messages.error(request, _("Payment not found"))
        return redirect("home")

    context = _check_invoice_confirm_context(request, context, inv)

    # Check if invoice is in submittable status
    if inv.status != PaymentStatus.SUBMITTED:
        messages.error(request, _("Payment already confirmed"))
        return redirect("home")

    # Links in emails open this page with a GET: ask to confirm before applying the change
    if request.method != "POST":
        context["el_name"] = str(inv)
        return render(request, "elements/confirm_action.html", context)

    try:
        confirmed_invoice = confirm_invoice(inv, (PaymentStatus.SUBMITTED,))
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return redirect("home")

    if not confirmed_invoice:
        messages.error(request, _("Payment already confirmed"))
        return redirect("home")

    save_log(context, PaymentInvoice, confirmed_invoice, confirmed_invoice.uuid, operation_type=LogOperationType.UPDATE)
    messages.success(request, _("Payment confirmed"))
    return redirect("home")


@login_required
def event_payments(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Show payment details for a specific event registration."""
    context = get_event_context(request, event_slug, signup=True, include_status=True)
    registration = context.get("registration")

    if not registration or not registration.tot_iscr:
        return redirect("event", event_slug=event_slug)

    invoices = (
        PaymentInvoice.objects.filter(
            registration=registration,
        )
        .select_related("method")
        .order_by("-created")
    )

    payment_items = (
        AccountingItemPayment.objects.filter(
            registration=registration,
        )
        .select_related("inv")
        .order_by("created")
    )

    other_items = AccountingItemOther.objects.filter(
        run=registration.run,
        member=registration.member,
    ).order_by("created")

    remaining = registration.tot_iscr - registration.tot_payed

    register_url = reverse("accounting_registration", kwargs={"registration_uuid": str(registration.uuid)})

    payment_invoices_dict = {registration.id: list(invoices)}
    run_status: dict = {}
    _status_payment(
        register_url,
        registration,
        run_status,
        context={"payment_invoices_dict": payment_invoices_dict},
    )

    context["invoices"] = invoices
    context["payment_items"] = payment_items
    context["other_items"] = other_items
    context["remaining"] = remaining
    context["payment_run_status"] = run_status
    context["payments_text"] = _get_payments_text(context)
    if has_member_documents(registration):
        context["easyverein_documents_url"] = reverse(
            "event_payments_registration",
            kwargs={"event_slug": registration.run.get_slug(), "registration_uuid": str(registration.uuid)},
        )

    return render(request, "larpmanager/member/event_payments.html", context)


def add_runs(ls: dict, lis: list, *, future: bool = True) -> None:
    """Add runs from events to dictionary, optionally filtering past runs."""
    for e in lis:
        # Filter and add runs to dictionary by ID
        for r in get_event_runs(e.id):
            if future and r.end < timezone.localdate():
                continue
            ls[r.id] = r
