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

"""Base accounting utilities and payment gateway integration."""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography.fernet import Fernet, InvalidToken
from django.db import models
from django.utils.translation import gettext_lazy as _

from larpmanager.cache.basic import get_run_association_id, get_run_event_id
from larpmanager.cache.config import get_association_config, get_event_config
from larpmanager.cache.feature import get_event_features
from larpmanager.models.accounting import (
    AccountingItemCollection,
    AccountingItemDiscount,
    AccountingItemPayment,
    AccountingItemTransaction,
    Collection,
)
from larpmanager.models.form import (
    BaseQuestionType,
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationQuestionApplicable,
    get_charged_quantity,
    is_unit_price_allowed,
)
from larpmanager.models.utils import get_payment_details_path
from larpmanager.utils.larpmanager.tasks import notify_admins

if TYPE_CHECKING:
    from larpmanager.models.association import Association
    from larpmanager.models.form import RegistrationQuestion
    from larpmanager.models.registration import Registration


def is_registration_provisional(
    instance: Registration,
    event_id: int | None = None,
    features: dict | None = None,
    context: dict | None = None,
) -> bool:
    """Check if a registration is in provisional status.

    A registration is provisional if payment is enabled, has outstanding balance,
    and provisional payments are not disabled for the event.

    Args:
        instance: Registration instance to check
        event_id: Optional event id, will be retrieved from run basic cache if None
        features: Optional event features dict, will query if None
        context: Optional dict for common data

    Returns:
        bool: True if registration is provisional, False otherwise

    """
    # Get event id from registration if not provided
    if not event_id:
        event_id = get_run_event_id(instance.run_id, context=context)

    # Get event features if not provided
    if not features:
        features = get_event_features(event_id)

    # Check if provisional payments are disabled for this event
    if get_event_config(event_id, "payment_no_provisional", context=context):
        return False

    # Check if payment feature is enabled and registration has outstanding balance
    # Registration is provisional if it has a positive total price but zero or negative payment
    return bool("payment" in features and instance.tot_iscr > 0 >= instance.tot_payed)


def get_registration_gross_fee(registration: Registration, options_total: Decimal) -> Decimal:
    """Return the registration fee before discounts: tickets, pay-what-you-want, options and surcharge."""
    gross_fee = options_total + (registration.pay_what or 0) + registration.surcharge
    if registration.ticket:
        gross_fee += registration.ticket.price * (1 + (registration.additionals or 0))
    return gross_fee


def get_registration_options_total(registration: Registration, *, percentage_discounts: bool = False) -> Decimal:
    """Return the total price of the options chosen in the registration form, plus the priced quantities.

    With ``percentage_discounts``, only the questions whose prices the percentage discounts may reduce count.
    """
    totals = get_registrations_options_totals([registration.id], percentage_discounts=percentage_discounts)
    return totals[registration.id]


def get_registrations_options_totals(
    registration_ids: list[int], *, percentage_discounts: bool = False
) -> dict[int, Decimal]:
    """Return the total price of chosen options and priced quantities of each registration, by registration id.

    With ``percentage_discounts``, only the questions whose prices the percentage discounts may reduce count.
    """
    totals = dict.fromkeys(registration_ids, Decimal(0))
    choices = RegistrationChoice.objects.filter(
        registration_id__in=registration_ids,
        question__typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE],
    )
    if percentage_discounts:
        choices = choices.filter(question__percentage_discounts=True)
    for registration_id, total in (
        choices.order_by().values_list("registration_id").annotate(total=models.Sum("option__price"))
    ):
        totals[registration_id] += total or Decimal(0)

    for registration_id, quantities in _get_registrations_quantities(registration_ids).items():
        for question, unit_price, quantity in quantities:
            if question.percentage_discounts or not percentage_discounts:
                totals[registration_id] += unit_price * quantity
    return totals


def get_registration_quantities(registration: Registration) -> list[tuple[RegistrationQuestion, Decimal, int]]:
    """Return (question, unit price, quantity) of the priced quantity questions answered in the registration."""
    return _get_registrations_quantities([registration.id]).get(registration.id, [])


