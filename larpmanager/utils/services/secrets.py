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

"""Encryption of the secret configs of an organization and of its events, with the organization key."""

from __future__ import annotations

import logging

from cryptography.fernet import Fernet, InvalidToken

from larpmanager.cache.config import get_association_config
from larpmanager.models.association import Association

logger = logging.getLogger(__name__)


def _get_key(association_id: int) -> bytes | None:
    """Return the encryption key of an organization, if any."""
    key = Association.objects.values_list("key", flat=True).get(pk=association_id)
    return bytes(key) if key else None


def encrypt_secret(association_id: int, value: str) -> str:
    """Encrypt a value with the organization key, creating the key if missing."""
    key = _get_key(association_id)
    if not key:
        Association.objects.filter(pk=association_id, key__isnull=True).update(key=Fernet.generate_key())
        key = _get_key(association_id)
    return Fernet(key).encrypt(value.encode()).decode()


def decrypt_secret(association_id: int, stored: str | None) -> str:
    """Decrypt a value with the organization key, returning an empty string if it is not possible."""
    if not stored:
        return ""
    key = _get_key(association_id)
    try:
        if key:
            return Fernet(key).decrypt(str(stored).encode()).decode()
    except InvalidToken:
        pass
    logger.warning("Cannot decrypt a secret of association %s", association_id)
    return ""


def decrypt_association_secret(association_id: int, config_name: str, *, bypass_cache: bool = False) -> str:
    """Return a secret config of an organization decrypted, or an empty string."""
    return decrypt_secret(
        association_id, get_association_config(association_id, config_name, bypass_cache=bypass_cache)
    )
