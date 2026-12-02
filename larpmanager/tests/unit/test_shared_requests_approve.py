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

"""Tests for the approval of signup requests into events linked together."""

from datetime import timedelta
from decimal import Decimal
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.db import IntegrityError, connection
from django.db.models import Max
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext, override

from larpmanager.cache.config import save_single_config
from larpmanager.cache.registration_counts import cache_registration_counts_key
from larpmanager.cache.widget import get_orga_widget_cache, get_widget_cache_key
from larpmanager.models.access import EventPermission, EventRole, PermissionModule
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Event, Run
from larpmanager.models.form import RegistrationAnswer, RegistrationQuestionApplicable
from larpmanager.models.member import Member, NotificationQueue
from larpmanager.models.miscellanea import EmailContent, EmailRecipient
from larpmanager.models.registration import Registration, RegistrationCharacterRel
from larpmanager.models.writing import Character
from larpmanager.tests.unit.test_shared_requests import APPROVAL, SharedRequestsTestCase
from larpmanager.utils.core.headers import get_association_url
from larpmanager.utils.registrations import shared_requests
from larpmanager.utils.registrations.characters import registration_find

CAMPAIGN_FEATURES_PATH = "larpmanager.utils.services.event.get_event_features"
FIND_PATH = "larpmanager.utils.registrations.shared_requests.registration_find"
PREVIOUS_CHARACTER_PATH = "larpmanager.models.signals.assign_previous_campaign_character"

ASSIGN_TEMPLATE = "elements/dashboard/request_assign.html"
SUCCESS_TEMPLATE = "elements/dashboard/form_success.html"

APPROVED_MESSAGE = "Signup request approved!"
HANDLED_MESSAGE = "This signup request has already been handled"
REQUIRED_ERROR = "Select at least one event"

PLAYER_MAIL = "player@example.com"
ORGANIZER_MAIL = "owner@example.com"
OTHER_ORGANIZER_MAIL = "others@example.com"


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


class TestAssignForm(ApproveRequestsTestCase):
    """The organizer chooses where the player is assigned."""

    def test_form_shown(self) -> None:
        """The runs where the request can be approved are listed, none of them selected."""
        for frame in (False, True):
            with self.subTest(frame=frame):
                response = self.open_approve(frame=frame)

                self.assertTemplateUsed(response, ASSIGN_TEMPLATE)
                self.assertContains(response, "Assign Paula Member to:")
                assert response.context["form"].fields["runs"].choices == [
                    (self.run_a.uuid, "Weekend a"),
                    (self.run_b.uuid, "Weekend b"),
                    (self.run_c.uuid, "Weekend c"),
                ]
                self.assertContains(response, 'type="checkbox" name="runs"', count=3)
                assert "checked" not in str(response.context["form"]["runs"])

        assert self.notified == []

    def test_form_in_frame(self) -> None:
        """Only the popup keeps itself in a frame and resizes, only the full page can be cancelled."""
        frame_marks = ('<input type="hidden" name="frame" value="1">', "floating_iframe outer_delete", "iframe_resize")
        cancel_url = reverse("orga_registration_requests", args=[self.run_a.get_slug()])
        cancel_link = rf'href="{cancel_url}"\s+class="btn-cancel"'

        in_frame = self.open_approve(frame=True)
        full_page = self.open_approve()

        for mark in frame_marks:
            self.assertContains(in_frame, mark)
            self.assertNotContains(full_page, mark)
        self.assertNotRegex(in_frame.content.decode(), cancel_link)
        self.assertRegex(full_page.content.decode(), cancel_link)

    def test_none_selected(self) -> None:
        """Choosing no run is an error, and changes nothing."""
        before = self.get_snapshot()

        for frame in (False, True):
            with self.subTest(frame=frame):
                response = self.approve(frame=frame)

                self.assertTemplateUsed(response, ASSIGN_TEMPLATE)
                self.assertContains(response, REQUIRED_ERROR)
                self.assertContains(response, "Assign Paula Member to:")
                assert ('name="frame"' in response.content.decode()) == frame
                assert self.notified == []

        assert self.get_snapshot() == before

    def test_foreign_run_rejected(self) -> None:
        """A run that is not in the list is refused, also together with one that is."""
        unlinked_run = self.get_first_run(self.create_approval_event("Weekend d", slug="weekendd"))
        concluded_run = self.create_run(event=self.second, number=2, development=DevelopStatus.DONE)
        before = self.get_snapshot()

        for posted in (
            [unlinked_run.uuid],
            [self.run_b.uuid, unlinked_run.uuid],
            [concluded_run.uuid],
            [str(self.run_b.pk)],
            ["missing"],
        ):
            with self.subTest(posted=posted):
                response = self.submit(self.get_url(), {"runs": posted})

                self.assertTemplateUsed(response, ASSIGN_TEMPLATE)
                assert list(response.context["form"].errors) == ["runs"]
                assert self.notified == []
                assert self.get_snapshot() == before

    def test_selection_kept_on_error(self) -> None:
        """The runs already chosen stay selected when the form is shown again."""
        response = self.submit(self.get_url(), {"runs": [self.run_c.uuid, "unknown"]})

        field = response.context["form"]["runs"]
        self.assertContains(response, str(field))
        assert [option.data["selected"] for option in field] == [False, False, True]

    def test_organizer_of_owner_only(self) -> None:
        """Only the organizers of the owner can approve the request."""
        before = self.get_snapshot()
        self.client.force_login(self.other_organizer.user)

        for response in (self.open_approve(), self.approve(self.run_b)):
            self.assertTemplateNotUsed(response, ASSIGN_TEMPLATE)
            self.assertTemplateUsed(response, "exception/permission.html")

        assert self.notified == []
        assert self.get_snapshot() == before


