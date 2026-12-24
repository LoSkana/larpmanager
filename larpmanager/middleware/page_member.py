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
"""Refusal of data sent from a page opened with another account."""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from django.http import JsonResponse
from django.shortcuts import render

from larpmanager.middleware.base import is_background_request
from larpmanager.utils.core.base import get_optional_context

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.http import HttpRequest, HttpResponse

# Header and form field holding the uuid of the member the page was opened with, set in structure.html
# together with the current CSRF token
PAGE_MEMBER_HEADER = "X-Page-Member"
PAGE_MEMBER_FIELD = "page_member"

SAFE_METHODS = ("GET", "HEAD", "OPTIONS", "TRACE")


class PageMemberMiddleware:
    """Refuse the data of a page left open while the browser logged in with another account.

    Pages always send the current CSRF token, so the token alone does not tell them apart,
    and the data of an account would be saved in the other one.
    """

    def __init__(self, get_response: Callable) -> None:
        """Initialize middleware with Django's get_response callable."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Process request through middleware chain."""
        return self.get_response(request)

    def process_view(self, request: HttpRequest, view: Callable, _args: Any, _kwargs: Any) -> HttpResponse | None:
        """Answer with an error if the page sending the data was opened with another account."""
        if request.method in SAFE_METHODS or getattr(view, "csrf_exempt", False):
            return None
        member = getattr(request.user, "member", None)
        # Leaving the current account is always possible
        if member is None or request.resolver_match.url_name == "logout":
            return None

        page_member = request.headers.get(PAGE_MEMBER_HEADER) or request.POST.get(PAGE_MEMBER_FIELD)
        if not page_member or page_member == str(member.uuid):
            return None

        if is_background_request(request):
            return JsonResponse({"res": "ko", "error": "other account"}, status=HTTPStatus.CONFLICT)
        context = get_optional_context(request)
        return render(request, "exception/other_account.html", context, status=HTTPStatus.CONFLICT)
