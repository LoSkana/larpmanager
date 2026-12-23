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

"""Registration accounting utilities for ticket pricing and payment calculation."""

from __future__ import annotations

import logging
import math
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from django.conf import settings as conf_settings
from django.contrib.postgres.aggregates import ArrayAgg
from django.db import models, transaction
from django.utils import timezone

from larpmanager.accounting.base import (
    get_registration_extras,
    get_registration_gross_fee,
    get_registration_options_total,
    round_to_nearest_cent,
)
from larpmanager.accounting.discount import (
    update_registration_discounts,
)
from larpmanager.accounting.token_credit import handle_tokes_credits
from larpmanager.cache.basic import get_run_association_id, get_run_basic_cache, get_run_event_id
from larpmanager.cache.config import get_event_config
from larpmanager.cache.feature import get_event_features
from larpmanager.cache.links import reset_event_links
from larpmanager.models.accounting import (
    AccountingItemDiscount,
    AccountingItemOther,
    AccountingItemPayment,
    AccountingItemTransaction,
    OtherChoices,
    PaymentChoices,
)
from larpmanager.models.casting import AssignmentTrait
from larpmanager.models.event import DevelopStatus, Run
from larpmanager.models.member import MembershipStatus, get_user_membership
from larpmanager.models.registration import (
    Registration,
    RegistrationCharacterRel,
    RegistrationInstallment,
    RegistrationSurcharge,
    TicketTier,
)
from larpmanager.utils.core.common import get_time_diff, get_time_diff_today

if TYPE_CHECKING:
    from datetime import date

    from django.db.models import QuerySet


logger = logging.getLogger(__name__)


def get_registration_iscr(registration: Registration) -> int:
    """Calculate total registration signup fee including discounts.

    Computes the total registration fee by summing base ticket price, additional
    tickets, pay-what-you-want amounts, registration choices, and surcharges,
    then applying any applicable discounts (except for gifted registrations).

    Args:
        registration: Registration instance to calculate fee for. Must have attributes:
            ticket, additionals, pay_what, member_id, run_id, redeem_code, surcharge

    Returns:
        int: Total signup fee after applying discounts and surcharges, minimum 0

    Side effects:
        Sets registration.options_total with the price of the chosen options
    """
    registration.options_total = get_registration_options_total(registration)
    total_registration_fee = get_registration_gross_fee(registration, registration.options_total)

    # Apply discounts only for non-gifted registrations
    if not registration.redeem_code:
        discount_items = AccountingItemDiscount.objects.filter(registration_id=registration.id)
        for discount_item in discount_items.select_related("disc"):
            total_registration_fee -= discount_item.deducted

    # Ensure fee is never negative
    return max(0, total_registration_fee)


def get_registration_payments(
    registration: Registration, accounting_payments: QuerySet[AccountingItemPayment] | None = None
) -> int:
    """Calculate total payments made for a registration.

    Args:
        registration: Registration instance
        accounting_payments: Optional queryset of payments, will query if None

    Returns:
        int: Total amount paid

    Side effects:
        Sets registration.payments dictionary with payment breakdown

    """
    if accounting_payments is None:
        accounting_payments = AccountingItemPayment.objects.filter(
            registration=registration,
        )

    total_paid = 0
    registration.payments = {}

    for accounting_item_payment in accounting_payments:
        if accounting_item_payment.pay not in registration.payments:
            registration.payments[accounting_item_payment.pay] = 0
        registration.payments[accounting_item_payment.pay] += accounting_item_payment.value
        total_paid += accounting_item_payment.value

    return total_paid


def get_registration_transactions(registration: Registration) -> Decimal:
    """Calculate total transaction fees for a registration."""
    total_transaction_fees = 0

    accounting_transactions = AccountingItemTransaction.objects.filter(registration=registration, user_burden=True)

    for accounting_item_transaction in accounting_transactions:
        total_transaction_fees += accounting_item_transaction.value

    return total_transaction_fees


