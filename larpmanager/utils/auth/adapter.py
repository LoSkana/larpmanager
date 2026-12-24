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

import logging
from typing import TYPE_CHECKING

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import User
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from larpmanager.cache.skin import get_host_base_domain
from larpmanager.utils.auth.second_factor import refuse_social_connect
from larpmanager.utils.auth.sso import pop_login_slug, pop_pending_next_url
from larpmanager.utils.services.easyverein.login import (
    EASYVEREIN_PROVIDER,
    easyverein_login_apps,
    get_claim_org,
    get_login_association_id,
    is_login_org_valid,
    is_trusted_org,
)
from larpmanager.utils.services.easyverein.member import get_easyverein_claims, sync_member_from_login

if TYPE_CHECKING:
    from allauth.socialaccount.models import SocialLogin
    from django.forms import Form
    from django.http import HttpRequest

logger = logging.getLogger(__name__)


def _get_redirect_url_with_subdomain_support(request: HttpRequest) -> str | None:
    """Get redirect URL with organization subdomain support.

    The OAuth provider callback is only ever reached on the main domain (Google's
    redirect URI is registered there, not per-subdomain), so `request.association`
    is always the main-domain association at this point - it cannot be used here to
    detect the subdomain the login started from. That information instead travels
    through the 'next' parameter, set server-side by `get_social_login_url` in
    show_tags.py, pointing to: /after_login/{slug}/

    The callback request itself carries no 'next' (allauth keeps it in its session
    state), so the slug stashed by SocialLoginTargetMiddleware is used as fallback
    whenever that state was lost.

    Returns:
        str: Redirect URL path, or None to use default behavior

    """
    # Prefer the current request's 'next' param; fall back to the one stashed by
    # SocialLoginTargetMiddleware when this login/signup attempt began, in case
    # it was lost along the way. That fallback is dropped once read, and ignored
    # if stale (see PENDING_AUTH_NEXT_URL_MAX_AGE).
    next_url = request.GET.get("next") or request.POST.get("next") or pop_pending_next_url(request)

    if next_url:
        # Validate the next URL for security
        allowed_hosts = {request.get_host(), get_host_base_domain(request.get_host())}
        if url_has_allowed_host_and_scheme(next_url, allowed_hosts=allowed_hosts):
            # Check if it's an after_login URL
            if "/after_login/" in next_url:
                # Return the path component of the URL
                # This will redirect to after_login which generates a token
                return next_url.split(request.get_host())[-1] if request.get_host() in next_url else next_url
            # For other valid next URLs, use them
            return next_url

    # No usable next parameter: fall back to the subdomain the login started from
    slug = pop_login_slug(request)
    if slug:
        return reverse("after_login", kwargs={"subdomain": slug})

    # Nothing to go back to - caller should use default behavior
    return None


