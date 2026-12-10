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

from typing import Any
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import override_settings

from larpmanager.cache.config import get_association_config, get_config, reset_association_configs, save_single_config
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.base import Feature
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.easyverein import (
    EASYVEREIN_TOKEN_CONFIG,
    INSTANCE_TOKEN_CONFIG,
    EasyvereinClient,
    EasyvereinError,
    get_easyverein_token,
    get_instance_token,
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
        self.assertEqual(get_easyverein_token(self.association.id), "old-token")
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
        self.assertEqual(get_easyverein_token(self.association.id), "new-token")

    def test_rate_limit_retry(self) -> None:
        """A 429 response is retried after the Retry-After delay."""
        client = EasyvereinClient(self.association.id)
        responses = [_response(429, body={}, headers={"Retry-After": "2"}), _response(body={"id": 1})]
        with (
            patch.object(client.session, "request", side_effect=responses),
            patch("larpmanager.utils.services.easyverein.time.sleep") as mock_sleep,
        ):
            self.assertEqual(client.get("member/1"), {"id": 1})
        mock_sleep.assert_called_once_with(2)

    def test_error_raises(self) -> None:
        """HTTP errors raise EasyvereinError."""
        client = EasyvereinClient(self.association.id)
        with (
            patch.object(client.session, "request", return_value=_response(404, body={"detail": "x"})),
            self.assertRaises(EasyvereinError),
        ):
            client.get("member/99")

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

    def test_missing_token(self) -> None:
        """A client cannot be built without a token."""
        self.association.configs.filter(name=EASYVEREIN_TOKEN_CONFIG).delete()
        reset_association_configs(self.association.id)
        self.assertFalse(is_easyverein_active(self.association.id))
        with self.assertRaises(EasyvereinError):
            EasyvereinClient(self.association.id)


class TestEasyvereinInstanceToken(BaseTestCase):
    """Test the instance-wide token shared by the organizations without their own one."""

    def setUp(self) -> None:
        """Enable the feature without an organization token."""
        super().setUp()
        cache.clear()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)

    def test_seeded_from_settings_and_encrypted(self) -> None:
        """The setting seeds the instance token, stored encrypted, and activates the organizations."""
        with override_settings(EASYVEREIN_API_TOKEN="seed-token"):
            assert get_instance_token() == "seed-token"
            assert "seed-token" not in get_config(INSTANCE_TOKEN_CONFIG)
            assert is_easyverein_active(self.association.id)
            assert EasyvereinClient(self.association.id).token == "seed-token"

    def test_refresh_kept_over_same_seed(self) -> None:
        """A refreshed instance token survives restarts with the same seed, a new seed replaces it."""
        with override_settings(EASYVEREIN_API_TOKEN="seed-token"):
            client = EasyvereinClient(self.association.id)
            responses = [
                _response(body={"id": 1}, headers={"tokenRefreshNeeded": "True"}),
                _response(body={"Bearer": "refreshed-token"}),
            ]
            with patch.object(client.session, "request", side_effect=responses):
                client.get("member/1")
            assert get_instance_token() == "refreshed-token"
            assert get_association_config(self.association.id, EASYVEREIN_TOKEN_CONFIG) == ""

        with override_settings(EASYVEREIN_API_TOKEN="new-seed"):
            assert get_instance_token() == "new-seed"

    def test_association_token_has_precedence(self) -> None:
        """An organization token is used instead of the instance one."""
        save_easyverein_token(self.association.id, "own-token")
        with override_settings(EASYVEREIN_API_TOKEN="seed-token"):
            client = EasyvereinClient(self.association.id)
        assert client.token == "own-token"
        assert not client.instance_token


class TestEasyvereinBaseUrl(BaseTestCase):
    """Test the API URL saved through the config form."""

    def test_collapsed_scheme_slashes_restored(self) -> None:
        """The config form turns https://host into https:/host; the client restores it."""
        association = self.get_association()
        save_easyverein_token(association.id, "token")
        save_single_config(association, "easyverein_api_url", "https:/easyverein.com/api/v2.0/")
        assert EasyvereinClient(association.id).base_url == "https://easyverein.com/api/v2.0"
