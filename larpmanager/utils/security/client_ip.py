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

"""Client IP resolution that trusts only the proxies declared by the deployment."""

from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING

from django.conf import settings

if TYPE_CHECKING:
    from django.http import HttpRequest


def get_client_ip(request: HttpRequest) -> str:
    """Return the client IP address.

    With LARPMANAGER_TRUSTED_PROXIES = N > 0, the client is the N-th entry from the right of
    X-Forwarded-For, the one appended by the nearest trusted proxy. Entries to its left are
    client-controlled and ignored. With 0 (default), or when the header has no valid entry at
    that position, the address of the connecting peer is used.
    """
    peer_address = request.META.get("REMOTE_ADDR", "")
    proxy_count = getattr(settings, "LARPMANAGER_TRUSTED_PROXIES", 0)
    if proxy_count <= 0:
        return peer_address

    forwarded_header = request.META.get("HTTP_X_FORWARDED_FOR", "")
    forwarded_entries = [entry.strip() for entry in forwarded_header.split(",") if entry.strip()]
    if len(forwarded_entries) < proxy_count:
        return peer_address

    try:
        return str(ipaddress.ip_address(forwarded_entries[-proxy_count]))
    except ValueError:
        return peer_address