def _get_registrations_quantities(
    registration_ids: list[int],
) -> dict[int, list[tuple[RegistrationQuestion, Decimal, int]]]:
    """Return the (question, unit price, quantity) entries of each registration, by registration id."""
    answers = (
        RegistrationAnswer.objects.filter(registration_id__in=registration_ids, question__typ=BaseQuestionType.QUANTITY)
        .filter(question__applicable=RegistrationQuestionApplicable.REGISTRATION, question__deleted__isnull=True)
        .exclude(question__price=0)
        .select_related("question")
    )
    quantities = {}
    for answer in answers.order_by("question__order"):
        question = answer.question
        if not is_unit_price_allowed(question.price, question.max_length):
            continue
        quantity = get_charged_quantity(answer.text, question.max_length)
        if quantity:
            quantities.setdefault(answer.registration_id, []).append((question, question.price, quantity))
    return quantities


def get_options_percentage_deduction(registration: Registration) -> Decimal:
    """Return the part of the percentage discounts that reduces the options, in proportion to their price."""
    if registration.redeem_code:
        return Decimal(0)

    items = AccountingItemDiscount.objects.filter(registration_id=registration.id, disc__percentage=True)
    deducted = items.aggregate(total=models.Sum("value"))["total"]
    if not deducted:
        return Decimal(0)
    event_id = get_run_event_id(registration.run_id)
    if not get_event_config(event_id, "discount_percentage_options", bypass_cache=True):
        return Decimal(0)

    options = get_registration_options_total(registration, percentage_discounts=True)
    if options <= 0:
        return Decimal(0)
    ticket_price = Decimal(registration.ticket.price or 0) if registration.ticket else Decimal(0)
    share = deducted * options / (ticket_price + options)
    return min(share, options).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def get_registration_extras(registration: Registration) -> Decimal:
    """Return the voluntary donation plus the chosen options, net of the percentage discounts on them."""
    if not hasattr(registration, "options_total"):
        registration.options_total = get_registration_options_total(registration)
    options_total = registration.options_total - get_options_percentage_deduction(registration)
    return max(Decimal(registration.pay_what or 0) + options_total, Decimal(0))


def has_installment_extras(event_id: int, features: dict, context: dict | None = None) -> bool:
    """Return True if the event adds donation and options to the first fixed installment."""
    return bool(
        "payment" in features
        and "reg_installments" in features
        and get_event_config(event_id, "payment_extras_first_installment", context=context)
    )


def get_installment_extras_note(
    registration: Registration, features: dict, currency_symbol: str, context: dict | None = None
) -> str:
    """Return the text telling the player that donation and options are added to the first installment.

    Args:
        registration: Registration instance to check
        features: Event features
        currency_symbol: Currency symbol of the amount
        context: Optional dict for common data

    Returns:
        str: Text to show, empty if nothing is added to the first installment

    """
    event_id = get_run_event_id(registration.run_id, context=context)
    if not has_installment_extras(event_id, features, context):
        return ""

    extras = get_registration_extras(registration)
    if not extras:
        return ""

    return _(
        "Installments apply to the ticket price only: your donation and chosen options (%(amount)s%(currency)s in total) "
        "are added to the first installment, or to the next one if you add them later."
    ) % {"amount": _format_decimal(extras), "currency": currency_symbol}


