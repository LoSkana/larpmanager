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
"""Helpers to resolve supported navigation languages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings as conf_settings
from django.utils import translation

if TYPE_CHECKING:
    from django.http import HttpRequest


def supported_language(language_code: str | None) -> str | None:
    """Return the supported base language of a language code (e.g. 'pt-br' -> 'pt'), or None."""
    if not language_code:
        return None
    base_code = language_code.lower().split("-")[0]
    return base_code if base_code in dict(conf_settings.LANGUAGES) else None


def installation_language() -> str:
    """Return the installation default language (LANGUAGE_CODE), or English if not supported."""
    return supported_language(conf_settings.LANGUAGE_CODE) or "en"


def request_language(request: HttpRequest) -> str:
    """Return the request language: language cookie, then Accept-Language, then the installation language."""
    return supported_language(translation.get_language_from_request(request)) or installation_language()
