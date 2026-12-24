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

"""Invoice generation and CSV import/export utilities."""

from __future__ import annotations

import csv
import logging
import math
import re
from decimal import Decimal
from io import StringIO
from typing import TYPE_CHECKING

from django.db import transaction

from larpmanager.models.accounting import PaymentInvoice, PaymentStatus, PaymentType
from larpmanager.utils.core.common import clean, detect_delimiter

if TYPE_CHECKING:
    from django.core.files.uploadedfile import InMemoryUploadedFile

logger = logging.getLogger(__name__)

# Slug of the organization permission / page managing the invoices of each type
INVOICE_PAGES = {
    PaymentType.DONATE: "exe_donations",
    PaymentType.COLLECTION: "exe_collections",
    PaymentType.MEMBERSHIP: "exe_membership",
}
INVOICE_DEFAULT_PAGE = "exe_payments"


def get_invoice_page(invoice_type: str | None) -> str:
    """Return the slug of the organization accounting page managing invoices of the type."""
    return INVOICE_PAGES.get(invoice_type, INVOICE_DEFAULT_PAGE)


def confirm_invoice(invoice: PaymentInvoice, allowed_statuses: tuple[str, ...]) -> PaymentInvoice | None:
    """Confirm the invoice, locking its row, only if its current status is one of those allowed.

    Returns:
        The confirmed invoice, or None if its status does not allow the confirmation

    Raises:
        ValidationError: If the payment can't be registered

    """
    with transaction.atomic():
        locked_invoice = PaymentInvoice.objects.select_for_update().get(pk=invoice.pk)
        if locked_invoice.status not in allowed_statuses:
            return None
        locked_invoice.status = PaymentStatus.CONFIRMED
        locked_invoice.save()
    return locked_invoice


