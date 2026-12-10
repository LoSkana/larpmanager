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
without their own mail server from the account of its mail server.
"""

from __future__ import annotations

from django.conf import settings


def is_self_hosted() -> bool:
    """Return whether the installation is self-hosted."""
    return bool(getattr(settings, "SELF_HOSTED", False))


def self_hosted_mail_sender() -> tuple[str, str]:
    """Return address and name of the installation sender, or empty strings if not self-hosted."""
    if not is_self_hosted():
        return "", ""
    return getattr(settings, "SELF_HOSTED_MAIL_SENDER", ""), getattr(settings, "SELF_HOSTED_MAIL_SENDER_NAME", "")
