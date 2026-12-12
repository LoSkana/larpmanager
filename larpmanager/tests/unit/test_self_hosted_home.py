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

"""Tests for the main page of self-hosted installations."""

from django.test import override_settings

from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.self_hosted import delegated_email_domain


class TestSelfHostedHome(BaseTestCase):
    """A self-hosted installation shows the directory of its organizations on its main domain."""

    def _main_site(self) -> None:
        """Browse the main domain, without organization."""
        session = self.client.session
        session["debug_slug"] = "main-domain-without-organization"
        session.save()

    @override_settings(
        SELF_HOSTED=True,
        SELF_HOSTED_TITLE="Events",
        SELF_HOSTED_IMPRINT_URL="https://example.org/imprint/",
    )
    def test_directory(self) -> None:
        """The organizations are listed with the registration of new ones, contact and imprint."""
        association = self.get_association()
        self._main_site()
        response = self.client.get("/")
        content = response.content.decode()
        assert response.status_code == 200
        assert 'id="self_hosted_associations"' in content
        assert association.name in content
        assert "https://example.org/imprint/" in content
        assert "/get-started-real/" in content
        assert "/usage/" not in content

    def test_presentation_when_not_self_hosted(self) -> None:
        """Without the setting the LarpManager presentation page is shown."""
        self._main_site()
        content = self.client.get("/").content.decode()
        assert 'id="self_hosted_associations"' not in content

    @override_settings(
        SELF_HOSTED=True,
        SELF_HOSTED_PRIVACY_CONTROLLER="Example e.V.\nMain street 1\n12345 Town",
        SELF_HOSTED_PRIVACY_EMAIL="info@example.org",
        SELF_HOSTED_PRIVACY_AUTHORITY_NAME="Example Data Protection Authority",
        SELF_HOSTED_PRIVACY_AUTHORITY_URL="https://authority.example.org",
        SELF_HOSTED_PRIVACY_PROCESSORS=["Hosting Ltd (servers in Germany)"],
    )
    def test_privacy_policy(self) -> None:
        """The privacy policy names the installation as controller, its authority and its service providers."""
        self._main_site()
        content = self.client.get("/privacy/").content.decode()
        assert 'id="self_hosted_privacy"' in content
        assert "Example e.V.<br>Main street 1" in content
        assert "Example e.V. collects the following data" in content
        assert "Example Data Protection Authority" in content
        assert "Hosting Ltd (servers in Germany)" in content
        assert "mailto:info@example.org" in content
        assert "larpmanager.com/contact" not in content
        assert "garanteprivacy" not in content

    @override_settings(SELF_HOSTED=True, SELF_HOSTED_PRIVACY_URL="https://example.org/privacy/")
    def test_privacy_policy_elsewhere(self) -> None:
        """A self-hosted installation can keep its privacy policy on its own website."""
        self._main_site()
        response = self.client.get("/privacy/")
        assert response.status_code == 302
        assert response["Location"] == "https://example.org/privacy/"

    @override_settings(SELF_HOSTED=True, SELF_HOSTED_DELEGATED_EMAIL_DOMAIN="example.org")
    def test_delegated_email_domain(self) -> None:
        """A self-hosted installation gives the delegated accounts addresses of its own domain."""
        assert delegated_email_domain() == "example.org"

    @override_settings(SELF_HOSTED_DELEGATED_EMAIL_DOMAIN="example.org")
    def test_delegated_email_domain_default(self) -> None:
        """Without SELF_HOSTED, the delegated accounts keep the larpmanager.com domain."""
        assert delegated_email_domain() == "larpmanager.com"