def get_payment_details(association: Association) -> dict:
    """Decrypt and retrieve payment details for association.

    Reads encrypted payment details from file system, decrypts using association's
    encryption key, and returns the data as a dictionary. If decryption fails or
    file doesn't exist, returns empty dictionary.

    Args:
        association: Association instance containing encryption key for decryption

    Returns:
        dict: Decrypted payment details dictionary, empty dict if file missing
              or decryption fails

    Raises:
        None: All exceptions are caught and handled internally

    """
    # Initialize cipher with association's encryption key
    cipher = Fernet(association.key)

    # Get the path to encrypted payment details file
    encrypted_file_path = get_payment_details_path(association)

    # Return empty dict if encrypted file doesn't exist
    if not Path(encrypted_file_path).exists():
        return {}

    # Read encrypted data from file
    with Path(encrypted_file_path).open("rb") as encrypted_file:
        encrypted_data = encrypted_file.read()

    # Attempt to decrypt and parse the data
    try:
        # Decrypt the binary data using Fernet cipher
        decrypted_bytes = cipher.decrypt(encrypted_data)

        # Convert decrypted bytes to JSON dictionary
        return json.loads(decrypted_bytes.decode("utf-8"))
    except InvalidToken as invalid_token_error:
        # Notify administrators of decryption failure and return empty dict
        notify_admins(f"invalid token for {association.slug}", f"{invalid_token_error}")
        return {}


def handle_accounting_item_payment_pre_save(instance: AccountingItemPayment) -> None:
    """Update payment member and handle registration changes.

    This function is called before saving an AccountingItemPayment instance to:
    1. Ensure the payment has a member (defaults to registration member)
    2. Track if payment value changed for registration updates
    3. Update related transactions when registration changes
    4. Check if to send payment confirmation

    Args:
        instance (AccountingItemPayment): The payment instance being saved

    Returns:
        None

    """
    # Skip pre-save logic when the instance is being soft-deleted
    if instance.deleted:
        return

    # Set member from registration if not already set
    if not instance.member:
        instance.member = instance.registration.member

    if instance.pk:
        # Get previous state to detect changes
        prev = AccountingItemPayment.objects.get(pk=instance.pk)

        # Flag if value changed to trigger registration updates
        instance._update_reg = prev.value != instance.value  # noqa: SLF001

        # Update all related transactions if registration changed using bulk update
        if prev.registration_id != instance.registration_id:
            AccountingItemTransaction.objects.filter(inv_id=instance.inv_id).update(registration=instance.registration)
    else:
        # Check if payment notifications are enabled for this association
        association_id = get_run_association_id(instance.registration.run_id)
        if not get_association_config(association_id, "mail_payment"):
            return

        instance._send_confirmation = True  # noqa: SLF001


def handle_collection_pre_save(instance: Collection) -> None:
    """Generate unique codes and calculate collection totals.

    This function handles pre-save operations for Collection instances, including
    generating unique contribution and redemption codes for new instances, and
    calculating the total value from associated collection gifts for existing instances.

    Args:
        instance (Collection): The Collection instance being saved.

    Returns:
        None

    """
    # Handle new Collection instances - generate unique codes
    if not instance.pk:
        instance.unique_contribute_code()
        instance.unique_redeem_code()
        return

    # Reset total value for existing instances
    instance.total = 0

    # Calculate total from all associated collection gifts
    for el in instance.collection_gifts.all():
        instance.total += el.value


def handle_accounting_item_collection_post_save(instance: AccountingItemCollection) -> None:
    """Update collection total when items are added."""
    if instance.collection:
        instance.collection.save()


def round_decimal(amount: Decimal) -> Decimal:
    """Round decimal value."""
    return amount.quantize(PRECISION, rounding=ROUND_HALF_UP)


def round_to_nearest_cent(amount: float) -> float:
    """Round a number to the nearest cent with tolerance for small differences."""
    rounded_amount = round(amount * 100) / 100
    rounding_tolerance = 0.03
    if abs(float(amount) - rounded_amount) <= rounding_tolerance:
        return rounded_amount
    return float(amount)


def _format_decimal(decimal_value: Decimal) -> str | Decimal:
    """Format a decimal value for visualization."""
    try:
        rounded_value = round_to_nearest_cent(float(decimal_value))
        if rounded_value == 0:
            return ""
        if rounded_value == int(rounded_value):
            return str(int(rounded_value))
        return f"{rounded_value:.2f}".rstrip("0").rstrip(".")
    except (ValueError, TypeError):
        return decimal_value


PRECISION = Decimal("0.01")