class TestAssign(ApproveRequestsTestCase):
    """The player ends up registered exactly in the runs chosen, and knows about it from a single email."""

    def test_owner_only(self) -> None:
        """The request is approved where it was sent, nothing is created in the other events."""
        response = self.approve(self.run_a)

        self.assert_success(response, frame=False)
        self.assert_approved(self.run_a)
        assert self.get_rows(self.run_a) == [self.signup_request]
        self.assert_assigned_email("Weekend a")

    def test_other_only(self) -> None:
        """The request is replaced by a registration in the other event, without telling anyone it was removed."""
        assert get_orga_widget_cache(self.run_a, "actions")["pending_registration_requests"] == {"count": 1}

        response = self.approve(self.run_b)

        self.assert_success(response, frame=False)
        self.assert_approved(self.run_b)
        self.assert_assigned_email("Weekend b")

        created = self.get_rows(self.run_b)[0]
        assert created.ticket is None
        assert created.created == self.signup_request.created

        removed = Registration.all_objects.get(pk=self.signup_request.pk)
        assert removed.deleted is not None
        assert removed.run == self.run_a
        assert "pending_registration_requests" not in get_orga_widget_cache(self.run_a, "actions")

    def test_several(self) -> None:
        """All the runs chosen are approved, and listed with their links in one email."""
        response = self.approve(self.run_a, self.run_b, self.run_c)

        self.assert_success(response, frame=False)
        self.assert_approved(self.run_a, self.run_b, self.run_c)
        assert {self.get_rows(run)[0].created for run in (self.run_b, self.run_c)} == {self.signup_request.created}

        self.assert_assigned_email("Weekend a", "Weekend b", "Weekend c")
        body = self.get_player_email().body
        for slug in ("weekenda", "weekendb", "weekendc"):
            assert body.count(get_association_url(f"{slug}/register", self.association.id)) == 1

    def test_others_without_owner(self) -> None:
        """Several events can be chosen without the one where the request was sent."""
        self.approve(self.run_b, self.run_c)

        self.assert_approved(self.run_b, self.run_c)
        self.assert_assigned_email("Weekend b", "Weekend c")

    def test_in_frame(self) -> None:
        """The popup is closed after the approval."""
        response = self.approve(self.run_b, frame=True)

        self.assert_success(response, frame=True)
        self.assert_approved(self.run_b)
        self.assert_assigned_email("Weekend b")

    def test_second_run_of_pointing_event(self) -> None:
        """A single run of an event with several of them can be chosen."""
        next_run = self.create_run(event=self.second, number=2)

        self.approve(next_run)

        self.assert_approved()
        assert [registration.pending for registration in self.get_rows(next_run)] == [False]
        self.assert_assigned_email("Weekend b #2")
        assert get_association_url("weekendb-2/register", self.association.id) in self.get_player_email().body

    def test_existing_registration_not_duplicated(self) -> None:
        """A registration already completed in another event is left as it is."""
        ticket = self.ticket(event=self.second)
        existing = self.create_registration(member=self.player, run=self.run_b, ticket=ticket)
        Registration.objects.filter(pk=existing.pk).update(tot_payed=Decimal("50.00"))
        before = Registration.objects.filter(pk=existing.pk).values().get()

        self.approve(self.run_b)

        self.assert_approved(self.run_b)
        assert Registration.objects.filter(run=self.run_b).values().get() == before
        self.assert_assigned_email("Weekend b")

    def test_existing_pending_is_approved(self) -> None:
        """A request still pending in another event is approved instead of creating a registration."""
        existing = self.create_request(self.run_b)

        self.approve(self.run_b)

        self.assert_approved(self.run_b)
        assert self.get_rows(self.run_b) == [existing]
        assert self.get_rows(self.run_b)[0].created == existing.created
        self.assert_assigned_email("Weekend b")

    def test_cancelled_registration_is_not_reused(self) -> None:
        """A registration cancelled in another event stays cancelled, beside the new one."""
        cancelled = self.create_registration(member=self.player, run=self.run_b, cancellation_date=timezone.now())

        self.approve(self.run_b)

        self.assert_approved(self.run_b)
        cancelled.refresh_from_db()
        assert cancelled.cancellation_date is not None
        assert cancelled.deleted is None

    def test_integrity_error_is_skipped(self) -> None:
        """A registration created in the meantime in another event is not duplicated."""
        for pending in (False, True):
            with self.subTest(pending=pending):
                existing = self.create_registration(member=self.player, run=self.run_b, pending=pending)
                lookups = iter([lambda _run, _member: None])

                def miss_first(run: Run, member: Member, lookups: Any = lookups) -> Registration | None:
                    return next(lookups, registration_find)(run, member)

                with patch(FIND_PATH, side_effect=miss_first):
                    assigned = shared_requests.assign_request(
                        self.signup_request.pk, [self.run_a, self.run_b, self.run_c]
                    )

                assert assigned is True
                self.assert_approved(self.run_a, self.run_b, self.run_c)
                assert self.get_rows(self.run_b) == [existing]

            Registration.objects.all().delete()
            self.signup_request = self.create_request(self.run_a)

    def test_integrity_error_without_registration(self) -> None:
        """Any other integrity error leaves everything as it was, without emails."""
        before = self.get_snapshot()

        def fail_in_third(registration: Registration) -> None:
            if registration.run_id == self.run_c.pk:
                raise IntegrityError

        with patch(PREVIOUS_CHARACTER_PATH, side_effect=fail_in_third):
            with self.assertRaises(IntegrityError):
                shared_requests.assign_request(self.signup_request.pk, [self.run_b, self.run_c])
            assert self.get_snapshot() == before

            with override_settings(ADMINS=[]), self.assertLogs("django.request"), self.assertRaises(IntegrityError):
                self.approve(self.run_b, self.run_c)

        assert self.get_snapshot() == before
        assert self.notified == []

    def test_answers_stay_with_request(self) -> None:
        """The answers of a request removed from the owner are removed too, and never reach the other events."""
        question = self.question(event=self.owner, applicable=RegistrationQuestionApplicable.REQUEST)
        answer = RegistrationAnswer.objects.create(
            question=question, registration=self.signup_request, text="wandering healer"
        )
        requests_url = reverse("orga_registration_requests", args=[self.run_a.get_slug()])
        self.assertContains(self.client.get(requests_url), "wandering healer")

        self.approve(self.run_b)

        self.assertNotContains(self.client.get(requests_url), "wandering healer")
        stored = RegistrationAnswer.all_objects.get(question=question)
        assert (stored, stored.registration_id) == (answer, self.signup_request.pk)
        assert stored.deleted is not None

    def test_campaign_character_assigned(self) -> None:
        """A player assigned to a campaign event gets the character of the previous one, unless disabled."""
        parent = self.create_approval_event("Campaign", slug="campaign")
        chapter = self.create_event(name="Chapter", slug="chapter", parent=parent)
        self.link(chapter, self.owner)
        chapter_run = self.get_first_run(chapter)
        character = Character.objects.create(event=parent, name="Hero", number=1, player=self.player)
        previous = self.create_registration(member=self.player, run=self.get_first_run(parent))
        RegistrationCharacterRel.objects.create(registration=previous, character=character)

        for disabled in (True, False):
            with self.subTest(disabled=disabled), patch(CAMPAIGN_FEATURES_PATH, return_value={"campaign"}):
                save_single_config(parent, "campaign_disable_auto_assign", disabled)
                signup_request = self.signup_request if disabled else self.create_request(self.run_a)

                self.approve(chapter_run, registration=signup_request)

                assigned = self.get_rows(chapter_run)
                assert len(assigned) == 1
                assert list(assigned[0].characters.all()) == ([] if disabled else [character])
                assigned[0].delete()

    def test_failure_rolls_back(self) -> None:
        """An error while assigning to one of the runs leaves everything as it was, without emails."""
        before = self.get_snapshot()

        def fail_in_third(registration: Registration) -> None:
            if registration.run_id == self.run_c.pk:
                raise RuntimeError

        with patch(PREVIOUS_CHARACTER_PATH, side_effect=fail_in_third), self.assertRaises(RuntimeError):
            shared_requests.assign_request(self.signup_request.pk, [self.run_b, self.run_c])

        assert self.get_snapshot() == before
        assert self.notified == []

    def test_request_is_locked(self) -> None:
        """The request is locked before looking at it, as two organizers can approve it together."""
        with CaptureQueriesContext(connection) as queries:
            shared_requests.assign_request(self.signup_request.pk, [self.run_a])

        selects = [query["sql"] for query in queries if query["sql"].startswith("SELECT")]
        assert selects[0].endswith("FOR UPDATE")

    def test_widgets_reset_after_commit(self) -> None:
        """Widgets and counts cached by other requests before the commit are dropped for every run touched."""
        existing = self.create_request(self.run_c)
        runs = (self.run_a, self.run_b, existing.run)
        keys = [get_widget_cache_key("run", run.pk, "actions") for run in runs]
        keys += [cache_registration_counts_key(run.pk) for run in runs]

        with self.captureOnCommitCallbacks() as callbacks:
            assert shared_requests.assign_request(self.signup_request.pk, [self.run_b, self.run_c]) is True

        cache.set_many(dict.fromkeys(keys, "outdated"))
        for callback in callbacks:
            callback()

        assert cache.get_many(keys) == {}


