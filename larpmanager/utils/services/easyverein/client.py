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

import hashlib
import logging
import re
import time
from contextlib import contextmanager
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.core.cache import cache
from django.db import connection

from larpmanager.cache.config import get_association_config, save_single_config_by_id
from larpmanager.cache.feature import get_association_features
from larpmanager.models.association import Association

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

EASYVEREIN_HOST = "easyverein.com"
EASYVEREIN_API_BASE = f"https://{EASYVEREIN_HOST}/api"
EASYVEREIN_API_VERSION_RE = re.compile(r"^v\d+(\.\d+)*$")
EASYVEREIN_TIMEOUT = 30
EASYVEREIN_INTERACTIVE_TIMEOUT = 5
EASYVEREIN_PAGE_LIMIT = 100
EASYVEREIN_MAX_RETRIES = 3
EASYVEREIN_MAX_RETRY_WAIT = 60
EASYVEREIN_TOKEN_CONFIG = "easyverein_api_token"  # noqa: S105  # config name, not a secret
EASYVEREIN_ORGS_CONFIG = "easyverein_orgs"
# After a failure, pages do not ask the organizations of the same token again for this time
EASYVEREIN_ORGS_RETRY_SECONDS = 60
EASYVEREIN_OIDC_CLIENT_CONFIG = "easyverein_oidc_client_id"
EASYVEREIN_OIDC_SECRET_CONFIG = "easyverein_oidc_secret"  # noqa: S105  # config name, not a secret
# Configs stored encrypted with the organization key, never shown back
EASYVEREIN_SECRET_CONFIGS = (EASYVEREIN_TOKEN_CONFIG, EASYVEREIN_OIDC_SECRET_CONFIG)


class EasyvereinError(Exception):
    """Raised when the EasyVerein API cannot be reached or returns an error, with its HTTP status if any."""

    def __init__(self, message: str = "", *, status: int | None = None) -> None:
        """Store the HTTP status of the response, None if there was no response."""
        super().__init__(message)
        self.status = status

    @property
    def is_not_found(self) -> bool:
        """Return whether the requested object does not exist in EasyVerein."""
        return self.status == HTTPStatus.NOT_FOUND


@contextmanager
def exclusive_lock(name: str, object_id: int) -> Iterator[bool]:
    """Yield whether this process is the only one working on an object; never waits for another one.

    A database advisory lock: it holds no row and needs no open transaction, so it can be kept during
    slow requests, and it is released by the database if the process dies.
    """
    key = f"easyverein:{name}:{object_id}"
    # In a transaction the lock lasts until its end: a failed transaction could not release it
    in_transaction = connection.in_atomic_block
    function = "pg_try_advisory_xact_lock" if in_transaction else "pg_try_advisory_lock"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {function}(hashtextextended(%s, 0))", [key])
        acquired = cursor.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired and not in_transaction:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])


class EasyvereinBusyError(EasyvereinError):
    """Raised when another process is already synchronizing the same object."""


def is_easyverein_active(association_id: int) -> bool:
    """Return whether the organization has the feature enabled and its API token set."""
    if "easyverein" not in get_association_features(association_id):
        return False
    return bool(get_association_config(association_id, EASYVEREIN_TOKEN_CONFIG))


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


def decrypt_association_secret(association_id: int, config_name: str, *, bypass_cache: bool = False) -> str:
    """Return a secret config of an organization decrypted with its key, or an empty string."""
    encrypted = get_association_config(association_id, config_name, bypass_cache=bypass_cache)
    if not encrypted:
        return ""
    try:
        return _get_cipher(association_id).decrypt(encrypted.encode()).decode()
    except InvalidToken:
        logger.warning("Cannot decrypt %s of association %s", config_name, association_id)
        return ""


def get_association_token(association_id: int, *, bypass_cache: bool = False) -> str:
    """Return the decrypted API token set by an organization, or an empty string."""
    return decrypt_association_secret(association_id, EASYVEREIN_TOKEN_CONFIG, bypass_cache=bypass_cache)


def get_easyverein_orgs(association_id: int, *, interactive: bool = True) -> list[str]:
    """Return the ids of the EasyVerein organizations reached by the token of an organization (its own first).

    Asked to the API once and stored; saving a new token clears them. Empty if they cannot be told now:
    background tasks, not interactive, wait for slow replies and rate limits before giving up, while
    pages do not ask again right after a failure.
    """
    stored = str(get_association_config(association_id, EASYVEREIN_ORGS_CONFIG) or "")
    if stored:
        return stored.split(",")
    if not is_easyverein_active(association_id):
        return []
    # By token: the failure of an old one does not count for the one replacing it
    token = str(get_association_config(association_id, EASYVEREIN_TOKEN_CONFIG))
    failed_key = f"easyverein_orgs_failed_{association_id}_{hashlib.sha256(token.encode()).hexdigest()[:16]}"
    if interactive and cache.get(failed_key):
        return []
    try:
        data = EasyvereinClient(association_id, interactive=interactive).get("organization", {"query": "{id}"})
    except EasyvereinError as err:
        logger.warning("Cannot load the EasyVerein organization of association %s: %s", association_id, err)
        cache.set(failed_key, 1, EASYVEREIN_ORGS_RETRY_SECONDS)
        return []
    if isinstance(data, dict):
        data = data.get("results", [data] if data.get("id") else [])
    orgs = [str(org["id"]) for org in data or [] if isinstance(org, dict) and org.get("id")]
    if orgs:
        save_single_config_by_id(Association, association_id, EASYVEREIN_ORGS_CONFIG, ",".join(orgs))
    else:
        cache.set(failed_key, 1, EASYVEREIN_ORGS_RETRY_SECONDS)
    return orgs


