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

"""Tests for the association permission feature cache"""

from unittest.mock import patch

from django.core.cache import cache

from larpmanager.cache.permission import (
    association_permission_feature_key,
    get_association_permission_feature,
    get_cache_index_permission,
)
from larpmanager.models.access import AssociationPermission, PermissionModule
from larpmanager.models.base import Feature, FeatureModule
from larpmanager.tests.unit.base import BaseTestCase


class TestAssociationPermissionCache(BaseTestCase):
    """Test cases for the association permission feature cache"""

    def setUp(self) -> None:
        """Clear cache before each test."""
        super().setUp()
        cache.clear()

    @staticmethod
    def _create_permission(slug: str, *, placeholder: bool) -> AssociationPermission:
        """Create an association permission linked to a new feature."""
        module = FeatureModule.objects.create(name="Test module", order=100)
        feature = Feature.objects.create(
            name="Test Feature", slug=f"{slug}_feature", order=100, module=module, placeholder=placeholder
        )
        perm_module = PermissionModule.objects.create(name="Test module", order=100)
        return AssociationPermission.objects.create(
            name="Test Permission", slug=slug, number=100, descr="Test", feature=feature, module=perm_module
        )

    def test_cached_under_permission_slug(self) -> None:
        """Feature data is cached under the permission slug, then served from cache."""
        permission = self._create_permission("exe_cache_test", placeholder=False)
        cache.clear()

        result = get_association_permission_feature(permission.slug)

        assert result[0] == permission.feature.slug
        assert cache.get(association_permission_feature_key(permission.slug)) == result
        assert cache.get(association_permission_feature_key(permission.feature.slug)) is None

        with self.assertNumQueries(0):
            assert get_association_permission_feature(permission.slug) == result

    def test_placeholder_feature_returns_def(self) -> None:
        """Placeholder features are returned as "def" and cached under the permission slug."""
        permission = self._create_permission("exe_cache_placeholder_test", placeholder=True)
        cache.clear()

        result = get_association_permission_feature(permission.slug)

        assert result[0] == "def"
        assert cache.get(association_permission_feature_key(permission.slug)) == result

    def test_cache_cleared_on_permission_save(self) -> None:
        """Saving the permission clears its cached feature data."""
        permission = self._create_permission("exe_cache_save_test", placeholder=False)
        get_association_permission_feature(permission.slug)

        permission.save()

        assert cache.get(association_permission_feature_key(permission.slug)) is None

    def test_index_drops_permission_without_url(self) -> None:
        """A permission whose slug is not a URL name is left out of the index and reported to admins."""
        self._create_permission("exe_no_such_view", placeholder=False)
        valid = AssociationPermission.objects.get(slug="exe_no_such_view")
        valid.pk = None
        valid.slug = "exe_roles"
        valid.save()
        cache.clear()

        with patch("larpmanager.utils.larpmanager.tasks.notify_admins") as notify:
            slugs = [permission["slug"] for permission in get_cache_index_permission("association")]

        assert "exe_no_such_view" not in slugs
        assert "exe_roles" in slugs
        notify.assert_called_once()
        assert "exe_no_such_view" in notify.call_args.args[1]
