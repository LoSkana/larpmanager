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

"""Helpers shared by the tests of the signup requests sent to another event."""

from datetime import timedelta
from http import HTTPStatus
from typing import Any

from django.core import mail
from django.db.models import Max
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from larpmanager.cache.config import SIGNUP_REQUESTS_OWNER, save_single_config
from larpmanager.models.access import EventPermission, EventRole, PermissionModule
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Event, Run
from larpmanager.models.member import Member, NotificationQueue
from larpmanager.models.miscellanea import EmailContent, EmailRecipient
from larpmanager.models.registration import Registration
from larpmanager.tests.unit.base import BaseTestCase

APPROVAL = "registration_approval_process"
SUCCESS_TEMPLATE = "elements/dashboard/form_success.html"
APPROVED_MESSAGE = "Signup request approved!"
HANDLED_MESSAGE = "This signup request has already been handled"
PLAYER_MAIL = "player@example.com"
ORGANIZER_MAIL = "owner@example.com"
OTHER_ORGANIZER_MAIL = "others@example.com"


class SharedRequestsTestCase(BaseTestCase):
    """Helpers to build events linked by their signup requests."""

    def create_approval_event(self, name: str, **kwargs: Any) -> Event:
        """Create a visible event with the approval process enabled (its first run is created by signals)."""
        event = self.create_event(name=name, **kwargs)
        self.set_development(event, DevelopStatus.SHOW)
        save_single_config(event, APPROVAL, True)
        return event

    def link(self, event: Event, owner: Event) -> None:
        """Make the event send its signup requests to the owner."""
        save_single_config(event, SIGNUP_REQUESTS_OWNER, owner.uuid)

    def create_linked_events(self) -> tuple[Event, Event, Event]:
        """Create an owner event and two events pointing to it."""
        owner, second, third = (self.create_approval_event(f"Weekend {name}", slug=f"weekend{name}") for name in "abc")
        self.link(second, owner)
        self.link(third, owner)
        return owner, second, third

    def get_first_run(self, event: Event) -> Run:
        """Get the run created together with the event."""
        return Run.objects.select_related("event").get(event=event, number=1)

    def set_development(self, event: Event, development: str) -> None:
        """Set the development status of all the runs of the event."""
        Run.objects.filter(event=event).update(development=development)

    def set_past(self, event: Event) -> None:
        """Make all the runs of the event visible and ended yesterday."""
        yesterday = timezone.localdate() - timedelta(days=1)
        Run.objects.filter(event=event).update(development=DevelopStatus.SHOW, start=yesterday, end=yesterday)


