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

"""Tests for the EasyVerein login button on the login page."""

from django.conf import settings
from django.test import override_settings
from django.urls import reverse

from larpmanager.tests.unit.base import BaseTestCase

EASYVEREIN_APP = {
    "provider_id": "easyverein",
    "name": "EasyVerein",
    "client_id": "client",
    "secret": "secret",
    "settings": {"server_url": "https://easyverein.com/oauth2/.well-known/openid-configuration"},
}


class TestEasyvereinLoginButton(BaseTestCase):
    """Test that the login page offers the EasyVerein login only when configured."""

    def test_button_when_configured(self) -> None:
        """The button links to the OpenID Connect login of the easyverein app."""
        providers = {**getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}), "openid_connect": {"APPS": [EASYVEREIN_APP]}}
        with override_settings(SOCIALACCOUNT_PROVIDERS=providers):
            response = self.client.get(reverse("login"))
        content = response.content.decode()
        assert 'id="easyverein_login"' in content
        assert "/accounts/oidc/easyverein/login/" in content

    def test_no_button_without_configuration(self) -> None:
        """Without the app the button is not shown."""
        providers = {k: v for k, v in getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}).items() if k != "openid_connect"}
        with override_settings(SOCIALACCOUNT_PROVIDERS=providers):
            response = self.client.get(reverse("login"))
        assert 'id="easyverein_login"' not in response.content.decode()