def get_accounting_refund(registration: Registration) -> None:
    """Get refund information for a registration.

    Args:
        registration: Registration instance to get refunds for

    Side effects:
        Sets registration.refunds dictionary with refund amounts by type

    """
    registration.refunds = {}

    if not hasattr(registration, "accounting_refunds"):
        registration.accounting_refunds = AccountingItemOther.objects.filter(
            run_id=registration.run_id,
            member_id=registration.member_id,
            cancellation=True,
        )

    if not registration.accounting_refunds:
        return

    for accounting_item_other in registration.accounting_refunds:
        if accounting_item_other.oth not in registration.refunds:
            registration.refunds[accounting_item_other.oth] = 0
        registration.refunds[accounting_item_other.oth] += accounting_item_other.value


def _calculate_quota_deadline(registration: Registration, quota_count: int, association_id: int) -> int:
    """Calculate deadline for a specific quota installment."""
    if quota_count == 1:
        return get_payment_deadline(registration, 8, association_id)
    days_left = registration.tot_days * 1.0 * (registration.quotas - (quota_count - 1)) / registration.quotas
    return math.floor(registration.days_event - days_left)


def _calculate_quota_amount(registration: Registration, quota_share_ratio: Decimal, *, is_last_quota: bool) -> float:
    """Calculate the amount due for a quota installment."""
    if is_last_quota:
        return registration.tot_iscr - registration.tot_payed
    quota_amount = registration.tot_iscr * quota_share_ratio - registration.tot_payed
    return math.floor(quota_amount)


def _should_skip_quota(deadline: int, alert: int, quota_amount: float) -> bool:
    """Determine if a quota should be skipped."""
    return deadline >= alert or quota_amount <= 0 or not deadline or deadline < 0


def quota_check(registration: Registration, start: date, alert: int, association_id: int) -> None:
    """Check payment quotas and deadlines for a registration.

    Calculates payment quotas based on event start date and registration timing.
    Sets quota amount and deadline for next payment.

    Args:
        registration: Registration instance to check quotas for
        start: Event start date
        alert: Alert threshold in days
        association_id: Association ID for payment deadline calculation

    Side effects:
        Sets registration.quota, registration.deadline, and registration.qsr attributes

    """
    if not start or registration.quotas == 0:
        if registration.quotas == 0:
            logger.error("Registration %s has zero quotas", registration.pk)
        return

    registration.days_event = get_time_diff_today(start)
    registration.tot_days = get_time_diff(start, timezone.localtime(registration.created).date())

    quota_share = Decimal(1.0 / registration.quotas)
    quota_share_ratio = Decimal(0)
    accumulated_overdue_ratio = Decimal(0)

    first_valid_deadline = None
    oldest_overdue_deadline = None
    has_distant_quotas = False

    for quota_count in range(1, registration.quotas + 1):
        quota_share_ratio += quota_share
        deadline = _calculate_quota_deadline(registration, quota_count, association_id)

        # Quota is too far in the future
        if deadline >= alert:
            has_distant_quotas = True
            continue

        is_last_quota = quota_count == registration.quotas
        current_quota_amount = _calculate_quota_amount(registration, quota_share_ratio, is_last_quota=is_last_quota)

        if current_quota_amount <= 0:
            continue

        # Handle Overdue Quotas
        if deadline < 0:
            accumulated_overdue_ratio = quota_share_ratio
            if oldest_overdue_deadline is None or deadline < oldest_overdue_deadline:
                oldest_overdue_deadline = deadline
            continue

        # Found first valid future deadline
        if first_valid_deadline is None:
            registration.qsr = quota_share_ratio
            registration.quota = current_quota_amount
            registration.deadline = deadline
            return

    _quota_fallback(
        accumulated_overdue_ratio,
        registration,
        has_distant_quotas=has_distant_quotas,
        overdue_deadline=oldest_overdue_deadline,
    )


