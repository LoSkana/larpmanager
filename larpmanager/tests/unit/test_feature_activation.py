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

"""Tests for feature activation links and environment detection."""

import os
from http import HTTPStatus
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import RequestFactory, override_settings
from django.urls import reverse

from larpmanager.cache.association import clear_association_cache
from larpmanager.middleware.association import AssociationIdentifyMiddleware
from larpmanager.models.access import AssociationRole
from larpmanager.models.base import Feature
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.views.larpmanager import _feature_activation_next


class TestFeatureActivation(BaseTestCase):
    """Features are activated only on POST, and the redirect stays on the site."""

    def setUp(self) -> None:
        """Log in an organization admin and create an organization feature."""
        super().setUp()
        cache.clear()
        self.association = self.get_association()
        site_settings = override_settings(SINGLE_ORGANIZATION=self.association.slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        member = self.create_member(user=self.create_user(username="featadmin", email="featadmin@example.com"))
        role, _created = AssociationRole.objects.get_or_create(
            association=self.association, number=1, defaults={"name": "Admin"}
        )
        role.members.add(member)
        self.client.force_login(member.user)

        self.feature = Feature.objects.create(name="Activation test", slug="activation-test", overall=True)
        clear_association_cache(self.association.slug)

    def is_active(self) -> bool:
        """Return whether the feature is active for the organization."""
        return self.association.features.filter(pk=self.feature.pk).exists()

    def test_get_does_not_activate(self) -> None:
        """A GET only shows the confirmation form posting to the same URL."""
        url = reverse("activate_feature_assoc", args=[self.feature.slug])
        response = self.client.get(url)
        assert response.status_code == HTTPStatus.OK
        assert f'action="{url}"' in response.content.decode()
        assert not self.is_active()

    def test_post_activates_and_redirects_locally(self) -> None:
        """A POST activates the feature and lands on the requested local page."""
        url = reverse("activate_feature_assoc", args=[self.feature.slug, "manage"])
        response = self.client.post(url)
        assert response.status_code == HTTPStatus.FOUND
        assert response["Location"] == "/manage/"
        assert self.is_active()

    def test_next_never_off_site(self) -> None:
        """Paths with leading slashes or backslashes never become an off-site URL."""
        assert _feature_activation_next("/evil.example/") == "/evil.example/"
        assert _feature_activation_next("//evil.example") == "/evil.example/"
        assert _feature_activation_next("\\evil.example") is None
        assert _feature_activation_next("") is None


class TestEnvironmentDetection(BaseTestCase):
    """The environment defaults to prod unless explicitly set otherwise."""

    def get_enviro(self) -> str:
        """Run the association middleware detection outside pytest and return the environment."""
        self.get_association()
        request = RequestFactory().get("/", HTTP_HOST="localhost")
        request.session = {}
        request.user = AnonymousUser()
        with patch.dict(os.environ):
            for name in ("ENV", "env", "PYTEST_CURRENT_TEST"):
                os.environ.pop(name, None)
            AssociationIdentifyMiddleware.get_association_info(request)
        return request.enviro

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["*"])
    def test_missing_env_is_prod(self) -> None:
        """Without ENV and without DEBUG the environment is prod."""
        assert self.get_enviro() == "prod"

    @override_settings(DEBUG=True, ALLOWED_HOSTS=["*"])
    def test_debug_is_dev(self) -> None:
        """With DEBUG on the environment is dev."""
        assert self.get_enviro() == "dev"
