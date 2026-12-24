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
from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import redirect

from larpmanager.middleware.base import is_background_request
from larpmanager.utils.auth.second_factor import (
    OTP_RESUMED_URL_SESSION_KEY,
    is_second_factor_missing,
    start_otp_challenge,
)
from larpmanager.utils.auth.sso import (
    AUTH_FLOW_PATH_PREFIXES,
    AUTH_FLOW_PATHS,
    pop_pending_next_url,
    safe_local_url,
    same_host_url,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.http import HttpRequest, HttpResponse


class SecondFactorMiddleware:
    """Require the OTP code from every session of a user with an OTP device.

    Single enforcement point for all the login methods: a session that did not
    pass the second factor is closed and sent to the OTP page. Background requests
    only get an error, so the page that made them keeps its unsaved data.
    """

    def __init__(self, get_response: Callable) -> None:
        """Initialize middleware with Django's get_response callable."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Serve the request only if the logged in user, if any, passed the second factor."""
        if not request.user.is_authenticated or not is_second_factor_missing(request):
            return self._leave_post_only_url(request, self.get_response(request))

        if is_background_request(request):
            return JsonResponse({"res": "ko", "error": "second factor required"}, status=401)

        user = request.user
        # Authentication pages are no destination, except the one leading to an organization
        is_auth_page = request.path.startswith(AUTH_FLOW_PATH_PREFIXES + AUTH_FLOW_PATHS)
        if is_auth_page and not request.path.startswith("/after_login/"):
            # Read before the logout, as it empties the session
            next_url = request.GET.get("next") or request.POST.get("next") or pop_pending_next_url(request)
            next_url = same_host_url(request, next_url)
            data_lost = False
        else:
            # Forms are mostly sent to the url of their own page
            next_url = safe_local_url(request.get_full_path())
            data_lost = request.method == "POST"
        logout(request)
        return start_otp_challenge(request, user, next_url, data_lost=data_lost)

    @staticmethod
    def _leave_post_only_url(request: HttpRequest, response: HttpResponse) -> HttpResponse:
        """Go to the home page if the url of an interrupted form cannot be opened as a page."""
        if request.method != "GET" or response.status_code != HTTPStatus.METHOD_NOT_ALLOWED:
            return response
        if request.session.pop(OTP_RESUMED_URL_SESSION_KEY, None) != request.get_full_path():
            return response
        return redirect(settings.LOGIN_REDIRECT_URL)
