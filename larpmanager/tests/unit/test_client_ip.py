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
"""Unit tests for client IP resolution and the login lockout scope."""

from axes.handlers.proxy import AxesProxyHandler
from django.contrib.auth import authenticate
from django.test import RequestFactory, override_settings

from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.client_ip import get_client_ip


class TestClientIp(BaseTestCase):
    """Tests that the client IP comes only from the proxy-set header."""

    def test_forwarded_for_is_ignored(self) -> None:
        """A forged X-Forwarded-For never replaces the connection address."""
        request = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="1.2.3.4")
        assert get_client_ip(request) == "10.0.0.1"

    @override_settings(RATELIMIT_IP_META_KEY="HTTP_X_REAL_IP")
    def test_proxy_header_is_used(self) -> None:
        """The header set by the proxy wins, with REMOTE_ADDR as fallback."""
        factory = RequestFactory()
        request = factory.get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_REAL_IP="5.6.7.8", HTTP_X_FORWARDED_FOR="1.2.3.4")
        assert get_client_ip(request) == "5.6.7.8"
        assert get_client_ip(factory.get("/", REMOTE_ADDR="10.0.0.1")) == "10.0.0.1"


class TestLoginLockout(BaseTestCase):
    """Tests that failed logins lock only the username/IP pair."""

    def test_lockout_is_per_ip(self) -> None:
        """Failures from one IP do not lock the same username from another IP."""
        factory = RequestFactory()
        credentials = {"username": "victim@test.it", "password": "wrong"}
        attacker = factory.post("/login/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="9.9.9.9")
        for _attempt in range(6):
            authenticate(attacker, **credentials)

        assert AxesProxyHandler.is_locked(attacker, credentials)
        victim = factory.post("/login/", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="9.9.9.9")
        assert not AxesProxyHandler.is_locked(victim, credentials)