def parse_payment_amount(value: str) -> float | None:
    """Parse a monetary amount string into a float.

    Handles both decimal separator conventions, thousands separators,
    currency symbols and surrounding whitespace:
    "1.234,56" -> 1234.56, "1,234.56" -> 1234.56, "1234.56" -> 1234.56,
    "1234,56" -> 1234.56, "EUR 12,50" -> 12.5, "1.234" -> 1234.0 (thousands).

    Args:
        value: Raw amount string from the CSV

    Returns:
        Parsed amount, or None if the string contains no valid number

    """
    cleaned = re.sub(r"[^\d,.\-]", "", value)
    if not cleaned:
        return None

    last_dot = cleaned.rfind(".")
    last_comma = cleaned.rfind(",")
    if last_comma > last_dot:
        # Comma is the decimal separator unless it matches a pure thousands
        # grouping pattern like "1,000" or "1,234,567" (no dot present)
        cleaned = cleaned.replace(".", "")
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+", cleaned):
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(",", ".")
    elif last_dot > last_comma:
        # Dot is the decimal separator unless it matches a pure thousands
        # grouping pattern like "1.234" or "1.234.567" (no comma present)
        cleaned = cleaned.replace(",", "")
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+", cleaned):
            cleaned = cleaned.replace(".", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _extract_row_payment(row: list[str]) -> tuple[str, float] | None:
    """Extract causal and amount from a CSV row.

    Args:
        row: CSV row with format [amount, causal, ...]

    Returns:
        Tuple of (causal, amount), or None if the row is malformed,
        missing the causal, or the amount is unparsable (e.g. header rows)

    """
    min_columns = 2
    if len(row) < min_columns:
        return None

    payment_causal = row[1]
    payment_amount = parse_payment_amount(row[0])
    if not payment_causal or payment_amount is None:
        return None

    return payment_causal, payment_amount


def _invoice_matches(pending_invoice: PaymentInvoice, payment_causal: str) -> bool:
    """Check whether a CSV payment causal matches a pending invoice.

    All comparisons go through clean(), which lowercases and strips symbols,
    spaces and accents, so formatting differences in the bank statement
    (punctuation, casing, extra whitespace) do not prevent a match.

    Args:
        pending_invoice: Pending invoice to match against
        payment_causal: Causal text from the bank CSV row

    Returns:
        True if the payment causal matches the invoice by causal text,
        causal without the special code prefix, invoice code
        or transaction ID

    """
    cleaned_payment: str = clean(payment_causal)

    # Try to match causal text directly
    if clean(pending_invoice.causal) in cleaned_payment:
        return True

    # With the payment_special_code setting the causal is prefixed with
    # "{cod} - "; also try the causal without the code, since payers
    # often omit it in the bank transfer reason
    special_code_prefix: str = f"{pending_invoice.cod} - "
    if pending_invoice.causal.startswith(special_code_prefix):
        causal_without_code = pending_invoice.causal[len(special_code_prefix) :]
        if clean(causal_without_code) in cleaned_payment:
            return True

    # Try matching the invoice code, communicated to the payer in the
    # wire transfer instructions
    if pending_invoice.cod and clean(pending_invoice.cod) in cleaned_payment:
        return True

    # Try matching transaction ID if available
    return bool(pending_invoice.txn_id and clean(pending_invoice.txn_id) in cleaned_payment)


def invoice_verify(context: dict, csv_upload: InMemoryUploadedFile) -> int:
    """Verify and match payments from CSV upload against pending invoices.

    Processes a CSV file containing payment data and matches entries against
    pending payment invoices using causal codes, registration codes, or transaction IDs.
    Marks matching invoices as verified when payment amounts are sufficient.

    Args:
        context (dict): Context dictionary containing 'todo' key with list of pending invoices
        csv_upload (InMemoryUploadedFile): Uploaded CSV file containing payment data with
            format [amount, causal, ...] where amount uses dot for thousands
            and comma for decimal separator

    Returns:
        int: Number of successfully verified payments

    Note:
        CSV format expected: [amount, causal, ...] where amount uses dot for thousands
        and comma for decimal separator. Only processes unverified invoices where
        payment amount meets or exceeds invoice amount.

    """
    # Decode CSV content and detect delimiter
    csv_content: str = csv_upload.read().decode("utf-8")
    delimiter: str = detect_delimiter(csv_content)
    csv_data = csv.reader(StringIO(csv_content), delimiter=delimiter)

    verified_payments_count: int = 0

    # Process each row in the CSV file
    for row in csv_data:
        # Skip malformed rows, missing causal or unparsable amount (e.g. header rows)
        row_payment = _extract_row_payment(row)
        if row_payment is None:
            continue

        payment_causal, payment_amount = row_payment

        # Check payment against all pending invoices
        for pending_invoice in context["todo"]:
            # Skip already verified invoices
            if pending_invoice.verified:
                continue

            # Skip if no match found
            if not _invoice_matches(pending_invoice, payment_causal):
                continue

            # Verify payment amount is sufficient (rounded up)
            # amount_difference > 0 means overpayment (ok), < 0 means underpayment (skip)
            amount_difference: float = math.ceil(payment_amount) - math.ceil(
                float(pending_invoice.mc_gross),
            )
            if amount_difference < 0:
                # Payment is less than invoice amount - skip this invoice
                continue

            # Mark invoice as verified and increment counter
            verified_payments_count += 1
            with transaction.atomic():
                pending_invoice.verified = True
                pending_invoice.save()

    return verified_payments_count


def get_gateway_invoice(context: dict, invoice_code: str, method_slug: str) -> PaymentInvoice | None:
    """Return the invoice with the code of the context association and payment method, or None."""
    if not invoice_code:
        return None
    return PaymentInvoice.objects.filter(
        cod=invoice_code,
        association_id=context["association_id"],
        method__slug=method_slug,
    ).first()


def invoice_received_money(
    invoice: PaymentInvoice,
    gross_amount: float | Decimal | None,
    processing_fee: float | Decimal | None = None,
    transaction_id: str | None = None,
    payment_method: str | None = None,
) -> bool | None:
    """Mark an invoice as paid after checking the amount received from the payment processor.

    Args:
        invoice: Invoice the payment refers to
        gross_amount: Gross amount received, required: the payment is rejected without it
        processing_fee: Optional processing fee charged by payment processor
        transaction_id: Optional transaction ID from payment processor
        payment_method: Optional payment method name for logging

    Returns:
        True if the payment was registered (or already was), None if the amount is missing or too low

    """
    method_name = payment_method or invoice.method.slug
    if gross_amount is None:
        logger.error(
            "Payment alert: Missing Amount - Invoice: %s, TxnID: %s, Method: %s",
            invoice.cod,
            transaction_id,
            method_name,
        )
        return None

    received_amount = gross_amount if isinstance(gross_amount, Decimal) else Decimal(str(gross_amount))
    expected = invoice.mc_gross if isinstance(invoice.mc_gross, Decimal) else Decimal(str(invoice.mc_gross))

    # Allow small rounding differences (1 cent tolerance)
    amount_tolerance = Decimal("0.01")

    # Reject if received amount is less than expected (underpayment)
    if received_amount < (expected - amount_tolerance):
        logger.error(
            "Payment alert: Insufficient Amount - Expected: %s, Received: %s, Invoice: %s, TxnID: %s, Method: %s, Association: %s",
            expected,
            received_amount,
            invoice.cod,
            transaction_id,
            method_name,
            invoice.association_id,
        )
        return None

    # Log warning for overpayment (but still accept)
    if received_amount > (expected + amount_tolerance):
        logger.warning(
            "Payment overpayment detected. Expected: %s, Received: %s, Invoice: %s, Method: %s",
            expected,
            received_amount,
            invoice.cod,
            method_name,
        )

    with transaction.atomic():
        locked_invoice = PaymentInvoice.objects.select_for_update().get(pk=invoice.pk)

        # Skip processing if already checked or confirmed
        if locked_invoice.status in (PaymentStatus.CHECKED, PaymentStatus.CONFIRMED):
            return True

        locked_invoice.mc_gross = received_amount
        if processing_fee is not None:
            locked_invoice.mc_fee = (
                processing_fee if isinstance(processing_fee, Decimal) else Decimal(str(processing_fee))
            )
        if transaction_id:
            locked_invoice.txn_id = transaction_id

        locked_invoice.status = PaymentStatus.CHECKED
        locked_invoice.save()

    # Keep the caller instance in sync with the saved values
    invoice.mc_gross = locked_invoice.mc_gross
    invoice.mc_fee = locked_invoice.mc_fee
    invoice.txn_id = locked_invoice.txn_id
    invoice.status = locked_invoice.status
    return True
