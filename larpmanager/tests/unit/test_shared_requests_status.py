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

"""Tests for the status of a pending signup request on every event linked to the one holding it."""

from datetime import timedelta
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from larpmanager.cache.config import save_single_config
from larpmanager.models.event import DevelopStatus, Event, Run
from larpmanager.models.registration import Registration
from larpmanager.tests.unit.base import APPROVAL, SharedRequestsTestCase
from larpmanager.utils.registrations import shared_requests
from larpmanager.utils.registrations.shared_requests import assign_request

PENDING_TEXT = "Signup request pending"
AWAITING_MESSAGE = "Your signup request is awaiting organizer approval"

CALENDAR_COVERED_RUNS = "larpmanager.views.user.event.get_covered_runs"
EVENT_COVERED_RUNS = "larpmanager.utils.core.base.get_linked_covered_runs"
REGISTER_LIST_COVERED_RUNS = "larpmanager.views.user.event.get_linked_covered_runs"


class TestSharedRequestsStatus(SharedRequestsTestCase):
    """A pending request shows on the home page and event page of every event it covers."""

    def setUp(self) -> None:
        """Create three linked events on the home page, and log in a player without registrations."""
        super().setUp()
        self.owner, self.second, self.third = self.create_linked_events()
        self.events = [self.owner, self.second, self.third]
        self.run_a, self.run_b, self.run_c = (self.get_first_run(event) for event in self.events)
        for event in self.events:
            self.set_dates(event)

        site_settings = override_settings(SINGLE_ORGANIZATION=self.owner.association.slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        self.member = self.create_member(user=self.create_user(username="player", email="player@example.com"))
        self.client.force_login(self.member.user)

    def set_dates(self, event: Event) -> None:
        """Move the runs of the event in the next month, so that they are shown on the home page."""
        start = timezone.localdate() + timedelta(days=30)
        Run.objects.filter(event=event).update(start=start, end=start + timedelta(days=2))

    def create_unlinked_event(self, name: str, slug: str) -> Run:
        """Create an event with the approval process and no links, and return its run on the home page."""
        event = self.create_approval_event(name, slug=slug)
        self.events.append(event)
        self.set_dates(event)
        return self.get_first_run(event)

    def send_request(self, run: Run) -> Registration:
        """Create a pending signup request of the player in the run."""
        return self.create_registration(member=self.member, run=run, pending=True, tot_iscr=0)

    def get_home(self) -> Any:
        """Open the home page of the organization."""
        response = self.client.get(reverse("home"))
        assert response.status_code == HTTPStatus.OK
        return response

    def get_calendar_statuses(self) -> dict[int, dict]:
        """Get the status of each card of the test events on the home page, by run."""
        event_ids = {event.id for event in self.events}
        return {run.id: run.status for run in self.get_home().context["all_runs"] if run.event_id in event_ids}

    def open_event(self, run: Run) -> Any:
        """Open the event page of the run."""
        response = self.client.get(reverse("event", args=[run.get_slug()]))
        assert response.status_code == HTTPStatus.OK
        return response

    def get_event_status(self, run: Run) -> dict:
        """Get the status shown on the event page of the run, checking it holds no registration of another run."""
        context = self.open_event(run).context
        assert context["registration"] == context["run_status"]["registration"]
        if context["registration"]:
            assert context["registration"].run_id == run.id
        return context["run_status"]

    def get_all_statuses(self) -> dict[str, dict]:
        """Get the statuses of the runs on the home page and on their event pages."""
        statuses = {f"home {run_id}": status for run_id, status in self.get_calendar_statuses().items()}
        for run in (self.run_a, self.run_b, self.run_c):
            statuses[f"event {run.id}"] = self.get_event_status(run)
        return statuses

    def assert_pending(self, status: dict) -> None:
        """Check that the status is the one of a signup request awaiting approval."""
        assert status["text"] == PENDING_TEXT
        assert status["status_type"] == "request_pending"
        assert status["action"] == {"label": "Awaiting approval", "label_long": AWAITING_MESSAGE}
        assert status["can_pay"] is False

    def assert_covered(self, status: dict) -> None:
        """Check that the status shows a request held by another run, without holding a registration."""
        self.assert_pending(status)
        assert status["registration"] is None

    def assert_registered(self, status: dict, run: Run) -> None:
        """Check that the status shows the approved registration of the player in the run."""
        assert status["registration"] == Registration.objects.get(member=self.member, run=run, pending=False)
        assert status["status_type"] != "request_pending"

    def test_pending_in_owner(self) -> None:
        """The request is pending on the owner card and on the linked ones."""
        self.assertNotContains(self.get_home(), PENDING_TEXT)
        signup_request = self.send_request(self.run_a)

        statuses = self.get_calendar_statuses()
        self.assert_pending(statuses[self.run_a.id])
        assert statuses[self.run_a.id]["registration"] == signup_request
        self.assert_covered(statuses[self.run_b.id])
        self.assert_covered(statuses[self.run_c.id])

        self.assert_pending(self.get_event_status(self.run_a))
        for run in (self.run_b, self.run_c):
            with self.subTest(run=str(run)):
                self.assert_covered(self.get_event_status(run))
                self.assertContains(self.open_event(run), PENDING_TEXT)

    def test_pending_in_hidden_owner(self) -> None:
        """A request held by a hidden run is still shown on the linked events."""
        self.send_request(self.run_a)
        self.set_development(self.owner, DevelopStatus.START)

        statuses = self.get_calendar_statuses()
        assert set(statuses) == {self.run_b.id, self.run_c.id}
        for run in (self.run_b, self.run_c):
            self.assert_covered(statuses[run.id])
            self.assert_covered(self.get_event_status(run))

    def test_approved_into_linked_run_only(self) -> None:
        """Once approved into a linked run, it shows the registration, and the others are back to normal."""
        before = self.get_all_statuses()
        signup_request = self.send_request(self.run_a)

        assert assign_request(signup_request.pk, [self.run_b])

        after = self.get_all_statuses()
        for page in ("home", "event"):
            with self.subTest(page=page):
                self.assert_registered(after.pop(f"{page} {self.run_b.id}"), self.run_b)
                before.pop(f"{page} {self.run_b.id}")
        assert after == before

    def test_approved_into_both(self) -> None:
        """Once approved into the owner and a linked run, both show their registration."""
        before = self.get_all_statuses()
        signup_request = self.send_request(self.run_a)

        assert assign_request(signup_request.pk, [self.run_a, self.run_b])

        after = self.get_all_statuses()
        for page in ("home", "event"):
            for run in (self.run_a, self.run_b):
                with self.subTest(page=page, run=str(run)):
                    self.assert_registered(after.pop(f"{page} {run.id}"), run)
                    before.pop(f"{page} {run.id}")
        assert after == before

    def test_rejected(self) -> None:
        """Once the request is rejected, every card and event page is back to normal."""
        before = self.get_all_statuses()
        signup_request = self.send_request(self.run_a)

        signup_request.delete()

        assert not Registration.objects.filter(member=self.member).exists()
        assert self.get_all_statuses() == before

    def test_confirmed_registration_not_shown_elsewhere(self) -> None:
        """A registration already approved in a linked run is never shown on the others."""
        before = self.get_all_statuses()
        self.create_registration(member=self.member, run=self.run_b)

        after = self.get_all_statuses()
        for page in ("home", "event"):
            self.assert_registered(after.pop(f"{page} {self.run_b.id}"), self.run_b)
            before.pop(f"{page} {self.run_b.id}")
        assert after == before

    def test_own_registration_comes_first(self) -> None:
        """A run where the player has a registration shows it, whatever is pending in the linked ones."""
        self.send_request(self.run_a)
        self.create_registration(member=self.member, run=self.run_b)

        statuses = self.get_calendar_statuses()
        self.assert_registered(statuses[self.run_b.id], self.run_b)
        self.assert_registered(self.get_event_status(self.run_b), self.run_b)
        self.assert_covered(statuses[self.run_c.id])

    def test_hidden_linked_run_left_out(self) -> None:
        """A hidden run of a linked event is not covered by the request."""
        signup_request = self.send_request(self.run_a)
        self.set_development(self.third, DevelopStatus.START)

        statuses = self.get_calendar_statuses()
        assert set(statuses) == {self.run_a.id, self.run_b.id}
        self.assert_covered(statuses[self.run_b.id])

        assert shared_requests.get_covered_runs([signup_request]) == {self.run_b.id}
        assert shared_requests.get_linked_covered_runs(self.third, self.member) == {self.run_b.id}

    def test_other_runs_of_the_group(self) -> None:
        """Every live run of the linked events is covered, the ones not live are not."""
        second_owner_run = self.create_run(event=self.owner, number=2, development=DevelopStatus.SHOW)
        second_linked_run = self.create_run(event=self.second, number=2, development=DevelopStatus.SHOW)
        concluded_run = self.create_run(event=self.third, number=2, development=DevelopStatus.DONE)
        signup_request = self.send_request(self.run_a)

        covered_runs = shared_requests.get_covered_runs([signup_request])

        assert covered_runs == {run.id for run in (self.run_b, self.run_c, second_owner_run, second_linked_run)}
        assert concluded_run.id not in covered_runs

    def test_runs_not_live_left_out(self) -> None:
        """The event pages of the concluded, cancelled and ended runs of a linked event are not covered."""
        yesterday = timezone.localdate() - timedelta(days=1)
        runs = [
            self.create_run(event=self.second, number=2, development=DevelopStatus.DONE),
            self.create_run(event=self.second, number=3, development=DevelopStatus.CANC),
            self.create_run(
                event=self.second, number=4, development=DevelopStatus.SHOW, start=yesterday, end=yesterday
            ),
        ]
        before = {run.id: self.get_event_status(run) for run in runs}
        self.send_request(self.run_a)

        for run in runs:
            with self.subTest(run=str(run)):
                assert self.get_event_status(run) == before[run.id]
        self.assert_covered(self.get_event_status(self.run_b))

    def test_request_in_run_without_dates(self) -> None:
        """A request held by a run without dates is shown on the linked events too."""
        Run.objects.filter(pk=self.run_a.pk).update(start=None, end=None)
        self.send_request(self.run_a)

        statuses = self.get_calendar_statuses()
        assert set(statuses) == {self.run_b.id, self.run_c.id}
        for run in (self.run_b, self.run_c):
            with self.subTest(run=str(run)):
                self.assert_covered(statuses[run.id])
                self.assert_covered(self.get_event_status(run))

    def test_event_register_list(self) -> None:
        """The list of the runs of a linked event shows the request on each of them."""
        start = timezone.localdate() + timedelta(days=60)
        next_run = self.create_run(event=self.second, number=2, development=DevelopStatus.SHOW, start=start, end=start)
        self.send_request(self.run_a)

        response = self.client.get(reverse("event_register", args=[self.second.slug]))

        assert response.status_code == HTTPStatus.OK
        statuses = {run.id: run.status for run in response.context["list"]}
        assert set(statuses) == {self.run_b.id, next_run.id}
        for status in statuses.values():
            self.assert_covered(status)

    def test_request_held_by_linked_event(self) -> None:
        """A request left in a linked event covers the owner and the other linked events."""
        self.send_request(self.run_b)

        statuses = self.get_calendar_statuses()
        self.assert_pending(statuses[self.run_b.id])
        for run in (self.run_a, self.run_c):
            self.assert_covered(statuses[run.id])

    def test_unlinked_events_unchanged(self) -> None:
        """A request in an event without links is shown only there, and the linked events keep their status."""
        unlinked_run = self.create_unlinked_event("Weekend d", "weekendd")
        other_run = self.create_unlinked_event("Weekend e", "weekende")
        before = self.get_calendar_statuses()
        self.send_request(unlinked_run)

        after = self.get_calendar_statuses()
        self.assert_pending(after.pop(unlinked_run.id))
        before.pop(unlinked_run.id)
        assert after == before
        assert other_run.id in after

    def test_without_approval_process_unchanged(self) -> None:
        """Without the approval process in the owner, its links are not active and a request covers nothing."""
        save_single_config(self.owner, APPROVAL, False)
        before = self.get_all_statuses()
        self.send_request(self.run_a)

        after = self.get_all_statuses()
        for page in ("home", "event"):
            self.assert_pending(after.pop(f"{page} {self.run_a.id}"))
            before.pop(f"{page} {self.run_a.id}")
        assert after == before

    def count_queries(self, url: str, target: str) -> tuple[int, int]:
        """Count the queries of the page, then the ones with the covered runs never looked for."""
        self.client.get(url)
        with CaptureQueriesContext(connection) as queries:
            self.client.get(url)
        with patch(target, return_value={}), CaptureQueriesContext(connection) as queries_without:
            self.client.get(url)
        return len(queries), len(queries_without)

    def test_no_pending_request_adds_no_queries(self) -> None:
        """The home page of a player without pending requests runs the same queries as before."""
        self.create_registration(member=self.member, run=self.run_b)
        unlinked_run = self.create_unlinked_event("Weekend d", "weekendd")
        self.create_registration(member=self.member, run=unlinked_run)

        queries, queries_without = self.count_queries(reverse("home"), CALENDAR_COVERED_RUNS)
        assert queries == queries_without

    def test_events_without_links_add_no_queries(self) -> None:
        """The pages of an event without links, or without the approval process, run no new query."""
        unlinked_run = self.create_unlinked_event("Weekend d", "weekendd")
        self.send_request(self.create_unlinked_event("Weekend e", "weekende"))
        no_approval_run = self.create_unlinked_event("Weekend f", "weekendf")
        save_single_config(no_approval_run.event, APPROVAL, False)
        self.link(no_approval_run.event, self.owner)

        start = timezone.localdate() + timedelta(days=60)
        for run in (unlinked_run, no_approval_run, self.run_a):
            self.create_run(event=run.event, number=2, development=DevelopStatus.SHOW, start=start, end=start)
            pages = {
                "event": (reverse("event", args=[run.get_slug()]), EVENT_COVERED_RUNS),
                "event_register": (reverse("event_register", args=[run.event.slug]), REGISTER_LIST_COVERED_RUNS),
            }
            for page, (url, target) in pages.items():
                with self.subTest(run=str(run), page=page):
                    queries, queries_without = self.count_queries(url, target)
                    assert queries == queries_without

    def test_signup_pages_unchanged(self) -> None:
        """Registering or requesting from a linked event still leads to the pending request in the owner."""
        self.send_request(self.run_a)
        owner_event_url = reverse("event", args=[self.run_a.get_slug()])
        owner_register_url = reverse("register", args=[self.run_a.get_slug()])

        with patch(EVENT_COVERED_RUNS, wraps=shared_requests.get_linked_covered_runs) as covered_runs:
            for view_name in ("register", "request_signup"):
                with self.subTest(view_name=view_name):
                    response = self.client.get(reverse(view_name, args=[self.run_b.get_slug()]), follow=True)

                    expected_chain = [(owner_register_url, HTTPStatus.FOUND), (owner_event_url, HTTPStatus.FOUND)]
                    if view_name == "register":
                        request_url = reverse("request_signup", args=[self.run_b.get_slug()])
                        expected_chain.insert(0, (request_url, HTTPStatus.FOUND))
                    assert response.redirect_chain == expected_chain
                    assert [str(message) for message in response.context["messages"]] == [AWAITING_MESSAGE]
            covered_runs.assert_not_called()

        assert list(Registration.objects.filter(member=self.member).values_list("run_id", "pending")) == [
            (self.run_a.id, True)
        ]
