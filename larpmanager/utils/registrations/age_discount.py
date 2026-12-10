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

"""Age discounts: by the age of the participant on the first day of the event, as amount or percentage.

Percentage discounts come last: they apply to what is left after all the
discounts given as amount, never with an amount deducted in between.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from larpmanager.accounting.base import get_registration_options_total
from larpmanager.cache.config import get_event_config
from larpmanager.models.accounting import AccountingItemDiscount, Discount, DiscountType

if TYPE_CHECKING:
    from datetime import date

    from larpmanager.models.event import Run
    from larpmanager.models.member import Member
    from larpmanager.models.registration import Registration

# Discounts applied automatically, never redeemable by code
AUTOMATIC_DISCOUNT_TYPES = (DiscountType.AGE,)


def age_on(birth_date: date, reference_date: date) -> int:
    """Return the age in years on the reference date."""
    return (
        reference_date.year
        - birth_date.year
        - ((reference_date.month, reference_date.day) < (birth_date.month, birth_date.day))
    )


def matching_age_discount(member: Member, run: Run) -> Discount | None:
    """Return the age discount of the run matching the age of the member, the highest if several.

    Without birth date, or without event date, no age discount applies.
    """
    if not member.birth_date or not run.start:
        return None
    age = age_on(member.birth_date, run.start)
    discounts = [
        discount
        for discount in Discount.objects.filter(runs__id=run.id, typ=DiscountType.AGE, value__gt=0)
        if (discount.min_age is None or age >= discount.min_age)
        and (discount.max_age is None or age <= discount.max_age)
    ]
    return max(discounts, key=lambda discount: (discount.percentage, discount.value), default=None)


def age_discount_base(registration: Registration, event_id: int) -> Decimal:
    """Return the amount the age discount applies to: the ticket, and the options if so configured.

    Options count only if the event applies the age discounts to the options, and only those of the
    questions that allow percentage discounts (e.g. not a bed that costs the same for everyone).
    """
    base = Decimal(str(registration.ticket.price)) if registration.ticket and registration.ticket.price else Decimal(0)
    if get_event_config(event_id, "discount_age_options"):
        base += Decimal(str(get_registration_options_total(registration, percentage_discounts=True)))
    return base


def apply_age_discount(registration: Registration, association_id: int) -> None:
    """Add, update or remove the age discount of a registration, computed after the other discounts.

    The discount applies to the ticket (and options, if so configured) minus the
    discounts given as amount; gifted registrations get no discount.
    """
    current = AccountingItemDiscount.objects.filter(registration=registration, disc__typ=DiscountType.AGE)
    discount = None if registration.redeem_code else matching_age_discount(registration.member, registration.run)
    if discount is None:
        current.delete()
        return

    # Percentages come last: only the discounts given as amount are deducted before
    amount_discounts = sum(
        (
            Decimal(str(item.deducted))
            for item in AccountingItemDiscount.objects.filter(registration=registration)
            .exclude(disc__typ=DiscountType.AGE)
            .select_related("disc")
        ),
        Decimal(0),
    )
    base = max(Decimal(0), age_discount_base(registration, registration.run.event_id) - amount_discounts)
    if discount.percentage:
        value = (base * discount.value / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        value = min(base, Decimal(str(discount.value)))

    current.exclude(disc=discount).delete()
    item = current.filter(disc=discount).first()
    if item is None:
        AccountingItemDiscount.objects.create(
            registration=registration, disc=discount, value=value, association_id=association_id
        )
    elif item.value != value:
        item.value = value
        item.save()
