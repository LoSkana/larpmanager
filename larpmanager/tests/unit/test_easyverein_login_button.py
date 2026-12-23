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

"""Tests for the EasyVerein login button and the login application of each organization."""

from unittest.mock import MagicMock

from django.test import RequestFactory
from django.urls import reverse

from larpmanager.cache.config import save_single_config
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.base import Feature
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.auth.adapter import MySocialAccountAdapter
from larpmanager.utils.services.easyverein.client import encrypt_easyverein_token
from larpmanager.utils.services.easyverein.login import EASYVEREIN_OIDC_SESSION_KEY


class TestEasyvereinLoginButton(BaseTestCase):
    """Test that the login page offers the EasyVerein login only when the organization configured it."""

    def setUp(self) -> None:
        """Enable the feature on the test organization."""
        super().setUp()
        self.association = self.get_association()
        # The login page is served for the test organization
        session = self.client.session
        session["debug_slug"] = self.association.slug
        session.save()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)

    def _configure(self) -> None:
        """Set the login application of the organization."""
        save_single_config(self.association, "easyverein_oidc_client_id", "client")
        save_single_config(
            self.association, "easyverein_oidc_secret", encrypt_easyverein_token(self.association.id, "secret")
        )

    def test_button_when_configured(self) -> None:
        """The button links to the OpenID Connect login of the easyverein app."""
        self._configure()
        content = self.client.get(reverse("login")).content.decode()
        assert 'id="easyverein_login"' in content
        assert "/accounts/oidc/easyverein/login/" in content

    def test_no_button_without_configuration(self) -> None:
        """Without the login application of the organization the button is not shown."""
        assert 'id="easyverein_login"' not in self.client.get(reverse("login")).content.decode()

    def test_app_of_the_login_organization(self) -> None:
        """The app is the one of the organization the login comes from, remembered for the callback."""
        self._configure()
        adapter = MySocialAccountAdapter()
        request = RequestFactory().get(
            "/accounts/oidc/easyverein/login/", {"next": f"https://example.com/after_login/{self.association.slug}/"}
        )
        request.association = {"id": 0}
        request.session = {}
        apps = [app for app in adapter.list_apps(request, provider="easyverein") if app.provider_id == "easyverein"]
        assert [(app.client_id, app.secret) for app in apps] == [("client", "secret")]
        assert request.session[EASYVEREIN_OIDC_SESSION_KEY] == self.association.id

        callback = RequestFactory().get("/accounts/oidc/easyverein/login/callback/")
        callback.association = {"id": 0}
        callback.session = dict(request.session)
        callback.resolver_match = MagicMock(url_name="openid_connect_callback")
        apps = [app for app in adapter.list_apps(callback, provider="easyverein") if app.provider_id == "easyverein"]
        assert [app.client_id for app in apps] == ["client"]

    def test_no_app_without_configuration(self) -> None:
        """An organization without login application gets no EasyVerein app."""
        request = RequestFactory().get("/accounts/oidc/easyverein/login/")
        request.association = {"id": self.association.id}
        request.session = {}
        apps = MySocialAccountAdapter().list_apps(request, provider="easyverein")
        assert not [app for app in apps if app.provider_id == "easyverein"]
