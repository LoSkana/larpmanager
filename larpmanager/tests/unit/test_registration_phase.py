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

"""Tests for the registration phase of a run, and for the screens wording it."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone

from larpmanager.models.event import DevelopStatus, RegistrationStatus, Run
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.publication.api import _build_published_event_data
from larpmanager.utils.registrations.phase import (
    RegistrationPhase,
    get_registration_phase,
    get_registration_phase_label,
)
from larpmanager.utils.registrations.status import registration_status
from larpmanager.views.user.registration import _check_registration_status

LINK = "https://example.com/signup"
PAST = timedelta(days=-1)
FUTURE = timedelta(days=1)

OPEN, CLOSED, PRE, EXTERNAL, ON_DATE, CLOSING = (
    {"registration_status": status}
    for status in (
        RegistrationStatus.OPEN,
        RegistrationStatus.CLOSED,
        RegistrationStatus.PRE,
        RegistrationStatus.EXTERNAL,
        RegistrationStatus.FUTURE,
        RegistrationStatus.CLOSING,
    )
)
ENDED = {"start": timezone.localdate() - timedelta(days=9), "end": timezone.localdate() - timedelta(days=8)}
DONE = {"development": DevelopStatus.DONE}
CANCELLED = {"development": DevelopStatus.CANC}

# (case, run fields, offset of the registration date, spots left, phase, player "open", published status, label)
CASES = [
    ("external", EXTERNAL, None, "primary", "external", True, "external", "Registrations on external link"),
    ("pre-registration", PRE, None, "primary", "preregister", False, "preregister", "Pre-registration active"),
    ("closed", CLOSED, None, "primary", "closed", False, "closed", "Registration closed"),
    ("opening not set", ON_DATE, None, "primary", "not_set", False, "not_set", "Registrations opening not set"),
    ("opening ahead", ON_DATE, FUTURE, "primary", "future", False, "future", "Registrations opening on: "),
    ("opening passed", ON_DATE, PAST, "primary", "primary", True, "primary", "Registrations open"),
    ("closing not set", CLOSING, None, "primary", "primary", True, "primary", "Registrations open"),
    ("closing ahead", CLOSING, FUTURE, "primary", "primary", True, "primary", "Registrations open"),
    ("closing passed", CLOSING, PAST, "primary", "closed", False, "closed", "Registration closed"),
    ("open", OPEN, None, "primary", "primary", True, "primary", "Registrations open"),
    ("reserve", OPEN, None, "filler", "filler", True, "filler", "Reserve registrations"),
    ("waiting", OPEN, None, "waiting", "waiting", True, "waiting", "Waiting list registrations"),
    ("sold out", OPEN, None, "closed", "sold_out", True, "closed", "Registration closed"),
    ("concluded", OPEN | DONE, None, "primary", "concluded", False, "closed", "Registration closed"),
    ("cancelled", OPEN | CANCELLED, None, "primary", "concluded", False, "closed", "Registration closed"),
    ("concluded external", EXTERNAL | DONE, None, "primary", "concluded", False, "closed", "Registration closed"),
    ("ended", OPEN | ENDED, None, "primary", "concluded", True, "closed", "Registration closed"),
]


class TestRegistrationPhase(BaseTestCase):
    """Test that every screen agrees on the registration phase"""

    def _prepare(self, fields: dict, offset: timedelta | None) -> Run:
        """Return an unsaved upcoming run with the given fields."""
        today = timezone.localdate()
        values = {
            "development": DevelopStatus.SHOW,
            "start": today + timedelta(days=30),
            "end": today + timedelta(days=31),
            "register_link": LINK,
            "registration_open": timezone.now() + offset if offset else None,
        }
        run = self.get_run()
        for name, value in {**values, **fields}.items():
            setattr(run, name, value)
        return run

    def _patch_spots(self, spots: str) -> Any:
        """Force the kind of spots left in the event."""

        def fill(_run: Run, _features: dict, run_status: dict, _context: dict | None = None) -> None:
            run_status[spots] = True

        self.enterContext(patch("larpmanager.utils.registrations.phase.registration_available", side_effect=fill))
        self.enterContext(patch("larpmanager.utils.registrations.status.registration_available", side_effect=fill))

    def test_every_phase(self) -> None:
        """The phase, the player page, the API and the organizer label follow the same table"""
        for case, fields, offset, spots, phase, is_open, published, label in CASES:
            with self.subTest(case):
                run = self._prepare(fields, offset)
                self._patch_spots(spots)

                found = get_registration_phase(run)
                self.assertEqual(found[0], phase)
                self.assertTrue(get_registration_phase_label(*found).startswith(label))
                self.assertEqual(registration_status({}, run, None)["open"], is_open)
                data = _build_published_event_data(RequestFactory().get("/"), run)
                self.assertEqual(data["status"], published)

    def test_every_phase_is_covered(self) -> None:
        """The table has at least one case for each phase"""
        self.assertEqual({case[4] for case in CASES}, {phase.value for phase in RegistrationPhase})

    def test_additional_value(self) -> None:
        """The phase carries the external link or the opening date"""
        self.assertEqual(get_registration_phase(self._prepare(EXTERNAL, None))[1], LINK)
        run = self._prepare(ON_DATE, FUTURE)
        self.assertEqual(get_registration_phase(run)[1], run.registration_open)

    def test_closing_date_shown_to_players(self) -> None:
        """Players see when registrations close, only if there is a date"""
        self._patch_spots("primary")
        self.assertIn("close on", registration_status({}, self._prepare(CLOSING, FUTURE), None)["details"])
        self.assertEqual(registration_status({}, self._prepare(CLOSING, None), None)["details"], "")

    def _register_page(self, fields: dict, offset: timedelta | None = None) -> Any:
        """Return the redirect target or the template answered to a direct link, None if it can go on."""
        run = self._prepare(fields, offset)
        context = {"run": run, "event": SimpleNamespace(slug="test"), "run_status": {"primary": True}}
        module = "larpmanager.views.user.registration"
        with patch(f"{module}.render", side_effect=lambda _request, template, _context: HttpResponse(template)):
            response = _check_registration_status(RequestFactory().get("/"), context)
        if response is None:
            return None
        return response.url if response.status_code == 302 else response.content.decode()

    def test_register_page(self) -> None:
        """A direct link to the form is refused unless registrations are open"""
        closed = "larpmanager/event/closed.html"
        not_open = "larpmanager/event/not_open.html"

        for case, fields, offset, expected in (
            ("open", OPEN, None, None),
            ("closing ahead", CLOSING, FUTURE, None),
            ("closing not set", CLOSING, None, None),
            ("closing passed", CLOSING, PAST, closed),
            ("concluded", OPEN | DONE, None, closed),
            ("cancelled", OPEN | CANCELLED, None, closed),
            ("ended", OPEN | ENDED, None, closed),
            ("closed", CLOSED, None, not_open),
            ("opening ahead", ON_DATE, FUTURE, not_open),
            ("opening not set", ON_DATE, None, not_open),
            ("opening passed", ON_DATE, PAST, None),
            ("external", EXTERNAL, None, LINK),
            ("external without link", EXTERNAL | {"register_link": ""}, None, None),
        ):
            with self.subTest(case):
                self.assertEqual(self._register_page(fields, offset), expected)

        self.assertIn("pre", self._register_page(PRE))
