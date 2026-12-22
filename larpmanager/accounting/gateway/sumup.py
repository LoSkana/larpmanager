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

"""Sumup payment gateway integration."""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import TYPE_CHECKING

import requests
from django.urls import reverse

from larpmanager.accounting.gateway import GatewayError, PaymentGateway
from larpmanager.accounting.invoice import get_gateway_invoice, invoice_received_money
from larpmanager.utils.core.base import get_context, update_payment_details
from larpmanager.utils.larpmanager.tasks import notify_admins

if TYPE_CHECKING:
    from django.http import HttpRequest

    from larpmanager.models.accounting import PaymentInvoice

logger = logging.getLogger(__name__)


def _sumup_access_token(context: dict) -> str:
    """Return an access token for the SumUp API with the association client credentials.

    Raises:
        GatewayError: If SumUp cannot be reached or refuses the authentication

    """
    # Authenticate with SumUp API to obtain access token
    authentication_url = "https://api.sumup.com/token"
    authentication_headers = {"Content-Type": "application/x-www-form-urlencoded"}
    authentication_payload = {
        "client_id": context["sumup_client_id"],
        "client_secret": context["sumup_client_secret"],
        "grant_type": "client_credentials",
    }

    # Make authentication request and extract token
    try:
        authentication_response = requests.request(
            "POST",
            authentication_url,
            headers=authentication_headers,
            data=authentication_payload,
            timeout=30,
        )
    except requests.RequestException as err:
        msg = f"SumUp authentication request failed: {err}"
        raise GatewayError(msg) from err

    # Validate authentication response
    expected_success_code = 200
    if authentication_response.status_code != expected_success_code:
        msg = f"SumUp authentication failed with status {authentication_response.status_code}: {authentication_response.text}"
        raise GatewayError(msg)

    try:
        authentication_response_data = json.loads(authentication_response.text)
        access_token = authentication_response_data["access_token"]
    except (json.JSONDecodeError, KeyError) as e:
        msg = f"Failed to parse SumUp authentication response: {e}\nResponse: {authentication_response.text}"
        raise GatewayError(msg) from e
    return access_token


def _fetch_sumup_checkout(context: dict, checkout_id: str) -> dict | None:
    """Read the checkout from the SumUp API with the association credentials, or None if it cannot be read."""
    try:
        access_token = _sumup_access_token(context)
        response = requests.get(
            f"https://api.sumup.com/v0.1/checkouts/{checkout_id}",
            headers={"Accept": "application/json", "Authorization": f"Bearer {access_token}"},
            timeout=30,
        )
    except (GatewayError, KeyError, requests.RequestException):
        logger.exception("SumUp webhook: cannot read checkout %s", checkout_id)
        return None

    expected_success_code = 200
    if response.status_code != expected_success_code:
        logger.error("SumUp webhook: checkout %s read failed with status %s", checkout_id, response.status_code)
        return None

    try:
        return json.loads(response.text)
    except json.JSONDecodeError:
        logger.exception("SumUp webhook: invalid checkout response for %s", checkout_id)
        return None