def get_quota_schedule(registration: Registration, association_id: int) -> list[dict]:
    """Return the dynamic quotas of the registration.

    Each entry holds the amount of the quota, its due date and whether the payments
    received so far already cover it. Amounts and deadlines follow the same rules as quota_check.

    Args:
        registration: Registration instance
        association_id: Association ID used for payment deadline calculation

    Returns:
        list[dict]: Quotas with keys amount, date and paid, empty if there is a single quota

    """
    schedule = []
    start = registration.run.start
    if not start or registration.quotas <= 1:
        return schedule

    registration.days_event = get_time_diff_today(start)
    registration.tot_days = get_time_diff(start, timezone.localtime(registration.created).date())

    quota_share = Decimal(1.0 / registration.quotas)
    quota_share_ratio = Decimal(0)
    previous_cumulative = 0
    today = timezone.localdate()

    for quota_count in range(1, registration.quotas + 1):
        quota_share_ratio += quota_share
        if quota_count == registration.quotas:
            cumulative_amount = registration.tot_iscr
        else:
            cumulative_amount = math.floor(registration.tot_iscr * quota_share_ratio)

        deadline_days = _calculate_quota_deadline(registration, quota_count, association_id)
        schedule.append(
            {
                "amount": cumulative_amount - previous_cumulative,
                "date": today + timedelta(days=deadline_days),
                "paid": cumulative_amount <= registration.tot_payed,
            }
        )
        previous_cumulative = cumulative_amount

    return schedule


def _quota_fallback(
    accumulated_overdue_ratio: Decimal,
    registration: Registration,
    *,
    has_distant_quotas: bool,
    overdue_deadline: int = 0,
) -> None:
    """Handle fallback logic preserving negative deadlines for overdue payments."""
    if has_distant_quotas:
        if accumulated_overdue_ratio > 0:
            registration.qsr = accumulated_overdue_ratio
            registration.quota = _calculate_quota_amount(registration, accumulated_overdue_ratio, is_last_quota=False)
            # Preserve the negative deadline indicating days late
            registration.deadline = overdue_deadline
        else:
            registration.quota = 0
            registration.deadline = 0

    elif registration.tot_iscr > registration.tot_payed:
        # Total debt remaining with no future valid deadlines
        registration.quota = registration.tot_iscr - registration.tot_payed
        registration.deadline = overdue_deadline


def _is_installment_applicable(installment_tickets: list, registration_ticket_id: int) -> bool:
    """Check if an installment applies to the registration's ticket type."""
    applicable_ticket_ids = [ticket_id for ticket_id in installment_tickets if ticket_id is not None]
    return not applicable_ticket_ids or registration_ticket_id in applicable_ticket_ids


def _calculate_installment_cumulative(installment_amount: float, current_cumulative: float, total: float) -> float:
    """Calculate cumulative amount due up to this installment."""
    if installment_amount:
        return min(current_cumulative + installment_amount, total)
    return total


def _get_installment_extras(registration: Registration, event_id: int, context: dict | None) -> Decimal:
    """Return the extras to add to the first fixed installment, if the event charges them early."""
    # Read without cache, as registration accounting also runs in background tasks
    if not get_event_config(event_id, "payment_extras_first_installment", context=context, bypass_cache=True):
        return Decimal(0)
    return get_registration_extras(registration)


def _add_installment_extras(installment_amount: int, pending_extras: Decimal) -> tuple[Decimal | int, Decimal]:
    """Add the pending extras to an installment with a fixed amount.

    Returns:
        The installment amount to use and the extras still pending.

    """
    if not installment_amount:
        return installment_amount, pending_extras
    return installment_amount + pending_extras, Decimal(0)


def _set_installment_fallback(
    registration: Registration,
    cumulative_amount: float,
    *,
    deferrable_extras: Decimal,
    has_distant_installments: bool,
    overdue_deadline: int | None = None,
) -> None:
    """Set fallback quota when no installments were processed.

    Args:
        registration: Registration instance
        cumulative_amount: Cumulative amount from installments
        deferrable_extras: Extras that can wait for a distant installment
        has_distant_installments: Whether installments exist but are beyond alert threshold
        overdue_deadline: Most overdue (most negative) deadline seen, if any

    """
    if has_distant_installments:
        if cumulative_amount - deferrable_extras > registration.tot_payed:
            # Overdue installments exist despite distant future ones: immediate payment
            registration.quota = cumulative_amount - registration.tot_payed
            registration.deadline = overdue_deadline if overdue_deadline is not None else 0
        else:
            # All installments are beyond alert threshold, or only extras are missing: player is OK for now
            registration.quota = 0
            registration.deadline = 0

    elif not cumulative_amount:
        # No installments configured at all: use registration date as deadline
        registration.deadline = get_time_diff_today(registration.created)
        registration.quota = registration.tot_iscr - registration.tot_payed

    elif registration.tot_iscr > registration.tot_payed and registration.quota == 0:
        # Outstanding debt but no valid installment deadline found: immediate payment
        registration.quota = registration.tot_iscr - registration.tot_payed
        registration.deadline = overdue_deadline if overdue_deadline is not None else 0