class TestAssignedEmail(ApproveRequestsTestCase):
    """The player is told where to complete the registration."""

    def test_body(self) -> None:
        """The email is sent for the first run, with each event name linked to its registration."""
        self.approve(self.run_b, self.run_c)

        content = self.get_player_email()
        assert content.run == self.run_b
        assert content.association == self.association
        link_b, link_c = (
            get_association_url(f"{slug}/register", self.association.id) for slug in ("weekendb", "weekendc")
        )
        assert content.body == (
            "Great news! Your request has been approved. You can now complete your registration for:"
            f"<br /><br /><a href='{link_b}'>Weekend b</a>"
            f"<br /><br /><a href='{link_c}'>Weekend c</a>"
        )

    def test_event_names_escaped(self) -> None:
        """Event names are escaped in the body, not in the subject."""
        self.second.name = "Knights & <b>Kings</b>"
        self.second.save()

        self.approve(self.run_b)

        self.assert_assigned_email("Knights & <b>Kings</b>")
        body = self.get_player_email().body
        assert "Knights &amp; &lt;b&gt;Kings&lt;/b&gt;" in body
        assert "<b>" not in body

    def test_language(self) -> None:
        """The email is in the language of the player, the page stays in the one of the organizer."""
        Member.objects.filter(pk=self.player.pk).update(language="it")
        with override("it"):
            subject = gettext("Registration request approved for %(event)s") % {"event": "Weekend b"}
        assert "Richiesta" in subject

        response = self.approve(self.run_b, frame=True)

        assert self.notified == [(PLAYER_MAIL, f"[{self.association.name}] {subject}")]
        assert EmailRecipient.objects.get(recipient=PLAYER_MAIL).language_code == "it"
        self.assertContains(response, '<html lang="en"')


