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

"""Tests for the note telling organizers which event handles the signup requests of theirs."""

from http import HTTPStatus

from django.urls import reverse

from larpmanager.cache.config import SIGNUP_REQUESTS_OWNER, get_event_config
from larpmanager.models.access import EventPermission
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Event, Run
from larpmanager.tests.unit.shared_requests_base import ApproveRequestsTestCase
from larpmanager.utils.registrations import shared_requests

REQUESTS_VIEW = "orga_registration_requests"
FORM_VIEW = "orga_registration_form"

NOTE = "Signup requests for this event are handled by"
OWNER_NOTE = "This event also handles the signup requests of"


class TestRequestsNote(ApproveRequestsTestCase):
    """Organizers of an event whose requests are handled by another one are told where to find them."""

    def setUp(self) -> None:
        """Log in the organizer of the events pointing to the owner."""
        super().setUp()
        self.client.force_login(self.other_organizer.user)

    def create_permission(self) -> None:
        """Create the permissions protecting the requests and the form pages."""
        super().create_permission()
        requests_permission = EventPermission.objects.get(slug=REQUESTS_VIEW)
        EventPermission.objects.get_or_create(
            slug=FORM_VIEW,
            defaults={
                "name": "Form",
                "number": 2,
                "feature": requests_permission.feature,
                "module": requests_permission.module,
            },
        )

    def get_requests_url(self, run: Run) -> str:
        """Get the url of the requests of the run."""
        return reverse(REQUESTS_VIEW, args=[run.get_slug()])

    def get_form_url(self, run: Run, form_type: str = "request") -> str:
        """Get the url of a tab of the form of the run, by default the one of the request questions."""
        return reverse(FORM_VIEW, args=[run.get_slug(), form_type])

    def assert_note(self, url: str, target_url: str, name: str = "Weekend a") -> None:
        """Check that the page links once to the page of the event handling the requests."""
        response = self.client.get(url)
        assert response.status_code == HTTPStatus.OK
        self.assertContains(response, f'{NOTE} <a href="{target_url}">{name}</a>', count=1)

    def assert_no_note(self, url: str) -> None:
        """Check that the page is shown without the note."""
        response = self.client.get(url)
        assert response.status_code == HTTPStatus.OK
        self.assertNotContains(response, NOTE)

    def assert_notes(self, run: Run, owner_run: Run, name: str = "Weekend a") -> None:
        """Check that both pages of the run link to the same page of the owner run."""
        self.assert_note(self.get_requests_url(run), self.get_requests_url(owner_run), name)
        self.assert_note(self.get_form_url(run), self.get_form_url(owner_run), name)

    def assert_no_notes(self, run: Run) -> None:
        """Check that neither page of the run has the note."""
        self.assert_no_note(self.get_requests_url(run))
        self.assert_no_note(self.get_form_url(run))

    def create_unlinked_event(self) -> Event:
        """Create an event of the logged organizer, without links."""
        event = self.create_approval_event("Weekend d", slug="weekendd")
        self.add_organizer(event, self.other_organizer)
        return event

    def test_note_in_pointing_event(self) -> None:
        """Requests and request questions link to the owner, also if its pages are not open to the organizer."""
        for run in (self.run_b, self.run_c):
            with self.subTest(run=str(run)):
                self.assert_notes(run, self.run_a)

    def test_leftover_requests_listed(self) -> None:
        """The requests still pending in the event can be handled there."""
        leftover = self.create_request(self.run_b)

        response = self.client.get(self.get_requests_url(self.run_b))

        self.assertContains(response, NOTE)
        assert response.context["list"] == [leftover]
        self.assertContains(response, "Paula Member")
        self.assertContains(response, self.get_url(registration=leftover))

    def test_no_note_in_owner_or_unlinked(self) -> None:
        """An event handling its own requests has no note, whether or not it handles those of others."""
        self.add_organizer(self.owner, self.other_organizer)
        unlinked_run = self.get_first_run(self.create_unlinked_event())

        for run in (self.run_a, unlinked_run):
            with self.subTest(run=str(run)):
                self.assert_no_notes(run)

    def test_owner_names_pointing_events(self) -> None:
        """Requests and request questions of the owner name the events sending their requests there."""
        self.add_organizer(self.owner, self.other_organizer)
        unlinked_run = self.get_first_run(self.create_unlinked_event())

        for url in (self.get_requests_url(self.run_a), self.get_form_url(self.run_a)):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), f"{OWNER_NOTE} Weekend b, Weekend c", count=1)

        for url in (
            self.get_form_url(self.run_a, "registration"),
            self.get_requests_url(self.run_b),
            self.get_requests_url(unlinked_run),
            self.get_form_url(unlinked_run),
        ):
            with self.subTest(url=url):
                self.assertNotContains(self.client.get(url), OWNER_NOTE)

    def test_owner_note_names_escaped(self) -> None:
        """The names of the events pointing to the owner are shown as plain text."""
        self.add_organizer(self.owner, self.other_organizer)
        Event.objects.filter(pk=self.second.pk).update(name="Salt & <b>Iron</b>")

        response = self.client.get(self.get_requests_url(self.run_a))

        self.assertContains(response, f"{OWNER_NOTE} Salt &amp; &lt;b&gt;Iron&lt;/b&gt;, Weekend c")

    def test_no_note_in_other_tabs(self) -> None:
        """The questions not asked with the request have no note."""
        for slug in ("matchmaker", "debrief"):
            feature, _created = Feature.objects.get_or_create(slug=slug, defaults={"name": slug, "overall": False})
            self.second.features.add(feature)

        for form_type in ("registration", "matchmaker", "debrief"):
            with self.subTest(form_type=form_type):
                self.assert_no_note(self.get_form_url(self.run_b, form_type))

    def test_links_to_first_live_run(self) -> None:
        """The runs of the owner that are not live are skipped, the earliest of the others is linked."""
        next_run = self.create_run(event=self.owner, number=2)
        self.create_run(event=self.owner, number=3)
        Run.objects.filter(pk=self.run_a.pk).update(development=DevelopStatus.DONE)

        self.assert_notes(self.run_b, next_run)

    def test_no_note_if_link_is_not_active(self) -> None:
        """An event pointing to one that cannot take its requests handles them."""
        self.link(self.owner, self.create_unlinked_event())
        self.assert_no_notes(self.run_b)

        self.link(self.owner, self.owner)
        self.assert_notes(self.run_b, self.run_a)

        self.set_development(self.owner, DevelopStatus.CANC)
        self.assert_no_notes(self.run_b)

    def test_name_is_escaped(self) -> None:
        """The name of the owner is shown as plain text."""
        Event.objects.filter(pk=self.owner.pk).update(name="Salt & <b>Iron</b> 100%")

        self.assert_notes(self.run_b, self.run_a, "Salt &amp; &lt;b&gt;Iron&lt;/b&gt; 100%")

    def test_no_queries_without_link(self) -> None:
        """Looking for the run to link relies only on cached configs if the event has no link."""
        event = self.create_unlinked_event()
        get_event_config(event.id, SIGNUP_REQUESTS_OWNER)

        with self.assertNumQueries(0):
            assert shared_requests.get_requests_owner_run(event) is None
