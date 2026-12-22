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

"""Tests for the signup requests of players in events linked together."""

from http import HTTPStatus
from typing import Any

from django.test import override_settings
from django.urls import reverse

from larpmanager.cache.config import save_single_config
from larpmanager.models.event import DevelopStatus, RegistrationStatus, Run
from larpmanager.models.miscellanea import EmailContent
from larpmanager.models.registration import Registration
from larpmanager.tests.unit.base import SharedRequestsTestCase

AWAITING_MESSAGE = "Your signup request is awaiting organizer approval"
SUBMITTED_MESSAGE = "Your signup request has been submitted!"
NOT_OPEN_MESSAGE = "Signup requests for this event are not open yet"
COVERS_NOTE = "This signup request covers"


class TestSharedRequestsSignup(SharedRequestsTestCase):
    """Players reach the event that takes their request, or the one they are already in."""

    def setUp(self) -> None:
        """Create three linked events, and log in a player without registrations."""
        super().setUp()
        self.owner, self.second, self.third = self.create_linked_events()
        self.run_a, self.run_b, self.run_c = (
            self.get_first_run(event) for event in (self.owner, self.second, self.third)
        )

        site_settings = override_settings(SINGLE_ORGANIZATION=self.owner.association.slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        self.member = self.create_member(user=self.create_user(username="player", email="player@example.com"))
        self.client.force_login(self.member.user)

    def get_url(self, view_name: str, run: Run) -> str:
        """Get the url of a page of the run."""
        return reverse(view_name, args=[run.get_slug()])

    def open_request(self, run: Run) -> Any:
        """Open the signup request page of the run, following redirects."""
        return self.client.get(self.get_url("request_signup", run), follow=True)

    def submit_request(self, run: Run) -> Any:
        """Submit a valid signup request to the run, following redirects."""
        return self.client.post(self.get_url("request_signup", run), {"confirm": "on"}, follow=True)

    def open_register(self, run: Run) -> Any:
        """Open the registration page of the run, following redirects."""
        return self.client.get(self.get_url("register", run), follow=True)

    def assert_lands_on(self, response: Any, view_name: str, run: Run, *messages: str) -> None:
        """Check that following redirects shows the page of the run, with only those messages."""
        assert response.status_code == HTTPStatus.OK
        assert response.request["PATH_INFO"] == self.get_url(view_name, run)
        assert [str(message) for message in response.context["messages"]] == list(messages)

    def assert_own_form(self, run: Run) -> None:
        """Check that the request form of the run is shown, without redirects."""
        response = self.open_request(run)
        assert response.redirect_chain == []
        self.assert_lands_on(response, "request_signup", run)
        self.assertContains(response, 'id="id_confirm"')

    def assert_own_submit(self, run: Run) -> None:
        """Check that a request submitted to the run creates its only pending registration."""
        response = self.submit_request(run)
        assert response.redirect_chain == [(self.get_url("event", run), HTTPStatus.FOUND)]
        self.assert_lands_on(response, "event", run, SUBMITTED_MESSAGE)

        assert Registration.objects.get(member=self.member, pending=True).run == run

    def test_pointing_event_redirects_to_owner(self) -> None:
        """The form of the owner is shown instead of the one of the events pointing to it, without saving anything."""
        owner_form = [(self.get_url("request_signup", self.run_a), HTTPStatus.FOUND)]

        for run in (self.run_b, self.run_c):
            for send in (self.open_request, self.submit_request):
                with self.subTest(run=str(run), send=send.__name__):
                    response = send(run)
                    assert response.redirect_chain == owner_form
                    self.assert_lands_on(response, "request_signup", self.run_a)

        self.assert_lands_on(self.open_register(self.run_b), "request_signup", self.run_a)
        assert not Registration.objects.filter(member=self.member).exists()

        self.assert_own_form(self.run_a)
        self.assert_own_submit(self.run_a)

    def test_redirects_to_first_live_run_of_owner(self) -> None:
        """The runs of the owner that are not live are skipped, the earliest of the others is chosen."""
        next_run = self.create_run(
            event=self.owner, number=2, development=DevelopStatus.SHOW, registration_status=RegistrationStatus.OPEN
        )
        self.create_run(
            event=self.owner, number=3, development=DevelopStatus.SHOW, registration_status=RegistrationStatus.OPEN
        )
        Run.objects.filter(pk=self.run_a.pk).update(development=DevelopStatus.DONE)

        for send in (self.open_request, self.submit_request):
            with self.subTest(send=send.__name__):
                self.assert_lands_on(send(self.run_b), "request_signup", next_run)

    def test_hidden_owner_shows_error(self) -> None:
        """If every live run of the owner is hidden, players get an error and no request is saved."""
        self.set_development(self.owner, DevelopStatus.START)

        for send in (self.open_request, self.submit_request):
            with self.subTest(send=send.__name__):
                self.assert_lands_on(send(self.run_b), "event", self.run_b, NOT_OPEN_MESSAGE)

        assert not Registration.objects.filter(member=self.member).exists()

    def test_past_run_of_owner_is_skipped(self) -> None:
        """A player registered in a run of the owner that already ended can send a request to its next run."""
        self.set_past(self.owner)
        next_run = self.create_run(
            event=self.owner, number=2, development=DevelopStatus.SHOW, registration_status=RegistrationStatus.OPEN
        )
        self.create_registration(member=self.member, run=self.run_a)

        for send in (self.open_request, self.submit_request):
            with self.subTest(send=send.__name__):
                self.assert_lands_on(send(self.run_b), "request_signup", next_run)

        self.assert_own_form(next_run)
        self.assert_own_submit(next_run)

    def test_pending_in_owner(self) -> None:
        """A pending request is awaiting approval from every event, even if the one it was sent to is hidden."""
        self.create_registration(member=self.member, run=self.run_a, pending=True)

        for development in (DevelopStatus.START, DevelopStatus.SHOW):
            self.set_development(self.owner, development)
            for run in (self.run_a, self.run_b, self.run_c):
                for send in (self.open_register, self.open_request, self.submit_request):
                    with self.subTest(owner=development.label, run=str(run), send=send.__name__):
                        self.assert_lands_on(send(run), "event", self.run_a, AWAITING_MESSAGE)

    def test_assigned_elsewhere(self) -> None:
        """A player registered in one of the events is sent there by the others."""
        self.create_registration(member=self.member, run=self.run_b)

        for run in (self.run_a, self.run_c):
            for send in (self.open_register, self.open_request, self.submit_request):
                with self.subTest(run=str(run), send=send.__name__):
                    message = (
                        f"You already have a registration for Weekend b. To join {run} as well, contact the organizers."
                    )
                    self.assert_lands_on(send(run), "register", self.run_b, message)

    def test_assigned_elsewhere_skips_owner(self) -> None:
        """A player registered in one of the events is sent there directly, with an informative message."""
        self.create_registration(member=self.member, run=self.run_b)

        for send in (self.open_request, self.submit_request):
            with self.subTest(send=send.__name__):
                response = send(self.run_c)
                assert response.redirect_chain == [(self.get_url("register", self.run_b), HTTPStatus.FOUND)]
                assert [message.level_tag for message in response.context["messages"]] == ["info"]

    def test_own_registration_comes_first(self) -> None:
        """A player with a registration in the event stays there, whatever is found in the others."""
        self.create_registration(member=self.member, run=self.run_b)
        self.create_registration(member=self.member, run=self.run_c)

        for send in (self.open_request, self.submit_request):
            with self.subTest(send=send.__name__):
                self.assert_lands_on(send(self.run_b), "register", self.run_b)

    def test_no_second_request(self) -> None:
        """A player already in one of the events cannot send a request to another."""
        for pending in (False, True):
            with self.subTest(pending=pending):
                registration = self.create_registration(member=self.member, run=self.run_b, pending=pending)

                self.submit_request(self.run_a)
                self.submit_request(self.run_c)

                assert list(Registration.objects.filter(member=self.member)) == [registration]
                registration.delete()

    def test_request_names_all_events(self) -> None:
        """The request form and the email confirming it name all the events the request can be approved into."""
        events = "Weekend a, Weekend b, Weekend c"
        self.assertContains(self.open_request(self.run_b), f"{COVERS_NOTE} {events}.", count=1)

        with self.captureOnCommitCallbacks(execute=True):
            self.submit_request(self.run_a)

        email = EmailContent.objects.get(recipients__recipient="player@example.com")
        assert email.subj.endswith(f"Registration request received for {events}")
        assert f"your request to register for <b>{events}</b>" in email.body

    def test_request_names_skip_hidden_runs(self) -> None:
        """The hidden runs of the other events are not named to the player, the one of the request is."""
        self.set_development(self.third, DevelopStatus.START)
        self.assertContains(self.open_request(self.run_a), f"{COVERS_NOTE} Weekend a, Weekend b.", count=1)

        self.set_development(self.owner, DevelopStatus.START)
        self.assertContains(self.open_request(self.run_a), f"{COVERS_NOTE} Weekend a, Weekend b.", count=1)

        self.set_development(self.second, DevelopStatus.START)
        self.assertNotContains(self.open_request(self.run_a), COVERS_NOTE)

        with self.captureOnCommitCallbacks(execute=True):
            self.submit_request(self.run_a)
        email = EmailContent.objects.get(recipients__recipient="player@example.com")
        assert email.subj.endswith("Registration request received for Weekend a")

    def test_request_names_escaped(self) -> None:
        """The names of the events are shown as plain text."""
        self.second.name = "Salt & <b>Iron</b>"
        self.second.save()

        self.assertContains(self.open_request(self.run_a), "Weekend a, Salt &amp; &lt;b&gt;Iron&lt;/b&gt;, Weekend c")

    def test_owner_cancelled(self) -> None:
        """An event pointing to a cancelled one takes its own requests."""
        self.set_development(self.owner, DevelopStatus.CANC)

        self.assertNotContains(self.open_request(self.run_b), COVERS_NOTE)
        self.assert_own_form(self.run_b)
        self.assert_own_submit(self.run_b)

    def test_mutual_links(self) -> None:
        """Two events pointing at each other both take their own requests."""
        self.link(self.owner, self.second)

        self.assert_own_form(self.run_a)
        self.assert_own_form(self.run_b)
        self.assert_own_submit(self.run_b)

    def test_unlinked_unchanged(self) -> None:
        """An event without links takes its own requests, with or without linked events in the organization."""
        unlinked_run = self.get_first_run(self.create_approval_event("Weekend d", slug="weekendd"))
        self.create_registration(member=self.member, run=self.run_b)

        for other_events in ("linked", "not linked"):
            with self.subTest(other_events=other_events):
                if other_events == "not linked":
                    save_single_config(self.second, "signup_requests_owner", "")
                    save_single_config(self.third, "signup_requests_owner", "")
                    self.assert_own_form(self.run_a)

                self.assert_own_form(unlinked_run)
                self.assertNotContains(self.open_request(unlinked_run), COVERS_NOTE)
                self.assert_own_submit(unlinked_run)
                Registration.objects.get(member=self.member, run=unlinked_run).delete()
