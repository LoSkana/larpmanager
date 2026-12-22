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

"""Tests for signup requests following the registration phase of the run."""

from datetime import timedelta
from http import HTTPStatus
from typing import Any

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from larpmanager.models.access import Feature
from larpmanager.models.event import DevelopStatus, RegistrationStatus, Run
from larpmanager.models.member import MembershipStatus, get_user_membership
from larpmanager.models.registration import Registration, RegistrationTicket, TicketTier
from larpmanager.tests.unit.base import SharedRequestsTestCase
from larpmanager.utils.registrations.phase import RegistrationPhase, get_registration_phase

FORM = "larpmanager/event/request_signup.html"
CLOSED = "larpmanager/event/closed.html"
NOT_OPEN = "larpmanager/event/not_open.html"


class TestSignupRequestPhase(SharedRequestsTestCase):
    """Players can send a signup request only while registrations are open."""

    def setUp(self) -> None:
        """Create an event with the approval process, and log in a player without registrations."""
        super().setUp()
        self.event = self.create_approval_event("Approval", slug="approvalphase")
        self.run = self.get_first_run(self.event)

        site_settings = override_settings(SINGLE_ORGANIZATION=self.event.association.slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        self.member = self.create_member(user=self.create_user(username="player", email="player@example.com"))
        self.client.force_login(self.member.user)
        self.request_url = reverse("request_signup", args=[self.run.get_slug()])

    def update_run(self, **fields: Any) -> None:
        """Set the fields of the run, clearing the cached data depending on them."""
        self.run = Run.objects.get(pk=self.run.pk)
        for name, value in fields.items():
            setattr(self.run, name, value)
        self.run.save()

    def get_template(self, url: str) -> str:
        """Return the page shown at the url, following redirects."""
        response = self.client.get(url, follow=True)
        assert response.status_code == HTTPStatus.OK
        return response.templates[0].name

    def count_requests(self) -> int:
        """Send a valid signup request and return how many are saved."""
        self.client.post(self.request_url, {"confirm": "on"})
        return Registration.objects.filter(member=self.member, pending=True).count()

    def test_refused_unless_open(self) -> None:
        """The form is not shown, and no request is saved, unless registrations are open."""
        past, future = (timezone.now() + timedelta(days=days) for days in (-1, 1))
        for status, date, template in (
            (RegistrationStatus.CLOSED, None, NOT_OPEN),
            (RegistrationStatus.FUTURE, future, NOT_OPEN),
            (RegistrationStatus.FUTURE, None, NOT_OPEN),
            (RegistrationStatus.CLOSING, past, CLOSED),
        ):
            with self.subTest(status=status, date=date):
                self.update_run(registration_status=status, registration_open=date)
                assert self.get_template(self.request_url) == template
                assert self.count_requests() == 0

        self.update_run(registration_status=RegistrationStatus.OPEN, development=DevelopStatus.DONE)
        assert self.get_template(self.request_url) == CLOSED
        assert self.count_requests() == 0

    def test_accepted_when_open(self) -> None:
        """The form is shown and the request is saved while registrations are open."""
        self.update_run(registration_status=RegistrationStatus.OPEN)
        assert self.get_template(self.request_url) == FORM
        assert self.count_requests() == 1

    def enable_secret_link(self) -> None:
        """Enable the secret link feature in the event."""
        feature, _created = Feature.objects.get_or_create(
            slug="registration_secret", defaults={"name": "Secret link", "overall": False}
        )
        self.event.features.add(feature)
        self.event.save()

    def link_to_owner(self, **fields: Any) -> Run:
        """Send the requests of the event to another one, with the given fields in its run, and return that run."""
        owner = self.create_approval_event("Owner", slug="ownerphase")
        self.link(self.event, owner)
        owner_run = self.get_first_run(owner)
        for name, value in fields.items():
            setattr(owner_run, name, value)
        owner_run.save()
        return owner_run

    def count_owner_requests(self, owner_run: Run) -> int:
        """Send a valid signup request to the owner run and return how many it has."""
        self.client.post(reverse("request_signup", args=[owner_run.get_slug()]), {"confirm": "on"})
        return Registration.objects.filter(member=self.member, run=owner_run, pending=True).count()

    def sell_out(self) -> None:
        """Fill the only spot of the event with another player."""
        self.event.max_pg = 1
        self.event.save()
        ticket = RegistrationTicket.objects.filter(event=self.event, tier=TicketTier.STANDARD).first()
        ticket = ticket or self.ticket(event=self.event, tier=TicketTier.STANDARD)
        other = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        self.create_registration(member=other, run=self.run, ticket=ticket)
        self.update_run(registration_status=RegistrationStatus.OPEN)
        assert get_registration_phase(self.run)[0] == RegistrationPhase.SOLD_OUT

    def test_refused_when_sold_out(self) -> None:
        """A sold out event takes no requests, not even with the secret link."""
        self.sell_out()
        self.enable_secret_link()
        secret_url = reverse("register_exclusive", args=[self.run.get_slug(), self.run.registration_secret])
        register_url = reverse("register", args=[self.run.get_slug()])

        for status, link, template in (
            (RegistrationStatus.OPEN, "https://example.com/", CLOSED),
            (RegistrationStatus.CLOSED, "https://example.com/", NOT_OPEN),
            (RegistrationStatus.EXTERNAL, "", CLOSED),
        ):
            with self.subTest(status=status):
                self.update_run(registration_status=status, register_link=link)
                for url in (self.request_url, register_url, secret_url):
                    assert self.get_template(url) == template
                assert self.count_requests() == 0

    def test_sold_out_event_with_owner(self) -> None:
        """Players of a sold out event are not sent to the owner of its requests."""
        self.sell_out()
        owner_run = self.link_to_owner(registration_status=RegistrationStatus.CLOSED)
        assert self.get_template(self.request_url) == CLOSED
        assert self.count_owner_requests(owner_run) == 0

    def test_refused_when_membership_revoked(self) -> None:
        """A member with a revoked membership can not send a request."""
        self.update_run(registration_status=RegistrationStatus.OPEN)
        membership = get_user_membership(self.member, self.event.association_id)
        membership.status = MembershipStatus.REWOKED
        membership.save()

        assert self.get_template(self.request_url) != FORM
        assert self.count_requests() == 0

    def test_wrong_secret_code_warns(self) -> None:
        """A wrong code shows a warning and is not kept, the right one shows none."""
        self.enable_secret_link()
        self.update_run(registration_status=RegistrationStatus.CLOSED)
        for code, warned in (("wrong", True), (self.run.registration_secret, False)):
            with self.subTest(code=code):
                url = reverse("register_exclusive", args=[self.run.get_slug(), code])
                response = self.client.get(url, follow=True)
                found = [str(message) for message in response.context["messages"]]
                assert ("The registration code is not active at the moment" in found) == warned
                assert (f"signup_secret_{self.run.pk}" in self.client.session) != warned

    def test_new_gift_refused_when_ended(self) -> None:
        """New gifts can not be added to a run past its end date, the list of those already bought stays available."""
        feature, _created = Feature.objects.get_or_create(slug="gift", defaults={"name": "Gift", "overall": False})
        self.event.features.add(feature)
        self.event.save()
        gift_url = reverse("gift", args=[self.run.get_slug()])
        new_url = reverse("gift_new", args=[self.run.get_slug()])

        self.update_run(registration_status=RegistrationStatus.OPEN)
        assert self.client.get(new_url).status_code == HTTPStatus.OK

        yesterday = timezone.localdate() - timedelta(days=1)
        self.update_run(start=yesterday, end=yesterday)
        assert self.client.get(gift_url).status_code == HTTPStatus.OK
        for response in (self.client.get(new_url), self.client.post(new_url, {})):
            self.assertRedirects(response, gift_url)

    def test_open_event_with_closed_owner(self) -> None:
        """Players of an open event can send a request to a closed owner, those reaching the owner directly can not."""
        external = {"registration_status": RegistrationStatus.EXTERNAL, "register_link": "https://example.com/"}
        self.update_run(registration_status=RegistrationStatus.OPEN)
        owner_run = self.link_to_owner(registration_status=RegistrationStatus.CLOSED)
        owner_url = reverse("request_signup", args=[owner_run.get_slug()])

        assert self.get_template(owner_url) == NOT_OPEN
        assert self.count_owner_requests(owner_run) == 0

        assert self.get_template(self.request_url) == FORM
        assert self.get_template(reverse("register", args=[owner_run.get_slug()])) == NOT_OPEN

        for name, value in external.items():
            setattr(owner_run, name, value)
        owner_run.save()
        assert self.get_template(self.request_url) == FORM

        # The event is checked again when the request is sent
        self.update_run(registration_status=RegistrationStatus.CLOSED)
        assert self.count_owner_requests(owner_run) == 0
        self.update_run(registration_status=RegistrationStatus.OPEN)
        assert self.count_owner_requests(owner_run) == 1

    def test_closed_event_with_open_owner(self) -> None:
        """Players of a closed event are not sent to the owner, even if that is open."""
        self.update_run(registration_status=RegistrationStatus.CLOSED)
        owner_run = self.link_to_owner(registration_status=RegistrationStatus.OPEN)

        for url in (self.request_url, reverse("register", args=[self.run.get_slug()])):
            assert self.get_template(url) == NOT_OPEN
        assert self.get_template(reverse("request_signup", args=[owner_run.get_slug()])) == FORM

    def test_secret_link_with_closed_owner(self) -> None:
        """The secret link of a closed event allows a request to its closed owner, a wrong code does not."""
        self.enable_secret_link()
        self.update_run(registration_status=RegistrationStatus.CLOSED)
        owner_run = self.link_to_owner(registration_status=RegistrationStatus.CLOSED)

        assert self.get_template(reverse("register_exclusive", args=[self.run.get_slug(), "wrong"])) == NOT_OPEN
        assert self.count_owner_requests(owner_run) == 0

        secret_url = reverse("register_exclusive", args=[self.run.get_slug(), self.run.registration_secret])
        assert self.get_template(secret_url) == FORM
        assert self.count_owner_requests(owner_run) == 1

    def test_secret_link(self) -> None:
        """The secret link allows a request with registrations closed, a wrong or missing code does not."""
        self.enable_secret_link()
        self.update_run(registration_status=RegistrationStatus.CLOSED)

        def secret_url(code: str) -> str:
            return reverse("register_exclusive", args=[self.run.get_slug(), code])

        assert self.get_template(secret_url("wrong")) == NOT_OPEN
        assert self.get_template(secret_url(self.run.registration_secret)) == FORM
        assert self.get_template(reverse("register", args=[self.run.get_slug()])) == NOT_OPEN
        assert self.count_requests() == 0

        self.get_template(secret_url(self.run.registration_secret))
        assert self.count_requests() == 1

    def test_secret_link_refused_when_concluded(self) -> None:
        """A secret link already opened does not allow a request once the event is concluded, cancelled or ended."""
        self.enable_secret_link()
        yesterday = timezone.localdate() - timedelta(days=1)
        secret_url = reverse("register_exclusive", args=[self.run.get_slug(), self.run.registration_secret])
        assert self.get_template(secret_url) == FORM

        for fields in (
            {"development": DevelopStatus.DONE},
            {"development": DevelopStatus.CANC},
            {"development": DevelopStatus.SHOW, "start": yesterday, "end": yesterday},
        ):
            with self.subTest(fields=fields):
                self.update_run(**fields)
                assert self.get_template(self.request_url) == CLOSED
                assert self.count_requests() == 0

    def test_sold_out_event_page_has_no_link(self) -> None:
        """The event page of a sold out event does not link the request form."""
        self.sell_out()
        run_status = self.client.get(reverse("event", args=[self.run.get_slug()])).context["run_status"]
        assert "url" not in run_status
        assert "closed" in str(run_status["text_long"])
