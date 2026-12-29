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

"""PayPal payment gateway integration."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from django.conf import settings as conf_settings
from django.core import signing
from django.core.exceptions import ObjectDoesNotExist
from django.urls import reverse
from paypal.standard.forms import PayPalPaymentsForm
from paypal.standard.models import ST_PP_COMPLETED

from larpmanager.accounting.base import get_payment_details
from larpmanager.accounting.gateway import PaymentGateway
from larpmanager.accounting.invoice import invoice_received_money
from larpmanager.models.accounting import PaymentInvoice
from larpmanager.models.association import Currency

if TYPE_CHECKING:
    from decimal import Decimal

    from django.http import HttpRequest

logger = logging.getLogger(__name__)

CHECKOUT_SALT = "paypal-checkout"

# How long the currency asked at checkout is accepted, after the association changed it
CHECKOUT_MAX_AGE = timedelta(days=1)


def _sign_checkout(invoice: PaymentInvoice, amount: Decimal, currency: str) -> str:
    """Return a signed value binding the invoice to the amount and currency asked at checkout."""
    return signing.dumps([invoice.cod, f"{amount:.2f}", currency], salt=CHECKOUT_SALT)


def _get_expected_currency(invoice: PaymentInvoice, custom: str) -> str:
    """Return the currency asked at checkout, or the one of the association if the signed value is not valid.

    The signed value must be recent, and refer to this invoice and to its current amount: the invoice is reused
    by later checkouts, so an older one must not settle it in a currency no longer asked.
    """
    try:
        signed_cod, signed_amount, signed_currency = signing.loads(custom, salt=CHECKOUT_SALT, max_age=CHECKOUT_MAX_AGE)
    except (signing.BadSignature, ValueError):
        signed_cod, signed_amount, signed_currency = None, None, None
    if signed_cod == invoice.cod and invoice.mc_gross is not None and signed_amount == f"{invoice.mc_gross:.2f}":
        return signed_currency
    return invoice.association.get_payment_currency_display() or Currency.EUR.label


def get_paypal_form(request: HttpRequest, context: dict, invoice: PaymentInvoice, amount: Decimal) -> None:
    """Create PayPal payment form.

    Args:
        request: Django HTTP request object
        context: Context dictionary with payment configuration
        invoice: PaymentInvoice instance
        amount (float): Payment amount

    Returns:
        dict: PayPal form context data

    """
    currency = context["payment_currency"] or Currency.EUR.label
    paypal_payment_data = {
        "business": context["paypal_id"],
        "amount": amount,
        "currency_code": currency,
        "item_name": invoice.causal,
        "invoice": invoice.cod,
        # Returned unchanged in the notification, as the association currency can change in the meantime
        "custom": _sign_checkout(invoice, amount, currency),
        "notify_url": request.build_absolute_uri(reverse("paypal-ipn")),
        "return": request.build_absolute_uri(reverse("accounting_payed", args=[invoice.uuid])),
        "cancel_return": request.build_absolute_uri(reverse("accounting_cancelled")) + f"?invoice={invoice.uuid}",
    }
    context["paypal_form"] = PayPalPaymentsForm(initial=paypal_payment_data)


def _is_accepted_environment(ipn_obj: Any) -> bool:
    """Return whether the notification can be registered: sandbox ones, carrying no real money, only in test mode."""
    if ipn_obj.test_ipn and not conf_settings.PAYPAL_TEST:
        logger.error("PayPal IPN: Sandbox notification refused: %s, TxnID: %s", ipn_obj.invoice, ipn_obj.txn_id)
        return False
    return True


def handle_valid_paypal_ipn(ipn_obj: Any) -> bool | None:
    """Handle valid PayPal IPN notifications.

    Args:
        ipn_obj: IPN object from PayPal

    Returns:
        Result from invoice_received_money or None

    """
    if ipn_obj.payment_status == ST_PP_COMPLETED and _is_accepted_environment(ipn_obj):
        # SECURITY: Verify receiver email matches expected business email
        # This prevents attackers from crediting invoices with payments to their own PayPal account
        try:
            invoice = PaymentInvoice.objects.get(cod=ipn_obj.invoice, method__slug="paypal")
        except ObjectDoesNotExist:
            logger.exception("PayPal IPN: Invoice not found: %s, TxnID: %s", ipn_obj.invoice, ipn_obj.txn_id)
            return None

        # Get payment configuration for invoice's association
        payment_config = get_payment_details(invoice.association)
        expected_paypal_email = payment_config.get("paypal_id")
        if not expected_paypal_email:
            logger.error("PayPal IPN: No PayPal ID configured for association %s", invoice.association.slug)
            return None

        # Verify receiver email matches (case-insensitive)
        if ipn_obj.receiver_email.lower() != expected_paypal_email.lower():
            logger.error(
                "PayPal IPN: Receiver email mismatch. Expected: %s, Got: %s, Invoice: %s, TxnID: %s",
                expected_paypal_email,
                ipn_obj.receiver_email,
                ipn_obj.invoice,
                ipn_obj.txn_id,
            )
            return None

        # Verify payment currency matches the one asked at checkout
        expected_currency = _get_expected_currency(invoice, ipn_obj.custom)
        if ipn_obj.mc_currency != expected_currency:
            logger.error(
                "PayPal IPN: Currency mismatch. Expected: %s, Got: %s, Invoice: %s",
                expected_currency,
                ipn_obj.mc_currency,
                ipn_obj.invoice,
            )
            return None

        return invoice_received_money(
            invoice,
            ipn_obj.mc_gross,
            ipn_obj.mc_fee,
            ipn_obj.txn_id,
            payment_method="paypal",
        )
    return None


def handle_invalid_paypal_ipn(invalid_ipn_object: Any) -> None:
    """Handle invalid PayPal IPN notifications."""
    invoice_code = getattr(invalid_ipn_object, "invoice", "unknown")
    logger.error("PayPal IPN validation failed for invoice: %s", invoice_code)


PAYPAL_GATEWAY = PaymentGateway(
    slug="paypal",
    required_keys=("paypal_id",),
    prepare_form=get_paypal_form,
    legacy=True,
)
