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

"""Tests for the access rules of help question attachments."""

from http import HTTPStatus

from django.test import override_settings
from django.urls import reverse

from larpmanager.models.access import AssociationRole, EventPermission, EventRole, PermissionModule
from larpmanager.models.base import Feature
from larpmanager.models.member import Member
from larpmanager.models.miscellanea import HelpQuestion
from larpmanager.tests.unit.base import BaseTestCase


class TestHelpAttachment(BaseTestCase):
    """Who can open the attachment of a help question."""

    def setUp(self) -> None:
        """Create an event, a question with attachment and the members to test."""
        super().setUp()
        self.association = self.get_association()
        site_settings = override_settings(SINGLE_ORGANIZATION=self.association.slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        self.event = self.create_event(slug="helpevent")
        self.run = self.event.runs.first()
        self.owner = self.create_named_member("Owner", "owner@example.com")
        self.question = self.create_question(self.association, self.owner)

    def create_named_member(self, name: str, email: str) -> Member:
        """Create a member with its own user."""
        return self.create_member(user=self.create_user(username=name, email=email))

    def create_question(self, association: object, member: Member) -> HelpQuestion:
        """Create a question on the run with an attachment."""
        return HelpQuestion.objects.create(
            member=member,
            run=self.run,
            association=association,
            text="Question",
            attachment="attachment/file.pdf",
        )

    def add_event_role(self, member: Member, number: int, permission_slugs: list[str]) -> None:
        """Give the member an event role with the given permissions."""
        role, _created = EventRole.objects.get_or_create(
            event=self.event, number=number, defaults={"name": f"Role {number}"}
        )
        role.members.add(member)
        for slug in permission_slugs:
            feature, _created = Feature.objects.get_or_create(
                slug="help_test", defaults={"name": "Help", "placeholder": True}
            )
            module, _created = PermissionModule.objects.get_or_create(
                slug="help_test", defaults={"name": "Help", "icon": "question"}
            )
            permission, _created = EventPermission.objects.get_or_create(
                slug=slug, defaults={"name": slug, "number": 1, "feature": feature, "module": module}
            )
            role.permissions.add(permission)

    def open_attachment(self, member: Member, question: HelpQuestion | None = None) -> int:
        """Open the attachment as the member and return the status code."""
        self.client.force_login(member.user)
        question = question or self.question
        return self.client.get(reverse("help_attachment", args=[question.uuid])).status_code

    def test_owner_allowed(self) -> None:
        """The author of the question opens its attachment."""
        assert self.open_attachment(self.owner) == HTTPStatus.FOUND

    def test_association_role_allowed(self) -> None:
        """A member with an association role opens the attachment."""
        member = self.create_named_member("Exec", "exec@example.com")
        role = AssociationRole.objects.create(association=self.association, number=2, name="Exec")
        role.members.add(member)
        assert self.open_attachment(member) == HTTPStatus.FOUND

    def test_event_organizer_allowed(self) -> None:
        """The organizer of the question's event opens the attachment."""
        member = self.create_named_member("Orga", "orga@example.com")
        self.add_event_role(member, 1, [])
        assert self.open_attachment(member) == HTTPStatus.FOUND

    def test_event_staff_with_permission_allowed(self) -> None:
        """Event staff with the questions permission opens the attachment."""
        member = self.create_named_member("Staff", "staff@example.com")
        self.add_event_role(member, 2, ["orga_questions"])
        assert self.open_attachment(member) == HTTPStatus.FOUND

    def test_event_staff_without_permission_denied(self) -> None:
        """Event staff without the questions permission gets 404."""
        member = self.create_named_member("Staff", "staff@example.com")
        self.add_event_role(member, 2, [])
        assert self.open_attachment(member) == HTTPStatus.NOT_FOUND

    def test_other_member_denied(self) -> None:
        """A member without roles gets 404."""
        member = self.create_named_member("Other", "other@example.com")
        assert self.open_attachment(member) == HTTPStatus.NOT_FOUND

    def test_other_association_denied(self) -> None:
        """A question of another association is not reachable, even with an association role."""
        other_association = self.create_association(name="Other", slug="other-association")
        question = self.create_question(other_association, self.owner)
        member = self.create_named_member("Exec", "exec@example.com")
        role = AssociationRole.objects.create(association=self.association, number=1, name="Admin")
        role.members.add(member)
        assert self.open_attachment(member, question) == HTTPStatus.NOT_FOUND
