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

"""Tests for private media authorization, one-shot login tokens and client IP resolution."""

from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.http import Http404, HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve

from larpmanager.middleware.token import TokenAuthMiddleware
from larpmanager.utils.auth.sso import session_token_key
from larpmanager.utils.publication.api import get_client_ip


def _call(request: object) -> HttpResponse:
    """Resolve the request path and call the matched view."""
    route = resolve(request.path)
    return route.func(request, **route.kwargs)


class PrivateMediaTests(SimpleTestCase):
    """Private media is served only to the owner or an authorized administrator."""

    path = "/media/document/existing.pdf"

    def request_document(self, *, association_id: int = 1, member_id: int = 3) -> HttpResponse:
        """Request the private document as a signed-in member."""
        request = RequestFactory().get(self.path)
        request.association = {"id": association_id}
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=False, member=SimpleNamespace(pk=member_id))
        return _call(request)

    def test_owner_can_download_an_existing_file(self) -> None:
        """The owner receives the file inline, never cached."""
        file = Mock()
        file.open.return_value = BytesIO(b"private")
        with patch("larpmanager.views.media.Membership.objects.filter") as memberships:
            memberships.return_value.first.return_value = SimpleNamespace(member_id=3, document=file)
            response = self.request_document()
        memberships.assert_called_once_with(association_id=1, document="document/existing.pdf")
        self.addCleanup(response.close)
        assert b"".join(response.streaming_content) == b"private"
        assert "no-store" in response["Cache-Control"]
        assert "Content-Security-Policy" not in response

    def test_wrong_association_has_no_access(self) -> None:
        """A file of another association is not found."""
        with patch("larpmanager.views.media.Membership.objects.filter") as memberships:
            memberships.return_value.first.return_value = None
            with pytest.raises(Http404):
                self.request_document(association_id=2)
        memberships.assert_called_once_with(association_id=2, document="document/existing.pdf")

    def test_member_without_permission_has_no_access(self) -> None:
        """Another member without the membership permission is refused."""
        with (
            patch("larpmanager.views.media.Membership.objects.filter") as memberships,
            patch("larpmanager.views.media.get_context", return_value={"association_id": 1}),
            patch("larpmanager.views.media.has_association_permission", return_value=False),
        ):
            memberships.return_value.first.return_value = SimpleNamespace(member_id=4)
            with pytest.raises(Http404):
                self.request_document()

    def test_membership_administrator_can_download_in_the_current_association(self) -> None:
        """A membership administrator of the association receives the file."""
        file = Mock()
        file.open.return_value = BytesIO(b"private")
        with (
            patch("larpmanager.views.media.Membership.objects.filter") as memberships,
            patch("larpmanager.views.media.get_context", return_value={"association_id": 1}),
            patch("larpmanager.views.media.has_association_permission", return_value=True) as permissions,
        ):
            memberships.return_value.first.return_value = SimpleNamespace(member_id=4, document=file)
            response = self.request_document()
        self.addCleanup(response.close)
        assert response.status_code == 200
        permissions.assert_called_once()

    @override_settings(DEBUG=True)
    def test_blocked_directories_are_never_served(self) -> None:
        """Backups, receipts and files with their own views are not reachable by path."""
        for path in (
            "/media/bkp/document/existing.pdf",
            "/media/receipts/1/1.pdf",
            "/media/volunteer_registry/def.pdf",
            "/media/attachment/file.pdf",
            "/media/onetime_content/video.mp4",
            "/media/tmp_restore/dump.sql",
            "/media/pdf/members/1/sheet.pdf",
        ):
            with self.subTest(path=path), pytest.raises(Http404):
                _call(RequestFactory().get(path))

    @override_settings(DEBUG=True)
    def test_debug_media_cannot_serve_a_private_file_as_public(self) -> None:
        """A traversal into a private directory still requires a login."""
        request = RequestFactory().get("/media/profile/../document/existing.pdf")
        request.user = AnonymousUser()
        with patch("larpmanager.views.media.serve") as public_media:
            response = _call(request)
        assert response.status_code == 302
        public_media.assert_not_called()


class TokenConsumptionTests(SimpleTestCase):
    """Cross-domain login tokens can be used only once."""

    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
    def test_only_the_request_that_deletes_the_token_logs_in(self) -> None:
        """Two requests reading the same token log in only once."""
        middleware = TokenAuthMiddleware(Mock())
        requests = [RequestFactory().get("/after_login/?token=one-shot&next=%2Fhome") for _unused in range(2)]
        key = session_token_key("one-shot")
        cache.set(key, 3)
        # Both requests already read the same value before either tries to consume it.
        with (
            patch("larpmanager.middleware.token.cache.get", return_value=3),
            patch("larpmanager.middleware.token.get_user_model"),
            patch("larpmanager.middleware.token.get_user_backend"),
            patch("larpmanager.middleware.token.welcome_user"),
            patch("larpmanager.middleware.token.login") as login,
        ):
            for request in requests:
                response = middleware(request)
                assert response["Location"] == "/after_login/?next=%2Fhome"
                assert response["Referrer-Policy"] == "no-referrer"
                assert response["Cache-Control"] == "no-store"
        login.assert_called_once()
        assert cache.get(key) is None


class PublicationIpTests(SimpleTestCase):
    """The publication API logs the same client address as the rate limiter."""

    @override_settings(RATELIMIT_IP_META_KEY="HTTP_X_REAL_IP")
    def test_uses_the_same_address_as_the_rate_limiter(self) -> None:
        """The configured header wins over a client-supplied X-Forwarded-For."""
        request = RequestFactory().get(
            "/",
            HTTP_X_FORWARDED_FOR="192.0.2.1",
            HTTP_X_REAL_IP="198.51.100.1",
        )
        assert get_client_ip(request) == "198.51.100.1"

    @override_settings(RATELIMIT_IP_META_KEY="HTTP_X_REAL_IP")
    def test_falls_back_to_the_peer_address(self) -> None:
        """Without the header, the peer address is used."""
        request = RequestFactory().get("/", REMOTE_ADDR="198.51.100.2")
        assert get_client_ip(request) == "198.51.100.2"