def installment_check(registration: Registration, alert: int, association_id: int, context: dict | None = None) -> None:
    """Check installment payment schedule for a registration.

    Processes configured installments for the event and determines
    next payment amount and deadline based on the installment schedule.
    If the event config "payment_extras_first_installment" is enabled, the voluntary
    donation and the chosen options are added to the first installment with a fixed amount.
    If the fixed amounts already due are paid, the missing extras wait for the next installment.

    Args:
        registration: Registration instance to check installments for
        alert: Alert threshold in days for deadline filtering
        association_id: Association ID used for payment deadline calculation
        context: Context dictionary used to share the event configs already loaded

    Side Effects:
        Sets registration.quota and registration.deadline

    """
    if not registration.ticket:
        return

    cumulative_amount = 0
    has_distant_installments = False
    most_overdue_deadline = None
    event_id = get_run_event_id(registration.run_id)
    installments_query = _get_event_installments(event_id)
    is_first_deadline = True
    extras = _get_installment_extras(registration, event_id, context)
    pending_extras = extras
    is_all_outstanding_due = False

    for installment in installments_query:
        if not _is_installment_applicable(installment.tickets_map, registration.ticket_id):
            continue

        deadline_days = _get_deadline_installment(association_id, installment, registration)
        if deadline_days and deadline_days >= alert:
            has_distant_installments = True
            continue

        installment_amount, pending_extras = _add_installment_extras(installment.amount, pending_extras)
        is_all_outstanding_due = is_all_outstanding_due or not installment.amount

        cumulative_amount = _calculate_installment_cumulative(
            installment_amount, cumulative_amount, registration.tot_iscr
        )

        # Skip installments with invalid deadline
        if not deadline_days:
            continue

        # Track the most overdue deadline if negative
        if deadline_days < 0:
            if most_overdue_deadline is None or deadline_days < most_overdue_deadline:
                most_overdue_deadline = deadline_days
            continue

        registration.quota = max(cumulative_amount - registration.tot_payed, 0)

        logger.debug("Registration %s installment quota calculated: %s", registration.id, registration.quota)

        if registration.quota <= 0:
            continue

        if is_first_deadline:
            registration.deadline = deadline_days
            return

    _set_installment_fallback(
        registration,
        cumulative_amount,
        deferrable_extras=Decimal(0) if is_all_outstanding_due else extras,
        has_distant_installments=has_distant_installments,
        overdue_deadline=most_overdue_deadline,
    )


def _get_event_installments(event_id: int) -> QuerySet[RegistrationInstallment]:
    """Return the event installments in order, annotated with the ids of their tickets."""
    installments_query = RegistrationInstallment.objects.filter(event_id=event_id)
    return installments_query.annotate(tickets_map=ArrayAgg("tickets__id")).order_by("order")


def get_installment_schedule(
    registration: Registration, association_id: int, context: dict | None = None
) -> list[dict]:
    """Return the fixed installments that apply to the registration ticket.

    Each entry holds the amount of the installment, its due date (None if it has no deadline)
    and whether the payments received so far already cover it. Installments past the
    registration total are left out.

    Args:
        registration: Registration instance
        association_id: Association ID used for payment deadline calculation
        context: Context dictionary used to share the event configs already loaded

    Returns:
        list[dict]: Installments with keys amount, date and paid

    """
    schedule = []
    if not registration.ticket_id:
        return schedule

    event_id = get_run_event_id(registration.run_id)
    pending_extras = _get_installment_extras(registration, event_id, context)
    cumulative_amount = 0
    today = timezone.localdate()

    for installment in _get_event_installments(event_id):
        if cumulative_amount >= registration.tot_iscr:
            break
        if not _is_installment_applicable(installment.tickets_map, registration.ticket_id):
            continue

        installment_amount, pending_extras = _add_installment_extras(installment.amount, pending_extras)
        new_cumulative = _calculate_installment_cumulative(installment_amount, cumulative_amount, registration.tot_iscr)

        deadline_days = _get_deadline_installment(association_id, installment, registration)
        schedule.append(
            {
                "amount": new_cumulative - cumulative_amount,
                "date": today + timedelta(days=deadline_days) if deadline_days is not None else None,
                "paid": new_cumulative <= registration.tot_payed,
            }
        )
        cumulative_amount = new_cumulative

    return schedule


