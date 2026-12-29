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

"""Login with EasyVerein (OpenID Connect), with the OAuth2 application of each organization.

An EasyVerein OAuth2 application only lets in the members of the EasyVerein organization
that created it, so each organization sets its own client id and secret. The login starts
and ends on the main domain: the organization is taken from the page the login comes from
and kept in the session for the callback.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from allauth.socialaccount.models import SocialApp
from django.conf import settings as conf_settings
from django.contrib.auth.models import User
from django.db.models import Q

from larpmanager.cache.config import get_association_config
from larpmanager.cache.feature import get_association_features
from larpmanager.models.association import Association
from larpmanager.utils.services.easyverein.client import (
    EASYVEREIN_OIDC_CLIENT_CONFIG,
    EASYVEREIN_OIDC_SECRET_CONFIG,
    get_easyverein_orgs,
)
from larpmanager.utils.services.secrets import decrypt_association_secret

if TYPE_CHECKING:
    from django.http import HttpRequest

logger = logging.getLogger(__name__)

EASYVEREIN_PROVIDER = "easyverein"
EASYVEREIN_OIDC_SERVER_URL = "https://easyverein.com/oauth2/.well-known/openid-configuration"
# myself and custom carry member id, organization, groups and profile data
EASYVEREIN_OIDC_SCOPES = ["openid", "profile", "myself", "custom"]
EASYVEREIN_OIDC_SESSION_KEY = "easyverein_oidc_association"
# Pages of a login already started, served by the main domain: the callback, and the form asking for another email
LOGIN_RUNNING_URL_NAMES = ("openid_connect_callback", "socialaccount_signup")
AFTER_LOGIN_SLUG_RE = re.compile(r"/after_login/(?P<slug>[\w-]+)/")


def is_easyverein_login_enabled(association_id: int | None) -> bool:
    """Return whether the organization offers the login with EasyVerein."""
    if not association_id or "easyverein" not in get_association_features(association_id):
        return False
    return bool(
        get_association_config(association_id, EASYVEREIN_OIDC_CLIENT_CONFIG)
        and get_association_config(association_id, EASYVEREIN_OIDC_SECRET_CONFIG)
    )


def build_easyverein_app(association_id: int) -> SocialApp | None:
    """Return the (unsaved) OpenID Connect app of the EasyVerein login of an organization."""
    if not is_easyverein_login_enabled(association_id):
        return None
    secret = decrypt_association_secret(association_id, EASYVEREIN_OIDC_SECRET_CONFIG)
    if not secret:
        return None
    return SocialApp(
        provider="openid_connect",
        provider_id=EASYVEREIN_PROVIDER,
        name="EasyVerein",
        client_id=get_association_config(association_id, EASYVEREIN_OIDC_CLIENT_CONFIG),
        secret=secret,
        settings={"server_url": EASYVEREIN_OIDC_SERVER_URL, "scope": EASYVEREIN_OIDC_SCOPES},
    )


def _association_from_next(request: HttpRequest) -> int | None:
    """Return the organization of the /after_login/<slug>/ page the login returns to."""
    next_url = request.GET.get("next") or request.POST.get("next") or ""
    match = AFTER_LOGIN_SLUG_RE.search(next_url)
    if not match:
        return None
    return Association.objects.filter(slug=match["slug"]).values_list("id", flat=True).first()


def get_login_association_id(request: HttpRequest | None) -> int | None:
    """Return the organization whose EasyVerein login is running.

    At the start it is the organization of the page the login comes from (or of the
    current domain), remembered in the session; in the following pages it is the remembered one.
    """
    if request is None:
        return None
    session = getattr(request, "session", None)
    match = getattr(request, "resolver_match", None)
    if match is not None and match.url_name in LOGIN_RUNNING_URL_NAMES:
        return session.get(EASYVEREIN_OIDC_SESSION_KEY) if session is not None else None
    association_id = _association_from_next(request) or (getattr(request, "association", None) or {}).get("id")
    if association_id and session is not None:
        session[EASYVEREIN_OIDC_SESSION_KEY] = association_id
    return association_id


def easyverein_login_apps(request: HttpRequest | None) -> list[SocialApp]:
    """Return the EasyVerein app of the login running in the request.

    Without a request (e.g. showing the connected accounts), the app of any organization
    with the login is returned, only used to describe the provider.
    """
    association_id = get_login_association_id(request)
    if association_id:
        app = build_easyverein_app(association_id)
        return [app] if app else []
    for candidate in Association.objects.order_by("id").values_list("id", flat=True):
        app = build_easyverein_app(candidate)
        if app:
            return [app]
    return []


def get_claim_org(claims: dict[str, Any]) -> str:
    """Return the id of the EasyVerein organization of the member that logged in."""
    myself = claims.get("myself") or {}
    return str(myself.get("org") or claims.get("org") or "")


def is_login_org_valid(request: HttpRequest | None, claims: dict[str, Any]) -> bool:
    """Return whether the login comes from the EasyVerein organization of the login application.

    Checked against the organizations reached by the API token of the organization: without a
    token, or while they cannot be read, no login is accepted.
    """
    association_id = get_login_association_id(request)
    org = get_claim_org(claims)
    if not association_id or not org:
        return False
    return org in get_easyverein_orgs(association_id)


def is_trusted_org(org: str) -> bool:
    """Return whether the email addresses of an EasyVerein organization may be used to link existing accounts.

    EasyVerein does not tell whether an email address is verified, and the admins of an
    organization can set any address on its members: only the organizations listed in the
    EASYVEREIN_TRUSTED_ORGS setting are trusted.
    """
    trusted = {str(value) for value in getattr(conf_settings, "EASYVEREIN_TRUSTED_ORGS", []) or []}
    return bool(org) and org in trusted


def get_email_owners(email: str) -> list[User]:
    """Return the first users (at most two) having the email address.

    Secondary addresses count only when verified, since any user can add the one of somebody else.
    """
    return list(
        User.objects.filter(Q(email__iexact=email) | Q(emailaddress__email__iexact=email, emailaddress__verified=True))
        .distinct()
        .order_by("id")[:2]
    )


def is_signup_email_available(email: str) -> bool:
    """Return whether a new EasyVerein account can use the email, also as its username."""
    return bool(email) and not get_email_owners(email) and not User.objects.filter(username__iexact=email).exists()
