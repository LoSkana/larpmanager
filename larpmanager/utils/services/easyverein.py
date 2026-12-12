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

"""Integration with the EasyVerein association management REST API."""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import time
from http import HTTPStatus
from typing import Any
from urllib.parse import urlparse

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings as conf_settings

from larpmanager.cache.config import get_association_config, get_config, save_config, save_single_config_by_id
from larpmanager.cache.feature import get_association_features
from larpmanager.models.association import Association

logger = logging.getLogger(__name__)

EASYVEREIN_TIMEOUT = 30
EASYVEREIN_PAGE_LIMIT = 100
EASYVEREIN_MAX_RETRIES = 3
EASYVEREIN_MAX_RETRY_WAIT = 60
EASYVEREIN_TOKEN_CONFIG = "easyverein_api_token"  # noqa: S105  # config name, not a secret


class EasyvereinError(Exception):
    """Raised when the EasyVerein API cannot be reached or returns an error."""


INSTANCE_TOKEN_CONFIG = "easyverein_instance_api_token"  # noqa: S105  # config name, not a secret
INSTANCE_TOKEN_SEED_CONFIG = "easyverein_instance_api_token_seed"  # noqa: S105  # config name, not a secret


def is_easyverein_active(association_id: int) -> bool:
    """Return whether the organization has the feature enabled and an API token (its own or the instance one)."""
    if "easyverein" not in get_association_features(association_id):
        return False
    return bool(get_association_config(association_id, EASYVEREIN_TOKEN_CONFIG) or get_instance_token())