def _get_deadline_installment(
    association_id: int, installment: RegistrationInstallment, registration: Registration
) -> int | None:
    """Calculate deadline for a specific installment."""
    if installment.days_deadline:
        deadline = get_payment_deadline(registration, installment.days_deadline, association_id)
    elif installment.date_deadline:
        deadline = get_time_diff_today(installment.date_deadline)
    else:
        deadline = None
    return deadline


def get_payment_deadline(registration: Registration, days_to_add: int, association_id: int) -> int:
    """Calculate payment deadline based on registration and membership dates."""
    days_since_registration = get_time_diff_today(registration.created)
    if not hasattr(registration, "membership"):
        registration.membership = get_user_membership(registration.member, association_id)
    if registration.membership.date:
        days_since_registration = max(days_since_registration, get_time_diff_today(registration.membership.date))
    return days_since_registration + days_to_add


def registration_payments_status(registration: Registration) -> None:
    """Determine registration payment status and balance.

    Args:
        registration: Registration instance to check status for

    Returns:
        tuple: (is_paid, balance) where is_paid is boolean and balance is amount owed

    """
    registration.payment_status = ""
    remaining_balance = registration.tot_iscr - registration.tot_payed
    if (
        registration.tot_iscr <= 0
        or -conf_settings.MAX_ROUNDING_TOLERANCE < remaining_balance <= conf_settings.MAX_ROUNDING_TOLERANCE
    ):
        registration.payment_status = "c"
    elif registration.tot_iscr > 0:
        if registration.tot_payed == 0:
            registration.payment_status = "n"
        elif registration.tot_payed < registration.tot_iscr:
            registration.payment_status = "p"
        else:
            registration.payment_status = "t"


def get_cancel_run_summary(run: Run) -> dict[str, Decimal | int]:
    """Return the active registrations count and the payment totals by type that cancelling the run would affect.

    The money paid in EasyVerein is told apart, as it is paid back there.
    """
    # Imported here: the EasyVerein services import the template tags, which import these modules
    from larpmanager.utils.services.easyverein.invoice import get_easyverein_booked  # noqa: PLC0415

    registrations = Registration.objects.filter(run=run, cancellation_date__isnull=True)
    easyverein = sum(get_easyverein_booked(registrations, get_run_association_id(run.id)).values(), Decimal(0))
    totals = dict(
        AccountingItemPayment.objects.filter(registration__run=run, registration__cancellation_date__isnull=True)
        .values("pay")
        .annotate(total=models.Sum("value"))
        .values_list("pay", "total")
    )
    return {
        "registrations": registrations.count(),
        "money": max(Decimal(0), totals.get(PaymentChoices.MONEY, Decimal(0)) - easyverein),
        "easyverein": easyverein,
        "tokens": totals.get(PaymentChoices.TOKEN, Decimal(0)),
        "credits": totals.get(PaymentChoices.CREDIT, Decimal(0)),
    }


