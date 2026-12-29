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
import logging
from collections.abc import Callable

from django.contrib.auth import get_user, get_user_model, login
from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

from larpmanager.utils.auth.second_factor import restore_login_state
from larpmanager.utils.auth.sso import (
    LOGIN_BINDING_COOKIE,
    consume_session_token,
    is_bound_session_token,
    login_binding_cookie_domain,
    protect_token_response,
    read_session_token,
    safe_local_url,
)
from larpmanager.utils.core.common import welcome_user
from larpmanager.views.user.member import get_user_backend

logger = logging.getLogger(__name__)


class TokenAuthMiddleware:
    """Middleware to handle the cross-subdomain login token.

    Takes the 'token' query parameter off the URL. The token logs in only the
    browser that requested it (holding its binding cookie); any other anonymous
    visitor is sent to the login page, and a visitor already logged in keeps
    their own session.
    """

    def __init__(self, get_response: Callable) -> None:
        """Initialize middleware with Django's get_response callable."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Process the login token from query parameters.

        Args:
            request: Django HTTP request object containing potential token parameter

        Returns:
            HttpResponse: Redirect to the clean URL without the token (logged in when
                         the token is bound to this browser), to the login page
                         for a token of another browser on an anonymous visitor,
                         or the normal response if there is no token

        Note:
            A link carrying someone else's token must never switch the visitor's
            account. Invalid, expired or already used tokens are only
            logged, as the token value itself must never reach the response.

        """
        # Extract authentication token from query parameters
        token = request.GET.get("token")
        if not token:
            return self.get_response(request)

        # Rebuild the URL from the local path only, so it can never point to another host
        query = request.GET.copy()
        query.pop("token", None)
        clean_url = safe_local_url(request.path) or "/"
        if query:
            clean_url = f"{clean_url}?{query.urlencode()}"

        stored = read_session_token(token)
        if not stored:
            # Expired, already used or forged token: the user stays anonymous
            logger.info(
                "Cross-subdomain login token not found in cache for host %s path %s",
                request.get_host(),
                request.path,
            )
            return protect_token_response(redirect(clean_url))

        if is_bound_session_token(request, stored[1]):
            return self._login_bound(request, token, stored, clean_url)

        # A visitor already logged in keeps their session, whoever the token belongs to
        if get_user(request).is_authenticated:
            return protect_token_response(redirect(clean_url))

        # The token was requested by another browser: the visitor logs in with their own credentials
        logger.info("Cross-subdomain login token refused, not bound to this browser, for host %s", request.get_host())
        return protect_token_response(redirect_to_login(clean_url, reverse("login")))

    @staticmethod
    def _login_bound(request: HttpRequest, token: str, stored: tuple, clean_url: str) -> HttpResponse:
        """Log in the browser that requested the token, consuming token and binding cookie.

        Only the request that actually removes the token from the cache logs in.
        """
        user_id, _binding, second_factor, main_account = stored
        if not consume_session_token(token):
            logger.info("Cross-subdomain login token already consumed for host %s", request.get_host())
        else:
            try:
                user = get_user_model().objects.get(pk=user_id)
                welcome_user(request, user)
                login(request, user, backend=get_user_backend())
                restore_login_state(request, user, second_factor=second_factor, main_account=main_account)
            except get_user_model().DoesNotExist:
                logger.warning("Cross-subdomain login token referenced missing user %s", user_id)

        response = redirect(clean_url)
        response.delete_cookie(LOGIN_BINDING_COOKIE, domain=login_binding_cookie_domain(request))
        return protect_token_response(response)
