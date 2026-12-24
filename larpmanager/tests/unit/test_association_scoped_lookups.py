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

"""Tests for views retrieving objects by an identifier sent by the user, limited to the current organization."""

from http import HTTPStatus
from unittest.mock import patch

import pytest
from django.http import Http404
from django.test import RequestFactory

from larpmanager.models.association import Association
from larpmanager.models.member import Badge, Member, Membership
from larpmanager.models.miscellanea import Album, ChatMessage, Contact, HelpQuestion
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.common import get_album_cod
from larpmanager.views.exe.member import exe_badges_toggle, exe_membership_evaluation
from larpmanager.views.orga.member import orga_questions_answer, orga_questions_close
from larpmanager.views.user.member import chat


class TestAssociationScopedLookups(BaseTestCase):
    """Members and albums of other organizations cannot be reached by their identifier."""

    def setUp(self) -> None:
        """Create a member of the organization, and one only of another organization."""
        super().setUp()
        self.association = self.get_association()
        self.other = Association.objects.create(name="Other", slug="otherorg")
        self.me = self.new_member("scopedme", self.association)
        self.colleague = self.new_member("scopedcolleague", self.association)
        self.stranger = self.new_member("scopedstranger", self.other)

    def new_member(self, username: str, association: Association) -> Member:
        """Create a user, member only of the given organization."""
        member = self.create_user(username=username, email=f"{username}@example.com").member
        Membership.objects.filter(member=member).delete()
        Membership.objects.create(member=member, association=association)
        return member

    def send_message(self, receiver: Member) -> int:
        """Post a chat message to a member, returning the response status."""
        request = RequestFactory().post("/chat/", {"text": "Hello"})
        request.user = self.me.user
        context = {"association_id": self.association.id, "member": self.me, "features": {"chat": 1}}
        with (
            patch("larpmanager.views.user.member.get_context", return_value=context),
            patch("larpmanager.views.user.member.messages"),
        ):
            request.path_info = "/chat/"
            return chat(request, str(receiver.uuid)).status_code

    def toggle_badge(self, badge: Badge, member: Member) -> bytes:
        """Toggle a badge of a member, returning the response content."""
        request = RequestFactory().post("/", {"badge_uuid": str(badge.uuid), "member_uuid": str(member.uuid)})
        request.user = self.me.user
        with patch(
            "larpmanager.views.exe.member.check_association_context",
            return_value={"association_id": self.association.id},
        ):
            return exe_badges_toggle(request).content

    def test_chat(self) -> None:
        """Messages are sent only to members of the organization."""
        assert self.send_message(self.colleague) == HTTPStatus.FOUND
        with pytest.raises(Http404):
            self.send_message(self.stranger)
        assert not ChatMessage.objects.filter(receiver=self.stranger).exists()

    def test_chat_contacts_by_association(self) -> None:
        """Two members sharing two organizations have distinct contacts in each of them."""
        Contact.objects.create(me=self.colleague, you=self.me, association=self.other, num_unread=5)
        self.send_message(self.colleague)
        contacts = Contact.objects.filter(me=self.colleague, you=self.me)
        assert contacts.get(association=self.association).num_unread == 1
        assert contacts.get(association=self.other).num_unread == 5

    def test_badge(self) -> None:
        """Badges are assigned only to members of the organization."""
        badge = Badge.objects.create(name="B", name_eng="B", descr="D", descr_eng="D", association=self.association)
        assert b"added" in self.toggle_badge(badge, self.colleague)
        assert b"ko" in self.toggle_badge(badge, self.stranger)
        assert list(badge.members.all()) == [self.colleague]

    def test_membership_evaluation(self) -> None:
        """Opening the evaluation of a member of another organization does not add them to this one."""
        request = RequestFactory().get("/")
        request.user = self.me.user
        with (
            patch(
                "larpmanager.views.exe.member._check_membership_context",
                return_value={"association_id": self.association.id},
            ),
            pytest.raises(Http404),
        ):
            exe_membership_evaluation(request, str(self.stranger.uuid))
        assert not Membership.objects.filter(member=self.stranger, association=self.association).exists()

    def test_questions(self) -> None:
        """Organizers answer only to members who asked a question to the organization."""
        HelpQuestion.objects.create(member=self.stranger, association=self.other, text="Hi")
        for view in (orga_questions_answer, orga_questions_close):
            request = RequestFactory().post("/", {"text": "Answer"})
            request.user = self.me.user
            with (
                patch(
                    "larpmanager.views.orga.member.check_event_context",
                    return_value={"association_id": self.association.id, "run": self.get_run()},
                ),
                pytest.raises(Http404),
            ):
                view(request, "test", str(self.stranger.uuid))

    def test_album(self) -> None:
        """An album is found by code only from its own run."""
        run = self.get_run()
        other_run = self.create_event(association=self.other, name="Foreign", slug="foreign").runs.first()
        album = Album.objects.create(name="Mine", run=run, association=self.association)
        foreign = Album.objects.create(name="Foreign", run=other_run, association=self.other)

        context = {"run": run}
        get_album_cod(context, album.cod)
        assert context["album"] == album
        with pytest.raises(Http404):
            get_album_cod(context, foreign.cod)