def cancel_run(run: Run) -> int:
    """Cancel all active registrations of a cancelled run and refund them.

    Tokens and credits spent are returned to the members' balances. Money paid is
    refunded as credits if the credits feature is enabled, otherwise the registration
    is left not refunded for the organizer to handle. Money paid in EasyVerein is paid
    back there, with the expense invoice of the cancellation.

    Args:
        run: Run to cancel registrations for, must be in cancelled status

    Returns:
        Number of registrations cancelled

    """
    # Imported here: the EasyVerein services import the template tags, which import these modules
    from larpmanager.utils.services.easyverein.invoice import get_easyverein_booked  # noqa: PLC0415

    if run.development != DevelopStatus.CANC:
        return 0

    run_cache = get_run_basic_cache(run.id)
    association_id = run_cache["association_id"]
    credits_enabled = "credits" in get_event_features(run_cache["event_id"])

    with transaction.atomic():
        registrations = list(Registration.objects.select_for_update().filter(run=run, cancellation_date__isnull=True))
        easyverein_booked = get_easyverein_booked(registrations, association_id)
        for registration in registrations:
            cancel_reg(registration)

            payments = AccountingItemPayment.objects.select_for_update().filter(registration=registration)

            # Return spent tokens and credits to the member balance
            for payment in payments.filter(pay__in=[PaymentChoices.TOKEN, PaymentChoices.CREDIT]):
                payment.delete()

            if registration.refunded:
                continue

            money_paid = payments.filter(pay=PaymentChoices.MONEY).aggregate(total=models.Sum("value"))["total"] or 0
            money_paid -= easyverein_booked.get(registration.id, 0)
            if money_paid > 0:
                if not credits_enabled:
                    continue
                AccountingItemOther.objects.get_or_create(
                    oth=OtherChoices.CREDIT,
                    run=run,
                    descr="Refund",
                    member_id=registration.member_id,
                    association_id=association_id,
                    value=money_paid,
                    cancellation=True,
                    defaults={},
                )

            Registration.objects.filter(pk=registration.pk).update(refunded=True)

    return len(registrations)


@transaction.atomic
def cancel_reg(registration: Registration) -> None:
    """Cancel a specific registration and clean up related data.

    All in one transaction: what waits for its commit (e.g. the EasyVerein mails) sees the registration cancelled.

    Args:
        registration: Registration instance to cancel

    Side effects:
        Sets cancellation date, deletes characters, traits, discounts,
        bonus items, and resets event links. The automatic discounts it had
        go to the oldest registrations waiting for them

    """
    applied_discounts = AccountingItemDiscount.objects.filter(registration_id=registration.id)
    applied_discount_ids = list(applied_discounts.values_list("disc_id", flat=True))

    registration.cancellation_date = timezone.now()
    registration.save()

    # delete characters related
    RegistrationCharacterRel.objects.filter(registration=registration).delete()

    # delete trait assignments
    AssignmentTrait.objects.filter(run_id=registration.run_id, member_id=registration.member_id).delete()

    # delete discounts
    AccountingItemDiscount.objects.filter(registration_id=registration.id).delete()
    # Imported here: the recompute imports this module
    from larpmanager.accounting.recompute import reassign_released_discounts  # noqa: PLC0415

    reassign_released_discounts(applied_discount_ids)

    # delete bonus credits / tokens
    AccountingItemOther.objects.filter(ref_addit=registration.id).delete()

    # Reset event links
    reset_event_links(registration.member_id, get_run_association_id(registration.run_id))


def process_registration_pre_save(registration: Registration) -> None:
    """Process registration before saving."""
    if registration.deleted:
        return
    run_cache = get_run_basic_cache(registration.run_id)
    registration.surcharge = get_date_surcharge(registration, run_cache["event_id"])
    registration.member.join(run_cache["association_id"])


def get_date_surcharge(registration: Registration | None, event_id: int) -> int:
    """Calculate date-based surcharge for a registration.

    Args:
        registration: Registration instance (None for current date)
        event_id: id of the Event to get surcharges for

    Returns:
        int: Total surcharge amount based on registration date

    """
    if registration and registration.ticket:
        ticket_tier = registration.ticket.tier
        if ticket_tier in (TicketTier.WAITING, TicketTier.STAFF, TicketTier.NPC):
            return 0

    reference_date = timezone.localdate()
    if registration and registration.created:
        reference_date = timezone.localtime(registration.created).date()

    applicable_surcharges = RegistrationSurcharge.objects.filter(event_id=event_id, date__lt=reference_date)
    if not applicable_surcharges:
        return 0

    total_surcharge = 0
    for surcharge in applicable_surcharges:
        total_surcharge += surcharge.amount

    return total_surcharge


def _should_skip_accounting(registration: Registration) -> bool:
    """Check if accounting should be skipped for this registration."""
    return registration.run.development in [DevelopStatus.CANC, DevelopStatus.DONE]


def _get_registration_paid(registration: Registration) -> Decimal:
    """Return the amount paid for a registration, without the transaction fees and rounded to the nearest cent."""
    paid = get_registration_payments(registration) - get_registration_transactions(registration)
    return Decimal(round_to_nearest_cent(paid))


