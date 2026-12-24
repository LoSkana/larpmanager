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

"""Tests for the access control of the event template pages."""

from http import HTTPStatus

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from larpmanager.cache.association import clear_association_cache
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.access import AssociationPermission, AssociationRole, EventRole, PermissionModule
from larpmanager.models.base import Feature
from larpmanager.models.member import Member
from larpmanager.tests.unit.base import BaseTestCase

PERMISSION_TEMPLATE = "exception/permission.html"


class TestTemplatePermissions(BaseTestCase):
    """Template configuration and roles are reserved to members with the templates permission."""

    def setUp(self) -> None:
        """Create a template event with a role, in an organization with the template feature."""
        super().setUp()
        cache.clear()
        self.association = self.get_association()
        site_settings = override_settings(SINGLE_ORGANIZATION=self.association.slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        feature, _created = Feature.objects.get_or_create(
            slug="template", defaults={"name": "Template", "overall": True}
        )
        module, _created = PermissionModule.objects.get_or_create(
            slug="events", defaults={"name": "Events", "icon": "calendar", "order": 1}
        )
        AssociationPermission.objects.get_or_create(
            slug="exe_templates",
            defaults={"name": "Template", "number": 51, "feature": feature, "module": module, "descr": "Templates"},
        )
        self.association.features.add(feature)
        reset_association_features(self.association.id)
        clear_association_cache(self.association.slug)

        self.template = self.create_event(association=self.association, name="Template", slug="tmpl", template=True)
        self.role, _created = EventRole.objects.get_or_create(
            event=self.template, number=1, defaults={"name": "Organizer"}
        )
        self.urls = [
            reverse("exe_templates_config", args=[self.template.uuid]),
            reverse("exe_templates_roles_new", args=[self.template.uuid]),
            reverse("exe_templates_roles_edit", args=[self.template.uuid, self.role.uuid]),
        ]

    def login(self, username: str) -> Member:
        """Create a member and log them in."""
        member = self.create_member(user=self.create_user(username=username, email=f"{username}@example.com"))
        self.client.force_login(member.user)
        return member

    def test_common_user_is_denied(self) -> None:
        """A member without permissions can neither open nor submit the pages."""
        self.login("tmpluser")
        roles_before = EventRole.objects.filter(event=self.template).count()

        for url in self.urls:
            for response in (self.client.get(url), self.client.post(url, {"name": "Hacked"})):
                self.assertTemplateUsed(response, PERMISSION_TEMPLATE)

        self.role.refresh_from_db()
        assert self.role.name != "Hacked"
        assert EventRole.objects.filter(event=self.template).count() == roles_before

    def login_admin(self) -> Member:
        """Create an organization admin and log them in."""
        member = self.login("tmpladmin")
        role, _created = AssociationRole.objects.get_or_create(
            association=self.association, number=1, defaults={"name": "Admin"}
        )
        role.members.add(member)
        return member

    def test_admin_is_allowed(self) -> None:
        """An organization admin opens all the pages."""
        self.login_admin()

        for url in self.urls:
            response = self.client.get(url)
            assert response.status_code == HTTPStatus.OK
            self.assertTemplateNotUsed(response, PERMISSION_TEMPLATE)
            self.assertTemplateUsed(response, "larpmanager/exe/edit.html")

    def test_role_of_other_event_is_not_found(self) -> None:
        """An admin cannot edit the role of an event of another organization through a template."""
        member = self.login_admin()
        other = self.create_association(name="Other", slug="otherorg")
        event = self.create_event(association=other, name="Foreign", slug="foreign")
        role, _created = EventRole.objects.get_or_create(event=event, number=1, defaults={"name": "Organizer"})

        url = reverse("exe_templates_roles_edit", args=[self.template.uuid, role.uuid])
        assert self.client.get(url).status_code == HTTPStatus.NOT_FOUND
        response = self.client.post(url, {"name": "Hacked", "members": [str(member.pk)]})
        assert response.status_code == HTTPStatus.NOT_FOUND

        role.refresh_from_db()
        assert role.name != "Hacked"
        assert not role.members.filter(pk=member.pk).exists()
