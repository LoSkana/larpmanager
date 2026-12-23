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

"""Tests for the sessions published in the EasyVerein calendar."""

from datetime import date
from unittest.mock import patch

from django.core.cache import cache

from larpmanager.cache.config import save_single_config
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Event, Run
from larpmanager.models.miscellanea import EasyvereinLink
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.easyverein.calendar import LINK_RUN, sync_missing_calendar_events, sync_run_calendar
from larpmanager.utils.services.easyverein.client import EasyvereinClient, save_easyverein_token


class TestEasyvereinCalendar(BaseTestCase):
    """Test creation, update, cancellation and removal of the calendar events."""

    def setUp(self) -> None:
        """Enable the calendar on the test organization, with a visible session."""
        super().setUp()
        cache.clear()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)
        save_easyverein_token(self.association.id, "token")
        save_single_config(self.association, "easyverein_calendar_id", "42")
        self.run = self.get_run()
        Run.objects.filter(pk=self.run.pk).update(
            start=date(2027, 5, 1), end=date(2027, 5, 3), development=DevelopStatus.SHOW
        )
        patchers = {
            name: patch.object(EasyvereinClient, name, autospec=True, return_value={"id": 700})
            for name in ("post", "patch", "delete")
        }
        patchers["get"] = patch.object(EasyvereinClient, "get", autospec=True, return_value={"id": 700})
        self.mocks = {name: patcher.start() for name, patcher in patchers.items()}
        for patcher in patchers.values():
            self.addCleanup(patcher.stop)

    def _set(self, **fields: object) -> None:
        """Update the test session without signals."""
        Run.objects.filter(pk=self.run.pk).update(**fields)

    def test_create_then_update(self) -> None:
        """A visible session is created once, then updated (sending canceled only to cancel)."""
        sync_run_calendar(self.run.id)
        path, payload = self.mocks["post"].call_args.args[1:]
        assert path == "event"
        assert payload["calendar"] == 42
        assert (payload["start"], payload["end"]) == ("2027-05-01T00:00:00", "2027-05-03T23:59:59")
        assert payload["allDay"]
        assert not payload["canceled"]
        assert payload["description"].startswith("<p>")
        assert payload["description"].endswith(f"/{self.run.get_slug()}/</p>")
        assert "href" not in payload["description"]
        assert EasyvereinLink.objects.get(kind=LINK_RUN, object_id=self.run.id).easyverein_id == "700"

        self._set(end=date(2027, 5, 4))
        sync_run_calendar(self.run.id)
        path, payload = self.mocks["patch"].call_args.args[1:]
        assert path == "event/700"
        assert payload["end"] == "2027-05-04T23:59:59"
        assert "canceled" not in payload

        self._set(development=DevelopStatus.CANC)
        sync_run_calendar(self.run.id)
        assert self.mocks["post"].call_count == 1
        path, payload = self.mocks["patch"].call_args.args[1:]
        assert path == "event/700"
        assert payload["canceled"]

    def test_cancelled_event_is_final(self) -> None:
        """A cancelled EasyVerein event is not changed again; a session active again gets a new event."""
        sync_run_calendar(self.run.id)
        self.mocks["get"].return_value = {"id": 700, "canceled": True}
        self._set(development=DevelopStatus.CANC)
        sync_run_calendar(self.run.id)
        self.mocks["patch"].assert_not_called()

        self.mocks["post"].return_value = {"id": 701}
        self._set(development=DevelopStatus.SHOW)
        sync_run_calendar(self.run.id)
        assert self.mocks["post"].call_count == 2
        assert EasyvereinLink.objects.get(kind=LINK_RUN, object_id=self.run.id).easyverein_id == "701"

    def test_hidden_removed(self) -> None:
        """A session hidden again is removed from the calendar; never published ones are skipped."""
        self._set(development=DevelopStatus.START)
        sync_run_calendar(self.run.id)
        self.mocks["post"].assert_not_called()

        self._set(development=DevelopStatus.SHOW)
        sync_run_calendar(self.run.id)
        self._set(development=DevelopStatus.START)
        sync_run_calendar(self.run.id)
        self.mocks["delete"].assert_called_once()
        assert self.mocks["delete"].call_args.args[1] == "event/700"
        assert not EasyvereinLink.objects.filter(kind=LINK_RUN).exists()

    def test_without_calendar(self) -> None:
        """Nothing is sent without a configured calendar."""
        save_single_config(self.association, "easyverein_calendar_id", "")
        sync_run_calendar(self.run.id)
        self.mocks["post"].assert_not_called()

    def test_calendar_by_name_or_short(self) -> None:
        """The calendar can be configured by name or short name, resolved to its id."""
        calendars = [
            {"id": 3000173, "name": "Inseln der Macht", "short": "I"},
            {"id": 632119131, "name": "IDM-LM", "short": "idm2"},
        ]
        for value in ("IDM-LM", "idm2"):
            cache.clear()
            save_single_config(self.association, "easyverein_calendar_id", value)
            EasyvereinLink.objects.filter(kind=LINK_RUN).delete()
            with patch.object(EasyvereinClient, "get_all", autospec=True, return_value=calendars):
                sync_run_calendar(self.run.id)
            assert self.mocks["post"].call_args.args[2]["calendar"] == 632119131

    def test_unknown_calendar(self) -> None:
        """An unknown calendar sends nothing (logged)."""
        save_single_config(self.association, "easyverein_calendar_id", "Nicht da")
        with patch.object(EasyvereinClient, "get_all", autospec=True, return_value=[]):
            sync_run_calendar(self.run.id)
        self.mocks["post"].assert_not_called()

    def test_missing_events_caught_up(self) -> None:
        """Visible sessions without a calendar event are published by the catch-up, once."""
        assert sync_missing_calendar_events() == 1
        assert EasyvereinLink.objects.filter(kind=LINK_RUN, object_id=self.run.id).exists()
        assert sync_missing_calendar_events() == 0

    def test_description_with_event_text(self) -> None:
        """The calendar event carries the event description, without unsafe markup, before the link."""
        Event.objects.filter(pk=self.run.event_id).update(
            description="<p>Ein <strong>Abenteuer</strong></p><script>alert(1)</script>"
        )
        sync_run_calendar(self.run.id)
        description = self.mocks["post"].call_args.args[2]["description"]
        assert description.startswith("<p>Ein <strong>Abenteuer</strong></p>")
        assert "<script>" not in description
        assert description.endswith(f"/{self.run.get_slug()}/</p>")
        assert "href" not in description
