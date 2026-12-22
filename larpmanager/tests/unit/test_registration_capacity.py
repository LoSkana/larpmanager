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


"""Tests for the player spots check when a registration is saved."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from django.core.exceptions import PermissionDenied

from larpmanager.forms.registration import RegistrationForm
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.registrations.save import _enforce_capacity_under_lock


class TestRegistrationCapacity(BaseTestCase):
    """Test which registrations take the player spots of an event"""

    def setUp(self) -> None:
        """Create an event with three player spots."""
        super().setUp()
        self.enterContext(patch("larpmanager.mail.registration.my_send_mail"))
        self.run_obj = self.get_run()
        Registration.objects.filter(run=self.run_obj).delete()
        self.run_obj.event.max_pg = 3
        self.run_obj.event.save()
        self.standard = self.ticket(event=self.run_obj.event)

    def _new(self, **kwargs: Any) -> Registration:
        defaults = {"run": self.run_obj, "member": self.get_member(), "ticket": self.standard}
        return Registration(**{**defaults, **kwargs})

    def _other(self, **kwargs: Any) -> Registration:
        member = self.create_member(user=self.create_user(username="other", email="other@test.it"))
        return self.create_registration(member=member, run=self.run_obj, **kwargs)

    def test_own_additionals_take_spots(self) -> None:
        """The additional tickets of the new registration must fit in the event"""
        _enforce_capacity_under_lock(self.run_obj, self._new(additionals=2))
        with self.assertRaises(PermissionDenied):
            _enforce_capacity_under_lock(self.run_obj, self._new(additionals=3))

    def test_other_additionals_take_spots(self) -> None:
        """The additional tickets of the other registrations are counted"""
        self._other(ticket=self.standard, additionals=2)
        with self.assertRaises(PermissionDenied):
            _enforce_capacity_under_lock(self.run_obj, self._new())

    def test_pending_requests_take_no_spot(self) -> None:
        """Pending signup requests leave the spots free"""
        self.run_obj.event.max_pg = 1
        self._other(pending=True)
        _enforce_capacity_under_lock(self.run_obj, self._new())

    def test_non_player_ticket_not_limited(self) -> None:
        """Tickets of non player tiers ignore the player spots"""
        self._other(ticket=self.standard, additionals=2)
        staff = self.ticket(event=self.run_obj.event, tier=TicketTier.STAFF, name="Staff", number=2)
        _enforce_capacity_under_lock(self.run_obj, self._new(ticket=staff))

    def test_form_reports_too_many_additionals(self) -> None:
        """The form shows an error when the additional tickets do not fit"""
        for additionals, fits in ((2, True), (3, False)):
            with self.subTest(additionals=additionals):
                errors = []
                form = SimpleNamespace(
                    params={"run": self.run_obj},
                    instance=Registration(),
                    add_error=lambda field, message, errors=errors: errors.append((field, message)),
                )
                data = {"ticket": self.standard, "additionals": str(additionals)}
                with patch("larpmanager.forms.registration.get_registration_counts", return_value={}):
                    RegistrationForm._validate_additionals_capacity(form, data)
                assert not errors if fits else errors[0][0] == "additionals"
