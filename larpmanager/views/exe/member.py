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

import csv
import logging
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import FieldDoesNotExist, ObjectDoesNotExist
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from larpmanager.accounting.payment import unique_invoice_cod
from larpmanager.accounting.recompute import recompute_member_registrations
from larpmanager.cache.config import get_association_config, get_member_config, save_single_config
from larpmanager.forms.member import (
    ExeMembershipDocumentForm,
    ExeMembershipFeeForm,
    ExeMembershipForm,
    MembershipResponseForm,
)
from larpmanager.forms.miscellanea import OrgaHelpQuestionForm, SendMailForm
from larpmanager.mail.member import notify_membership_approved, notify_membership_reject
from larpmanager.models.access import AssociationRole, EventRole
from larpmanager.models.accounting import (
    AccountingItemCollection,
    AccountingItemDiscount,
    AccountingItemDonation,
    AccountingItemExpense,
    AccountingItemMembership,
    AccountingItemOther,
    AccountingItemPayment,
    AccountingItemTransaction,
    OtherChoices,
    PaymentChoices,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
)
from larpmanager.models.association import Association
from larpmanager.models.event import Run
from larpmanager.models.member import (
    Badge,
    LogOperationType,
    Member,
    MemberConfig,
    MemberFlagDef,
    Membership,
    MembershipStatus,
    NewsletterChoices,
    VolunteerRegistry,
    Vote,
    get_user_membership,
)
from larpmanager.models.miscellanea import EmailRecipient, HelpQuestion
from larpmanager.models.registration import Registration
from larpmanager.utils.core.checks import check_association_context
from larpmanager.utils.core.common import (
    _get_help_questions,
    ensure_timezone_aware,
    format_email_body,
    format_email_skipped,
    get_assoc_member,
    get_help_question_member,
    get_object_uuid,
    local_day_start,
    normalize_string,
)
from larpmanager.utils.core.exceptions import FeatureError
from larpmanager.utils.core.paginate import exe_paginate
from larpmanager.utils.edit.backend import save_log
from larpmanager.utils.edit.exe import ExeAction, exe_delete, exe_edit, exe_new
from larpmanager.utils.io.download.core import csv_response
from larpmanager.utils.io.pdf import (
    get_membership_request,
    print_volunteer_registry,
    return_pdf,
)
from larpmanager.utils.security.confirm import confirm_post
from larpmanager.utils.security.csv_validation import SanitizingCsvWriter
from larpmanager.utils.users.fiscal_code import calculate_fiscal_code
from larpmanager.utils.users.member import get_mail
from larpmanager.utils.users.member_flags import (
    get_association_flag_defs,
    get_member_flag_values,
    member_flags_active,
    set_member_flags,
)
from larpmanager.utils.users.shared_fields import get_shared_fields, hide_unshared_fields
from larpmanager.views.orga.member import member_field_correct, send_mail_batch

logger = logging.getLogger(__name__)


def _check_users_context(request: HttpRequest) -> dict:
    """Return the association context for the users pages, flagging the membership feature."""
    context = check_association_context(request, "exe_membership")
    context["membership"] = "membership" in context["features"]
    if not context["membership"]:
        # The configuration link points to the membership settings
        context.pop("config", None)
    return context


def _check_membership_context(request: HttpRequest) -> dict:
    """Return the association context, requiring the membership feature."""
    context = check_association_context(request, "exe_membership")
    if "membership" not in context["features"]:
        raise FeatureError(path=request.path, feature="membership", run=0)
    return context


def _association_users_filter(association_id: int) -> Q:
    """Return the filter on Membership for users who shared their data with the association.

    A user is listed if they have a registration, an accounting item or a role in the
    association, or if they are in the membership workflow.
    """
    users_filter = Q(
        member_id__in=Registration.objects.filter(run__event__association_id=association_id).values("member_id")
    )
    for accounting_model in (
        AccountingItemPayment,
        AccountingItemOther,
        AccountingItemMembership,
        AccountingItemDonation,
        AccountingItemExpense,
        AccountingItemTransaction,
        AccountingItemCollection,
    ):
        users_filter |= Q(
            member_id__in=accounting_model.objects.filter(association_id=association_id).values("member_id")
        )
    users_filter |= Q(member_id__in=AssociationRole.objects.filter(association_id=association_id).values("members"))
    users_filter |= Q(member_id__in=EventRole.objects.filter(event__association_id=association_id).values("members"))
    users_filter |= Q(status__in=[MembershipStatus.SUBMITTED, MembershipStatus.ACCEPTED, MembershipStatus.REWOKED])
    return users_filter


