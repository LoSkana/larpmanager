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

"""Tests for the login of LM admins as another user."""

import json
import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.urls import reverse
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.plugins.otp_totp.models import TOTPDevice

from larpmanager.models.member import Member
from larpmanager.models.miscellanea import Log
from larpmanager.tests.unit.base import BaseTestCase


class TestDebugUser(BaseTestCase):
    """The login as another user is POST-only, logged, and restricted to verified admins."""

    def setUp(self) -> None:
        """Log in a superuser on the main domain."""
        super().setUp()
        self.admin = User.objects.create_superuser(username="lm_admin", email="lm_admin@example.com", password="x")
        self.target = User.objects.create_user(username="target", email="target@example.com", password="x").member
        self.url = reverse("debug_user", args=[self.target.pk])
        self._login(self.admin)

    def _login(self, user: User) -> None:
        self.client.force_login(user)
        session = self.client.session
        session["debug_slug"] = ""
        session.save()

    def _current_user_id(self) -> int:
        return int(self.client.session["_auth_user_id"])

    def _logs(self) -> list[Log]:
        return list(Log.objects.filter(cls="DebugLogin", eid=self.target.pk))

    def test_get_rejected(self) -> None:
        """A GET request does not change the logged user."""
        with self.settings(SINGLE_ORGANIZATION=None):
            assert self.client.get(self.url).status_code == 405
        assert self._current_user_id() == self.admin.pk
        assert not self._logs()

    def test_post_logs_in_and_records(self) -> None:
        """A POST request logs in as the member and records who did it."""
        with self.settings(SINGLE_ORGANIZATION=None):
            assert self.client.post(self.url).status_code == 302
        assert self._current_user_id() == self.target.user_id
        (log,) = self._logs()
        assert log.member == Member.objects.get(user=self.admin)
        assert json.loads(log.dct)["target_user_id"] == self.target.user_id

    def test_non_admin_rejected(self) -> None:
        """A normal user cannot log in as another one."""
        self._login(User.objects.create_user(username="other", email="other@example.com", password="x"))
        with self.settings(SINGLE_ORGANIZATION=None):
            assert self.client.post(self.url).status_code == 404
        assert not self._logs()

    def test_otp_must_be_verified(self) -> None:
        """An admin with an OTP device must have verified it in the session."""
        device = TOTPDevice.objects.create(user=self.admin, name="phone", confirmed=True)
        with self.settings(SINGLE_ORGANIZATION=None):
            self.assertRedirects(self.client.post(self.url), reverse("otp_verify"), fetch_redirect_response=False)
            assert not self._logs()

            self._login(self.admin)
            session = self.client.session
            session[DEVICE_ID_SESSION_KEY] = device.persistent_id
            session.save()
            assert self.client.post(self.url).status_code == 302
        assert len(self._logs()) == 1

    def test_unavailable_in_production(self) -> None:
        """In production neither the login nor its admin button are available."""
        with (
            patch.dict(os.environ, {"ENV": "prod"}),
            self.settings(SINGLE_ORGANIZATION=None, ALLOWED_HOSTS=["larpmanager.com"]),
        ):
            assert self.client.post(self.url, HTTP_HOST="larpmanager.com").status_code == 404
            admin_url = reverse("admin:larpmanager_member_change", args=[self.target.pk])
            response = self.client.get(admin_url, HTTP_HOST="larpmanager.com")
        self.assertNotContains(response, self.url)
        assert self._current_user_id() == self.admin.pk
        assert not self._logs()

    def test_member_admin_button(self) -> None:
        """The admin page of the member offers the login as a POST form."""
        with self.settings(SINGLE_ORGANIZATION=None):
            response = self.client.get(reverse("admin:larpmanager_member_change", args=[self.target.pk]))
        self.assertContains(response, f'<form method="post" action="{self.url}">')

    def test_member_admin_button_hidden_in_organization(self) -> None:
        """The button is hidden within an organization, where the login is not served."""
        self.client.force_login(self.admin)
        session = self.client.session
        session["debug_slug"] = self.get_association().slug
        session.save()
        response = self.client.get(reverse("admin:larpmanager_member_change", args=[self.target.pk]))
        assert response.status_code == 200
        self.assertNotContains(response, self.url)
