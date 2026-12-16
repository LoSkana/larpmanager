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
"""Client IP resolution trusting only the address set by the reverse proxy."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings

if TYPE_CHECKING:
    from django.http import HttpRequest


def get_client_ip(request: HttpRequest) -> str | None:
    """Return the client IP from the proxy-set header, falling back to REMOTE_ADDR.

    X-Forwarded-For is never read: its leftmost entries are supplied by the client
    and can be forged. The header named by RATELIMIT_IP_META_KEY (X-Real-IP behind
    nginx) is overwritten by the proxy on every request.
    """
    meta_key = getattr(settings, "RATELIMIT_IP_META_KEY", None)
    if meta_key and isinstance(meta_key, str):
        proxy_ip = request.META.get(meta_key, "").strip()
        if proxy_ip:
            return proxy_ip
    return request.META.get("REMOTE_ADDR")
