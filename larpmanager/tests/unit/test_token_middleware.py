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

"""Tests for TokenAuthMiddleware.

Verifies the redirect that strips the 'token' parameter always stays on the
current host, so crafted paths cannot turn it into an open redirect.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.contrib.sessions.backends.cache import SessionStore
from django.http import HttpResponse
from django.test import RequestFactory

from larpmanager.middleware.token import TokenAuthMiddleware


class TestTokenAuthMiddleware:
    """Test the clean-URL redirect issued by TokenAuthMiddleware."""

    @pytest.fixture(autouse=True)
    def _allow_test_host(self, settings: Any) -> None:
        settings.ALLOWED_HOSTS = ["testserver"]

    @staticmethod
    def _call(path: str) -> HttpResponse:
        middleware = TokenAuthMiddleware(get_response=lambda request: HttpResponse("ok"))
        request = RequestFactory().get(path)
        request.session = SessionStore()
        return middleware(request)

    @pytest.mark.parametrize(
        "path",
        [
            "//evil.com/?token=x",
            "/\\evil.com/?token=x",
            "/%2F%2Fevil.com/?token=x",
        ],
    )
    def test_protocol_relative_path_redirects_home(self, path: str) -> None:
        """A path that would resolve to another host redirects to the site root."""
        response = self._call(path)

        assert response.status_code == 302
        assert response.url == "/"

    def test_token_removed_and_other_params_kept(self) -> None:
        """The token is dropped from the redirect while the rest of the query is kept."""
        response = self._call("/event/?a=1&token=x&b=2")

        assert response.status_code == 302
        assert response.url == "/event/?a=1&b=2"

    def test_no_token_passes_through(self) -> None:
        """Requests without a token reach the next handler unchanged."""
        response = self._call("//evil.com/")

        assert response.status_code == 200
        assert response.content == b"ok"
