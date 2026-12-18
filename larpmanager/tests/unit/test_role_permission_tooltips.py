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

"""Tests for the permission tooltips of the role forms."""

from types import SimpleNamespace

from django.utils import translation

from larpmanager.forms.utils import prepare_permissions_role
from larpmanager.models.access import AssociationPermission, PermissionModule
from larpmanager.models.base import Feature, FeatureModule
from larpmanager.tests.unit.base import BaseTestCase


class TestRolePermissionTooltips(BaseTestCase):
    """The tooltips of the permission checkboxes follow the active language."""

    def test_permission_descriptions_are_translated(self) -> None:
        """The description of a permission is rendered in the active language, like its name."""
        descr = "Manage the main settings of the organization"
        module = FeatureModule.objects.create(name="Test module", order=100)
        feature = Feature.objects.create(name="Test feature", slug="test_tooltip", order=100, module=module)
        perm_module = PermissionModule.objects.create(name="Test module", order=100)
        AssociationPermission.objects.create(
            name="Test permission", slug="test_tooltip", number=100, descr=descr, feature=feature, module=perm_module
        )
        form = SimpleNamespace(
            params={"features": [feature.slug]},
            instance=SimpleNamespace(pk=None, number=2),
            fields={},
        )
        prepare_permissions_role(form, AssociationPermission)
        field = form.fields[f"perm_{perm_module.pk}"]

        with translation.override("de"):
            translated = translation.gettext(descr)
            html = field.widget.render("perm", [], {"id": "perm"})

        assert translated != descr
        assert translated in html
        assert descr not in html
