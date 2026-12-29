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

"""Tests for the profile fields read by an association: only those the member shared with it."""

from http import HTTPStatus
from unittest.mock import patch

from django.contrib.auth.models import User
from django.urls import reverse

from larpmanager.cache.association import clear_association_cache
from larpmanager.cache.feature import clear_event_features_cache, reset_association_features
from larpmanager.forms.member import ProfileForm
from larpmanager.models.access import (
    AssociationPermission,
    AssociationRole,
    EventPermission,
    EventRole,
    PermissionModule,
)
from larpmanager.models.association import AssociationTextType
from larpmanager.models.base import Feature
from larpmanager.models.member import Member, Membership, MembershipStatus, NewsletterChoices
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.pdf import sheets
from larpmanager.utils.users.shared_fields import SHARED_PROFILE_FIELDS, hide_unshared_fields


class TestSharedProfileFields(BaseTestCase):
    """The profile is one for all the associations, each reads only what the member confirmed to it."""

    def setUp(self) -> None:
        """Create a player with health data, sharing only the diet, and an administrator."""
        super().setUp()
        self.association = self.get_association()
        self.association.mandatory_fields = "diet"
        self.association.optional_fields = "safety,phone_contact"
        self.association.save()
        clear_association_cache(self.association.slug)
        self.run = self.get_run()
        self.event = self.run.event
        self.event.slug = "sharedevent"
        self.event.save()
        self._create_permissions()

        self.player = self._create_member("shared_player")
        Member.objects.filter(pk=self.player.pk).update(
            name="Ann", surname="Smith", diet="Vegan", safety="Asthma", phone_contact="+390000001"
        )
        self.player.refresh_from_db()
        self.membership = Membership.objects.get(member=self.player, association=self.association)
        self.membership.status = MembershipStatus.JOINED
        self.membership.compiled = True
        self.membership.shared_fields = "diet"
        self.membership.save()
        self.create_registration(member=self.player, run=self.run)

        self.admin = self._create_member("shared_admin")
        role, _created = AssociationRole.objects.get_or_create(
            association=self.association, number=1, defaults={"name": "Admin"}
        )
        role.members.add(self.admin)
        EventRole.objects.get_or_create(event=self.event, number=1, defaults={"name": "Organizer"})[0].members.add(
            self.admin
        )
        self._login(self.admin)

    def _create_permissions(self) -> None:
        """Create the permissions of the pages under test."""
        module = PermissionModule.objects.create(name="Shared", slug="sharedtest", icon="tag")
        feature = Feature.objects.create(name="Shared", slug="sharedtest", placeholder=True)
        for model, slugs in (
            (AssociationPermission, ("exe_membership", "exe_newsletter")),
            (EventPermission, ("orga_registrations", "orga_characters", "orga_safety", "orga_diet", "orga_sensitive")),
        ):
            for slug in slugs:
                model.objects.get_or_create(
                    slug=slug, defaults={"name": slug, "number": 1, "feature": feature, "module": module}
                )
        membership_feature, _created = Feature.objects.get_or_create(
            slug="membership", defaults={"name": "Membership", "overall": True}
        )
        self.association.features.add(membership_feature)
        reset_association_features(self.association.id)
        clear_event_features_cache(self.event.id)

    def _create_member(self, username: str) -> Member:
        member = User.objects.create_user(username=username, email=f"{username}@example.com").member
        Membership.objects.get_or_create(member=member, association=self.association)
        return member

    def _login(self, member: Member) -> None:
        self.client.force_login(member.user, backend="django.contrib.auth.backends.ModelBackend")
        session = self.client.session
        session["debug_slug"] = self.association.slug
        session.save()

    def _get(self, view_name: str, *args: str) -> str:
        response = self.client.get(reverse(view_name, args=args))
        assert response.status_code == HTTPStatus.OK, (view_name, response.status_code)
        return response.content.decode()

    def test_staff_pages(self) -> None:
        """Each page with personal data shows the shared fields only."""
        slug = self.run.get_slug()
        assert "Vegan" in self._get("orga_diet", slug)
        assert "Asthma" not in self._get("orga_safety", slug)
        assert "+390000001" not in self._get("orga_sensitive", slug)
        content = self._get("exe_member", self.player.uuid)
        assert "Vegan" in content
        assert "Asthma" not in content
        assert "+390000001" not in content
        popup = self.client.post(reverse("orga_registration_member", args=[slug]), {"mid": self.player.uuid})
        assert "Vegan" in popup.json()["v"]
        assert "Asthma" not in popup.json()["v"]

        # Hiding the fields never changes the stored profile
        self.player.refresh_from_db()
        assert self.player.safety == "Asthma"

        self.membership.shared_fields = "diet,safety"
        self.membership.save()
        assert "Asthma" in self._get("orga_safety", slug)

    def test_membership_request(self) -> None:
        """The template of the membership request receives the shared fields only."""
        with (
            patch.object(sheets, "xhtml_pdf") as render,
            patch.object(sheets, "return_pdf"),
            patch.object(sheets, "get_association_text", return_value="x") as text,
        ):
            sheets.get_membership_request({"association_id": self.association.id}, self.player)
        text.assert_called_once_with(self.association.id, AssociationTextType.MEMBERSHIP)
        data = render.call_args.args[0]["member"]
        assert data["diet"] == "Vegan"
        assert data["safety"] == ""
        assert data["phone_contact"] == ""
        assert data["name"] == "Ann"
        assert "media_token" not in data

    def test_visitor_is_not_reachable(self) -> None:
        """Who only visited the site of the association has no page in the membership management."""
        visitor = self._create_member("shared_visitor")
        for view_name in ("exe_membership_evaluation", "exe_membership_request", "exe_membership_status"):
            with self.subTest(view_name=view_name):
                response = self.client.get(reverse(view_name, args=[visitor.uuid]))
                assert response.status_code == HTTPStatus.NOT_FOUND

    def test_newsletter(self) -> None:
        """The newsletter lists only who shared the data, the export skips who refused it."""
        self._create_member("shared_visitor")
        content = self._get("exe_newsletter")
        assert self.player.email in content
        assert "shared_visitor" not in content
        url = reverse("exe_newsletter_csv", args=[self.player.language])
        assert self.player.email in self.client.get(url).content.decode()
        self.membership.newsletter = NewsletterChoices.NO
        self.membership.save()
        assert self.player.email not in self.client.get(url).content.decode()

    def test_consent_is_asked_for_added_fields(self) -> None:
        """The consent is asked again only when the organization collects fields not shared yet."""
        params = {
            "association_id": self.association.id,
            "members_fields": {"diet", "safety"},
            "membership": self.membership,
            "features": {},
        }
        form = ProfileForm(instance=self.player, context=params)
        assert "share" in form.fields
        assert "Safety" in form.fields["share"].help_text
        self.membership.shared_fields = ",".join(form.get_shared_fields())
        assert self.membership.shared_fields == "diet,safety"
        assert "share" not in ProfileForm(instance=self.player, context=params).fields

    def test_withdrawal(self) -> None:
        """Withdrawing the consent requires a confirmation, and hides all the fields."""
        self._login(self.player)
        url = reverse("profile_privacy_rewoke", args=[self.association.slug])
        self.client.get(url)
        self.membership.refresh_from_db()
        assert self.membership.status == MembershipStatus.JOINED

        self.client.post(url)
        self.membership.refresh_from_db()
        assert self.membership.status == MembershipStatus.EMPTY
        assert not self.membership.compiled
        assert self.membership.shared_fields == ""

        # A new signup does not share the profile again
        self.player.join(self.association.id)
        hide_unshared_fields([self.player], self.association.id)
        assert not any(getattr(self.player, field_name) for field_name in SHARED_PROFILE_FIELDS)

    def test_removed_member_stays_removed(self) -> None:
        """A member removed by the association cannot clear the removal by withdrawing the consent."""
        self.membership.status = MembershipStatus.REWOKED
        self.membership.save()
        self._login(self.player)
        response = self.client.post(reverse("profile_privacy_rewoke", args=[self.association.slug]))
        assert response.status_code == HTTPStatus.NOT_FOUND
        self.membership.refresh_from_db()
        assert self.membership.status == MembershipStatus.REWOKED
