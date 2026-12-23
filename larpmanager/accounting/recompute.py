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

"""Recompute of the registration accounting: the only entry point to update totals, balances used and dependent caches.

Call recompute_registration instead of saving a registration when none of its fields changed.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from decimal import Decimal
from typing import TYPE_CHECKING

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from larpmanager.accounting.base import is_registration_provisional
from larpmanager.accounting.discount import (
    AUTOMATIC_DISCOUNT_TYPES,
    get_registrations_waiting_discount,
    has_uses_left,
    withdraw_age_discounts,
)
from larpmanager.accounting.registration import get_date_surcharge, update_registration_accounting
from larpmanager.accounting.token_credit import (
    get_regs_paying_incomplete,
    is_balance_payment,
    refresh_balances_on_save,
)
from larpmanager.cache.accounting import clear_registration_accounting_cache
from larpmanager.cache.basic import get_run_event_id
from larpmanager.cache.feature import get_event_features
from larpmanager.cache.links import on_registration_post_save_reset_event_links
from larpmanager.cache.registration_counts import clear_registration_counts_cache
from larpmanager.cache.run import get_event_runs
from larpmanager.cache.widget import reset_widgets
from larpmanager.mail.registration import update_registration_status_bkg
from larpmanager.models.accounting import (
    AccountingItemDiscount,
    AccountingItemPayment,
    AccountingItemTransaction,
    Discount,
)
from larpmanager.models.event import DevelopStatus
from larpmanager.models.form import BaseQuestionType, is_unit_price_allowed
from larpmanager.models.registration import Registration, RegistrationQuestionApplicable
from larpmanager.utils.core.clone_guard import is_clone_active
from larpmanager.utils.core.nav import invalidate_user_nav_entries
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.publication.base import publish_registration
from larpmanager.utils.services.mattermost import queue_registration_mattermost

if TYPE_CHECKING:
    from collections.abc import Iterable

    from larpmanager.models.accounting import (
        AccountingItemExpense,
        AccountingItemOther,
    )
    from larpmanager.models.form import RegistrationOption, RegistrationQuestion
    from larpmanager.models.member import Member
    from larpmanager.models.registration import RegistrationTicket

logger = logging.getLogger(__name__)

RECOMPUTED_FIELDS = ("surcharge", "tot_payed", "tot_iscr", "quota", "alert", "deadline", "payment_date")

# Registrations being recomputed: the payments changed by a recompute must not start it again
_recomputing: ContextVar[frozenset[int]] = ContextVar("recomputing_registrations", default=frozenset())


def recompute_registration(registration: Registration) -> None:
    """Recompute the accounting of a registration, then refresh what depends on it.

    The given instance is only used to identify the registration: the values are read again from the
    database under lock, and persisted without saving the model. Soft deleted registrations only get their
    caches dropped; signup requests awaiting approval are skipped.
    """
    if is_clone_active() or registration.pending or registration.pk in _recomputing.get():
        return

    if not registration.deleted and registration.member_id:
        token = _recomputing.set(_recomputing.get() | {registration.pk})
        try:
            released_discount_ids = _recompute_accounting(registration.pk)
        finally:
            _recomputing.reset(token)
        # Do this outside the transaction so the waiting registrations are not locked together.
        reassign_released_discounts(released_discount_ids)

    _refresh_dependents(registration)


def _recompute_accounting(registration_id: int) -> list[int]:
    """Recalculate accounting and return automatic discounts released by this registration."""
    with transaction.atomic():
        # Lock the registration to prevent concurrent accounting updates
        try:
            registration = Registration.objects.select_for_update().get(pk=registration_id)
        except ObjectDoesNotExist:
            return []

        # Transfer payments from cancelled registrations to this active one
        if not registration.cancellation_date:
            # Find all cancelled registrations for same run and member
            cancelled_registrations = Registration.objects.filter(
                run_id=registration.run_id,
                member_id=registration.member_id,
                cancellation_date__isnull=False,
            )
            cancelled_registration_ids = list(cancelled_registrations.values_list("pk", flat=True))

            # Transfer both payments and transactions from cancelled registrations using bulk update
            if cancelled_registration_ids:
                for accounting_item_type in [AccountingItemPayment, AccountingItemTransaction]:
                    accounting_item_type.objects.filter(registration__id__in=cancelled_registration_ids).update(
                        registration=registration
                    )

        was_provisional = is_registration_provisional(registration)

        registration.surcharge = get_date_surcharge(registration, get_run_event_id(registration.run_id))
        update_registration_accounting(registration)

        # Update the fields without triggering the save signals
        Registration.objects.filter(pk=registration.pk).update(
            **{field_name: getattr(registration, field_name) for field_name in RECOMPUTED_FIELDS}
        )

        # Send confirmation email if registration status changed from provisional to confirmed
        if was_provisional and not is_registration_provisional(registration):
            update_registration_status_bkg(registration.id)

    return getattr(registration, "released_discounts", [])


def _refresh_dependents(registration: Registration) -> None:
    """Refresh the caches and the external services showing data of the registration."""
    clear_registration_accounting_cache(registration.run_id)
    on_registration_post_save_reset_event_links(registration)
    if registration.member_id:
        invalidate_user_nav_entries(registration.member_id)
    clear_registration_counts_cache(registration.run_id)
    # After the other caches, as the widgets are computed from them
    reset_widgets(registration)

    if not registration.deleted:
        publish_registration(registration.id)
        # A payment can confirm the participant, who then joins the channels of the event
        queue_registration_mattermost(registration)

    # Issue, update or cancel the EasyVerein invoice
    # Imported here: the EasyVerein services import the template tags, which import these modules
    from larpmanager.utils.services.easyverein.invoice import queue_registration_invoice  # noqa: PLC0415

    queue_registration_invoice(registration)


def recompute_after_item_saved(
    item: AccountingItemOther | AccountingItemPayment | AccountingItemExpense,
) -> None:
    """Update balances and registrations affected by a saved (or soft deleted) accounting item.

    The balances are refreshed first, so the registrations are recomputed with the right amounts available.
    """
    # Created by a recompute, that already updated both the balance and the registration
    if is_balance_payment(item):
        return

    for member_id in refresh_balances_on_save(item):
        for registration in (
            get_regs_paying_incomplete(item.association_id)
            .filter(member_id=member_id)
            .select_related("run", "run__event", "ticket", "member")
        ):
            recompute_registration(registration)

    if isinstance(item, AccountingItemPayment) and item.registration:
        recompute_registration(item.registration)


def process_accounting_discount_post_save(discount_item: AccountingItemDiscount) -> Registration | None:
    """Recompute the registration of a saved discount item, returning it if found."""
    registration = (
        Registration.objects.filter(pk=discount_item.registration_id)
        .select_related("run", "run__event", "ticket", "member")
        .first()
    )
    if registration:
        recompute_registration(registration)
    return registration


def recompute_member_registrations(member: Member) -> None:
    """Recompute all registrations of a member."""
    for registration in Registration.objects.filter(member=member).select_related(
        "run", "run__event", "ticket", "member"
    ):
        recompute_registration(registration)


def log_registration_ticket_saved(ticket: RegistrationTicket) -> None:
    """Process registration ticket after save."""
    logger.debug("RegistrationTicket saved: %s at %s", ticket, timezone.now())
    check_registration_events(ticket.event_id)


def process_registration_option_post_save(option: RegistrationOption) -> None:
    """Process registration option after save."""
    logger.debug("RegistrationOption saved: %s at %s", option, timezone.now())
    check_registration_events(option.question.event_id)


def _get_percentage_discounts_flag(question: RegistrationQuestion) -> bool:
    """Return whether percentage discounts may reduce the prices of a registration question."""
    return question.applicable == RegistrationQuestionApplicable.REGISTRATION and question.percentage_discounts


def _get_question_charge(question: RegistrationQuestion) -> tuple[Decimal, int]:
    """Return the unit price and maximum quantity a question charges (zero if it charges nothing)."""
    if question.deleted:
        return Decimal(0), 0
    if question.typ != BaseQuestionType.QUANTITY or question.applicable != RegistrationQuestionApplicable.REGISTRATION:
        return Decimal(0), 0
    if not is_unit_price_allowed(question.price, question.max_length):
        return Decimal(0), 0
    return question.price, question.max_length or 0


def store_registration_question_previous_charge(question: RegistrationQuestion) -> None:
    """Remember the question charge and whether percentage discounts reduce it, before save."""
    if not question.pk:
        return
    previous = type(question).all_objects.filter(pk=question.pk).first()
    if previous:
        question._previous_charge = _get_question_charge(previous)  # noqa: SLF001
        question._previous_percentage_discounts = _get_percentage_discounts_flag(previous)  # noqa: SLF001


def process_registration_question_post_save(question: RegistrationQuestion, *, created: bool) -> None:
    """Recompute registrations if the question charge or its percentage discount setting changed.

    A new question has no answers yet, so nothing is recomputed.
    """
    if created:
        return
    previous_charge = getattr(question, "_previous_charge", (Decimal(0), 0))
    percentage_discounts = _get_percentage_discounts_flag(question)
    previous_percentage_discounts = getattr(question, "_previous_percentage_discounts", percentage_discounts)
    if previous_charge != _get_question_charge(question) or previous_percentage_discounts != percentage_discounts:
        check_registration_events(question.event_id)


def _get_discount_terms(discount: Discount) -> tuple:
    """Return the values of a discount that determine who gets it and how much it deducts."""
    return (
        discount.value,
        discount.percentage,
        discount.typ,
        discount.additionals,
        discount.max_redeem,
        discount.deleted,
    )


def store_discount_previous_terms(discount: Discount) -> None:
    """Remember the terms of a discount before save."""
    if not discount.pk:
        return
    previous = Discount.all_objects.filter(pk=discount.pk).first()
    if previous:
        discount._previous_terms = _get_discount_terms(previous)  # noqa: SLF001
        discount._previous_typ = previous.typ  # noqa: SLF001


def process_discount_post_save(discount: Discount, *, created: bool) -> None:
    """Recompute registrations affected by a discount when its terms change."""
    if created or getattr(discount, "_previous_terms", None) == _get_discount_terms(discount):
        return

    affected = Q(
        id__in=AccountingItemDiscount.objects.filter(disc_id=discount.id).values_list("registration_id", flat=True)
    )
    if discount.typ in AUTOMATIC_DISCOUNT_TYPES:
        affected |= Q(run_id__in=discount.runs.values_list("id", flat=True))
    registration_ids = _get_open_registration_ids(affected)

    previous_typ = getattr(discount, "_previous_typ", discount.typ)
    if previous_typ in AUTOMATIC_DISCOUNT_TYPES and discount.typ not in AUTOMATIC_DISCOUNT_TYPES:
        AccountingItemDiscount.objects.filter(disc_id=discount.id, registration_id__in=registration_ids).update(
            deleted=timezone.now()
        )

    check_registration_background(registration_ids)


def check_automatic_discounts_runs(run_ids: Iterable[int], *, discounts: Iterable[int] | None = None) -> None:
    """Recompute registrations of the runs when automatic discounts are involved."""
    automatic = Discount.objects.filter(typ__in=AUTOMATIC_DISCOUNT_TYPES)
    automatic = automatic.filter(runs__in=run_ids) if discounts is None else automatic.filter(id__in=discounts)
    if automatic.exists():
        check_registration_background(_get_open_registration_ids(Q(run_id__in=run_ids)))


def reassign_released_discounts(discount_ids: Iterable[int]) -> None:
    """Give released uses of limited automatic discounts to registrations waiting for them."""
    if not discount_ids:
        return
    discounts = Discount.objects.filter(
        id__in=discount_ids, typ__in=AUTOMATIC_DISCOUNT_TYPES, max_redeem__gt=0, value__gt=0
    )
    for discount in discounts:
        if "discount" not in get_event_features(discount.event_id):
            continue
        for run in discount.runs.exclude(development__in=[DevelopStatus.CANC, DevelopStatus.DONE]):
            for registration_id in get_registrations_waiting_discount(discount, run):
                if not has_uses_left(discount, run):
                    break
                trigger_registration_accounting(registration_id)


def process_registration_deleted_discounts(registration: Registration) -> None:
    """Withdraw automatic discounts of a deleted registration and reassign their uses."""
    reassign_released_discounts(withdraw_age_discounts(registration))


def check_automatic_discounts_member(member_id: int) -> None:
    """Recompute registrations of a member on runs with automatic discounts."""
    run_ids = Discount.objects.filter(typ__in=AUTOMATIC_DISCOUNT_TYPES).values("runs")
    check_registration_background(_get_open_registration_ids(Q(member_id=member_id, run_id__in=run_ids)))


def _get_open_registration_ids(condition: Q) -> list[int]:
    """Return matching active registrations on runs that have not concluded."""
    return list(
        Registration.objects.filter(condition, cancellation_date__isnull=True)
        .exclude(run__development__in=[DevelopStatus.CANC, DevelopStatus.DONE])
        .order_by("id")
        .values_list("id", flat=True)
    )


def check_registration_events(event_id: int) -> None:
    """Trigger background accounting updates for all registrations in an event."""
    registration_ids = [
        str(registration_id)
        for run in get_event_runs(event_id)
        for registration_id in run.registrations.values_list("id", flat=True)
    ]
    check_registration_background(",".join(registration_ids))


# The name is fixed, as it identifies the tasks already queued in the database
@background_auto(queue="acc", name="larpmanager.accounting.registration.check_registration_background")
def check_registration_background(registration_ids: int | str | Iterable[int]) -> None:
    """Process one or more registration IDs by invoking `trigger_registration_accounting` for each.

    Args:
        registration_ids (Union[int, str, Iterable[int]]):
            - int: a single registration ID
            - str: a comma-separated list of registration IDs
            - Iterable[int]: a collection (e.g. list, tuple) of registration IDs

    Behavior:
        - If an int is provided, calls `trigger_registration_accounting` once.
        - If a string is provided, splits it by commas and processes each ID.
        - If an iterable is provided, iterates through and processes each ID.

    """
    if not registration_ids:
        return

    # Single integer case
    if isinstance(registration_ids, int):
        trigger_registration_accounting(registration_ids)
        return

    # Comma-separated string case
    if isinstance(registration_ids, str):
        for registration_id in registration_ids.split(","):
            trigger_registration_accounting(int(registration_id.strip()))
        return

    # Iterable of IDs case
    for registration_id in registration_ids:
        trigger_registration_accounting(registration_id)


def trigger_registration_accounting(registration_id: int | None) -> None:
    """Recompute a single registration in background task."""
    if not registration_id:
        return
    try:
        registration = Registration.objects.get(pk=registration_id)
    except ObjectDoesNotExist:
        return
    recompute_registration(registration)
