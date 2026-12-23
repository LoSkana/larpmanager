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

"""Automatic discounts for association and department members from EasyVerein."""

from __future__ import annotations

from typing import TYPE_CHECKING

from larpmanager.cache.basic import get_run_event_id
from larpmanager.cache.feature import get_association_features, get_event_features
from larpmanager.models.accounting import AccountingItemDiscount, Discount, DiscountType
from larpmanager.models.event import DevelopStatus
from larpmanager.utils.services.easyverein.client import get_easyverein_orgs
from larpmanager.utils.services.easyverein.member import (
    is_easyverein_association_member,
    is_easyverein_department_member,
)

if TYPE_CHECKING:
    from larpmanager.models.registration import Registration

EASYVEREIN_DISCOUNT_TYPES = (DiscountType.EASYVEREIN_MEMBER, DiscountType.EASYVEREIN_DEPARTMENT)


def _are_discounts_enabled(run_id: int, association_id: int) -> bool:
    """Return whether the organization uses EasyVerein and the event of the run the discounts."""
    return "easyverein" in get_association_features(association_id) and "discount" in get_event_features(
        get_run_event_id(run_id)
    )


def _eligible_types(member_id: int, association_id: int) -> set[str]:
    """Return the EasyVerein discount types the member is entitled to."""
    eligible = set()
    if is_easyverein_association_member(member_id, association_id):
        eligible.add(DiscountType.EASYVEREIN_MEMBER)
    if is_easyverein_department_member(member_id, association_id):
        eligible.add(DiscountType.EASYVEREIN_DEPARTMENT)
    return eligible


def _has_free_slot(discount: Discount, run_id: int, registration_id: int | None = None) -> bool:
    """Return whether the discount can still be redeemed on the run (by the registration, if given)."""
    if discount.max_redeem <= 0:
        return True
    used = (
        AccountingItemDiscount.objects.filter(
            disc=discount,
            registration__run_id=run_id,
            registration__cancellation_date__isnull=True,
        )
        .exclude(registration_id=registration_id)
        .count()
    )
    return used < discount.max_redeem


def upcoming_easyverein_discounts(member_id: int, run_id: int, association_id: int) -> list[Discount]:
    """Return the EasyVerein member discounts a new registration of the member to the run will get.

    They are applied when the registration is saved: listed before, the registration
    summary shows the fee the member will actually pay.
    """
    if not _are_discounts_enabled(run_id, association_id):
        return []
    eligible = _eligible_types(member_id, association_id)
    if not eligible:
        return []
    discounts = Discount.objects.filter(runs__id=run_id, typ__in=eligible)
    return [discount for discount in discounts if _has_free_slot(discount, run_id)]


def prepare_easyverein_discounts(run_id: int, association_id: int) -> None:
    """Load what applying the discounts of a run asks to EasyVerein, to call before opening a transaction."""
    if _are_discounts_enabled(run_id, association_id):
        get_easyverein_orgs(association_id)


def apply_easyverein_discounts(registration: Registration, association_id: int) -> bool:
    """Add or remove the EasyVerein member discounts of the registration run, by the member status.

    Gifted registrations get no discount. The registrations of concluded or cancelled runs keep theirs, as their
    fee does not change anymore. While the EasyVerein organization of the association is not
    known, the member status cannot be told and the discounts stay as they are.

    Returns:
        Whether a discount was added or removed.

    """
    if registration.run.development in (DevelopStatus.DONE, DevelopStatus.CANC):
        return False
    if registration.redeem_code or not _are_discounts_enabled(registration.run_id, association_id):
        return False

    discounts = Discount.objects.filter(runs__id=registration.run_id, typ__in=EASYVEREIN_DISCOUNT_TYPES)
    if not discounts or not get_easyverein_orgs(association_id):
        return False

    eligible = _eligible_types(registration.member_id, association_id)
    applied = set(
        AccountingItemDiscount.objects.filter(registration=registration, disc__in=discounts).values_list(
            "disc_id", flat=True
        )
    )
    changed = False
    for discount in discounts:
        if discount.typ in eligible:
            if discount.id not in applied and _has_free_slot(discount, registration.run_id, registration.id):
                AccountingItemDiscount.objects.create(
                    registration=registration,
                    disc=discount,
                    value=discount.initial_deduction,
                    association_id=association_id,
                )
                changed = True
        elif discount.id in applied:
            AccountingItemDiscount.objects.filter(registration=registration, disc=discount).delete()
            changed = True
    return changed
