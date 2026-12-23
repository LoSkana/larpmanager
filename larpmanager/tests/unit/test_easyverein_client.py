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

"""Tests for the EasyVerein API client."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache

from larpmanager.cache.config import get_association_config, reset_association_configs, save_single_config
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.base import Feature
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.easyverein.client import (
    EASYVEREIN_TOKEN_CONFIG,
    EasyvereinClient,
    EasyvereinError,
    get_association_token,
    get_easyverein_orgs,
    get_org_client,
    is_easyverein_active,
    save_easyverein_token,
)


def _response(status: int = 200, body: Any = None, headers: dict | None = None) -> MagicMock:
    """Build a fake requests response."""
    response = MagicMock()
    response.status_code = status
    response.headers = headers or {}
    response.content = b"x" if body is not None else b""
    response.json.return_value = body
    response.text = str(body)
    return response


class TestEasyvereinClient(BaseTestCase):
    """Test token storage, authentication, refresh, rate limiting and pagination."""

    def setUp(self) -> None:
        """Enable the feature and store a token on the test organization."""
        super().setUp()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)
        save_easyverein_token(self.association.id, "old-token")

    def test_token_is_stored_encrypted(self) -> None:
        """The stored config value is not the plain token, but decrypts to it."""
        stored = get_association_config(self.association.id, EASYVEREIN_TOKEN_CONFIG)
        self.assertNotIn("old-token", stored)
        self.assertEqual(get_association_token(self.association.id), "old-token")
        self.assertTrue(is_easyverein_active(self.association.id))

    def test_requests_use_bearer_token(self) -> None:
        """Requests target the configured base URL with the bearer token."""
        client = EasyvereinClient(self.association.id)
        with patch.object(client.session, "request", return_value=_response(body={"id": 1})) as mock_request:
            self.assertEqual(client.get("member/1"), {"id": 1})

        args, kwargs = mock_request.call_args
        self.assertEqual(args, ("GET", "https://easyverein.com/api/v2.0/member/1"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer old-token")

    def test_token_refresh(self) -> None:
        """A tokenRefreshNeeded header replaces the stored token."""
        client = EasyvereinClient(self.association.id)
        responses = [
            _response(body={"id": 1}, headers={"tokenRefreshNeeded": "True"}),
            _response(body={"Bearer": "new-token"}),
        ]
        with patch.object(client.session, "request", side_effect=responses):
            client.get("member/1")

        self.assertEqual(client.token, "new-token")
        self.assertEqual(get_association_token(self.association.id), "new-token")

    def test_failed_token_refresh_keeps_the_result(self) -> None:
        """The result of a performed request is returned also if the token refresh after it fails."""
        client = EasyvereinClient(self.association.id)
        responses = [_response(body={"id": 5}, headers={"tokenRefreshNeeded": "true"}), requests.ConnectionError("x")]
        with patch.object(client.session, "request", side_effect=responses):
            self.assertEqual(client.post("event", {}), {"id": 5})
        self.assertEqual(client.token, "old-token")

    def test_token_replaced_by_another_process(self) -> None:
        """A client whose token was replaced meanwhile takes the stored one, and does not replace it again."""
        refused, told = EasyvereinClient(self.association.id), EasyvereinClient(self.association.id)
        save_easyverein_token(self.association.id, "newer")
        replies = [_response(401, {"detail": "invalid"}), _response(200, {"id": 1})]
        with patch.object(refused.session, "request", side_effect=replies) as mock_request:
            assert refused.get("member/1") == {"id": 1}
        assert mock_request.call_args.kwargs["headers"]["Authorization"] == "Bearer newer"

        reply = _response(200, {"id": 1}, {"tokenRefreshNeeded": "True"})
        with patch.object(told.session, "request", return_value=reply) as mock_request:
            told.get("member/1")
        mock_request.assert_called_once()
        assert told.token == "newer"

    def test_token_refreshed_by_one_process(self) -> None:
        """While another process refreshes the token, it is not refreshed twice."""
        client = EasyvereinClient(self.association.id)

        @contextmanager
        def busy(_name: str, _object_id: int) -> Iterator[bool]:
            yield False

        reply = _response(200, {"id": 1}, {"tokenRefreshNeeded": "True"})
        with (
            patch("larpmanager.utils.services.easyverein.client.exclusive_lock", new=busy),
            patch.object(client.session, "request", return_value=reply) as mock_request,
        ):
            client.get("member/1")
        mock_request.assert_called_once()

    def test_rate_limit_retry(self) -> None:
        """A 429 response is retried after the Retry-After delay."""
        client = EasyvereinClient(self.association.id)
        responses = [_response(429, body={}, headers={"Retry-After": "2"}), _response(body={"id": 1})]
        with (
            patch.object(client.session, "request", side_effect=responses),
            patch("larpmanager.utils.services.easyverein.client.time.sleep") as mock_sleep,
        ):
            self.assertEqual(client.get("member/1"), {"id": 1})
        mock_sleep.assert_called_once_with(2)

    def test_error_raises(self) -> None:
        """HTTP errors raise EasyvereinError."""
        client = EasyvereinClient(self.association.id)
        with (
            patch.object(client.session, "request", return_value=_response(404, body={"detail": "x"})),
            self.assertRaises(EasyvereinError) as raised,
        ):
            client.get("member/99")
        self.assertTrue(raised.exception.is_not_found)

    def test_get_all_follows_pagination(self) -> None:
        """All the pages of a list endpoint are collected."""
        client = EasyvereinClient(self.association.id)
        responses = [
            _response(body={"next": "https://easyverein.com/api/v2.0/member?page=2", "results": [{"id": 1}]}),
            _response(body={"next": None, "results": [{"id": 2}]}),
        ]
        with patch.object(client.session, "request", side_effect=responses) as mock_request:
            self.assertEqual(client.get_all("member"), [{"id": 1}, {"id": 2}])
        self.assertEqual(mock_request.call_args_list[0].kwargs["params"]["limit"], 100)

    def test_foreign_host_refused(self) -> None:
        """Pagination links to another host are never followed with the token."""
        client = EasyvereinClient(self.association.id)
        with self.assertRaises(EasyvereinError):
            client.get("https://evil.example.com/api/v2.0/member")

    def test_non_json_reply_raises(self) -> None:
        """A successful reply that is not JSON (e.g. an HTML maintenance page) raises EasyvereinError."""
        client = EasyvereinClient(self.association.id)
        response = _response(body="<html>maintenance</html>")
        response.json.side_effect = ValueError("Expecting value")
        with patch.object(client.session, "request", return_value=response), self.assertRaises(EasyvereinError):
            client.get("member/1")

    def test_interactive_client_does_not_wait(self) -> None:
        """An interactive client has a short timeout and fails on rate limits instead of waiting."""
        client = EasyvereinClient(self.association.id, interactive=True)
        assert (client.timeout, client.max_retries) == (5, 0)
        with (
            patch.object(
                client.session, "request", return_value=_response(429, body={}, headers={"Retry-After": "60"})
            ) as mock_request,
            patch("larpmanager.utils.services.easyverein.client.time.sleep") as mock_sleep,
            self.assertRaises(EasyvereinError),
        ):
            client.get("member/1")
        mock_sleep.assert_not_called()
        assert mock_request.call_args.kwargs["timeout"] == 5

    def test_organizations_asked_once(self) -> None:
        """The EasyVerein organizations of the token are asked once and stored; a client of the org is found."""
        with patch(
            "larpmanager.utils.services.easyverein.client.EasyvereinClient.get",
            return_value={"results": [{"id": 2143}, {"id": 2200}]},
        ) as mock_get:
            assert get_easyverein_orgs(self.association.id) == ["2143", "2200"]
            assert get_easyverein_orgs(self.association.id) == ["2143", "2200"]
        mock_get.assert_called_once()
        assert get_org_client("2143").association_id == self.association.id
        assert get_org_client("999") is None
        assert get_org_client("") is None

    def test_failed_organizations_not_asked_again_by_pages(self) -> None:
        """After a failure pages do not ask again at once, unless the token changes; background tasks do."""
        cache.clear()
        with patch(
            "larpmanager.utils.services.easyverein.client.EasyvereinClient.get", side_effect=EasyvereinError("down")
        ) as mock_get:
            assert get_easyverein_orgs(self.association.id) == []
            assert get_easyverein_orgs(self.association.id) == []
            assert mock_get.call_count == 1
            assert get_easyverein_orgs(self.association.id, interactive=False) == []
            assert mock_get.call_count == 2
            save_easyverein_token(self.association.id, "another")
            assert get_easyverein_orgs(self.association.id) == []
            assert mock_get.call_count == 3

    def test_missing_token(self) -> None:
        """A client cannot be built without a token."""
        self.association.configs.filter(name=EASYVEREIN_TOKEN_CONFIG).delete()
        reset_association_configs(self.association.id)
        self.assertFalse(is_easyverein_active(self.association.id))
        with self.assertRaises(EasyvereinError):
            EasyvereinClient(self.association.id)


class TestEasyvereinActivation(BaseTestCase):
    """Test that the integration needs the token of the organization itself."""

    def setUp(self) -> None:
        """Enable the feature without an organization token."""
        super().setUp()
        cache.clear()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)

    def test_inactive_without_own_token(self) -> None:
        """Without its own token an organization is not active and gets no client."""
        assert not is_easyverein_active(self.association.id)
        with self.assertRaises(EasyvereinError):
            EasyvereinClient(self.association.id)

    def test_active_with_own_token(self) -> None:
        """With its own token an organization is active and its client uses it."""
        save_easyverein_token(self.association.id, "own-token")
        assert is_easyverein_active(self.association.id)
        assert EasyvereinClient(self.association.id).token == "own-token"


class TestEasyvereinBaseUrl(BaseTestCase):
    """Test that the client always calls EasyVerein, only the API version being configurable."""

    def setUp(self) -> None:
        """Set a token on the organization."""
        super().setUp()
        self.association = self.get_association()
        save_easyverein_token(self.association.id, "token")

    def test_default_version(self) -> None:
        """Without a configured version the client uses v2.0 on the EasyVerein host."""
        assert EasyvereinClient(self.association.id).base_url == "https://easyverein.com/api/v2.0"

    def test_configured_version(self) -> None:
        """The configured version is used, surrounding slashes ignored."""
        save_single_config(self.association, "easyverein_api_version", "/v2.1/")
        assert EasyvereinClient(self.association.id).base_url == "https://easyverein.com/api/v2.1"

    def test_invalid_version_refused(self) -> None:
        """A version that is not of the form vN[.N] is refused, so no other path or host can be reached."""
        for version in ("../evil", "v2.0/../x", "https://evil.example/api", "2.0"):
            save_single_config(self.association, "easyverein_api_version", version)
            with self.assertRaises(EasyvereinError):
                EasyvereinClient(self.association.id)

    def test_foreign_absolute_url_refused(self) -> None:
        """Absolute URLs, e.g. pagination links, must point to EasyVerein."""
        client = EasyvereinClient(self.association.id)
        with self.assertRaises(EasyvereinError):
            client.get("https://evil.example/api/v2.0/member")