def _instance_cipher() -> Fernet:
    """Return the Fernet cipher of the instance-wide token, derived from the secret key."""
    digest = hashlib.sha256(f"easyverein-instance-token:{conf_settings.SECRET_KEY}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def save_instance_token(token: str) -> None:
    """Store the instance-wide API token, encrypted."""
    save_config(INSTANCE_TOKEN_CONFIG, _instance_cipher().encrypt(token.encode()).decode())


def get_instance_token() -> str:
    """Return the instance-wide API token shared by the organizations without their own one.

    The ``EASYVEREIN_API_TOKEN`` setting seeds it: a seed not adopted yet replaces the
    stored token, while later refreshes are kept in the database only.
    """
    seed = getattr(conf_settings, "EASYVEREIN_API_TOKEN", "") or ""
    if seed:
        seed_hash = hashlib.sha256(seed.encode()).hexdigest()
        if get_config(INSTANCE_TOKEN_SEED_CONFIG) != seed_hash:
            save_instance_token(seed)
            save_config(INSTANCE_TOKEN_SEED_CONFIG, seed_hash)
            return seed
    encrypted = get_config(INSTANCE_TOKEN_CONFIG)
    if not encrypted:
        return ""
    try:
        return _instance_cipher().decrypt(encrypted.encode()).decode()
    except InvalidToken:
        logger.warning("Cannot decrypt the instance EasyVerein token")
        return ""


def _get_cipher(association_id: int) -> Fernet:
    """Return the Fernet cipher built on the organization encryption key."""
    key = Association.objects.values_list("key", flat=True).get(pk=association_id)
    if not key:
        msg = f"Association {association_id} has no encryption key"
        raise EasyvereinError(msg)
    return Fernet(bytes(key))


def encrypt_easyverein_token(association_id: int, token: str) -> str:
    """Encrypt an API token with the organization key."""
    return _get_cipher(association_id).encrypt(token.encode()).decode()


def save_easyverein_token(association_id: int, token: str) -> None:
    """Store the API token of an organization, encrypted."""
    save_single_config_by_id(
        Association, association_id, EASYVEREIN_TOKEN_CONFIG, encrypt_easyverein_token(association_id, token)
    )


def get_association_token(association_id: int) -> str:
    """Return the decrypted API token set by an organization, or an empty string."""
    encrypted = get_association_config(association_id, EASYVEREIN_TOKEN_CONFIG)
    if not encrypted:
        return ""
    try:
        return _get_cipher(association_id).decrypt(encrypted.encode()).decode()
    except InvalidToken:
        logger.warning("Cannot decrypt EasyVerein token of association %s", association_id)
        return ""


def get_easyverein_token(association_id: int) -> str:
    """Return the API token used for an organization: its own one, otherwise the instance one."""
    return get_association_token(association_id) or get_instance_token()


class EasyvereinClient:
    """Minimal EasyVerein API client bound to one organization.

    Handles bearer authentication, the automatic token refresh signalled by the
    ``tokenRefreshNeeded`` response header, rate limiting and pagination.
    """

    def __init__(self, association_id: int) -> None:
        """Load base URL and token of the organization."""
        self.association_id = association_id
        # The config form collapses "//", turning https://host into https:/host: restore it
        base_url = get_association_config(association_id, "easyverein_api_url").strip().rstrip("/")
        self.base_url = re.sub(r"^(https?):/+", r"\1://", base_url)
        self.token = get_association_token(association_id)
        self.instance_token = not self.token
        if self.instance_token:
            self.token = get_instance_token()
        if not self.token:
            msg = f"EasyVerein token not configured for association {association_id}"
            raise EasyvereinError(msg)
        self.session = requests.Session()

    def _url(self, path: str) -> str:
        """Build the absolute URL of an endpoint; absolute URLs must point to the configured host."""
        if path.startswith(("http://", "https://")):
            if urlparse(path).netloc != urlparse(self.base_url).netloc:
                msg = f"Refusing to call foreign host {path}"
                raise EasyvereinError(msg)
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        payload: dict | list | None = None,
        refresh: bool = True,
    ) -> Any:
        """Perform a request and return the decoded JSON body (None if empty)."""
        url = self._url(path)
        for attempt in range(EASYVEREIN_MAX_RETRIES + 1):
            try:
                response = self.session.request(
                    method,
                    url,
                    params=params,
                    json=payload,
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=EASYVEREIN_TIMEOUT,
                )
            except requests.RequestException as err:
                msg = f"EasyVerein {method} {path} failed: {err}"
                raise EasyvereinError(msg) from err

            if response.status_code == HTTPStatus.TOO_MANY_REQUESTS and attempt < EASYVEREIN_MAX_RETRIES:
                time.sleep(self._retry_wait(response))
                continue
            break

        if refresh and response.headers.get("tokenRefreshNeeded", "").lower() in ("true", "1"):
            self.refresh_token()

        if response.status_code >= HTTPStatus.BAD_REQUEST:
            msg = f"EasyVerein {method} {path} returned {response.status_code}: {response.text[:500]}"
            raise EasyvereinError(msg)

        if not response.content:
            return None
        return response.json()

    @staticmethod
    def _retry_wait(response: requests.Response) -> int:
        """Return the seconds to wait before retrying a rate limited request."""
        try:
            wait = int(response.headers.get("Retry-After", EASYVEREIN_MAX_RETRY_WAIT))
        except ValueError:
            wait = EASYVEREIN_MAX_RETRY_WAIT
        return max(1, min(wait, EASYVEREIN_MAX_RETRY_WAIT))

    def refresh_token(self) -> None:
        """Replace the stored token with the one returned by the refresh endpoint."""
        data = self.request("GET", "refresh-token", refresh=False) or {}
        new_token = next((data[key] for key in ("Bearer", "token", "key") if data.get(key)), None)
        if not new_token:
            logger.warning("EasyVerein token refresh returned no token for association %s", self.association_id)
            return
        if new_token != self.token:
            self.token = new_token
            if self.instance_token:
                save_instance_token(new_token)
            else:
                save_easyverein_token(self.association_id, new_token)

    def get(self, path: str, params: dict | None = None) -> Any:
        """Perform a GET request."""
        return self.request("GET", path, params=params)

    def post(self, path: str, payload: dict | list | None = None) -> Any:
        """Perform a POST request."""
        return self.request("POST", path, payload=payload)

    def patch(self, path: str, payload: dict | list | None = None) -> Any:
        """Perform a PATCH request."""
        return self.request("PATCH", path, payload=payload)

    def delete(self, path: str) -> Any:
        """Perform a DELETE request."""
        return self.request("DELETE", path)

    def get_all(self, path: str, params: dict | None = None) -> list[dict]:
        """Return all the results of a list endpoint, following the pagination."""
        query = {"limit": EASYVEREIN_PAGE_LIMIT, **(params or {})}
        results: list[dict] = []
        data = self.get(path, query)
        while True:
            if isinstance(data, list):
                results.extend(data)
                return results
            results.extend((data or {}).get("results", []))
            next_url = (data or {}).get("next")
            if not next_url:
                return results
            data = self.get(next_url)
