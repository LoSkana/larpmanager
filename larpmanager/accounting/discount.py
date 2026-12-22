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

"""Discounts of a registration: automatic age discounts, and amounts deducted by the percentage discounts.

Percentage discounts come last: each applies to what is left after all the
discounts given as amount, whatever the order they were added in.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from django.utils import timezone

from larpmanager.accounting.base import get_registration_options_total
from larpmanager.cache.config import get_event_config
from larpmanager.models.accounting import AccountingItemDiscount, Discount, DiscountType
from larpmanager.models.base import auto_set_uuid, update_model_search_field

if TYPE_CHECKING:
    from datetime import date

    from larpmanager.models.event import Run
    from larpmanager.models.member import Member
    from larpmanager.models.registration import Registration

# Discounts applied automatically, never redeemable by code nor added by hand
AUTOMATIC_DISCOUNT_TYPES = (DiscountType.AGE,)


def age_on(birth_date: date, reference_date: date) -> int:
    """Return the age in years on the reference date."""
    return (
        reference_date.year
        - birth_date.year
        - ((reference_date.month, reference_date.day) < (birth_date.month, birth_date.day))
    )


def _has_uses_left(discount: Discount, run: Run, registration: Registration | None) -> bool:
    """Check if an age discount can still be applied on the run, by its maximum number of uses.

    A registration that already has the discount keeps it. When applying it to a registration the
    discount is locked, so concurrent registrations cannot exceed the maximum.
    """
    if discount.max_redeem <= 0:
        return True
    uses = AccountingItemDiscount.objects.filter(
        disc=discount,
        registration__run=run,
        registration__cancellation_date__isnull=True,
        registration__deleted__isnull=True,
    )
    if registration:
        if uses.filter(registration=registration).exists():
            return True
        Discount.objects.select_for_update().get(pk=discount.pk)
    return uses.count() < discount.max_redeem


def matching_age_discount(member: Member, run: Run, registration: Registration | None = None) -> Discount | None:
    """Return the age discount of the run matching the age of the member, the highest if several.

    Without birth date, or without event date, no age discount applies. Discounts that reached their
    maximum number of uses are skipped, unless already applied to the registration.
    """
    if not member.birth_date or not run.start:
        return None
    age = age_on(member.birth_date, run.start)
    discounts = [
        discount
        for discount in Discount.objects.filter(
            event_id=run.event_id, runs__id=run.id, typ=DiscountType.AGE, value__gt=0
        )
        if (discount.min_age is None or age >= discount.min_age)
        and (discount.max_age is None or age <= discount.max_age)
    ]
    discounts.sort(key=lambda discount: (discount.percentage, discount.value), reverse=True)
    return next((discount for discount in discounts if _has_uses_left(discount, run, registration)), None)


def sync_age_discount(registration: Registration, association_id: int) -> None:
    """Add or remove the age discount of a registration, by the age of its member.

    Gifted registrations get no age discount. Items are written without signals: the
    caller is already updating the accounting of the registration.
    """
    discount = None
    if not registration.redeem_code:
        discount = matching_age_discount(registration.member, registration.run, registration)
    current = AccountingItemDiscount.objects.filter(registration=registration, disc__typ=DiscountType.AGE)
    applied_ids = set(current.values_list("disc_id", flat=True))
    if applied_ids == ({discount.id} if discount else set()):
        return

    stale_ids = list(current.exclude(disc=discount).values_list("id", flat=True))
    AccountingItemDiscount.objects.filter(id__in=stale_ids).update(deleted=timezone.now())
    if discount and discount.id not in applied_ids:
        item = AccountingItemDiscount(
            registration=registration, disc=discount, value=discount.initial_deduction, association_id=association_id
        )
        auto_set_uuid(item)
        update_model_search_field(item)
        AccountingItemDiscount.objects.bulk_create([item])


def get_percentage_discounts_base(registration: Registration, event_id: int) -> Decimal:
    """Return the amount the percentage discounts apply to: the ticket, and the options if so configured.

    Options count only if the event applies the percentage discounts to them, and only those of the
    questions that allow percentage discounts (e.g. not a bed that costs the same for everyone).
    """
    base = Decimal(registration.ticket.price or 0) if registration.ticket else Decimal(0)
    if get_event_config(event_id, "discount_percentage_options"):
        base += get_registration_options_total(registration, percentage_discounts=True)
    return base


def update_percentage_discounts(registration: Registration, event_id: int) -> None:
    """Recompute the amounts deducted by the percentage discounts of a registration.

    All together they never deduct more than the amount they apply to.
    """
    items = list(AccountingItemDiscount.objects.filter(registration=registration).select_related("disc").order_by("id"))
    if not any(item.disc.percentage for item in items):
        return

    amount_discounts = sum((item.disc.value for item in items if not item.disc.percentage), Decimal(0))
    base = max(Decimal(0), get_percentage_discounts_base(registration, event_id) - amount_discounts)
    remaining = base
    for item in items:
        if not item.disc.percentage:
            continue
        value = (base * item.disc.value / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        value = min(value, remaining)
        remaining -= value
        if item.value != value:
            # Without signals: the caller is already updating the accounting of the registration
            item.value = value
            update_model_search_field(item)
            AccountingItemDiscount.objects.filter(pk=item.pk).update(value=value, search=item.search)


def update_registration_discounts(
    registration: Registration, event_id: int, association_id: int, event_features: dict
) -> None:
    """Bring the discounts of a registration up to date with its member, ticket and options."""
    if "discount" in event_features and not registration.cancellation_date:
        sync_age_discount(registration, association_id)
    update_percentage_discounts(registration, event_id)
