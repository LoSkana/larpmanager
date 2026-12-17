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

"""Tests for organizations served on a nested skin domain (e.g. slug.events.example.org)."""

from unittest.mock import patch

from django.core.cache import cache
from django.db.models import Max
from django.test import RequestFactory, override_settings

from larpmanager.cache.association import clear_association_cache
from larpmanager.cache.skin import cache_skin_key, get_cache_skin, get_host_base_domain, split_host
from larpmanager.middleware.association import AssociationIdentifyMiddleware
from larpmanager.models.association import AssociationSkin
from larpmanager.tests.unit.base import BaseTestCase


def _next_skin_id() -> int:
    """Return a free skin id (the test dump sequence may lag behind its rows)."""
    return (AssociationSkin.objects.aggregate(Max("id"))["id__max"] or 0) + 1


class TestNestedSkinDomain(BaseTestCase):
    """Test host splitting and association routing with a skin on a nested domain."""

    def setUp(self) -> None:
        """Create a skin on a nested domain and move the test organization to it."""
        super().setUp()
        cache.clear()
        self.skin = AssociationSkin.objects.create(id=_next_skin_id(), name="Events", domain="events.example.org")
        self.association = self.get_association()
        self.association.skin = self.skin
        self.association.save()
        clear_association_cache(self.association.slug)

    def test_split_host(self) -> None:
        """The base domain is the longest matching skin domain, otherwise the last two labels."""
        assert split_host("fantasy.events.example.org") == ("fantasy", "events.example.org")
        assert split_host("events.example.org") == ("events", "events.example.org")
        assert split_host("Fantasy.Events.Example.org:8443") == ("fantasy", "events.example.org")
        assert split_host("fantasy.other.org") == ("fantasy", "other.org")

    def test_skin_domains_follow_changes(self) -> None:
        """A new skin domain is recognized once saved."""
        assert split_host("a.games.example.net") == ("a", "example.net")
        AssociationSkin.objects.create(id=_next_skin_id(), name="Games", domain="games.example.net")
        assert split_host("a.games.example.net") == ("a", "games.example.net")

    @override_settings(SINGLE_ORGANIZATION=None, ALLOWED_HOSTS=["*"])
    def test_middleware_loads_association_without_redirect(self) -> None:
        """In production the organization on the nested domain is loaded, without redirect loops."""
        request = RequestFactory().get("/", HTTP_HOST=f"{self.association.slug}.events.example.org")
        request.session = {}
        with patch.dict("os.environ", {"ENV": "prod"}):
            response = AssociationIdentifyMiddleware.get_association_info(request)

        assert response is None
        assert request.association["slug"] == self.association.slug
        assert request.association["main_domain"] == "events.example.org"

    def test_after_login_redirect_keeps_nested_domain(self) -> None:
        """The post-login redirect builds the organization URL on the nested skin domain."""
        from larpmanager.views.base import get_base_domain

        request = RequestFactory().get("/", HTTP_HOST="events.example.org")
        with override_settings(ALLOWED_HOSTS=["*"]):
            assert get_base_domain(request) == "events.example.org"
            request = RequestFactory().get("/", HTTP_HOST="events.example.org:8443")
            assert get_base_domain(request) == "events.example.org:8443"
            request = RequestFactory().get("/", HTTP_HOST="www.other.org")
            assert get_base_domain(request) == "other.org"
            request = RequestFactory().get("/", HTTP_HOST="localhost:8000")
            assert get_base_domain(request) == "localhost:8000"

    def test_host_base_domain_keeps_port(self) -> None:
        """The base domain keeps the port of the host."""
        assert get_host_base_domain("fantasy.events.example.org:8000") == "events.example.org:8000"
        assert get_host_base_domain("fantasy.other.org:8000") == "other.org:8000"
        assert get_host_base_domain("localhost:8000") == "localhost:8000"

    def test_skin_domain_rename_clears_old_cache(self) -> None:
        """Renaming a skin domain drops the cached skin of the old domain."""
        assert get_cache_skin("events.example.org") is not None
        self.skin.domain = "games.example.org"
        self.skin.save()
        assert cache.get(cache_skin_key("events.example.org")) is None
        assert get_cache_skin("events.example.org") is None
        assert get_cache_skin("games.example.org")["skin_id"] == self.skin.id
        assert split_host("a.games.example.org") == ("a", "games.example.org")
