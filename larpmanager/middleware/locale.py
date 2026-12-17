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

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse
from django.utils import translation

from larpmanager.utils.core.language import request_language


class LocaleAdvMiddleware:
    """Advanced locale middleware with user preference support.

    Determines language based on user preferences, falling back to
    browser detection with validation against supported languages.
    """

    def __init__(self, get_response: Callable) -> None:
        """Initialize middleware with Django response handler."""
        self.get_response = get_response
        # One-time configuration and initialization.

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Activate language for request based on user/browser preferences."""
        request.LANGUAGE_CODE = self.get_lang(request)
        translation.activate(request.LANGUAGE_CODE)
        return self.get_response(request)

    @staticmethod
    def get_lang(request: HttpRequest) -> str:
        """Determine appropriate language for the request.

        Selects the most appropriate language based on a priority hierarchy:
        1. Authenticated member's language preference
        2. Language cookie
        3. Browser's Accept-Language header (validated against supported languages)
        4. Installation default language (LANGUAGE_CODE), then English

        Args:
            request: Django HTTP request object containing user and metadata

        Returns:
            str: Language code to be activated (e.g., 'en', 'it', 'es')

        """
        # Use the member's explicit preference when set
        if hasattr(request, "user") and hasattr(request.user, "member") and request.user.member.language:
            return request.user.member.language

        # Language cookie or browser language, else the installation language
        return request_language(request)