class MySocialAccountAdapter(DefaultSocialAccountAdapter):
    """Custom social account adapter for LarpManager.

    Handles automatic user linking and profile updates from social login data.
    """

    @staticmethod
    def update_member(user: User, sociallogin: SocialLogin) -> None:
        """Update member profile from social login data.

        Updates the member's name and surname fields if they are currently empty,
        using data from the social login provider (e.g., Google, Facebook).

        Args:
            user: Django User instance with associated member profile
            sociallogin: Social login instance containing extra data from OAuth provider

        Returns:
            None

        Side Effects:
            - Updates member's name field if empty and 'given_name' is available
            - Updates member's surname field if empty and 'family_name' is available
            - Saves the member instance to persist changes

        """
        # Extract extra data from social login account
        social_provider_data = sociallogin.account.extra_data

        # Update name field if it's empty and given_name is available
        if "given_name" in social_provider_data and len(user.member.name) == 0:
            user.member.name = social_provider_data["given_name"]

        # Update surname field if it's empty and family_name is available
        if "family_name" in social_provider_data and len(user.member.surname) == 0:
            user.member.surname = social_provider_data["family_name"]

        # Persist changes to database
        user.member.save()

        # if user exists, connect the account to the existing account and login

    def list_apps(self, request: HttpRequest | None, provider: str | None = None, client_id: str | None = None) -> list:
        """Return the known apps, the EasyVerein one being the app of the organization whose login is running."""
        apps = [
            app
            for app in super().list_apps(request, provider=provider, client_id=client_id)
            if app.provider_id != EASYVEREIN_PROVIDER
        ]
        if provider in (None, EASYVEREIN_PROVIDER, "openid_connect"):
            apps.extend(app for app in easyverein_login_apps(request) if not client_id or app.client_id == client_id)
        return apps

    @staticmethod
    def sync_easyverein(request: HttpRequest, user: User, sociallogin: SocialLogin) -> None:
        """Synchronize the member with EasyVerein data on every EasyVerein login; never blocks the login."""
        if sociallogin.account.provider != EASYVEREIN_PROVIDER:
            return
        try:
            sync_member_from_login(user.member, sociallogin.account.extra_data, get_login_association_id(request))
        except Exception:
            logger.exception("EasyVerein sync failed for user %s", user.id)

    @staticmethod
    def check_easyverein_login(request: HttpRequest, sociallogin: SocialLogin) -> dict:
        """Refuse an EasyVerein login coming from another EasyVerein organization; return its claims."""
        claims = get_easyverein_claims(sociallogin.account.extra_data)
        if not is_login_org_valid(request, claims):
            logger.warning("EasyVerein login refused: organization %s not allowed", get_claim_org(claims))
            messages.error(request, _("This EasyVerein account does not belong to this organization."))
            raise ImmediateHttpResponse(redirect("login"))
        return claims

    def pre_social_login(self, request: HttpRequest, sociallogin: SocialLogin) -> None:
        """Handle social login before user creation.

        Links social account to existing user if email matches, preventing
        duplicate accounts when users sign up with social providers after
        already having an account with the same email.

        Args:
            request: Django HTTP request object containing session and user data
            sociallogin: Social login instance containing user data from provider

        Returns:
            None

        Side Effects:
            - Connects social account to existing user if email match found
            - Updates member profile with social login data
            - No action taken if user already exists or has no email

        """
        # Before the match by email, that connects the account on its own
        refuse_social_connect(request, sociallogin)

        user = sociallogin.user
        easyverein = sociallogin.account.provider == EASYVEREIN_PROVIDER
        claims = self.check_easyverein_login(request, sociallogin) if easyverein else {}

        # Skip processing if user already has an ID (already exists)
        if user.id:
            self.sync_easyverein(request, user, sociallogin)
            return

        # Skip processing if no email provided by social provider
        if not user.email:
            return

        if easyverein:
            # EasyVerein does not verify email addresses: link by email only for trusted organizations
            if not is_trusted_org(get_claim_org(claims)):
                return
        elif sociallogin.account.extra_data.get("email_verified") is False:
            # Never link to an existing account on an email the provider states as unverified
            return

        # Look for existing user with matching email address (case-insensitive),
        # preferring an exact match, then the oldest account
        email = user.email.strip()
        candidates = User.objects.filter(email__iexact=email).order_by("id")
        existing_user = candidates.filter(email=email).first() or candidates.first()
        if not existing_user:
            # No existing user found - let normal signup process continue
            logger.debug(
                "No existing user found for email %s - proceeding with signup",
                sociallogin.account.extra_data.get("email"),
            )
            return

        # Connect the social account to the existing user
        sociallogin.connect(request, existing_user)

        # Update member profile with social login information
        self.update_member(existing_user, sociallogin)
        self.sync_easyverein(request, existing_user, sociallogin)

    def save_user(self, request: HttpRequest, sociallogin: SocialLogin, form: Form | None = None) -> User:
        """Save new user from social login."""
        # Create the base user instance using parent implementation
        user = super().save_user(request, sociallogin, form)

        # Update member profile with additional data from social login
        self.update_member(user, sociallogin)
        self.sync_easyverein(request, user, sociallogin)

        return user

    def get_login_redirect_url(self, request: HttpRequest) -> str:
        """Get redirect URL after social login with proper subdomain handling."""
        # Use common helper method for subdomain-aware redirect logic
        redirect_url = _get_redirect_url_with_subdomain_support(request)

        # If helper returned a URL, use it; otherwise use LOGIN_REDIRECT_URL setting
        if redirect_url is not None:
            return redirect_url

        # Default: use Django's LOGIN_REDIRECT_URL setting or reverse lookup
        return settings.LOGIN_REDIRECT_URL if hasattr(settings, "LOGIN_REDIRECT_URL") else reverse("home")


class MyAccountAdapter(DefaultAccountAdapter):
    """Custom account adapter for LarpManager.

    Handles redirect URLs for logins and first-time signups (including social OAuth
    signups). Uses the same logic as MySocialAccountAdapter to respect the 'next'
    parameter and enable token-based cross-subdomain authentication.
    """

    def get_signup_redirect_url(self, request: HttpRequest) -> str:
        """Get redirect URL after signup (first-time social login)."""
        # Use common helper method for subdomain-aware redirect logic
        redirect_url = _get_redirect_url_with_subdomain_support(request)

        # If helper returned a URL, use it; otherwise use default behavior
        return redirect_url if redirect_url is not None else super().get_signup_redirect_url(request)

    def get_login_redirect_url(self, request: HttpRequest) -> str:
        """Get redirect URL after login, respecting the originating subdomain.

        allauth resolves the post-login redirect through the account adapter (not
        the social one), so this override is what keeps a social login that lost
        its session state from landing on the main domain.
        """
        # Use common helper method for subdomain-aware redirect logic
        redirect_url = _get_redirect_url_with_subdomain_support(request)

        # If helper returned a URL, use it; otherwise use default behavior
        return redirect_url if redirect_url is not None else super().get_login_redirect_url(request)
