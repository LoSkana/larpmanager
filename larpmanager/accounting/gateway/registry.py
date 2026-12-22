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

"""Registry of the payment gateways, the only list of the methods confirmed automatically."""

from __future__ import annotations

from typing import TYPE_CHECKING

from larpmanager.accounting.gateway.paypal import PAYPAL_GATEWAY
from larpmanager.accounting.gateway.paypal_v2 import PAYPAL_V2_GATEWAY
from larpmanager.accounting.gateway.redsys import REDSYS_GATEWAY
from larpmanager.accounting.gateway.satispay import SATISPAY_GATEWAY
from larpmanager.accounting.gateway.stripe import STRIPE_GATEWAY
from larpmanager.accounting.gateway.sumup import SUMUP_GATEWAY

if TYPE_CHECKING:
    from larpmanager.accounting.gateway import PaymentGateway

PAYMENT_GATEWAYS: dict[str, PaymentGateway] = {
    gateway.slug: gateway
    for gateway in (
        PAYPAL_GATEWAY,
        PAYPAL_V2_GATEWAY,
        STRIPE_GATEWAY,
        SUMUP_GATEWAY,
        REDSYS_GATEWAY,
        SATISPAY_GATEWAY,
    )
}


def missing_gateway_keys(payment_method_slug: str, payment_details: dict) -> list[str]:
    """Return the required keys not configured for a payment method, none if it has no gateway."""
    gateway = PAYMENT_GATEWAYS.get(payment_method_slug)
    return gateway.missing_keys(payment_details) if gateway else []