class TestAlreadyHandled(ApproveRequestsTestCase):
    """A request handled in the meantime is never changed again."""

    def assert_nothing_happens(self, *runs: Run) -> None:
        """Check that neither opening the page nor approving into the runs has any effect."""
        before = self.get_snapshot()
        for frame in (False, True):
            with self.subTest(frame=frame):
                url = self.get_url() + ("?frame=1" if frame else "")
                self.assert_handled(self.client.get(url, follow=True), frame=frame)
                self.assert_handled(self.approve(*runs, frame=frame), frame=frame)
                assert self.notified == []
                assert self.get_snapshot() == before

    def test_stale_approve(self) -> None:
        """A player that completed the registration does not lose it because of a page left open."""
        Registration.objects.filter(pk=self.signup_request.pk).update(
            pending=False, ticket=self.ticket(event=self.owner), tot_payed=Decimal("80.00"), tot_iscr=Decimal("100.00")
        )

        self.assert_nothing_happens(self.run_b)

        self.assert_approved(self.run_a)
        kept = self.get_rows(self.run_a)[0]
        assert kept.tot_payed == Decimal("80.00")
        assert kept.ticket is not None

    def test_stale_approve_without_selection(self) -> None:
        """The request is reported as handled before checking what was selected."""
        Registration.objects.filter(pk=self.signup_request.pk).update(pending=False)

        self.assert_nothing_happens()

    def test_approved_twice(self) -> None:
        """Submitting the same approval again changes nothing, whatever happened to the request."""
        for runs in ([self.run_a, self.run_b], [self.run_b, self.run_c]):
            with self.subTest(runs=[str(run) for run in runs]):
                self.assert_success(self.approve(*runs), frame=False)
                self.assert_assigned_email(*[str(run) for run in runs])

                self.assert_nothing_happens(*runs)
                self.assert_approved(*runs)

            Registration.objects.all().delete()
            self.signup_request = self.create_request(self.run_a)

    def test_rejected(self) -> None:
        """A request already rejected cannot be approved."""
        self.signup_request.delete()

        self.assert_nothing_happens(self.run_b)
        self.assert_approved()

    def test_cancelled(self) -> None:
        """A request already cancelled cannot be approved."""
        Registration.objects.filter(pk=self.signup_request.pk).update(cancellation_date=timezone.now())

        self.assert_nothing_happens(self.run_b)

    def test_handled_after_check(self) -> None:
        """A request handled while the approval is being processed is reported in the same way."""
        before = self.get_snapshot()

        for frame in (False, True):
            with (
                self.subTest(frame=frame),
                patch("larpmanager.views.orga.registration.assign_request", return_value=False),
            ):
                self.assert_handled(self.approve(self.run_b, frame=frame), frame=frame)
                assert self.notified == []

        assert self.get_snapshot() == before

    def test_assign_request_needs_pending(self) -> None:
        """Nothing changes when the request is not pending anymore once locked."""
        for changes in ({"pending": False}, {"cancellation_date": timezone.now()}, {"deleted": timezone.now()}):
            with self.subTest(changes=list(changes)):
                Registration.all_objects.filter(pk=self.signup_request.pk).update(**changes)
                before = self.get_snapshot()

                with self.captureOnCommitCallbacks() as callbacks:
                    assigned = shared_requests.assign_request(self.signup_request.pk, [self.run_b])

                assert assigned is False
                assert callbacks == []
                assert self.get_snapshot() == before
                assert self.notified == []

                Registration.all_objects.filter(pk=self.signup_request.pk).update(
                    pending=True, cancellation_date=None, deleted=None
                )

    def test_unknown_request(self) -> None:
        """A request that never existed in the owner is not found."""
        other_request = self.create_request(self.run_b)
        for uuid in ("missing", other_request.uuid):
            url = reverse("orga_registration_request_approve", args=[self.run_a.get_slug(), uuid])
            assert self.client.get(url).status_code == HTTPStatus.NOT_FOUND
            assert self.client.post(url, {"runs": [self.run_b.uuid]}).status_code == HTTPStatus.NOT_FOUND

        assert self.get_rows(self.run_b)[0].pending is True


