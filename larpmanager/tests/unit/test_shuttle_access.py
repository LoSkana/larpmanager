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

"""Tests for the access to shuttle requests."""

from datetime import date, time
from http import HTTPStatus

from django.contrib.auth.models import User
from django.urls import reverse

from larpmanager.cache.feature import reset_association_features
from larpmanager.models.access import AssociationRole
from larpmanager.models.association import Association
from larpmanager.models.base import Feature
from larpmanager.models.member import Member
from larpmanager.models.miscellanea import ShuttleService, ShuttleStatus
from larpmanager.tests.unit.base import BaseTestCase


class TestShuttleAccess(BaseTestCase):
    """The staff manages all the requests of its association, the other members only their own."""

    def setUp(self) -> None:
        """Create the requests of two members and one of another association."""
        super().setUp()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="shuttle", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)

        self.owner = self._create_member("shuttle_owner")
        self.other = self._create_member("shuttle_other")
        self.staff = self._create_member("shuttle_staff")
        role = AssociationRole.objects.create(association=self.association, name="Drivers", number=57)
        role.members.add(self.staff)

        foreign = Association.objects.create(name="Shuttle Foreign", slug="shuttle-foreign")
        self.own_request = self._create_request(self.owner, self.association, "Owner street")
        self.other_request = self._create_request(self.other, self.association, "Other street")
        self.foreign_request = self._create_request(self.owner, foreign, "Foreign street")

    @staticmethod
    def _create_member(username: str) -> Member:
        return User.objects.create_user(username=username, email=f"{username}@example.com", password="x").member

    @staticmethod
    def _create_request(member: Member, association: Association, address: str) -> ShuttleService:
        return ShuttleService.objects.create(
            member=member,
            association=association,
            passengers=1,
            address=address,
            info="Red coat",
            date=date(2030, 1, 1),
            time=time(10, 0),
        )

    def _login(self, member: Member) -> None:
        self.client.force_login(member.user, backend="django.contrib.auth.backends.ModelBackend")
        session = self.client.session
        session["debug_slug"] = self.association.slug
        session.save()

    @staticmethod
    def _edit_url(shuttle: ShuttleService) -> str:
        return reverse("shuttle_edit", args=[shuttle.uuid])

    def _data(self, **values: object) -> dict:
        return {
            "passengers": 3,
            "address": "New street",
            "info": "Blue coat",
            "date": "2030-01-02",
            "time": "11:00",
            **values,
        }

    def test_member_lists_only_own_requests(self) -> None:
        """A member without roles does not see the requests of the others."""
        self._login(self.owner)
        content = self.client.get(reverse("shuttle")).content.decode()
        assert "Owner street" in content
        assert "Other street" not in content
        assert "Foreign street" not in content

    def test_staff_lists_association_requests(self) -> None:
        """The staff sees all the requests of its association only."""
        self._login(self.staff)
        content = self.client.get(reverse("shuttle")).content.decode()
        assert "Owner street" in content
        assert "Other street" in content
        assert "Foreign street" not in content

    def test_member_cannot_open_other_requests(self) -> None:
        """A member cannot read nor change the requests of the others."""
        self._login(self.owner)
        for shuttle in (self.other_request, self.foreign_request):
            with self.subTest(address=shuttle.address):
                url = self._edit_url(shuttle)
                assert self.client.get(url).status_code == HTTPStatus.NOT_FOUND
                assert self.client.post(url, self._data()).status_code == HTTPStatus.NOT_FOUND
                assert ShuttleService.objects.get(pk=shuttle.pk).address == shuttle.address

    def test_staff_cannot_open_foreign_request(self) -> None:
        """The staff cannot open a request of another association."""
        self._login(self.staff)
        assert self.client.get(self._edit_url(self.foreign_request)).status_code == HTTPStatus.NOT_FOUND

    def test_owner_edits_only_details(self) -> None:
        """The owner updates the details of the request, not the fields managed by the staff."""
        self._login(self.owner)
        data = self._data(status=ShuttleStatus.DONE, notes="Forged", working=self.other.pk, member=self.other.pk)
        response = self.client.post(self._edit_url(self.own_request), data)
        assert response.status_code == HTTPStatus.FOUND

        self.own_request.refresh_from_db()
        assert self.own_request.address == "New street"
        assert self.own_request.status == ShuttleStatus.OPEN
        assert self.own_request.working is None
        assert self.own_request.member == self.owner

    def test_staff_updates_status(self) -> None:
        """The staff updates the status, without changing who made the request."""
        self._login(self.staff)
        url = self._edit_url(self.own_request)
        form = self.client.get(url).context["form"]
        assert "member" not in form.fields

        data = self._data(status=ShuttleStatus.COMING, member=self.other.pk, working=self.staff.pk, notes="White van")
        response = self.client.post(url, data)
        assert response.status_code == HTTPStatus.FOUND, response.context["form"].errors

        self.own_request.refresh_from_db()
        assert self.own_request.status == ShuttleStatus.COMING
        assert self.own_request.member == self.owner
