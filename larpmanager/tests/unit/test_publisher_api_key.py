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

"""Tests for the storage and validation of the publisher API keys."""

import importlib

from django.apps import apps
from django.contrib.auth.models import User
from django.test import RequestFactory
from django.urls import reverse

from larpmanager.models.base import PublisherApiKey
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.publication.api import validate_api_key


def _validate(key: str) -> PublisherApiKey | None:
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {key}")
    return validate_api_key(request)[0]


class TestPublisherApiKey(BaseTestCase):
    """The keys are stored only as hashes."""

    def test_only_hash_is_stored(self) -> None:
        """The raw key authenticates, the stored value does not."""
        api_key = PublisherApiKey.objects.create(name="Test")
        stored = PublisherApiKey.objects.get(pk=api_key.pk)
        assert stored.raw_key is None
        assert stored.key_hash != api_key.raw_key
        assert _validate(api_key.raw_key) == stored
        assert _validate(stored.key_hash) is None

    def test_save_keeps_key(self) -> None:
        """Saving an existing key does not change it."""
        api_key = PublisherApiKey.objects.create(name="Test")
        stored = PublisherApiKey.objects.get(pk=api_key.pk)
        stored.name = "Renamed"
        stored.save()
        assert _validate(api_key.raw_key) == stored

    def test_migration_keeps_existing_keys_valid(self) -> None:
        """A key saved in plain text still authenticates once migrated."""
        api_key = PublisherApiKey.objects.create(name="Old")
        PublisherApiKey.objects.filter(pk=api_key.pk).update(key_hash="old-plain-key")
        migration = importlib.import_module("larpmanager.migrations.0213_publisher_api_key_hash")
        migration.hash_keys(apps, None)
        assert _validate("old-plain-key") == api_key

    def test_admin_shows_key_once(self) -> None:
        """The admin shows the key only after its creation."""
        admin = User.objects.create_superuser(username="lm_admin", email="lm_admin@example.com", password="x")
        self.client.force_login(admin)
        data = {"name": "Partner", "active": "on", "usage_count": "0"}
        response = self.client.post(reverse("admin:larpmanager_publisherapikey_add"), data)
        assert response.status_code == 302, response.context["adminform"].form.errors
        shown = [str(message) for message in response.wsgi_request._messages]
        raw_key = next(text for text in shown if text.startswith("API key: ")).split()[2]
        assert _validate(raw_key).name == "Partner"

    def test_admin_import_disabled(self) -> None:
        """The keys cannot be imported, and their hashes are not exported."""
        admin_user = User.objects.create_superuser(username="lm_admin", email="lm_admin@example.com", password="x")
        self.client.force_login(admin_user)
        assert self.client.get(reverse("admin:larpmanager_publisherapikey_import")).status_code == 403
        response = self.client.get(reverse("admin:larpmanager_publisherapikey_changelist"))
        self.assertNotContains(response, reverse("admin:larpmanager_publisherapikey_import"))
        response = self.client.get(reverse("admin:larpmanager_publisherapikey_export"))
        self.assertContains(response, "usage_count")
        self.assertNotContains(response, "key_hash")
