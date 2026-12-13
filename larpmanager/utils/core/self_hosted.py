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

"""Settings of installations hosting LarpManager themselves, for their own organizations.

A self-hosted installation (``SELF_HOSTED = True``) can send the mails of the organizations
without their own mail server from the account of its mail server, and shows on its main
domain the directory of its organizations instead of the LarpManager presentation pages.
"""

from __future__ import annotations

from django.conf import settings
from django.templatetags.static import static


def is_self_hosted() -> bool:
    """Return whether the installation is self-hosted."""
    return bool(getattr(settings, "SELF_HOSTED", False))


def self_hosted_mail_sender() -> tuple[str, str]:
    """Return address and name of the installation sender, or empty strings if not self-hosted."""
    if not is_self_hosted():
        return "", ""
    return getattr(settings, "SELF_HOSTED_MAIL_SENDER", ""), getattr(settings, "SELF_HOSTED_MAIL_SENDER_NAME", "")


def delegated_email_domain() -> str:
    """Return the domain of the addresses given to delegated accounts, which have no mailbox of their own."""
    if is_self_hosted() and getattr(settings, "SELF_HOSTED_DELEGATED_EMAIL_DOMAIN", ""):
        return settings.SELF_HOSTED_DELEGATED_EMAIL_DOMAIN
    return "larpmanager.com"


def self_hosted_site() -> dict | None:
    """Return title, logo, favicon and legal links of the main site of a self-hosted installation, or None."""
    if not is_self_hosted():
        return None
    return {
        "title": getattr(settings, "SELF_HOSTED_TITLE", "") or "LarpManager",
        "imprint_url": getattr(settings, "SELF_HOSTED_IMPRINT_URL", ""),
        "privacy_url": getattr(settings, "SELF_HOSTED_PRIVACY_URL", ""),
        "logo": _asset_url(getattr(settings, "SELF_HOSTED_LOGO", "")),
        "favicon": _asset_url(getattr(settings, "SELF_HOSTED_FAVICON", "")),
    }


def _asset_url(value: str) -> str:
    """Return the URL of an image setting: a URL or absolute path as is, otherwise a static file path."""
    if not value:
        return ""
    if value.startswith(("http://", "https://", "/")):
        return value
    return static(value)


def self_hosted_privacy() -> dict | None:
    """Return the data of the privacy policy of a self-hosted installation, or None if not self-hosted.

    The policy names the installation as controller, its supervisory authority and the
    service providers processing the data on its behalf.
    """
    if not is_self_hosted():
        return None
    controller = getattr(settings, "SELF_HOSTED_PRIVACY_CONTROLLER", "")
    return {
        "controller": controller,
        "controller_name": controller.splitlines()[0] if controller else "",
        "email": getattr(settings, "SELF_HOSTED_PRIVACY_EMAIL", ""),
        "authority_name": getattr(settings, "SELF_HOSTED_PRIVACY_AUTHORITY_NAME", ""),
        "authority_url": getattr(settings, "SELF_HOSTED_PRIVACY_AUTHORITY_URL", ""),
        "processors": list(getattr(settings, "SELF_HOSTED_PRIVACY_PROCESSORS", [])),
        "updated": getattr(settings, "SELF_HOSTED_PRIVACY_UPDATED", ""),
    }