class TestUnchanged(ApproveRequestsTestCase):
    """Rejections, deletions and approvals without links work as always."""

    def test_reject_still_declines(self) -> None:
        """Rejecting a request sent to the owner removes it and tells the player."""
        self.submit(self.get_url("orga_registration_request_reject"), {})

        self.assert_approved()
        assert self.notified == [
            (PLAYER_MAIL, f"[{self.association.name}] Registration request declined for Weekend a")
        ]

    def test_deletion_still_notifies(self) -> None:
        """Deleting a registration in the owner tells the player and the organizers."""
        Registration.objects.filter(pk=self.signup_request.pk).update(pending=False)

        Registration.objects.get(pk=self.signup_request.pk).delete()

        assert [recipient for recipient, _subject in self.notified] == [PLAYER_MAIL, ORGANIZER_MAIL]

    def assert_own_approval(self, run: Run) -> None:
        """Check that a request sent to the run is approved with a simple confirmation."""
        for frame in (False, True):
            signup_request = self.create_request(run)
            template = "elements/dashboard/approve_confirm.html" if frame else "elements/confirm_action.html"
            self.assertTemplateUsed(self.open_approve(frame=frame, registration=signup_request), template)

            response = self.submit(self.get_url(registration=signup_request), {}, frame=frame)

            assert [str(shown) for shown in response.context["messages"]] == [APPROVED_MESSAGE]
            if frame:
                self.assertTemplateUsed(response, SUCCESS_TEMPLATE)
            else:
                requests_url = reverse("orga_registration_requests", args=[run.get_slug()])
                assert response.redirect_chain == [(requests_url, HTTPStatus.FOUND)]

            signup_request.refresh_from_db()
            assert signup_request.pending is False
            subject = f"[{self.association.name}] Registration request approved for {run}"
            assert self.notified == [(PLAYER_MAIL, subject)]
            assert "Your request to register for" in EmailContent.objects.order_by("pk").last().body

            signup_request.delete()

    def test_unlinked_unchanged(self) -> None:
        """An event without others pointing to it approves its requests as always."""
        unlinked = self.create_approval_event("Weekend d", slug="weekendd")
        self.add_organizer(unlinked, self.organizer)

        self.assert_own_approval(self.get_first_run(unlinked))

    def test_pointing_event_unchanged(self) -> None:
        """Requests left in an event pointing to the owner are approved there as always."""
        self.client.force_login(self.other_organizer.user)

        self.assert_own_approval(self.run_b)

    def test_links_not_active(self) -> None:
        """The owner approves its requests as always when the links to it are not active."""
        self.signup_request.delete()
        save_single_config(self.second, APPROVAL, False)
        save_single_config(self.third, APPROVAL, False)

        self.assert_own_approval(self.run_a)

    def test_no_other_live_runs(self) -> None:
        """The owner approves its requests as always when the events pointing to it have no live run."""
        self.signup_request.delete()
        self.set_development(self.second, DevelopStatus.DONE)
        self.set_past(self.third)

        self.assert_own_approval(self.run_a)
