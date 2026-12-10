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
from django.utils import timezone

from larpmanager.accounting.base import is_registration_provisional
from larpmanager.accounting.registration import get_date_surcharge, update_registration_accounting
from larpmanager.accounting.token_credit import (
    get_regs_paying_incomplete,
    is_balance_payment,
    refresh_balances_on_save,
)
from larpmanager.cache.accounting import clear_registration_accounting_cache
from larpmanager.cache.basic import get_run_event_id
from larpmanager.cache.links import on_registration_post_save_reset_event_links
from larpmanager.cache.registration_counts import clear_registration_counts_cache
from larpmanager.cache.run import get_event_runs
from larpmanager.cache.widget import reset_widgets
from larpmanager.mail.registration import update_registration_status_bkg
from larpmanager.models.accounting import AccountingItemPayment, AccountingItemTransaction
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
        AccountingItemDiscount,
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
            _recompute_accounting(registration.pk)
        finally:
            _recomputing.reset(token)

    _refresh_dependents(registration)


def _recompute_accounting(registration_id: int) -> None:
    """Recalculate and persist the accounting fields of a registration, using or returning the member balances."""
    with transaction.atomic():
        # Lock the registration to prevent concurrent accounting updates
        try:
            registration = Registration.objects.select_for_update().get(pk=registration_id)
        except ObjectDoesNotExist:
            return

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
    from larpmanager.utils.services.easyverein_invoice import queue_registration_invoice  # noqa: PLC0415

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
    """Remember the unit price and maximum quantity charged by the question before save."""
    if not question.pk:
        return
    previous = type(question).all_objects.filter(pk=question.pk).first()
    if previous:
        question._previous_charge = _get_question_charge(previous)  # noqa: SLF001


def process_registration_question_post_save(question: RegistrationQuestion, *, created: bool) -> None:
    """Recompute the registrations of the event if the unit price or maximum quantity charged changed.

    A new question has no answers yet, so nothing is recomputed.
    """
    if created:
        return
    previous_charge = getattr(question, "_previous_charge", (Decimal(0), 0))
    if previous_charge != _get_question_charge(question):
        check_registration_events(question.event_id)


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
