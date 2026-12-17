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

"""Settings of installations running LarpManager on their own servers.

A single-organization installation sets ``SINGLE_ORGANIZATION`` (formerly ``SLUG_ASSOC``) to the slug
of its organization: every request loads that organization. A multi-organization installation sets
``MULTI_ORGANIZATION = True``: its main domain shows the directory of its organizations instead of the
LarpManager presentation pages. The two modes exclude each other.
The mail sender and the domain of delegated accounts apply to every installation.
"""

from __future__ import annotations

from functools import wraps
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import Http404
from django.templatetags.static import static

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.http import HttpRequest, HttpResponse


def single_organization_slug() -> str | None:
    """Return the slug of the organization of a single-organization installation, or None."""
    return getattr(settings, "SINGLE_ORGANIZATION", None) or getattr(settings, "SLUG_ASSOC", None)


def is_multi_organization() -> bool:
    """Return whether the installation hosts several organizations, listed on its main domain."""
    return bool(getattr(settings, "MULTI_ORGANIZATION", False))


def is_self_hosted(request: HttpRequest) -> bool:
    """Return whether the request is served by an installation running on its own servers.

    Development and test environments set ``SINGLE_ORGANIZATION`` too, so there it does not count.
    """
    if is_multi_organization():
        return True
    return bool(single_organization_slug()) and request.enviro not in ("dev", "test")


def presentation_page(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """Serve a page presenting the LarpManager service only on larpmanager.com, not found on self-hosted ones."""

    @wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if is_self_hosted(request):
            raise Http404
        return view(request, *args, **kwargs)

    return wrapper


def check_installation_mode() -> None:
    """Raise ImproperlyConfigured if the installation settings are inconsistent.

    The single and the multi-organization modes exclude each other, and a privacy policy turned on
    with ``MAIN_SITE_GDPR`` needs either an external one or the controller and its contact.
    """
    if is_multi_organization() and single_organization_slug():
        msg = "SINGLE_ORGANIZATION (or SLUG_ASSOC) and MULTI_ORGANIZATION cannot be set together: remove one of them"
        raise ImproperlyConfigured(msg)

    if (
        is_multi_organization()
        and getattr(settings, "MAIN_SITE_GDPR", False)
        and not getattr(settings, "MAIN_SITE_PRIVACY_URL", "")
        and not (
            getattr(settings, "MAIN_SITE_PRIVACY_CONTROLLER", "") and getattr(settings, "MAIN_SITE_PRIVACY_EMAIL", "")
        )
    ):
        msg = "MAIN_SITE_GDPR needs MAIN_SITE_PRIVACY_URL, or MAIN_SITE_PRIVACY_CONTROLLER and MAIN_SITE_PRIVACY_EMAIL"
        raise ImproperlyConfigured(msg)


def default_mail_sender() -> tuple[str, str]:
    """Return address and name of the installation sender, or empty strings to use the larpmanager.com ones."""
    return getattr(settings, "MAIL_DEFAULT_SENDER", ""), getattr(settings, "MAIL_DEFAULT_SENDER_NAME", "")


def delegated_email_domain() -> str:
    """Return the domain of the addresses given to delegated accounts, which have no mailbox of their own."""
    return getattr(settings, "DELEGATED_EMAIL_DOMAIN", "") or "larpmanager.com"


def main_site() -> dict | None:
    """Return title, logo, favicon and legal links of the main site of a multi-organization installation, or None.

    The privacy policy is linked, and the installation one shown, only with ``MAIN_SITE_GDPR``.
    """
    if not is_multi_organization():
        return None
    return {
        "title": getattr(settings, "MAIN_SITE_TITLE", "") or "LarpManager",
        "imprint_url": getattr(settings, "MAIN_SITE_IMPRINT_URL", ""),
        "gdpr": bool(getattr(settings, "MAIN_SITE_GDPR", False)),
        "privacy_url": getattr(settings, "MAIN_SITE_PRIVACY_URL", ""),
        "logo": _asset_url(getattr(settings, "MAIN_SITE_LOGO", "")),
        "favicon": _asset_url(getattr(settings, "MAIN_SITE_FAVICON", "")),
    }


def _asset_url(value: str) -> str:
    """Return the URL of an image setting: a URL or absolute path as is, otherwise a static file path."""
    if not value:
        return ""
    if value.startswith(("http://", "https://", "/")):
        return value
    return static(value)


def main_site_privacy() -> dict | None:
    """Return the data of the privacy policy of a multi-organization installation with GDPR on, or None.

    The policy names the installation as controller, its supervisory authority and the
    service providers processing the data on its behalf.
    """
    if not is_multi_organization() or not getattr(settings, "MAIN_SITE_GDPR", False):
        return None
    controller = getattr(settings, "MAIN_SITE_PRIVACY_CONTROLLER", "")
    return {
        "controller": controller,
        "controller_name": controller.splitlines()[0] if controller else "",
        "email": getattr(settings, "MAIN_SITE_PRIVACY_EMAIL", ""),
        "servers_location": getattr(settings, "MAIN_SITE_PRIVACY_SERVERS_LOCATION", ""),
        "authority_name": getattr(settings, "MAIN_SITE_PRIVACY_AUTHORITY_NAME", ""),
        "authority_url": getattr(settings, "MAIN_SITE_PRIVACY_AUTHORITY_URL", ""),
        "processors": list(getattr(settings, "MAIN_SITE_PRIVACY_PROCESSORS", [])),
        "updated": getattr(settings, "MAIN_SITE_PRIVACY_UPDATED", ""),
    }