def get_sumup_form(
    request: HttpRequest,
    context: dict,
    invoice: PaymentInvoice,
    amount: Decimal,
) -> None:
    """Generate SumUp payment form for invoice processing.

    Creates a SumUp checkout session by first authenticating with the SumUp API
    to obtain an access token, then creating a checkout with the invoice details.
    Updates the invoice code with the checkout ID for tracking purposes.

    Args:
        request: Django HTTP request object containing request metadata
        context: Context dictionary containing SumUp payment configuration:
            - sumup_client_id: SumUp API client ID
            - sumup_client_secret: SumUp API client secret
            - sumup_merchant_id: SumUp merchant identifier
            - payment_currency: Currency code for the payment
        invoice: Invoice instance to process payment for
        amount: Payment amount to charge (will be converted to float)

    Raises:
        KeyError: If required configuration keys are missing from context
        GatewayError: If SumUp cannot be reached or refuses the authentication or the checkout

    """
    access_token = _sumup_access_token(context)

    # Prepare checkout creation request with invoice details
    checkout_url = "https://api.sumup.com/v0.1/checkouts"
    checkout_payload = json.dumps(
        {
            "checkout_reference": invoice.cod,
            "amount": float(amount.quantize(Decimal("0.01"))),
            "currency": context["payment_currency"],
            "merchant_code": context["sumup_merchant_id"],
            "description": invoice.causal,
            # Configure callback URLs for payment flow
            "return_url": request.build_absolute_uri(reverse("accounting_webhook_sumup")),
            "redirect_url": request.build_absolute_uri(reverse("accounting_payed", args=[invoice.uuid])),
            "payment_type": "boleto",
        },
    )

    # Set authorization headers with obtained token
    checkout_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }

    # Create checkout session and extract checkout ID
    try:
        checkout_response = requests.request(
            "POST",
            checkout_url,
            headers=checkout_headers,
            data=checkout_payload,
            timeout=30,
        )
    except requests.RequestException as err:
        msg = f"SumUp checkout request failed: {err}"
        raise GatewayError(msg) from err

    # Validate checkout response
    expected_success_code = 201
    if checkout_response.status_code != expected_success_code:
        msg = f"SumUp checkout failed with status {checkout_response.status_code}: {checkout_response.text}"
        raise GatewayError(msg)

    try:
        checkout_response_data = json.loads(checkout_response.text)
        checkout_id = checkout_response_data["id"]
    except (json.JSONDecodeError, KeyError) as e:
        msg = f"Failed to parse SumUp checkout response: {e}\nResponse: {checkout_response.text}"
        raise GatewayError(msg) from e

    # Store checkout ID in context and update invoice for tracking
    context["sumup_checkout_id"] = checkout_id
    invoice.cod = checkout_id
    invoice.save()


def _sumup_checkout_amount(context: dict, checkout: dict, checkout_id: str) -> Decimal | None:
    """Return the amount of a paid checkout of the association merchant, or None if it is not one."""
    if checkout.get("id") != checkout_id or checkout.get("status") != "PAID":
        logger.info("SumUp webhook: checkout %s not paid: %s", checkout_id, checkout.get("status"))
        return None

    if checkout.get("merchant_code") != context.get("sumup_merchant_id"):
        logger.error("SumUp webhook: merchant mismatch for checkout %s", checkout_id)
        return None

    expected_currency = context.get("payment_currency")
    if expected_currency and checkout.get("currency") != expected_currency:
        logger.error(
            "SumUp webhook: Currency mismatch. Expected: %s, Got: %s, Invoice: %s",
            expected_currency,
            checkout.get("currency"),
            checkout_id,
        )
        return None

    amount = checkout.get("amount")
    return Decimal(str(amount)) if amount is not None else None


def sumup_webhook(request: HttpRequest) -> bool:
    """Handle SumUp webhook notifications for payment processing.

    The notification only carries the checkout id: status, merchant, currency and amount
    are read from the SumUp API with the association credentials, so a forged payload
    cannot mark an invoice as paid.

    Args:
        request: HTTP request object containing webhook payload from SumUp

    Returns:
        bool: True if payment was processed successfully, False otherwise

    """
    context = get_context(request)
    update_payment_details(context)

    # Parse the JSON payload from the webhook request body
    try:
        checkout_id = json.loads(request.body)["id"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        error_msg = f"Failed to parse SumUp webhook payload: {e}\nBody: {request.body}"
        logger.exception(error_msg)
        notify_admins("SumUp webhook JSON error", error_msg)
        return False

    invoice = get_gateway_invoice(context, str(checkout_id), "sumup")
    if not invoice:
        logger.error("SumUp webhook: Invoice not found: %s", checkout_id)
        return False

    checkout = _fetch_sumup_checkout(context, invoice.cod)
    if not checkout:
        return False

    amount = _sumup_checkout_amount(context, checkout, invoice.cod)
    if amount is None:
        return False

    return bool(invoice_received_money(invoice, amount, payment_method="sumup"))


SUMUP_GATEWAY = PaymentGateway(
    slug="sumup",
    required_keys=("sumup_merchant_id", "sumup_client_id", "sumup_client_secret"),
    prepare_form=get_sumup_form,
)
