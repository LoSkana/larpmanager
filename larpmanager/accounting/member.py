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

"""Member accounting utilities for managing membership fees and credits."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from dateutil.relativedelta import relativedelta
from django.utils import timezone

from larpmanager.cache.config import get_association_config
from larpmanager.cache.feature import get_association_features
from larpmanager.models.accounting import (
    AccountingItemCollection,
    AccountingItemDonation,
    AccountingItemExpense,
    AccountingItemMembership,
    AccountingItemOther,
    Collection,
    OtherChoices,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
    RefundStatus,
)
from larpmanager.models.event import DevelopStatus, Run
from larpmanager.models.form import (
    BaseQuestionType,
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
    RegistrationQuestionApplicable,
    get_charged_quantity,
    is_unit_price_allowed,
)
from larpmanager.models.member import Member, MemberConfig, get_user_membership
from larpmanager.models.registration import Registration, TicketTier


def info_accounting(context: dict) -> None:
    """Gather comprehensive accounting information for a member.

    Collects registration history, payment status, membership fees, donations,
    collections, refunds, and token/credit balances for display in member dashboard.

    Args:
        context: Context dictionary containing member object and association ID (association_id).
             Modified in-place to include accounting data.

    Returns:
        None: Function modifies context dictionary in-place

    Side Effects:
        Populates context with the following keys:
        - registration_list: List of registration records
        - payments_todo: Outstanding payments requiring action
        - payments_pending: Payments awaiting processing
        - refunds: Active refund requests
        - registration_years: Registration data grouped by year
        - Various balance and membership information

    """
    member = context["member"]
    # Initialize user membership data for the given association
    get_user_membership(member, context["association_id"])
    context["registration_list"] = []

    # Gather membership fee information and status
    _info_membership(context, member)

    # Collect donation history and outstanding donations
    _info_donations(context, member)

    # Process collection records and payment collections
    _info_collections(context, member)

    # Initialize registration years tracking dictionary
    context["registration_years"] = {}

    # Set up pending payments tracking for the member
    pending_payments = _init_pending(member)

    # Initialize payment choices and options
    payment_choices = _init_choices(member)

    # Initialize payment status lists for todo and pending items
    for status in ["payments_todo", "payments_pending"]:
        context[status] = []

    # Query all registrations for this member in the current association
    # Exclude cancelled events from the development status
    registration_query = Registration.objects.filter(
        member=member,
        run__event__association_id=context["association_id"],
    )
    registration_query = registration_query.exclude(run__development__in=[DevelopStatus.CANC])

    # Process each registration to populate payment and status information
    for registration in registration_query.select_related("run", "run__event", "ticket"):
        _init_regs(payment_choices, context, pending_payments, registration)

    # Retrieve open refund requests for this member and association
    context["refunds"] = context["member"].refund_requests.filter(
        status=RefundStatus.REQUEST,
        association_id=context["association_id"],
    )

    # Calculate and add token/credit balance information
    _info_token_credit(context, member)


def _init_regs(
    registration_choices: dict[int, dict],
    context: dict,
    pending_invoices: dict,
    registration: Registration,
) -> None:
    """Initialize registration options and payment status tracking.

    Args:
        registration_choices: Dictionary mapping registration IDs to their selected options
        context: Context dictionary to update with payment status
        pending_invoices: Dictionary of pending payment invoices
        registration: Registration instance to process

    Side effects:
        Updates context with payments_pending and payments_todo lists
        Sets registration.opts and registration.pending attributes

    """
    if registration.id not in registration_choices:
        registration_choices[registration.id] = {}
    registration.opts = registration_choices[registration.id]
    context["registration_list"].append(registration)

    # check if there is a pending payment
    if registration.id in pending_invoices:
        registration.currently_pending = True
        context["payments_pending"].append(registration)
    elif registration.quota > 0:
        context["payments_todo"].append(registration)
    if registration.run.start and not registration.cancellation_date:
        if registration.run.start < timezone.localdate():
            return
        context["registration_years"][registration.run.start.year] = 1


def _init_pending(member: Member) -> dict[int, list[PaymentInvoice]]:
    """Initialize pending payment tracking for a member.

    Args:
        member: Member instance to check for pending payments

    Returns:
        dict: Mapping of registration IDs to lists of pending payment invoices

    """
    pending_payments_by_registration = {}
    pending_payment_invoices = PaymentInvoice.objects.filter(
        member_id=member.id,
        status=PaymentStatus.SUBMITTED,
        typ=PaymentType.REGISTRATION,
    )
    for payment_invoice in pending_payment_invoices:
        if payment_invoice.idx not in pending_payments_by_registration:
            pending_payments_by_registration[payment_invoice.idx] = []
        pending_payments_by_registration[payment_invoice.idx].append(payment_invoice)
    return pending_payments_by_registration


def _init_choices(member: Member) -> dict[int, dict[int, dict[str, RegistrationQuestion | list[RegistrationOption]]]]:
    """Initialize registration choice tracking for a member.

    Args:
        member: Member instance to get registration choices for

    Returns:
        dict: Nested mapping of registration and question IDs to selected options

    """
    choices = {}
    choice_queryset = RegistrationChoice.objects.filter(
        registration__member_id=member.id, question__typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE]
    )
    choice_queryset = choice_queryset.select_related("option", "question").order_by("question__order")
    for registration_choice in choice_queryset:
        if registration_choice.registration_id not in choices:
            choices[registration_choice.registration_id] = {}
        if registration_choice.question_id not in choices[registration_choice.registration_id]:
            choices[registration_choice.registration_id][registration_choice.question_id] = {
                "question": registration_choice.question,
                "selected_options": [],
            }
        choices[registration_choice.registration_id][registration_choice.question_id]["selected_options"].append(
            registration_choice.option,
        )

    # Priced quantities are listed like options, with the quantity as name and the total as price
    quantity_answers = (
        RegistrationAnswer.objects.filter(registration__member_id=member.id, question__typ=BaseQuestionType.QUANTITY)
        .filter(question__applicable=RegistrationQuestionApplicable.REGISTRATION, question__deleted__isnull=True)
        .exclude(question__price=0)
        .select_related("question")
    )
    for answer in quantity_answers.order_by("question__order"):
        if not is_unit_price_allowed(answer.question.price, answer.question.max_length):
            continue
        quantity = get_charged_quantity(answer.text, answer.question.max_length)
        if not quantity:
            continue
        choices.setdefault(answer.registration_id, {})[answer.question_id] = {
            "question": answer.question,
            "selected_options": [SimpleNamespace(name=str(quantity), price=answer.question.price * quantity)],
        }
    return choices


def _info_token_credit(context: dict, member: Member) -> None:
    """Get token and credit balance information for a member.

    Args:
        context: Context dictionary with association ID to update
        member: Member instance to check balances for

    Side effects:
        Updates context with accounting_tokens and accounting_credits counts

    """
    # check if it had any token
    token_queryset = AccountingItemOther.objects.filter(
        member=member,
        oth=OtherChoices.TOKEN,
        association_id=context["association_id"],
    )
    context["accounting_tokens"] = token_queryset.count()

    # check if it had any credits
    expense_queryset = AccountingItemExpense.objects.filter(
        member=member,
        is_approved=True,
        association_id=context["association_id"],
    )
    credit_queryset = AccountingItemOther.objects.filter(
        member=member,
        oth=OtherChoices.CREDIT,
        association_id=context["association_id"],
    )
    context["accounting_credits"] = expense_queryset.count() + credit_queryset.count()


def _info_collections(context: dict, member: Member) -> None:
    """Get collection information if collections feature is enabled."""
    if "collection" not in context["features"]:
        return

    context["collections"] = Collection.objects.filter(organizer=member, association_id=context["association_id"])
    context["collection_gifts"] = AccountingItemCollection.objects.filter(
        member=member,
        collection__association_id=context["association_id"],
    )


def _info_donations(context: dict, member: Member) -> None:
    """Get donation history if donations feature is enabled."""
    if "donate" not in context["features"]:
        return

    donation_queryset = AccountingItemDonation.objects.filter(member=member, association_id=context["association_id"])
    context["donations"] = donation_queryset.order_by("-created")


def _info_membership(context: dict, member: Member) -> None:
    """Get membership fee information if membership feature is enabled.

    Retrieves and adds membership-related information to the context dictionary,
    including fee history, current year status, pending payments, and grace period
    calculations. Only processes if the membership feature is enabled for the association.

    Args:
        context: Context dictionary containing association ID, will be updated with
             membership information including fee history and status flags
        member: Member instance to retrieve membership information for

    Returns:
        None: Function modifies context dictionary in-place

    Side Effects:
        Updates context with the following keys if membership feature is enabled:
        - membership_fee: List of years with membership fees
        - year_membership_fee: Boolean indicating if current year fee exists
        - year_membership_pending: Boolean indicating pending membership payments
        - year: Current year
        - grazing: Boolean indicating if within the standalone payment window
        - vote_open: Boolean indicating if voting is currently open

    """
    # Early return if membership feature is not enabled
    if "membership" not in context["features"]:
        return

    # Get current year for membership calculations
    current_year = timezone.localdate().year

    # Retrieve all membership fee years for this member and association
    context["membership_fee"] = []
    for membership_item in AccountingItemMembership.objects.filter(
        member=member,
        association_id=context["association_id"],
    ).order_by("year"):
        context["membership_fee"].append(membership_item.year)

    # Check if current year membership fee exists
    context["year_membership_fee"] = current_year in context["membership_fee"]

    # Check for pending membership payment invoices
    pending_invoices_query = PaymentInvoice.objects.filter(
        member=member,
        association_id=context["association_id"],
        status=PaymentStatus.SUBMITTED,
        typ=PaymentType.MEMBERSHIP,
    )
    if pending_invoices_query.count() > 0:
        context["year_membership_pending"] = True

    # Store current year in context
    context["year"] = current_year

    context["grazing"] = is_membership_grazing(context["association_id"], context)
    context["vote_open"] = is_membership_vote_open(context["association_id"], context)


def is_membership_grazing(association_id: int, context: dict | None = None) -> bool:
    """Return whether today falls in the standalone payment window at the start of the membership year."""
    membership_day = get_association_config(association_id, "membership_day", context=context)
    if not membership_day:
        return False

    grace_period_months = int(get_association_config(association_id, "membership_grazing", context=context))
    window_start = datetime.strptime(f"{membership_day}-{timezone.localdate().year}", "%d-%m-%Y").replace(
        tzinfo=timezone.get_current_timezone(),
    )
    return timezone.now() < window_start + relativedelta(months=grace_period_months)


def is_membership_vote_open(association_id: int, context: dict | None = None) -> bool:
    """Return whether the vote feature is active and voting is currently open."""
    features = context["features"] if context and "features" in context else get_association_features(association_id)
    if "vote" not in features:
        return False
    return bool(get_association_config(association_id, "vote_open", context=context))


def has_upcoming_registration_this_year(member: Member, association_id: int) -> bool:
    """Return whether the member has an active registration to a run starting between today and year end."""
    today = timezone.localdate()
    return (
        Registration.objects.filter(
            member=member,
            run__event__association_id=association_id,
            cancellation_date__isnull=True,
            run__start__gte=today,
            run__start__year=today.year,
        )
        .exclude(run__development=DevelopStatus.CANC)
        .exists()
    )


def is_membership_fee_payable(member: Member, association_id: int, context: dict | None = None) -> bool:
    """Return whether the member may pay the annual fee on its own.

    Allowed inside the standalone payment window, while voting is open, or with an upcoming
    registration in the current year.
    """
    return (
        is_membership_grazing(association_id, context)
        or is_membership_vote_open(association_id, context)
        or has_upcoming_registration_this_year(member, association_id)
    )


def membership_fee_pending_config_name(association_id: int, year: int) -> str:
    """Return the MemberConfig key used to reserve a pending bundled membership fee."""
    return f"membership_fee_pending_{association_id}_{year}"


def set_membership_fee_pending(member_id: int, association_id: int, year: int, registration_id: int) -> bool:
    """Reserve the membership fee for a pending registration invoice.

    Uses get_or_create so that if another registration already holds the reservation,
    this call does not overwrite it. Returns True if this registration owns the reservation.
    """
    config_name = membership_fee_pending_config_name(association_id, year)
    obj, created = MemberConfig.objects.get_or_create(
        member_id=member_id,
        name=config_name,
        deleted=None,
        defaults={"value": str(registration_id)},
    )
    return created or obj.value == str(registration_id)


def is_membership_fee_reserved(association_id: int, member_id: int, year: int) -> bool:
    """Return True if a registration invoice already reserves this year's membership fee for the member."""
    config_name = membership_fee_pending_config_name(association_id, year)
    return MemberConfig.objects.filter(member_id=member_id, name=config_name, deleted__isnull=True).exists()