def get_org_client(org: str, *, interactive: bool = True) -> EasyvereinClient | None:
    """Return the client of an organization whose token reaches the given EasyVerein organization."""
    if not org:
        return None
    for association_id in Association.objects.order_by("id").values_list("id", flat=True):
        if not is_easyverein_active(association_id):
            continue
        if org not in get_easyverein_orgs(association_id, interactive=interactive):
            continue
        try:
            return EasyvereinClient(association_id, interactive=interactive)
        except EasyvereinError as err:
            logger.warning("EasyVerein client of association %s not usable: %s", association_id, err)
    return None


class EasyvereinClient:
    """Minimal EasyVerein API client bound to one organization.

    Handles bearer authentication, the automatic token refresh signalled by the
    ``tokenRefreshNeeded`` response header, rate limiting and pagination.
    """

    def __init__(self, association_id: int, *, interactive: bool = False) -> None:
        """Load API version and token of the organization; the host is always EasyVerein itself.

        An interactive client (used while a page is loading) has a short timeout and does not
        wait for rate limits, failing instead.
        """
        self.association_id = association_id
        self.interactive = interactive
        self.timeout = EASYVEREIN_INTERACTIVE_TIMEOUT if interactive else EASYVEREIN_TIMEOUT
        self.max_retries = 0 if interactive else EASYVEREIN_MAX_RETRIES
        version = str(get_association_config(association_id, "easyverein_api_version") or "").strip().strip("/")
        if not EASYVEREIN_API_VERSION_RE.match(version):
            msg = f"Invalid EasyVerein API version {version!r} for association {association_id}"
            raise EasyvereinError(msg)
        self.base_url = f"{EASYVEREIN_API_BASE}/{version}"
        self.token = get_association_token(association_id)
        if not self.token:
            msg = f"EasyVerein token not configured for association {association_id}"
            raise EasyvereinError(msg)
        self.session = requests.Session()

    @property
    def org(self) -> str:
        """Return the id of the EasyVerein organization of the token, empty if unknown."""
        orgs = get_easyverein_orgs(self.association_id, interactive=self.interactive)
        return orgs[0] if orgs else ""

    def require_org(self) -> str:
        """Return the id of the EasyVerein organization of the token.

        Raises:
            EasyvereinError: It cannot be told now, so neither can who is a member of it.

        """
        org = self.org
        if not org:
            msg = f"EasyVerein organization of association {self.association_id} unknown"
            raise EasyvereinError(msg)
        return org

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
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.request(
                    method,
                    url,
                    params=params,
                    json=payload,
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=self.timeout,
                )
            except requests.RequestException as err:
                msg = f"EasyVerein {method} {path} failed: {err}"
                raise EasyvereinError(msg) from err

            if response.status_code == HTTPStatus.TOO_MANY_REQUESTS and attempt < self.max_retries:
                time.sleep(self._retry_wait(response))
                continue
            break

        if response.status_code == HTTPStatus.UNAUTHORIZED and self._reload_token():
            return self.request(method, path, params=params, payload=payload, refresh=refresh)

        if refresh and response.headers.get("tokenRefreshNeeded", "").lower() in ("true", "1"):
            try:
                self.refresh_token()
            except EasyvereinError:
                # The request itself was performed: its result must reach the caller
                logger.exception("EasyVerein token refresh failed for association %s", self.association_id)

        if response.status_code >= HTTPStatus.BAD_REQUEST:
            msg = f"EasyVerein {method} {path} returned {response.status_code}: {response.text[:500]}"
            raise EasyvereinError(msg, status=response.status_code)

        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as err:
            msg = f"EasyVerein {method} {path} returned no JSON: {response.text[:200]}"
            raise EasyvereinError(msg) from err

    @staticmethod
    def _retry_wait(response: requests.Response) -> int:
        """Return the seconds to wait before retrying a rate limited request."""
        try:
            wait = int(response.headers.get("Retry-After", EASYVEREIN_MAX_RETRY_WAIT))
        except ValueError:
            wait = EASYVEREIN_MAX_RETRY_WAIT
        return max(1, min(wait, EASYVEREIN_MAX_RETRY_WAIT))

    def _reload_token(self) -> bool:
        """Take the stored token again if another process replaced it meanwhile; return whether it changed."""
        token = get_association_token(self.association_id, bypass_cache=True)
        if not token or token == self.token:
            return False
        self.token = token
        return True

    def refresh_token(self) -> None:
        """Replace the stored token with a new one, unless another process does it or already did."""
        with exclusive_lock("token", self.association_id) as acquired:
            if acquired and not self._reload_token():
                self._request_new_token()

    def _request_new_token(self) -> None:
        """Store the token returned by the refresh endpoint."""
        data = self.request("GET", "refresh-token", refresh=False) or {}
        new_token = next((data[key] for key in ("Bearer", "token", "key") if data.get(key)), None)
        if not new_token:
            logger.warning("EasyVerein token refresh returned no token for association %s", self.association_id)
            return
        if new_token != self.token:
            self.token = new_token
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