def _update_easyverein_paid(registration: Registration) -> None:
    """Update the amount paid of a registration whose fee is final with the payments booked from EasyVerein."""
    # Imported here: the EasyVerein services import the template tags, which import these modules
    from larpmanager.utils.services.easyverein.invoice import has_easyverein_payments  # noqa: PLC0415

    if not has_easyverein_payments(registration):
        return
    registration.tot_payed = _get_registration_paid(registration)
    remaining_balance = registration.tot_iscr - registration.tot_payed
    if _is_payment_complete(registration, remaining_balance, conf_settings.MAX_ROUNDING_TOLERANCE):
        registration.quota = 0
        registration.deadline = 0
        registration.alert = False


def _is_payment_complete(registration: Registration, remaining_balance: Decimal, tolerance: float = 0.05) -> bool:
    """Check if payment is complete within rounding tolerance."""
    if -tolerance < remaining_balance <= tolerance:
        if not registration.payment_date:
            registration.payment_date = timezone.now()
        return True
    return False


def _check_membership_requirements(registration: Registration, event_features: dict, association_id: int) -> bool:
    """Check membership requirements for registration."""
    if "membership" in event_features and "laog" not in event_features:
        if not hasattr(registration, "membership"):
            registration.membership = get_user_membership(registration.member, association_id)
        if registration.membership.status != MembershipStatus.ACCEPTED:
            return False
    return True


def update_registration_accounting(registration: Registration) -> None:
    """Update comprehensive accounting information for a registration.

    Calculates total signup fee, payments received, outstanding balance,
    payment quotas, and deadlines based on event configuration.

    Args:
        registration (Registration): Registration instance to update accounting for

    Returns:
        None

    Side Effects:
        Updates the following registration attributes:
        - registration.tot_iscr: Total inscription amount
        - registration.tot_payed: Total amount paid
        - registration.quota: Payment quota amount
        - registration.deadline: Payment deadline
        - registration.alert: Alert flag for upcoming deadlines
        - registration.payment_date: Date when payment was completed (if applicable)

    """
    # Skip processing for cancelled or completed runs: the fee is final, but EasyVerein may still book payments
    if _should_skip_accounting(registration):
        _update_easyverein_paid(registration)
        return

    # Extract basic event information
    event_start_date = registration.run.start
    run_cache = get_run_basic_cache(registration.run_id)
    event_features = get_event_features(run_cache["event_id"])
    association_id = run_cache["association_id"]

    # Bring discounts up to date before computing the fee they reduce
    update_registration_discounts(registration, run_cache["event_id"], association_id, event_features)

    # Calculate total inscription fee and payments
    registration.tot_iscr = get_registration_iscr(registration)
    registration.tot_payed = _get_registration_paid(registration)

    # Initialize payment tracking fields
    registration.quota = 0
    registration.deadline = 0
    registration.alert = False

    # Check if payment is complete (within rounding tolerance)
    remaining_balance = registration.tot_iscr - registration.tot_payed
    if _is_payment_complete(registration, remaining_balance, conf_settings.MAX_ROUNDING_TOLERANCE):
        return

    # Skip further processing if registration is cancelled
    if registration.cancellation_date:
        return

    # Handle membership requirements for non-LAOG events
    if not _check_membership_requirements(registration, event_features, association_id):
        return

    # Process tokens and credits
    handle_tokes_credits(association_id, event_features, registration, remaining_balance)

    # Check again, as the balances used or returned can settle the payment
    remaining_balance = registration.tot_iscr - registration.tot_payed
    if _is_payment_complete(registration, remaining_balance, conf_settings.MAX_ROUNDING_TOLERANCE):
        return

    # Get payment alert threshold from event configuration
    config_context: dict = {}
    alert_days_threshold = int(
        get_event_config(run_cache["event_id"], "payment_alert", context=config_context, bypass_cache=True)
    )

    # Calculate payment schedule based on feature flags
    if "reg_installments" in event_features:
        installment_check(registration, alert_days_threshold, association_id, config_context)
    else:
        quota_check(registration, event_start_date, alert_days_threshold, association_id)

    # Skip alert setting if quota is negligible
    if registration.quota <= conf_settings.MAX_ROUNDING_TOLERANCE:
        return

    # Set alert flag based on deadline proximity
    registration.alert = registration.deadline < alert_days_threshold