class ApproveRequestsTestCase(SharedRequestsTestCase):
    """Helpers to approve, as the organizer of the owner event, the request sent by a player."""

    def setUp(self) -> None:
        """Create three linked events with their organizers, and a request sent to the owner."""
        super().setUp()
        self.owner, self.second, self.third = self.create_linked_events()
        self.run_a, self.run_b, self.run_c = (
            self.get_first_run(event) for event in (self.owner, self.second, self.third)
        )
        self.association = self.owner.association
        save_single_config(self.association, "mail_signup_del", True)
        save_single_config(self.association, "mail_signup_new", True)

        site_settings = override_settings(SLUG_ASSOC=self.association.slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        self.create_permission()
        self.organizer = self.create_named_member("Olga", ORGANIZER_MAIL)
        self.other_organizer = self.create_named_member("Otto", OTHER_ORGANIZER_MAIL)
        self.add_organizer(self.owner, self.organizer)
        self.add_organizer(self.second, self.other_organizer)
        self.add_organizer(self.third, self.other_organizer)

        self.player = self.create_named_member("Paula", PLAYER_MAIL)
        self.signup_request = self.create_request(self.run_a)
        self.client.force_login(self.organizer.user)
        self.start_notified()

    def create_permission(self) -> None:
        """Create the permission protecting the requests page."""
        feature = Feature.objects.create(name="Registrations", slug="orga_registrations_test", placeholder=True)
        module = PermissionModule.objects.create(name="Registrations", slug="registrations_test", icon="tag")
        EventPermission.objects.get_or_create(
            slug="orga_registration_requests",
            defaults={"name": "Requests", "number": 1, "feature": feature, "module": module},
        )

    def create_named_member(self, name: str, email: str) -> Member:
        """Create a member of the organization with its own name and email."""
        member = self.create_member(user=self.create_user(username=name, email=email))
        member.name = name
        member.save()
        return member

    def add_organizer(self, event: Event, member: Member) -> None:
        """Give the member the organizer role of the event."""
        role, _created = EventRole.objects.get_or_create(event=event, number=1, defaults={"name": "Organizer"})
        role.members.add(member)

    def create_request(self, run: Run) -> Registration:
        """Create a request sent by the player to the run some days ago."""
        sent = timezone.now() - timedelta(days=10)
        return self.create_registration(member=self.player, run=run, pending=True, created=sent, tot_iscr=0)

    def get_url(self, view_name: str = "orga_registration_request_approve", registration: Any = None) -> str:
        """Get the url of an action on a request, by default the approval of the one sent by the player."""
        registration = registration or self.signup_request
        return reverse(view_name, args=[registration.run.get_slug(), registration.uuid])

    def open_approve(self, *, frame: bool = False, registration: Any = None) -> Any:
        """Open the approval page of the request."""
        return self.client.get(self.get_url(registration=registration), {"frame": 1} if frame else {})

    def submit(self, url: str, data: dict, *, frame: bool = False) -> Any:
        """Submit a page, following redirects, and keep as notified only who gets an email because of it."""
        self.start_notified()
        data = {**data, "frame": 1} if frame else data
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(url, data, follow=True)

    def approve(self, *runs: Run, frame: bool = False, registration: Any = None) -> Any:
        """Approve the request into the runs."""
        url = self.get_url(registration=registration)
        return self.submit(url, {"runs": [run.uuid for run in runs]}, frame=frame)

    def start_notified(self) -> None:
        """Ignore the emails sent until now."""
        self.last_recipient = EmailRecipient.objects.aggregate(Max("pk"))["pk__max"] or 0
        mail.outbox.clear()

    @property
    def notified(self) -> list[tuple[str, str]]:
        """Get recipient and subject of the emails queued and sent since the last submit, without summaries pending."""
        queued = EmailRecipient.objects.filter(pk__gt=self.last_recipient).order_by("pk")
        emails = list(queued.values_list("recipient", "email_content__subj"))
        assert emails == [(recipient, sent.subject) for sent in mail.outbox for recipient in sent.to]
        assert not NotificationQueue.objects.exists()
        return emails

    def get_player_email(self) -> EmailContent:
        """Get the only email sent to the player."""
        return EmailContent.objects.get(recipients__recipient=PLAYER_MAIL)

    def get_snapshot(self) -> list[dict]:
        """Get the stored values of all the registrations, soft deleted ones included."""
        return list(Registration.all_objects.order_by("pk").values())

    def get_rows(self, run: Run) -> list[Registration]:
        """Get the active registrations of the player in the run."""
        return list(Registration.objects.filter(run=run, member=self.player, cancellation_date__isnull=True))

    def assert_approved(self, *runs: Run) -> None:
        """Check that the player has exactly one approved registration in each of the runs, and no other."""
        for run in (self.run_a, self.run_b, self.run_c):
            expected = [False] if run in runs else []
            assert [registration.pending for registration in self.get_rows(run)] == expected, str(run)

    def assert_assigned_email(self, *names: str) -> None:
        """Check that the only email sent is the one listing to the player the events assigned."""
        subject = f"[{self.association.name}] Registration request approved for {', '.join(names)}"
        assert self.notified == [(PLAYER_MAIL, subject)]

    def assert_success(self, response: Any, *, frame: bool, message: str = APPROVED_MESSAGE) -> None:
        """Check that the page ends with the message, closing the popup or going back to the requests."""
        assert response.status_code == HTTPStatus.OK
        assert [str(shown) for shown in response.context["messages"]] == [message]
        if frame:
            self.assertTemplateUsed(response, SUCCESS_TEMPLATE)
            assert response.redirect_chain == []
        else:
            requests_url = reverse("orga_registration_requests", args=[self.run_a.get_slug()])
            assert response.redirect_chain == [(requests_url, HTTPStatus.FOUND)]

    def assert_handled(self, response: Any, *, frame: bool) -> None:
        """Check that the request is reported as already handled, in a popup too."""
        self.assert_success(response, frame=frame, message=HANDLED_MESSAGE)
        assert [shown.level_tag for shown in response.context["messages"]] == ["warning"]
        if frame:
            self.assertContains(response, f"text: '{HANDLED_MESSAGE}'")
