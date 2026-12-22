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

"""Base test case for unit tests with common methods"""

from datetime import timedelta
from http import HTTPStatus
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Max
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from larpmanager.cache.config import save_single_config
from larpmanager.models.access import EventPermission, EventRole, PermissionModule
from larpmanager.models.accounting import DiscountType
from larpmanager.models.association import DEFAULT_TIMEZONE, Association
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Event, RegistrationStatus, Run
from larpmanager.models.member import Member, NotificationQueue
from larpmanager.models.miscellanea import EmailContent, EmailRecipient
from larpmanager.models.registration import Registration


@pytest.mark.django_db
class BaseTestCase(TestCase):
    """Base test case with common test object accessors"""

    @classmethod
    def setUpClass(cls) -> None:
        """Compute dates in the organizations' timezone, the one requests are served in.

        Otherwise "today" differs between the test and the request around midnight.
        Set per class, so subclasses overriding setUp without super() still get it.
        """
        super().setUpClass()
        timezone.activate(DEFAULT_TIMEZONE)
        cls.addClassCleanup(timezone.deactivate)

    def get_association(self) -> Any:
        """Get the first association from test fixtures, or create one"""
        association = Association.objects.first()
        if not association:
            association = self.create_association()
        return association

    def get_user(self) -> Any:
        """Get the first user from test fixtures, or create one"""
        user = User.objects.first()
        if not user:
            user = self.create_user()
        return user

    def get_member(self) -> Any:
        """Get the first member from test fixtures, or create one"""
        from decimal import Decimal

        from larpmanager.models.member import Membership

        member = Member.objects.first()
        if not member:
            # Check if we already have a user to avoid constraint violations
            user = User.objects.first()
            if not user:
                user = self.create_user()
            # Check if this user already has a member
            try:
                member = user.member
            except ObjectDoesNotExist:
                member = self.create_member(user=user)

        # Ensure the member has a membership attribute set
        if not hasattr(member, "membership") or member.membership is None:
            association = self.get_association()
            membership, _ = Membership.objects.get_or_create(
                member=member,
                association=association,
                defaults={
                    "credit": Decimal("100.00"),
                    "tokens": Decimal("50.00"),
                },
            )
            member.membership = membership

        return member

    def get_event(self) -> Any:
        """Get the first event from test fixtures, or create one"""
        event = Event.objects.first()
        if not event:
            event = self.create_event()
        return event

    def get_run(self) -> Any:
        """Get the first run from test fixtures, or create one"""
        run = Run.objects.first()
        if not run:
            # Get or create event first
            event = Event.objects.first()
            if not event:
                event = self.create_event()
            # Check if this event already has a run with number 1
            run = Run.objects.filter(event=event, number=1).first()
            if not run:
                run = self.create_run(event=event)
        return run

    def get_registration(self) -> Any:
        """Get the first registration from test fixtures, or create one"""
        registration = Registration.objects.first()
        if not registration:
            registration = self.create_registration()
        return registration

    # Helper methods for creating specific test objects when needed
    def create_association(self, **kwargs: Any) -> Any:
        """Create a new association with defaults"""
        defaults = {
            "name": "Test Association",
            "slug": "test-association",
            "main_mail": "test@example.com",
            "lite_mode": False,
        }
        defaults.update(kwargs)
        return Association.objects.create(**defaults)

    def create_user(self, **kwargs: Any) -> Any:
        """Create a new user with defaults"""
        defaults = {"username": "testuser", "email": "test@example.com", "first_name": "Test", "last_name": "User"}
        defaults.update(kwargs)
        return User.objects.create_user(**defaults)

    def create_member(self, user: Any = None, **kwargs: Any) -> Any:
        """Create a new member with defaults"""
        from decimal import Decimal

        from larpmanager.models.member import Membership

        if user is None:
            user = self.create_user()

        member = user.member
        member.name = "Test"
        member.surname = "Member"

        # Create a membership for this member
        association = self.get_association()
        membership, _ = Membership.objects.get_or_create(
            member=member,
            association=association,
            defaults={
                "credit": Decimal("100.00"),
                "tokens": Decimal("50.00"),
            },
        )

        # Set the dynamic membership attribute like the function does
        member.membership = membership

        return member

    def create_event(self, association: Any = None, **kwargs: Any) -> Any:
        """Create a new event with defaults"""
        if association is None:
            association = self.get_association()
        defaults = {"name": "Test Event", "association": association}
        defaults.update(kwargs)
        return Event.objects.create(**defaults)

    def create_run(self, event: Any = None, **kwargs: Any) -> Any:
        """Create a new run with defaults"""
        if event is None:
            event = self.get_event()
        defaults = {"event": event, "number": 1, "start": timezone.localdate(), "end": timezone.localdate()}
        defaults.update(kwargs)
        return Run.objects.create(**defaults)

    def create_registration(self, member: Any = None, run: Any = None, **kwargs: Any) -> Any:
        """Create a new registration with defaults"""
        if member is None:
            member = self.get_member()
        if run is None:
            run = self.get_run()
        from decimal import Decimal

        defaults = {
            "member": member,
            "run": run,
            "tot_iscr": Decimal("100.00"),
            "tot_payed": Decimal("0.00"),
            "quotas": 1,
        }
        defaults.update(kwargs)
        return Registration.objects.create(**defaults)

    def payment_invoice(self, **kwargs: Any) -> Any:
        """Create a payment invoice for testing"""
        from decimal import Decimal

        from larpmanager.models.accounting import PaymentInvoice, PaymentStatus, PaymentType

        defaults = {
            "member": self.get_member(),
            "association": self.get_association(),
            "method": self.payment_method(),
            "typ": PaymentType.REGISTRATION,
            "status": PaymentStatus.CREATED,
            "mc_gross": Decimal("100.00"),
            "mc_fee": Decimal("5.00"),
            "causal": "Test payment",
            "cod": "TEST123",
            "txn_id": "TXN456",
            "verified": False,
        }
        defaults.update(kwargs)
        return PaymentInvoice(**defaults)

    def payment_item(self, **kwargs: Any) -> Any:
        """Create a payment item for testing"""
        from decimal import Decimal

        from django.utils import timezone

        from larpmanager.models.accounting import AccountingItemPayment, PaymentChoices

        defaults = {
            "member": self.get_member(),
            "value": Decimal("100.00"),
            "association": self.get_association(),
            "registration": self.get_registration(),
            "pay": PaymentChoices.MONEY,
            "created": timezone.now(),
        }
        defaults.update(kwargs)
        return AccountingItemPayment(**defaults)

    def other_item_token(self, **kwargs: Any) -> Any:
        """Create an other item for tokens"""
        from decimal import Decimal

        from larpmanager.models.accounting import AccountingItemOther, OtherChoices

        defaults = {
            "member": self.get_member(),
            "value": Decimal("5"),
            "association": self.get_association(),
            "run": self.get_run(),
            "oth": OtherChoices.TOKEN,
            "descr": "Test tokens",
        }
        defaults.update(kwargs)
        return AccountingItemOther(**defaults)

    def other_item_credit(self, **kwargs: Any) -> Any:
        """Create an other item for credits"""
        from decimal import Decimal

        from larpmanager.models.accounting import AccountingItemOther, OtherChoices

        defaults = {
            "member": self.get_member(),
            "value": Decimal("50.00"),
            "association": self.get_association(),
            "run": self.get_run(),
            "oth": OtherChoices.CREDIT,
            "descr": "Test credits",
        }
        defaults.update(kwargs)
        return AccountingItemOther(**defaults)

    def payment_method(self, **kwargs: Any) -> Any:
        """Create a payment method for testing"""
        from larpmanager.models.base import PaymentMethod

        defaults = {"name": "Test Method", "slug": "test", "fields": "field1,field2"}
        defaults.update(kwargs)
        return PaymentMethod.objects.create(**defaults)

    def ticket(self, event: Any = None, **kwargs: Any) -> Any:
        """Create a registration ticket for testing"""
        from decimal import Decimal

        from larpmanager.models.registration import RegistrationTicket, TicketTier

        if event is None:
            event = self.get_event()
        defaults = {
            "event": event,
            "tier": TicketTier.STANDARD,
            "name": "Standard Ticket",
            "price": Decimal("100.00"),
            "number": 1,
            "max_available": 50,
        }
        defaults.update(kwargs)
        return RegistrationTicket.objects.create(**defaults)

    def question(self, event: Any = None, **kwargs: Any) -> Any:
        """Create a registration question for testing"""
        from larpmanager.models.form import BaseQuestionType, QuestionStatus, RegistrationQuestion

        if event is None:
            event = self.get_event()
        defaults = {
            "event": event,
            "name": "dietary_requirements",
            "description": "Do you have any dietary requirements?",
            "typ": BaseQuestionType.TEXT,
            "status": QuestionStatus.MANDATORY,
            "order": 1,
        }
        defaults.update(kwargs)
        return RegistrationQuestion.objects.create(**defaults)

    def question_with_options(self, event: Any = None, **kwargs: Any) -> Any:
        """Create a question with multiple choice options for testing"""
        from decimal import Decimal

        from larpmanager.models.form import BaseQuestionType, QuestionStatus, RegistrationOption, RegistrationQuestion

        if event is None:
            event = self.get_event()

        question_defaults = {
            "event": event,
            "name": "accommodation",
            "description": "What accommodation do you prefer?",
            "typ": BaseQuestionType.SINGLE,
            "status": QuestionStatus.MANDATORY,
            "order": 1,
        }
        question_defaults.update(kwargs)
        question = RegistrationQuestion.objects.create(**question_defaults)

        option1 = RegistrationOption.objects.create(
            event=event, question=question, name="Hotel", price=Decimal("50.00"), order=1
        )
        option2 = RegistrationOption.objects.create(
            event=event, question=question, name="Camping", price=Decimal("20.00"), order=2
        )

        return question, option1, option2

    def character(self, event: Any = None, **kwargs: Any) -> Any:
        """Create a character for testing"""
        from larpmanager.models.writing import Character

        if event is None:
            event = self.get_event()

        # Get next available number for this event
        if "number" not in kwargs:
            last_char = Character.objects.filter(event=event).order_by("-number").first()
            next_number = (last_char.number + 1) if last_char else 1
            kwargs["number"] = next_number

        defaults = {"name": "Test Character", "event": event}
        defaults.update(kwargs)
        return Character.objects.create(**defaults)

    def invoice(self) -> Any:
        """Get or create a payment invoice for testing"""
        from larpmanager.models.accounting import PaymentInvoice

        invoice = PaymentInvoice.objects.first()
        if not invoice:
            invoice = self.payment_invoice()
            invoice.save()
        return invoice

    def accounting_item(self) -> Any:
        """Get or create an accounting item for testing"""
        from decimal import Decimal

        from larpmanager.models.accounting import AccountingItemExpense

        item = AccountingItemExpense.objects.first()
        if not item:
            item = AccountingItemExpense.objects.create(
                member=self.get_member(),
                value=Decimal("50.00"),
                association=self.get_association(),
                descr="Test expense",
            )
        return item

    def collection(self) -> Any:
        """Get or create a collection for testing"""
        from larpmanager.models.accounting import Collection

        collection = Collection.objects.first()
        if not collection:
            collection = Collection.objects.create(
                name="Test Collection", association=self.get_association(), organizer=self.organizer()
            )
        return collection

    def collection_item(self) -> Any:
        """Get or create a collection item for testing"""
        from decimal import Decimal

        from larpmanager.models.accounting import AccountingItemCollection

        item = AccountingItemCollection.objects.first()
        if not item:
            item = AccountingItemCollection.objects.create(
                member=self.get_member(),
                value=Decimal("25.00"),
                association=self.get_association(),
                collection=self.collection(),
            )
        return item

    def organizer(self) -> Any:
        """Get or create an organizer (member) for testing"""
        from larpmanager.models.member import Member

        organizer = Member.objects.filter(name="Organizer").first()
        if not organizer:
            # Try to get existing organizer user or create new one
            organizer_user, created = User.objects.get_or_create(
                username="organizer",
                defaults={"email": "organizer@example.com", "first_name": "Test", "last_name": "Organizer"},
            )
            # Check if this user already has a member
            try:
                organizer = organizer_user.member
            except ObjectDoesNotExist:
                organizer = Member.objects.create(user=organizer_user, name="Organizer", surname="Test", language="en")
        return organizer

    def refund_request(self) -> Any:
        """Get or create a refund request for testing"""
        from decimal import Decimal

        from larpmanager.models.accounting import RefundRequest

        refund = RefundRequest.objects.first()
        if not refund:
            refund = RefundRequest.objects.create(
                member=self.get_member(),
                value=Decimal("30.00"),
                details="Test refund request",
                association=self.get_association(),
            )
        return refund

    def other_item_refund(self) -> Any:
        """Create an other item for refunds"""
        from decimal import Decimal

        from larpmanager.models.accounting import AccountingItemOther, OtherChoices

        return AccountingItemOther(
            member=self.get_member(),
            value=Decimal("30.00"),
            association=self.get_association(),
            run=self.get_run(),
            oth=OtherChoices.REFUND,
            descr="Test refund",
        )

    def discount(self) -> Any:
        """Get or create a discount for testing"""
        from decimal import Decimal

        from larpmanager.models.accounting import Discount

        discount = Discount.objects.first()
        if not discount:
            discount = Discount.objects.create(
                name="Test Discount",
                value=Decimal("10.00"),
                max_redeem=10,
                typ=DiscountType.STANDARD,
                event=self.get_event(),
                number=1,
            )
            # Add the current run to the discount
            discount.runs.add(self.get_run())
        return discount

    def get_system_exp(self, event: Any = None) -> Any:
        """Get or create a SystemExp for testing"""
        from larpmanager.models.experience import SystemExp

        if event is None:
            event = self.get_event()
        system, _ = SystemExp.objects.get_or_create(event=event, number=1, defaults={"name": "XP"})
        return system

    def user_with_permissions(self) -> Any:
        """Get or create a user with permissions for testing"""
        # This can return the same as member().user for simplicity
        # or create a specific user with permissions if needed
        return self.get_member().user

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
        """Create a visible event with open registrations and approval process (signals create its first run)."""
        event = self.create_event(name=name, **kwargs)
        self.set_development(event, DevelopStatus.SHOW)
        Run.objects.filter(event=event).update(registration_status=RegistrationStatus.OPEN)
        save_single_config(event, APPROVAL, True)
        return event

    def link(self, event: Event, owner: Event) -> None:
        """Make the event send its signup requests to the owner."""
        save_single_config(event, "signup_requests_owner", owner.uuid)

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

        site_settings = override_settings(SINGLE_ORGANIZATION=self.association.slug)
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

    def get_player_email(self, run: Run | None = None) -> EmailContent:
        """Get the only email sent to the player, or the only one about the run."""
        emails = EmailContent.objects.filter(recipients__recipient=PLAYER_MAIL)
        return (emails.filter(run=run) if run else emails).get()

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
        """Check that the only emails sent are the ones telling the player about each of the events assigned."""
        subject = f"[{self.association.name}] Registration request approved for"
        assert self.notified == [(PLAYER_MAIL, f"{subject} {name}") for name in names]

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