@login_required
def exe_membership(request: HttpRequest) -> HttpResponse:
    """List the users of the association.

    Users are those who shared their data with the association (registrations, accounting,
    roles, membership requests). With the membership feature, also shows membership status,
    fee payments and pending requests.

    Args:
        request: The HTTP request object containing user and session data.

    Returns:
        HttpResponse: Rendered template with users data and statistics.

    """
    context = _check_users_context(request)
    context["page_info"] = _(
        "Review the users who shared their data with the organization: their profile, registrations and accounting."
    )
    if context["membership"]:
        context["page_info"] = ExeMembershipForm.page_info

        # Pending membership invoice approvals requiring confirmation
        context["pending_invoices"] = (
            PaymentInvoice.objects.filter(
                association_id=context["association_id"],
                status=PaymentStatus.SUBMITTED,
                typ=PaymentType.MEMBERSHIP,
            )
            .select_related("member", "method")
            .order_by("-created")
        )

    # Get set of member IDs who have paid membership fees for current year
    fees = set()
    if context["membership"]:
        fees = set(
            AccountingItemMembership.objects.filter(
                association_id=context["association_id"],
                year=timezone.localdate().year,
            ).values_list("member_id", flat=True),
        )

    # Build dictionary of upcoming runs (events that haven't ended yet)
    next_runs = dict(
        Run.objects.filter(event__association_id=context["association_id"], end__gt=timezone.localdate()).values_list(
            "pk",
            "search",
        ),
    )

    # Get active registrations for upcoming runs and group by member
    next_regs_qs = Registration.objects.filter(
        run__id__in=next_runs.keys(), cancellation_date__isnull=True, pending=False
    ).values_list("run_id", "member_id")

    # Create member_id -> [run_ids] mapping for upcoming registrations
    next_regs = defaultdict(list)
    for run_id, member_id in next_regs_qs:
        next_regs[member_id].append(run_id)

    # Query users, with pending membership requests first
    que = (
        Membership.objects.filter(association_id=context["association_id"])
        .filter(_association_users_filter(context["association_id"]))
        .annotate(
            sort_priority=Case(
                When(status=MembershipStatus.SUBMITTED, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
        )
        .order_by("sort_priority", "-updated")
    )

    # Define fields to extract from membership query
    values = ("member__id", "member__surname", "member__name", "member__email", "card_number", "status", "member__uuid")
    context["list"] = []
    context["sum"] = {}

    # Process each membership record
    for el in que.values(*values):
        status = el["status"]

        # Mark accepted members with paid fees as "paid" status
        if status == MembershipStatus.ACCEPTED and el["member__id"] in fees:
            el["status"] = "p"
            el["status_display"] = _("Payed")
        else:
            el["status_display"] = MembershipStatus(el["status"]).label

        # Count memberships by status for summary statistics
        if el["status"] not in context["sum"]:
            context["sum"][el["status"]] = 0
        context["sum"][el["status"]] += 1

        # Add upcoming run names for members with registrations
        if el["member__id"] in next_regs:
            el["run_names"] = ", ".join(
                [next_runs[run_id] for run_id in next_regs[el["member__id"]] if run_id in next_runs],
            )
        context["list"].append(el)

    # Add the status flags of each user
    if member_flags_active(context["association_id"], context):
        context["flag_defs"] = list(get_association_flag_defs(context["association_id"]))
        flags = _members_flags([el["member__id"] for el in context["list"]], context["flag_defs"])
        for el in context["list"]:
            el["flags"] = flags[el["member__id"]]

    return render(request, "larpmanager/exe/users/membership.html", context)


@login_required
def exe_membership_evaluation(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Evaluate membership applications.

    Handles membership approval/rejection processes and status updates,
    including notifications, duplicate checking, and registration updates
    for approved members.

    Args:
        request: The HTTP request object
        member_uuid: UUID of the member to evaluate

    Returns:
        HttpResponse: Rendered template with membership evaluation form

    """
    # Check user permissions and get association context
    context = _check_membership_context(request)

    # Get member and their membership status
    member = _get_association_user(member_uuid, context["association_id"])
    get_user_membership(member, context["association_id"])

    if request.method == "POST":
        # Process membership evaluation form submission
        form = MembershipResponseForm(request.POST)
        if form.is_valid():
            resp = form.cleaned_data["response"]

            # Handle approval or rejection based on form data
            if form.cleaned_data["is_approved"]:
                # Approve member and send notifications
                member.membership.status = MembershipStatus.ACCEPTED
                member.membership.save()
                save_log(context, Membership, member.membership, None, operation_type=LogOperationType.UPDATE)
                notify_membership_approved(member, resp)
                recompute_member_registrations(member)
                messages.success(request, _("Member approved!"))
            else:
                # Reject member and send notifications
                member.membership.status = MembershipStatus.EMPTY
                member.membership.save()
                save_log(context, Membership, member.membership, None, operation_type=LogOperationType.UPDATE)
                notify_membership_reject(member, resp)
                messages.success(request, _("Member refused!"))

            return redirect("exe_membership")
    else:
        # Initialize empty form for GET requests
        form = MembershipResponseForm()

    # Add member and form to context
    hide_unshared_fields([member], context["association_id"])
    context["member"] = member
    context["form"] = form

    # Add document path if document exists
    if member.membership.document:
        context["doc_path"] = member.membership.get_document_filepath().lower()

    # Add request path if request exists
    if member.membership.request:
        context["req_path"] = member.membership.get_request_filepath().lower()

    # Normalize member name and surname for duplicate checking
    normalized_name = normalize_string(member.name)
    normalized_surname = normalize_string(member.surname)

    # Check for existing members with same normalized name/surname
    context["member_exists"] = False
    que = Membership.objects.select_related("member").filter(association_id=context["association_id"])
    que = que.exclude(status__in=[MembershipStatus.EMPTY, MembershipStatus.JOINED]).exclude(member_id=member.id)

    # Compare normalized names to detect potential duplicates
    for other in que.values_list("member__surname", "member__name"):
        if normalize_string(other[1]) == normalized_name and normalize_string(other[0]) == normalized_surname:
            context["member_exists"] = True

    # Add fiscal code validation if feature is enabled
    if "fiscal_code_check" in context["features"]:
        context.update(calculate_fiscal_code(member))

    return render(request, "larpmanager/exe/users/membership_evaluation.html", context)


@login_required
def exe_membership_request(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Handle membership request display for organization executives."""
    context = _check_membership_context(request)
    member_request = _get_association_user(member_uuid, context["association_id"])
    return get_membership_request(context, member_request)


@login_required
def exe_membership_check(request: HttpRequest) -> HttpResponse:
    """Check and report membership status inconsistencies.

    Analyzes membership data to identify and report various inconsistencies,
    including fiscal code validation when the feature is enabled.

    Args:
        request: The HTTP request object containing user and session data.

    Returns:
        HttpResponse: Rendered template with membership check report data.

    """
    # Check user permissions and get association context
    context = check_association_context(request, "exe_membership_check")

    # Get all members with active memberships (excluding empty/joined status)
    member_ids = set(
        Membership.objects.filter(association_id=context["association_id"])
        .select_related("member")
        .exclude(status__in=[MembershipStatus.EMPTY, MembershipStatus.JOINED])
        .values_list("member_id", flat=True),
    )

    # Perform fiscal code validation if feature is enabled
    if "fiscal_code_check" in context["features"]:
        context["cf"] = []

        # Pre-fetch all memberships
        members = list(Member.objects.filter(pk__in=member_ids))
        memberships_dict = {
            m.member_id: m
            for m in Membership.objects.filter(
                member_id__in=member_ids, association_id=context["association_id"]
            ).select_related("member")
        }

        # Cache membership on each member object
        for member in members:
            if member.id in memberships_dict:
                member.membership = memberships_dict[member.id]

        # Check each member's fiscal code for correctness
        shared_fields = get_shared_fields(member_ids, context["association_id"])
        hide_unshared_fields(members, context["association_id"])
        for member in members:
            if "fiscal_code" not in shared_fields.get(member.id, ()):
                continue

            # Skip members whose fiscal code was manually marked valid
            if get_member_config(member.id, "fiscal_code_valid"):
                continue

            check = calculate_fiscal_code(member)
            if not check:
                continue

            # Add members with incorrect fiscal codes to report
            if not check["correct_cf"]:
                check["member"] = str(member)
                check["member_uuid"] = member.uuid
                check["email"] = member.email
                check["membership"] = get_user_membership(member, context["association_id"])
                context["cf"].append(check)

    return render(request, "larpmanager/exe/users/membership_check.html", context)


@login_required
def exe_membership_check_valid(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Mark a member's fiscal code as manually validated, skipping it in future checks.

    Shows a confirmation page before applying the change: bare frame popup when opened
    via the iframe modal, full-chrome confirm page on a direct GET otherwise.
    """
    context = check_association_context(request, "exe_membership_check")
    member = get_assoc_member(member_uuid, context["association_id"])

    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    if request.method != "POST":
        context["frame"] = is_frame
        context["el_name"] = str(member)
        template = "elements/dashboard/approve_confirm.html" if is_frame else "elements/confirm_action.html"
        return render(request, template, context)

    save_single_config(member, "fiscal_code_valid", "True")
    messages.success(request, _("Fiscal code marked as valid"))

    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)
    return redirect("exe_membership_check")


def _get_association_user(member_uuid: str, association_id: int) -> Member:
    """Get a member by UUID, scoped to the users listed for the association."""
    users = Membership.objects.filter(association_id=association_id).filter(_association_users_filter(association_id))
    queryset = Member.objects.filter(id__in=users.values("member_id"))
    return get_object_uuid(Member, member_uuid, queryset_base=queryset)


def _member_profile_rows(context: dict, member: Member) -> list[tuple[str, Any]]:
    """Return (label, value) pairs of the profile fields collected by the association."""
    member_fields = ["name", "surname", *sorted(field for field in context["members_fields"] if field)]
    member_field_correct(member, member_fields)

    rows = []
    for field_name in member_fields:
        if field_name == "profile":
            continue
        try:
            # noinspection PyUnresolvedReferences, PyProtectedMember
            model_field = Member._meta.get_field(field_name)  # noqa: SLF001  # Django model metadata
        except FieldDoesNotExist:
            continue
        value = getattr(member, field_name)
        if model_field.choices:
            value = dict(model_field.flatchoices).get(value, value)
        rows.append((model_field.verbose_name, value))
    return rows


@login_required
def exe_member(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Display the profile of a user of the association, with membership documents if enabled.

    Args:
        request: The HTTP request object containing user session data
        member_uuid: The unique identifier (UUID) of the member to display

    Returns:
        HttpResponse: Rendered template with member profile data

    Raises:
        Http404: If member with given ID doesn't exist or is not a user of the association

    """
    context = _check_users_context(request)
    context["member_edit"] = _get_association_user(member_uuid, context["association_id"])
    hide_unshared_fields([context["member_edit"]], context["association_id"])
    context["frame"] = request.GET.get("frame") == "1"
    context["page_info"] = _("View the personal data the user shared with the organization.")
    context["profile_rows"] = _member_profile_rows(context, context["member_edit"])

    if context["membership"]:
        # Process membership data and document paths
        get_user_membership(context["member_edit"], context["association_id"])

        if context["member_edit"].membership.document:
            context["doc_path"] = context["member_edit"].membership.get_document_filepath().lower()

        if context["member_edit"].membership.request:
            context["req_path"] = context["member_edit"].membership.get_request_filepath().lower()

    # Add fiscal code validation if feature is enabled
    if "fiscal_code_check" in context["features"]:
        context.update(calculate_fiscal_code(context["member_edit"]))

    return render(request, "larpmanager/exe/users/member.html", context)


@login_required
def exe_member_accounting(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Display member accounting information including payments, credits, and discounts.

    This view shows detailed accounting data for a specific member including payment
    history, other accounting items, token/credit balances, and available discounts.

    Args:
        request: The HTTP request object containing user session data
        member_uuid: The UUID of the member

    Returns:
        HttpResponse: Rendered template with member accounting data

    Raises:
        Http404: If member with given ID doesn't exist or user lacks permissions

    """
    # Check user permissions and get association context
    context = _check_users_context(request)
    context["member_edit"] = _get_association_user(member_uuid, context["association_id"])

    # Add accounting payment items to context
    member_add_accountingitempayment(context, context["member_edit"])

    # Add membership fee payments to context
    context["membership_fees"] = AccountingItemMembership.objects.filter(
        member=context["member_edit"],
        association_id=context["association_id"],
    ).order_by("-year")

    # Add other accounting items to context
    member_add_accountingitemother(context, context["member_edit"])

    # Get member discounts for current association
    context["discounts"] = AccountingItemDiscount.objects.filter(
        registration__member=context["member_edit"],
        association_id=context["association_id"],
    ).select_related("registration__run", "disc")

    # Process membership data for credit/token balances
    get_user_membership(context["member_edit"], context["association_id"])

    return render(request, "larpmanager/exe/users/member_accounting.html", context)


@login_required
def exe_member_registrations(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Display member event registrations and participation history.

    This view shows all event registrations for a specific member within the
    current association, including costs and payment status.

    Args:
        request: The HTTP request object containing user session data
        member_uuid: The uuid of the member

    Returns:
        HttpResponse: Rendered template with member registration data

    Raises:
        Http404: If member with given ID doesn't exist or user lacks permissions

    """
    # Check user permissions and get association context
    context = _check_users_context(request)
    context["member_edit"] = _get_association_user(member_uuid, context["association_id"])

    # Get member registrations for current association events
    context["regs"] = Registration.objects.filter(
        member=context["member_edit"],
        run__event__association=context["association_id"],
    ).select_related("run")

    return render(request, "larpmanager/exe/users/member_registrations.html", context)


def member_add_accountingitempayment(context: dict, member: Member) -> None:
    """Add accounting item payment information to context for a member.

    Retrieves payments for the member and sets display type based on payment method.
    """
    # Fetch payments for the member in the current association
    context["pays"] = AccountingItemPayment.objects.filter(
        member=member,
        association_id=context["association_id"],
    ).select_related("registration")

    # Set display type based on payment method
    for payment in context["pays"]:
        if payment.pay == PaymentChoices.TOKEN:
            payment.typ = context.get("tokens_name", _("Credits"))
        elif payment.pay == PaymentChoices.CREDIT:
            payment.typ = context.get("credits_name", _("Credits"))
        else:
            payment.typ = payment.get_pay_display()


def member_add_accountingitemother(context: dict, member: Member) -> None:
    """Add accounting other items to member context with localized type labels."""
    # Query accounting items for the member in current association
    context["others"] = AccountingItemOther.objects.filter(
        member=member,
        association_id=context["association_id"],
    ).select_related("run")

    # Set localized type labels based on item category
    for accounting_item in context["others"]:
        if accounting_item.oth == OtherChoices.TOKEN:
            accounting_item.typ = context.get("tokens_name", _("Credits"))
        elif accounting_item.oth == OtherChoices.CREDIT:
            accounting_item.typ = context.get("credits_name", _("Credits"))
        else:
            accounting_item.typ = accounting_item.get_oth_display()


@login_required
def exe_membership_status(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Edit membership status and details for a specific member.

    Args:
        request: Django HTTP request object
        member_uuid: Member UUID

    Returns:
        Rendered membership editing form or redirect after successful update

    """
    context = _check_membership_context(request)
    context["member_edit"] = _get_association_user(member_uuid, context["association_id"])
    context["membership_edit"] = get_object_or_404(
        Membership,
        member_id=context["member_edit"].id,
        association_id=context["association_id"],
    )

    if request.method == "POST":
        form = ExeMembershipForm(request.POST, request.FILES, instance=context["membership_edit"], request=request)
        if form.is_valid():
            form.save()
            save_log(context, Membership, context["membership_edit"], None, operation_type=LogOperationType.UPDATE)
            messages.success(request, _("Profile updated"))
            return redirect(request.path)
    else:
        form = ExeMembershipForm(instance=context["membership_edit"], request=request)
    context["form"] = form

    context["num"] = member_uuid
    context["name"] = context["member_edit"].display_real()

    context["form"].page_title = str(context["member_edit"]) + " - " + _("Membership status")

    return render(request, "larpmanager/exe/edit.html", context)


@login_required
def exe_membership_registry(request: HttpRequest) -> HttpResponse:
    """Generate membership registry with card numbers for association executives.

    Creates a formatted list of association members who have card numbers,
    with properly capitalized names split into first and last name components.

    Args:
        request: Django HTTP request object containing user session and context

    Returns:
        HttpResponse: Rendered registry.html template with formatted member list
        containing members with card numbers, ordered by card number

    """
    # Check user permissions for accessing membership registry
    context = check_association_context(request, "exe_membership_registry")

    # Initialize empty list for processed members
    context["list"] = []

    # Query memberships with card numbers for current association
    que = Membership.objects.filter(association_id=context["association_id"], card_number__isnull=False)

    # Process each membership and format member data
    for mb in que.select_related("member").order_by("card_number"):
        member = mb.member
        member.membership = mb

        # Add processed member to context list
        context["list"].append(member)
    hide_unshared_fields(context["list"], context["association_id"])

    # Render template with processed member data
    return render(request, "larpmanager/exe/users/registry.html", context)


@login_required
def exe_membership_fee(request: HttpRequest) -> HttpResponse:
    """Process membership fee payments for executives.

    This function handles both GET and POST requests for processing membership fee
    payments. It validates the form data, creates a payment invoice, and confirms
    the payment automatically.

    Args:
        request (HttpRequest): The HTTP request object containing form data for POST
                              requests or empty for GET requests to display the form.

    Returns:
        HttpResponse: For GET requests, returns the membership fee form page.
                     For successful POST requests, redirects to the membership page.
                     For invalid POST requests, returns the form with validation errors.

    Raises:
        PermissionDenied: If user lacks 'exe_membership' permission (handled by decorator).

    """
    # Check user permissions and get association context
    context = _check_membership_context(request)

    if request.method == "POST":
        # Initialize form with POST data and context
        form = ExeMembershipFeeForm(request.POST, request.FILES, context=context)

        if form.is_valid():
            # Extract validated form data
            member = form.cleaned_data["member"]
            association_id = context["association_id"]

            # Get membership fee amount from association configuration
            fee = get_association_config(association_id, "membership_fee", context=context)

            # Create payment invoice record with confirmed status
            payment = PaymentInvoice.objects.create(
                member=member,
                typ=PaymentType.MEMBERSHIP,
                invoice=form.cleaned_data["invoice"],
                method_id=form.cleaned_data["method"],
                mc_gross=fee,
                causal=_("Membership fee of") + f" {member}",
                association_id=association_id,
                cod=unique_invoice_cod(),
            )

            # Automatically confirm the payment and save
            payment.status = PaymentStatus.CONFIRMED
            payment.save()
            save_log(context, PaymentInvoice, payment, None)

            # Show success message and redirect to membership page
            messages.success(request, _("Operation completed!"))
            return redirect("exe_membership")
    else:
        # Initialize empty form for GET requests
        form = ExeMembershipFeeForm(context=context)

    # Add form to context and render the edit template
    context["form"] = form
    context["num"] = "0"
    return render(request, "larpmanager/exe/edit.html", context)


@login_required
def exe_membership_document(request: HttpRequest) -> Any:
    """Handle membership document upload and approval process.

    Args:
        request: Django HTTP request object

    Returns:
        Rendered form for document upload or redirect to membership list

    """
    context = _check_membership_context(request)

    if request.method == "POST":
        form = ExeMembershipDocumentForm(request.POST, request.FILES, context=context)
        if form.is_valid():
            member = form.cleaned_data["member"]
            membership = Membership.objects.get(association_id=context["association_id"], member=member)
            membership.document = form.cleaned_data["document"]
            membership.request = form.cleaned_data["request"]
            membership.card_number = form.cleaned_data["card_number"]
            membership.date = form.cleaned_data["date"]
            membership.status = MembershipStatus.ACCEPTED
            membership.save()
            save_log(context, Membership, membership, None, operation_type=LogOperationType.UPDATE)
            messages.success(request, _("Operation completed!"))
            return redirect("exe_membership")
    else:
        form = ExeMembershipDocumentForm(context=context)
    context["form"] = form
    context["num"] = "0"

    return render(request, "larpmanager/exe/edit.html", context)


@login_required
def exe_enrolment(request: HttpRequest) -> HttpResponse:
    """Display yearly enrollment list with membership card numbers.

    Generates a list of enrolled members for the current year, including their
    membership card numbers and enrollment dates. Members are ordered by their
    card numbers and include calculated enrollment order based on days from
    year start.

    Args:
        request (HttpRequest): The HTTP request object containing user and
            association context.

    Returns:
        HttpResponse: Rendered template with context containing:
            - year: Current year
            - list: List of members with membership details, enrollment dates,
              and formatted names

    """
    # Check user permissions and get association context
    context = check_association_context(request, "exe_enrolment")

    # Set current year and calculate year start date
    context["year"] = timezone.localdate().year
    start = local_day_start(date(context["year"], 1, 1))

    # Build cache of member enrollment dates from accounting items
    cache = {}
    for el in AccountingItemMembership.objects.filter(
        association_id=context["association_id"],
        year=context["year"],
    ).values_list("member_id", "created"):
        cache[el[0]] = el[1]

    # Query memberships with card numbers for enrolled members
    context["list"] = []
    que = Membership.objects.filter(
        member_id__in=cache.keys(),
        association_id=context["association_id"],
        card_number__isnull=False,
    )
    que = que.select_related("member").order_by("card_number")

    # Process each membership and prepare member data
    for mb in que:
        member = mb.member
        member.membership = mb
        member.last_enrolment = cache[member.id]

        # Calculate enrollment order based on days from year start
        # Ensure both datetimes are timezone-aware for comparison
        member.order = (ensure_timezone_aware(member.last_enrolment) - start).days

        context["list"].append(member)
    hide_unshared_fields(context["list"], context["association_id"])

    return render(request, "larpmanager/exe/users/enrolment.html", context)


@login_required
def exe_volunteer_registry(request: HttpRequest) -> HttpResponse:
    """Display volunteer registry for organization.

    Args:
        request: HTTP request object

    Returns:
        Rendered volunteer registry template

    """
    # Check user permissions and get association context
    context = check_association_context(request, "exe_volunteer_registry")

    # Fetch volunteer registries with member info, ordered by start date and surname
    context["list"] = (
        VolunteerRegistry.objects.filter(association_id=context["association_id"])
        .select_related("member")
        .order_by("start", "member__surname")
    )
    hide_unshared_fields([el.member for el in context["list"]], context["association_id"])

    return render(request, "larpmanager/exe/users/volunteer_registry.html", context)


@login_required
def exe_volunteer_registry_new(request: HttpRequest) -> HttpResponse:
    """Create a new volunteer registry entry."""
    return exe_new(request, ExeAction.VOLUNTEER_REGISTRY)


@login_required
def exe_volunteer_registry_edit(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Edit volunteer registry entry using standard exe form handling."""
    return exe_edit(request, ExeAction.VOLUNTEER_REGISTRY, member_uuid)


@login_required
def exe_volunteer_registry_delete(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Delete member."""
    return exe_delete(request, ExeAction.VOLUNTEER_REGISTRY, member_uuid)


@login_required
def exe_volunteer_registry_print(request: HttpRequest) -> HttpResponse:
    """Generate and return a PDF of the volunteer registry for an association.

    Args:
        request: The HTTP request object containing user and permission data.

    Returns:
        HttpResponse containing the PDF file with volunteer registry data.

    Raises:
        PermissionDenied: If user lacks exe_volunteer_registry permission.
        ObjectDoesNotExist: If association not found.

    """
    # Check user permissions and get association context
    context = check_association_context(request, "exe_volunteer_registry")

    # Retrieve the association object for the current context
    context["association"] = Association.objects.get(pk=context["association_id"])

    # Query volunteer registry entries with member data, ordered by start date and surname
    context["list"] = (
        VolunteerRegistry.objects.filter(association=context["association"])
        .select_related("member")
        .order_by("start", "member__surname")
    )
    hide_unshared_fields([el.member for el in context["list"]], context["association_id"])

    # Generate current date string for filename
    context["date"] = timezone.localdate().strftime("%Y-%m-%d")

    # Generate the PDF, send it and delete it: it is regenerated on every request
    fp = print_volunteer_registry(context)
    try:
        return return_pdf(fp, f"Registro_Volontari_{context['association'].name}_{context['date']}")
    finally:
        Path(fp).unlink(missing_ok=True)


@login_required
def exe_vote(request: HttpRequest) -> HttpResponse:
    """Handle voting functionality for executives.

    Displays voting interface with candidates and current vote counts for the current year.
    Shows list of voters who have already participated in the voting process.

    Args:
        request (HttpRequest): HTTP request object containing user session and data

    Returns:
        HttpResponse: Rendered voting interface page with candidates, vote counts, and voter list

    Note:
        Requires 'exe_vote' permission for the associated organization.
        Candidates are configured via 'vote_candidates' association config.

    """
    # Check user permissions and get association context
    context = check_association_context(request, "exe_vote")
    context["year"] = timezone.localdate().year
    association_id = context["association_id"]

    # Parse candidate IDs from association configuration
    idxs = [
        el.strip()
        for el in get_association_config(association_id, "vote_candidates", context=context).split(",")
        if el.strip()
    ]

    # Fetch candidate member objects and build candidates dictionary
    context["candidates"] = {}
    for mb in Member.objects.filter(pk__in=idxs):
        context["candidates"][mb.id] = mb

    # Query vote counts grouped by candidate for current year and association
    votes = (
        Vote.objects.filter(year=context["year"], association_id=context["association_id"])
        .values("candidate_id")
        .annotate(total=Count("candidate_id"))
    )

    # Attach vote counts to candidate objects
    for el in votes:
        if el["candidate_id"] not in context["candidates"]:
            continue
        context["candidates"][el["candidate_id"]].votes = el["total"]

    # Get list of members who have already voted this year
    context["voters"] = Member.objects.filter(
        votes_given__year=context["year"],
        votes_given__association_id=context["association_id"],
    ).distinct()

    return render(request, "larpmanager/exe/users/vote.html", context)


@login_required
def exe_badges(request: HttpRequest) -> HttpResponse:
    """Display and manage association badges."""
    # Check user permissions for badge management
    context = check_association_context(request, "exe_badges")

    # Load all badges for the association with member relationships
    context["list"] = Badge.objects.filter(association_id=context["association_id"]).prefetch_related("members")

    return render(request, "larpmanager/exe/users/badges.html", context)


@login_required
def exe_badges_new(request: HttpRequest) -> HttpResponse:
    """Create a new badge."""
    return exe_new(request, ExeAction.BADGES)


@login_required
def exe_badges_edit(request: HttpRequest, badge_uuid: str) -> HttpResponse:
    """Delegate to generic edit view for badge editing."""
    return exe_edit(request, ExeAction.BADGES, badge_uuid)


@login_required
def exe_badges_delete(request: HttpRequest, badge_uuid: str) -> HttpResponse:
    """Delete badge."""
    return exe_delete(request, ExeAction.BADGES, badge_uuid)


@login_required
def exe_badges_assign(request: HttpRequest) -> HttpResponse:
    """Two-panel badge assignment UI: search members, click to assign/unassign."""
    context = check_association_context(request, "exe_badges")
    association_id = context["association_id"]

    badges = Badge.objects.filter(association_id=association_id).prefetch_related("members")

    badges_data = []
    for badge in badges:
        entry = {
            "uuid": str(badge.uuid),
            "name": badge.name,
            "members": [str(m.uuid) for m in badge.members.all()],
        }
        if badge.img:
            entry["img_url"] = badge.img_thumb.url
        badges_data.append(entry)

    allowed_statuses = [MembershipStatus.ACCEPTED, MembershipStatus.SUBMITTED, MembershipStatus.JOINED]
    members_qs = (
        Member.objects.filter(memberships__association_id=association_id, memberships__status__in=allowed_statuses)
        .distinct()
        .order_by("surname", "name")
    )
    members_data = [{"uuid": str(m.uuid), "name": str(m)} for m in members_qs]

    context["badges_data"] = badges_data
    context["members_data"] = members_data

    return render(request, "larpmanager/exe/users/badges_assign.html", context)


@login_required
def exe_badges_toggle(request: HttpRequest) -> JsonResponse:
    """Toggle a member's assignment to a badge (AJAX POST)."""
    context = check_association_context(request, "exe_badges")

    try:
        badge_uuid = request.POST["badge_uuid"]
        member_uuid = request.POST["member_uuid"]

        badge = Badge.objects.get(uuid=badge_uuid, association_id=context["association_id"])
        member = (
            Member.objects.filter(memberships__association_id=context["association_id"])
            .distinct()
            .get(uuid=member_uuid)
        )

        if badge.members.filter(pk=member.pk).exists():
            badge.members.remove(member)
            return JsonResponse({"res": "ok", "action": "removed"})
        badge.members.add(member)
        return JsonResponse({"res": "ok", "action": "added"})
    except (ObjectDoesNotExist, KeyError):
        return JsonResponse({"res": "ko"})


@login_required
def exe_member_flags(request: HttpRequest) -> HttpResponse:
    """Display and manage member status flag definitions."""
    context = check_association_context(request, "exe_member_flags")
    if not member_flags_active(context["association_id"], context):
        raise Http404

    context["list"] = MemberFlagDef.objects.filter(association_id=context["association_id"], deleted=None).order_by(
        "order",
    )

    return render(request, "larpmanager/exe/users/member_flags.html", context)


@login_required
def exe_member_flags_new(request: HttpRequest) -> HttpResponse:
    """Create a new member status flag definition."""
    context = check_association_context(request, "exe_member_flags")
    if not member_flags_active(context["association_id"], context):
        raise Http404
    return exe_new(request, ExeAction.MEMBER_FLAGS)


@login_required
def exe_member_flags_edit(request: HttpRequest, memberflagdef_uuid: str) -> HttpResponse:
    """Edit a member status flag definition."""
    context = check_association_context(request, "exe_member_flags")
    if not member_flags_active(context["association_id"], context):
        raise Http404
    return exe_edit(request, ExeAction.MEMBER_FLAGS, memberflagdef_uuid)


@login_required
def exe_member_flags_delete(request: HttpRequest, memberflagdef_uuid: str) -> HttpResponse:
    """Delete a member status flag definition."""
    context = check_association_context(request, "exe_member_flags")
    if not member_flags_active(context["association_id"], context):
        raise Http404
    return exe_delete(request, ExeAction.MEMBER_FLAGS, memberflagdef_uuid)


def _members_flags(member_ids: list[int], flag_defs: list) -> dict[int, list[bool]]:
    """Return {member_id: [is_set per flag def]} for the given members, in one query."""
    config_names = {flag_def.config_name(): flag_def.id for flag_def in flag_defs}
    set_pairs = MemberConfig.objects.filter(
        member_id__in=member_ids,
        name__in=config_names,
        deleted=None,
    ).values_list("member_id", "name")

    flags_by_member: dict[int, set[int]] = defaultdict(set)
    for member_id, name in set_pairs:
        flags_by_member[member_id].add(config_names[name])

    return {
        member_id: [flag_def.id in flags_by_member[member_id] for flag_def in flag_defs] for member_id in member_ids
    }


@login_required
def exe_membership_flags_get(request: HttpRequest) -> JsonResponse:
    """Return a user's current flag values as HTML for the edit modal (AJAX POST)."""
    context = _check_users_context(request)
    if not member_flags_active(context["association_id"], context):
        return JsonResponse({"k": 0})

    try:
        member = _get_association_user(request.POST["mid"], context["association_id"])
    except (Http404, KeyError):
        return JsonResponse({"k": 0})

    flag_defs = list(get_association_flag_defs(context["association_id"]))
    context["member"] = member
    context["flag_defs"] = flag_defs
    context["values"] = get_member_flag_values(member, flag_defs)

    html = render(request, "larpmanager/exe/users/members_flags_form.html", context).content.decode()
    return JsonResponse({"k": 1, "v": html})


@login_required
def exe_membership_flags_save(request: HttpRequest) -> JsonResponse:
    """Save a user's flag values from the edit modal (AJAX POST)."""
    context = _check_users_context(request)
    if not member_flags_active(context["association_id"], context):
        return JsonResponse({"k": 0})

    try:
        member = _get_association_user(request.POST["mid"], context["association_id"])
    except (Http404, KeyError):
        return JsonResponse({"k": 0})

    flag_defs = list(get_association_flag_defs(context["association_id"]))
    active_by_flag_id = {flag_def.id: request.POST.get(f"flag_{flag_def.id}") == "1" for flag_def in flag_defs}
    set_member_flags(member, flag_defs, active_by_flag_id)

    return JsonResponse({"k": 1})


@login_required
def exe_send_mail(request: HttpRequest) -> HttpResponse:
    """Handle sending mail to association members.

    This view allows association administrators to send bulk emails to members.
    On GET requests, displays the mail sending form. On POST requests with valid
    form data, queues the mail for batch sending.

    Args:
        request: The HTTP request object containing user data and form submission.

    Returns:
        HttpResponse: Rendered template with form or redirect after successful submission.

    """
    # Check if user has permission to send mail for this association
    context = check_association_context(request, "exe_send_mail")

    if request.method == "POST":
        # Process form submission for mail sending
        form = SendMailForm(request.POST)
        if form.is_valid():
            # Queue mail for batch processing
            context["added"], context["ignored"], context["unsubscribed"], context["suppressed"] = send_mail_batch(
                request, association_id=context["association_id"]
            )
            return render(request, "larpmanager/exe/users/send_mail_result.html", context)
    else:
        # Display empty form for GET requests
        form = SendMailForm()

    # Add form to context and render template
    context["form"] = form
    return render(request, "larpmanager/exe/users/send_mail.html", context)


@login_required
def exe_archive_email(request: HttpRequest) -> HttpResponse:
    """Display archived emails for the organization with pagination and formatting.

    This view shows a paginated list of all emails sent through the system,
    with formatted display of email content and metadata.

    Args:
        request: The HTTP request object containing user session and parameters

    Returns:
        HttpResponse: Rendered template with paginated email archive

    """
    # Check user permissions for accessing email archive
    context = check_association_context(request, "exe_archive_email")
    context["exe"] = True

    # Define table columns for the email archive display
    context.update(
        {
            "selrel": ("email_content",),
            "fields": [
                ("run", _("Event")),
                ("recipient", _("Recipient")),
                ("subj", _("Subject")),
                ("body", _("Body")),
                ("sent", _("Sent")),
                ("skipped", _("Skipped")),
            ],
            # Define formatting callbacks for each field
            "callbacks": {
                "body": format_email_body,
                "sent": lambda el: timezone.localtime(el.sent).strftime("%d/%m/%Y %H:%M") if el.sent else "",
                "run": lambda el: str(el.run) if el.run else "",
                "skipped": format_email_skipped,
            },
            # DB paths for related and callback fields, enabling sort and search on these columns
            "field_db_paths": {
                "run": ["email_content__run__search"],
                "subj": ["email_content__subj"],
                "body": ["email_content__body"],
                "sent": ["sent"],
                "skipped": ["skipped"],
            },
        },
    )

    # Return paginated view of EmailRecipient objects
    return exe_paginate(request, context, EmailRecipient, "larpmanager/exe/users/archive_mail.html", "exe_read_mail")


@login_required
def exe_read_mail(request: HttpRequest, mail_uuid: str) -> HttpResponse:
    """Display archived email details for organization executives."""
    # Verify user has email archive access permissions
    context = check_association_context(request, "exe_archive_email")
    context["exe"] = True

    # Retrieve and add email data to context
    context["email"] = get_mail(context, mail_uuid)

    return render(request, "larpmanager/exe/users/read_mail.html", context)


@login_required
def exe_questions(request: HttpRequest) -> HttpResponse:
    """Handle display and management of help questions for organization executives.

    Retrieves open and closed help questions for the organization. When POST method
    is used, moves all questions to open status by combining open and closed lists.

    Args:
        request: The HTTP request object containing user and method information.

    Returns:
        Rendered template response with question lists and context data.

    """
    # Check user permissions for accessing executive questions feature
    context = check_association_context(request, "exe_questions")

    # Retrieve categorized help questions for the organization
    closed_q, open_q = _get_help_questions(context, request)

    # Handle POST request to reopen all closed questions
    if request.method == "POST":
        # Move all closed questions to open list
        open_q.extend(closed_q)
        closed_q = []

    # Sort questions by creation date for display
    # Open questions: oldest first, closed questions: newest first
    context["open"] = sorted(open_q, key=lambda x: x.created)
    context["closed"] = sorted(closed_q, key=lambda x: x.created, reverse=True)

    return render(request, "larpmanager/exe/users/questions.html", context)


@login_required
def exe_questions_answer(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Handle question answering for executives.

    This view allows organization executives to answer help questions submitted by members.
    It displays the member's question history and provides a form to submit answers.

    Args:
        request: The HTTP request object containing user session and POST data
        member_uuid: The UUID the Member who submitted the question

    Returns:
        HttpResponse: Rendered question answer form page or redirect to questions list
            after successful form submission

    Raises:
        ObjectDoesNotExist: If the member with the given ID doesn't exist

    """
    # Check executive permissions for question management
    context = check_association_context(request, "exe_questions")

    # Retrieve the member and their question history
    context["member_edit"] = get_help_question_member(member_uuid, context["association_id"])
    context["list"] = HelpQuestion.objects.filter(
        member=context["member_edit"],
        association_id=context["association_id"],
    ).order_by("-created")

    # Get the most recent question from this member
    last = context["list"].first()

    # Handle form submission for new answers
    if request.method == "POST":
        form = OrgaHelpQuestionForm(request.POST, request.FILES)
        if form.is_valid():
            # Create answer object without saving to database yet
            hp = form.save(commit=False)

            # Associate answer with the same run as the original question if applicable
            if last and last.run:
                hp.run = last.run

            # Set answer metadata and save to database
            hp.member = context["member_edit"]
            hp.is_user = False
            hp.association_id = context["association_id"]
            hp.save()
            save_log(context, HelpQuestion, hp, None)

            # Notify user of successful submission and redirect
            messages.success(request, _("Answer submitted!"))
            return redirect("exe_questions")
    else:
        # Initialize empty form for GET requests
        form = OrgaHelpQuestionForm()

    # Add form to context for template rendering
    context["form"] = form

    return render(request, "larpmanager/exe/users/questions_answer.html", context)


def _exe_questions_close_name(request: HttpRequest, member_uuid: str) -> str:
    """Return the label of the help question being closed."""
    context = check_association_context(request, "exe_questions")
    member = get_help_question_member(member_uuid, context["association_id"])
    return str(_("Close question of %(member)s") % {"member": member})


@login_required
@confirm_post(el_name=_exe_questions_close_name)
def exe_questions_close(request: HttpRequest, member_uuid: str) -> HttpResponse:
    """Close a help question for a member."""
    context = check_association_context(request, "exe_questions")

    # Get the member and their most recent help question
    member = get_help_question_member(member_uuid, context["association_id"])
    h = (
        HelpQuestion.objects.filter(member=member, association_id=context["association_id"])
        .order_by("-created")
        .first()
    )

    # Mark the question as closed and save if it exists
    if h:
        h.closed = True
        h.save()
        save_log(context, HelpQuestion, h, None, operation_type=LogOperationType.UPDATE)

    return redirect("exe_questions")


@login_required
def exe_newsletter(request: HttpRequest) -> Any:
    """Display newsletter subscription management for association members.

    Args:
        request: HTTP request object

    Returns:
        HttpResponse: Rendered newsletter management page with subscriber lists by language

    """
    context = check_association_context(request, "exe_newsletter")

    context["lst"] = {}
    for el in (
        Membership.objects.filter(association_id=context["association_id"])
        .exclude(status=MembershipStatus.EMPTY)
        .select_related("member")
        .values_list("member__email", "member__language", "newsletter")
    ):
        m = el[0]
        language = el[1]
        if language not in context["lst"]:
            context["lst"][language] = {}
        newsletter = el[2]
        if newsletter not in context["lst"][language]:
            context["lst"][language][newsletter] = []
        context["lst"][language][newsletter].append(m)
    return render(request, "larpmanager/exe/users/newsletter.html", context)


@login_required
def exe_newsletter_csv(request: HttpRequest, lang: str) -> HttpResponse:
    """Export newsletter subscriber data as CSV for specific language.

    Exports member information (email, membership number, name, surname) for all
    members of an association who have the specified language preference.

    Args:
        request: HTTP request object containing user authentication and session data
        lang: Language code to filter subscribers (e.g., 'en', 'it', 'fr')

    Returns:
        HttpResponse: CSV file download response with member data, formatted as
                     email, membership_number, name, surname per row

    Raises:
        PermissionDenied: If user lacks exe_newsletter permission for the association

    """
    # Check user permissions for newsletter export functionality
    context = check_association_context(request, "exe_newsletter")

    # Set up CSV response with appropriate headers for file download
    response = csv_response(f"Newsletter-{lang}.csv")
    writer = SanitizingCsvWriter(csv.writer(response))

    # Iterate through the members sharing their data, except those who refused the newsletter
    memberships = Membership.objects.filter(association_id=context["association_id"])
    memberships = memberships.exclude(status=MembershipStatus.EMPTY).exclude(newsletter=NewsletterChoices.NO)
    for el in memberships.select_related("member"):
        m = el.member

        # Skip members who don't match the requested language
        if m.language != lang:
            continue

        # Build row data starting with member email
        lis = [m.email]

        # Add membership number or empty string if not available
        if el.card_number:
            lis.append(el.card_number)
        else:
            lis.append("")

        # Add member's personal information
        lis.append(m.name)
        lis.append(m.surname)

        # Write the complete row to CSV
        writer.writerow(lis)

    return response
