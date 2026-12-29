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

"""Tests for the limits on what the staff can delete and copy, and for the data of the casting page."""

import json
import re
from http import HTTPStatus

from django.contrib.auth.models import User
from django.urls import reverse

from larpmanager.cache.feature import clear_event_features_cache, reset_association_features
from larpmanager.models.access import (
    AssociationPermission,
    AssociationRole,
    EventPermission,
    EventRole,
    PermissionModule,
)
from larpmanager.models.association import Association
from larpmanager.models.base import Feature
from larpmanager.models.event import Event, Run
from larpmanager.models.member import Member
from larpmanager.tests.unit.base import BaseTestCase

MARKUP = "</script><script>window.injected = 1</script>"


class StaffTestCase(BaseTestCase):
    """Base with two events of the same association and helpers to act as their staff."""

    def setUp(self) -> None:
        """Create the two events."""
        super().setUp()
        self.association = self.get_association()
        self._create_permissions()
        self.target = self._create_event("stafftarget")
        self.source = self._create_event("staffsource")

    @staticmethod
    def _create_permissions() -> None:
        """Create the permissions of the pages under test."""
        module = PermissionModule.objects.create(name="Staff limits", slug="stafflimits", icon="tag")
        for model, slug, feature_slug in (
            (EventPermission, "orga_config", "stafflimitsconfig"),
            (EventPermission, "orga_copy", "copy"),
            (EventPermission, "orga_casting", "casting"),
            (AssociationPermission, "exe_config", "stafflimitsconfig"),
        ):
            defaults = {"name": feature_slug, "placeholder": feature_slug == "stafflimitsconfig"}
            feature, _created = Feature.objects.get_or_create(slug=feature_slug, defaults=defaults)
            model.objects.get_or_create(
                slug=slug, defaults={"name": slug, "number": 1, "feature": feature, "module": module}
            )

    def _create_event(self, slug: str) -> Event:
        event = Event.objects.create(name=slug, slug=slug, association=self.association)
        for feature_slug in ("copy", "character", "casting"):
            event.features.add(Feature.objects.get_or_create(slug=feature_slug, defaults={"name": feature_slug})[0])
        clear_event_features_cache(event.id)
        if not Run.objects.filter(event=event).exists():
            Run.objects.create(event=event, number=1)
        return event

    @staticmethod
    def _create_member(username: str) -> Member:
        return User.objects.create_user(username=username, email=f"{username}@example.com").member

    @staticmethod
    def _organizer_role(event: Event) -> EventRole:
        return EventRole.objects.get_or_create(event=event, number=1, defaults={"name": "Organizer"})[0]

    @staticmethod
    def _grant(member: Member, event: Event, slug: str) -> None:
        """Give the member a role with a single permission."""
        role = EventRole.objects.create(event=event, name=f"Role {slug}", number=57)
        role.permissions.add(EventPermission.objects.get(slug=slug))
        role.members.add(member)

    def _login(self, member: Member) -> None:
        self.client.force_login(member.user, backend="django.contrib.auth.backends.ModelBackend")
        session = self.client.session
        session["debug_slug"] = self.association.slug
        session.save()


class TestDeleteRefused(StaffTestCase):
    """The edit forms do not delete the elements whose deletion they do not offer."""

    def _post_form(self, url: str) -> None:
        """Send back the form as shown by the page, asking also to delete."""
        form = self.client.get(url).context["form"]
        data = {}
        for bound_field in form:
            value = bound_field.value()
            if value not in (None, False):
                data[bound_field.html_name] = value
        response = self.client.post(url, {**data, "delete": "1"})
        assert response.status_code == HTTPStatus.OK, "the form must be shown again"
        assert not response.context["form"].errors
        assert "Operation not allowed" in response.content.decode()

    def test_event_settings(self) -> None:
        """The event configuration does not delete the event."""
        member = self._create_member("staff_config")
        self._grant(member, self.target, "orga_config")
        self._login(member)
        self._post_form(reverse("orga_config", args=[self.target.slug]))
        assert Event.objects.filter(pk=self.target.pk).exists()

    def test_association_settings(self) -> None:
        """The organization configuration does not delete the organization."""
        member = self._create_member("staff_admin")
        role, _created = AssociationRole.objects.get_or_create(
            association=self.association, number=1, defaults={"name": "Admin"}
        )
        role.members.add(member)
        reset_association_features(self.association.id)
        self._login(member)
        self._post_form(reverse("exe_config"))
        assert Association.objects.filter(pk=self.association.pk).exists()


class TestCopyLimits(StaffTestCase):
    """The staff copies only from the events it manages, and only organizers copy the roles."""

    def setUp(self) -> None:
        """Create a member allowed to use only the copy page of the target event."""
        super().setUp()
        self.member = self._create_member("staff_copy")
        self._grant(self.member, self.target, "orga_copy")
        self.owner = self._create_member("staff_owner")
        self._organizer_role(self.target).members.set([self.owner])
        self.url = reverse("orga_copy", args=[self.target.slug])

    def _form(self) -> object:
        return self.client.get(self.url).context["form"]

    def _target_organizers(self) -> set[Member]:
        return set(EventRole.objects.get(event=self.target, number=1).members.all())

    def test_other_events_refused(self) -> None:
        """An event where the member has no role is neither listed nor accepted."""
        self._login(self.member)
        form = self._form()
        assert not form.fields["parent"].choices
        assert not form.fields["parent"].widget.get_queryset().exists()

        response = self.client.post(self.url, {"parent": self.source.id, "target": ["config"]})
        assert "parent" in response.context["form"].errors

    def test_roles_reserved_to_organizers(self) -> None:
        """The organizer of the source event does not become organizer of the target by copying the roles."""
        self._organizer_role(self.source).members.set([self.member])
        self._login(self.member)
        assert [choice[0] for choice in self._form().fields["parent"].choices] == [self.source.id]

        response = self.client.post(self.url, {"parent": self.source.id, "target": ["role"], "step": "elements"})
        assert "target" in response.context["form"].errors
        assert self._target_organizers() == {self.owner}

    def test_organizer_copies_roles(self) -> None:
        """An organizer of both events can copy the roles."""
        self._organizer_role(self.source).members.set([self.owner])
        self._login(self.owner)
        choices = [key for key, _label in self._form().fields["target"].choices]
        assert "role" in choices


class TestCastingPageData(StaffTestCase):
    """The casting page receives its data without breaking out of the script."""

    def test_names_cannot_close_the_script(self) -> None:
        """The name of a participant containing markup is sent as data."""
        organizer = self._create_member("staff_casting")
        self._organizer_role(self.target).members.add(organizer)
        player = self._create_member("staff_player")
        player.name = MARKUP
        player.save()
        self.create_registration(member=player, run=self.target.runs.first(), ticket=self.ticket(event=self.target))

        self._login(organizer)
        content = self.client.get(reverse("orga_casting", args=[self.target.slug])).content.decode()

        assert MARKUP not in content
        match = re.search(r'<script id="casting-data" type="application/json">(.*?)</script>', content, re.DOTALL)
        names = [el["name"] for el in json.loads(match.group(1))["players"].values()]
        assert any(MARKUP in name for name in names), names
