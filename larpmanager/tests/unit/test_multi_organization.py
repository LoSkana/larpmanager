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

"""Tests for the installation modes and the main page of multi-organization installations."""

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.http import Http404, HttpResponse
from django.test import RequestFactory, override_settings
from django.utils import timezone
from django.utils.translation import get_language

from larpmanager.cache.larpmanager import cache_multi_organization_home_key, get_cache_multi_organization_home
from larpmanager.models.event import DevelopStatus
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.installation import (
    check_installation_mode,
    delegated_email_domain,
    presentation_page,
    single_organization_slug,
)


class TestMultiOrganization(BaseTestCase):
    """A multi-organization installation shows the directory of its organizations on its main domain."""

    def setUp(self) -> None:
        """Start without a cached main page."""
        super().setUp()
        cache.clear()

    def _main_site(self) -> None:
        """Browse the main domain, without organization."""
        session = self.client.session
        session["debug_slug"] = "main-domain-without-organization"
        session.save()

    @override_settings(
        MULTI_ORGANIZATION=True,
        MAIN_SITE_TITLE="Events",
        MAIN_SITE_IMPRINT_URL="https://example.org/imprint/",
    )
    def test_directory(self) -> None:
        """The organizations are listed with the registration of new ones, contact and imprint."""
        association = self.get_association()
        self._main_site()
        response = self.client.get("/")
        content = response.content.decode()
        assert response.status_code == 200
        assert 'id="multi_organization_associations"' in content
        assert association.name in content
        assert "https://example.org/imprint/" in content
        assert "/get-started-real/" in content
        assert "/usage/" not in content

    @override_settings(MULTI_ORGANIZATION=True, MAIN_SITE_TITLE="Events")
    def test_coming_events(self) -> None:
        """The coming events of the organizations are shown as tiles linking to the event in its organization."""
        run = self.get_run()
        today = timezone.localdate()
        run.start = today + timedelta(days=30)
        run.end = today + timedelta(days=32)
        run.development = DevelopStatus.SHOW
        run.save()
        event = run.event
        event.visible = True
        event.save()

        self._main_site()
        content = self.client.get("/").content.decode()
        assert 'id="multi_organization_events"' in content
        assert f"/{run.get_slug()}/" in content
        assert f"https://{event.association.slug}." in content
        assert event.name in content

        # Past and cancelled events are not shown
        for start, development in ((today - timedelta(days=30), DevelopStatus.SHOW), (run.start, DevelopStatus.CANC)):
            run.start = start
            run.end = start + timedelta(days=2)
            run.development = development
            run.save()
            content = self.client.get("/").content.decode()
            assert 'id="multi_organization_events"' not in content

    @override_settings(
        MULTI_ORGANIZATION=True,
        MAIN_SITE_LOGO="example/logo.png",
        MAIN_SITE_FAVICON="https://cdn.example.org/favicon.png",
    )
    def test_logo_and_favicon(self) -> None:
        """The installation's logo is shown next to its title, and its favicon replaces the LarpManager one."""
        self._main_site()
        content = self.client.get("/").content.decode()
        assert '<img src="/static/example/logo.png"' in content
        assert '<link rel="icon" href="https://cdn.example.org/favicon.png">' in content
        assert "lm_logo.png" not in content

    @override_settings(MULTI_ORGANIZATION=True)
    def test_default_favicon(self) -> None:
        """Without the settings the LarpManager favicon is kept and no logo is shown."""
        self._main_site()
        content = self.client.get("/").content.decode()
        assert '<link rel="icon" href="/static/lm_logo.png">' in content
        brand = content.split('class="nav-brand"')[1].split("</a>")[0]
        assert "<img" not in brand

    def test_presentation_when_not_multi_organization(self) -> None:
        """Without the setting the LarpManager presentation page is shown."""
        self._main_site()
        content = self.client.get("/").content.decode()
        assert 'id="multi_organization_associations"' not in content

    @override_settings(
        MULTI_ORGANIZATION=True,
        MAIN_SITE_GDPR=True,
        MAIN_SITE_PRIVACY_CONTROLLER="Example e.V.\nMain street 1\n12345 Town",
        MAIN_SITE_PRIVACY_EMAIL="info@example.org",
        MAIN_SITE_PRIVACY_SERVERS_LOCATION="Germany",
        MAIN_SITE_PRIVACY_AUTHORITY_NAME="Example Data Protection Authority",
        MAIN_SITE_PRIVACY_AUTHORITY_URL="https://authority.example.org",
        MAIN_SITE_PRIVACY_PROCESSORS=["Hosting Ltd (servers in Germany)"],
    )
    def test_privacy_policy(self) -> None:
        """The privacy policy names the installation as controller, its authority and its service providers."""
        self._main_site()
        content = self.client.get("/privacy/").content.decode()
        assert 'id="multi_organization_privacy"' in content
        assert "Example e.V.<br>Main street 1" in content
        assert "Example e.V. collects the following data" in content
        assert "Example Data Protection Authority" in content
        assert "Hosting Ltd (servers in Germany)" in content
        assert "mailto:info@example.org" in content
        assert "servers located in Germany" in content
        assert "larpmanager.com/contact" not in content
        assert "garanteprivacy" not in content

    @override_settings(
        MULTI_ORGANIZATION=True, MAIN_SITE_GDPR=True, MAIN_SITE_PRIVACY_URL="https://example.org/privacy/"
    )
    def test_privacy_policy_elsewhere(self) -> None:
        """A multi-organization installation can keep its privacy policy on its own website."""
        self._main_site()
        response = self.client.get("/privacy/")
        assert response.status_code == 302
        assert response["Location"] == "https://example.org/privacy/"

    @override_settings(MULTI_ORGANIZATION=True, MAIN_SITE_PRIVACY_CONTROLLER="Example e.V.")
    def test_privacy_policy_without_gdpr(self) -> None:
        """Without MAIN_SITE_GDPR, the footer links no privacy policy and the privacy page is not found."""
        self._main_site()
        content = self.client.get("/").content.decode()
        footer = content.split('class="site-footer"')[1]
        assert "/privacy/" not in footer
        response = self.client.get("/privacy/")
        assert response.status_code == 404
        assert "garanteprivacy" not in response.content.decode()

    @override_settings(MULTI_ORGANIZATION=True, MAIN_SITE_PRIVACY_URL="https://example.org/privacy/")
    def test_privacy_url_without_gdpr(self) -> None:
        """Without MAIN_SITE_GDPR, the external privacy policy is not linked either."""
        self._main_site()
        assert self.client.get("/privacy/").status_code == 404

    @override_settings(MULTI_ORGANIZATION=True)
    def test_organization_pages_without_gdpr(self) -> None:
        """Without MAIN_SITE_GDPR, the pages of the organizations link no privacy policy."""
        response = self.client.get("/")
        assert response.status_code == 200
        assert 'href="/privacy/"' not in response.content.decode()

    @override_settings(MULTI_ORGANIZATION=True, MAIN_SITE_GDPR=True)
    def test_organization_pages_with_gdpr(self) -> None:
        """With MAIN_SITE_GDPR, the pages of the organizations link the privacy policy."""
        response = self.client.get("/")
        assert response.status_code == 200
        assert 'href="/privacy/"' in response.content.decode()

    @override_settings(MULTI_ORGANIZATION=True)
    def test_skin_save_clears_main_page(self) -> None:
        """Saving a skin refreshes the cached main page, whose links use the skin domain."""
        get_cache_multi_organization_home()
        assert cache.get(cache_multi_organization_home_key(get_language())) is not None
        self.get_association().skin.save()
        assert cache.get(cache_multi_organization_home_key(get_language())) is None

    @override_settings(MULTI_ORGANIZATION=True, MAIN_SITE_GDPR=True)
    def test_privacy_link_with_gdpr(self) -> None:
        """With MAIN_SITE_GDPR, the footer links the privacy policy."""
        self._main_site()
        content = self.client.get("/").content.decode()
        assert "/privacy/" in content.split('class="site-footer"')[1]

    @override_settings(MULTI_ORGANIZATION=True)
    def test_layout_on_other_landing_pages(self) -> None:
        """The other landing pages of the main domain use the layout of the installation."""
        self._main_site()
        content = self.client.get("/contact/").content.decode()
        assert "/get-started-real/" in content
        assert "/usage/" not in content

    @override_settings(DELEGATED_EMAIL_DOMAIN="example.org")
    def test_delegated_email_domain(self) -> None:
        """The installation gives the delegated accounts addresses of its own domain."""
        assert delegated_email_domain() == "example.org"

    def test_delegated_email_domain_default(self) -> None:
        """Without a domain set, the delegated accounts keep the larpmanager.com domain."""
        assert delegated_email_domain() == "larpmanager.com"

    @override_settings(MULTI_ORGANIZATION=True, SINGLE_ORGANIZATION="def")
    def test_installation_modes_exclude_each_other(self) -> None:
        """MULTI_ORGANIZATION and SINGLE_ORGANIZATION cannot be set together."""
        with pytest.raises(ImproperlyConfigured):
            check_installation_mode()

    @override_settings(MULTI_ORGANIZATION=True, SINGLE_ORGANIZATION=None, SLUG_ASSOC="def")
    def test_installation_modes_exclude_legacy_slug(self) -> None:
        """The legacy SLUG_ASSOC counts as SINGLE_ORGANIZATION."""
        with pytest.raises(ImproperlyConfigured):
            check_installation_mode()

    @override_settings(MULTI_ORGANIZATION=True, SINGLE_ORGANIZATION=None, MAIN_SITE_GDPR=True)
    def test_gdpr_needs_policy_data(self) -> None:
        """MAIN_SITE_GDPR needs an external policy, or the controller and its contact."""
        with pytest.raises(ImproperlyConfigured):
            check_installation_mode()
        with override_settings(MAIN_SITE_PRIVACY_CONTROLLER="Example e.V."), pytest.raises(ImproperlyConfigured):
            check_installation_mode()
        with override_settings(MAIN_SITE_PRIVACY_CONTROLLER="Example e.V.", MAIN_SITE_PRIVACY_EMAIL="p@example.org"):
            check_installation_mode()
        with override_settings(MAIN_SITE_PRIVACY_URL="https://example.org/privacy/"):
            check_installation_mode()

    @override_settings(MULTI_ORGANIZATION=True)
    def test_presentation_pages_hidden_multi_organization(self) -> None:
        """A multi-organization installation does not serve the pages presenting the LarpManager service."""
        self._main_site()
        for path in ("/pricing/", "/about-us/", "/blog/", "/discover/", "/get-started/", "/donate/", "/discord/"):
            assert self.client.get(path).status_code == 404, path
        # Help pages, linked from the organization interface, are kept
        assert self.client.get("/guides/").status_code == 200

    def test_presentation_pages_hidden_single_organization(self) -> None:
        """A single-organization installation does not serve them, except in development and test environments."""
        request = RequestFactory().get("/pricing/")
        view = presentation_page(lambda _request: HttpResponse())
        for enviro, status in (("test", 200), ("dev", 200), ("prod", None)):
            request.enviro = enviro
            if status:
                assert view(request).status_code == status
            else:
                with pytest.raises(Http404):
                    view(request)
        with override_settings(SINGLE_ORGANIZATION=None, SLUG_ASSOC=None):
            assert view(request).status_code == 200

    @override_settings(MULTI_ORGANIZATION=True, SINGLE_ORGANIZATION=None)
    def test_installation_mode_multi(self) -> None:
        """MULTI_ORGANIZATION alone is a valid installation mode."""
        check_installation_mode()

    @override_settings(SINGLE_ORGANIZATION=None, SLUG_ASSOC="legacy")
    def test_single_organization_legacy_slug(self) -> None:
        """Installations still setting SLUG_ASSOC keep loading their organization."""
        assert single_organization_slug() == "legacy"

    @override_settings(SINGLE_ORGANIZATION="new", SLUG_ASSOC="legacy")
    def test_single_organization_precedence(self) -> None:
        """SINGLE_ORGANIZATION takes precedence over the legacy SLUG_ASSOC."""
        assert single_organization_slug() == "new"