def is_membership_fee_exempt(registration: Registration | None) -> bool:
    """Return True if the registration ticket tier is exempt from the membership fee."""
    return bool(
        registration and registration.ticket and registration.ticket.tier in TicketTier.membership_fee_exempt_tiers()
    )


def get_membership_fee_for_reg(
    association_id: int,
    member_id: int,
    run: Run,
    registration: Registration | None = None,
) -> int:
    """Return membership fee to bundle with registration, or 0 if not applicable.

    Bundling happens when:
     - membership_fee_separated is False
     - the ticket tier is not exempt from the membership fee (waiting, audience)
     - the event is not in a past year
     - the member has not already paid the membership fee
     - the member has no wire-transfer membership invoice pending staff approval
     - the signup is not gifted (redeem_code)
     - no other registration's invoice already reserves the fee for the same year.
    """
    redeem_code = registration.redeem_code if registration else None
    if (
        "membership" not in get_association_features(association_id)
        or get_association_config(association_id, "membership_fee_separated")
        or redeem_code
        or is_membership_fee_exempt(registration)
    ):
        return 0

    current_year = timezone.localdate().year
    event_year = run.start.year
    if event_year < current_year:
        return 0

    fee = int(get_association_config(association_id, "membership_fee"))
    if not fee:
        return 0

    already_paid = AccountingItemMembership.objects.filter(
        member_id=member_id,
        association_id=association_id,
        year=event_year,
        deleted__isnull=True,
    ).exists()

    pending_wire = PaymentInvoice.objects.filter(
        member_id=member_id,
        association_id=association_id,
        typ=PaymentType.MEMBERSHIP,
        status=PaymentStatus.SUBMITTED,
    ).exists()

    if already_paid or pending_wire:
        return 0

    # If another registration's invoice already includes the fee, don't bundle again
    config_name = membership_fee_pending_config_name(association_id, event_year)
    qs = MemberConfig.objects.filter(member_id=member_id, name=config_name, deleted__isnull=True)
    if registration:
        qs = qs.exclude(value=str(registration.id))
    if qs.exists():
        return 0

    return fee
