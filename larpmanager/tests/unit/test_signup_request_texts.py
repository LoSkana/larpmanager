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

"""Tests for the event texts added to the emails about a signup request."""

from typing import Any

from larpmanager.forms.event import OrgaEventTextForm
from larpmanager.mail.registration import (
    send_registration_request_accepted_email,
    send_registration_request_received_email,
)
from larpmanager.models.event import Event, EventText, EventTextType
from larpmanager.models.member import Member
from larpmanager.tests.unit.base import ApproveRequestsTestCase
from larpmanager.utils.core.headers import get_association_url

REQUEST_TYPES = [EventTextType.REGISTRATION_REQUEST_APPROVED, EventTextType.REGISTRATION_REQUEST_DECLINED]


def add_text(event: Event, typ: str, text: str, language: str = "en", *, default: bool = True) -> EventText:
    """Create a text of the event."""
    return EventText.objects.create(event=event, typ=typ, text=text, language=language, default=default)


def get_text_form(event: Event) -> OrgaEventTextForm:
    """Build the form of a new event text."""
    return OrgaEventTextForm(context={"event": event, "features": set()})


def get_type_values(event: Event) -> list[str]:
    """Get the text types offered for the event."""
    return [value for value, _label in get_text_form(event).fields["typ"].choices]


class TestTextTypes(ApproveRequestsTestCase):
    """The texts of the request emails are offered only to events with the approval process."""

    def test_offered_with_approval(self) -> None:
        """Both types are offered, and explained in the help text."""
        values = get_type_values(self.owner)
        assert all(typ in values for typ in REQUEST_TYPES)
        help_text = get_text_form(self.owner).fields["typ"].help_text
        assert "Registration request approved email" in help_text
        assert "Registration request declined email" in help_text

    def test_hidden_without_approval(self) -> None:
        """An event without the approval process does not offer them."""
        values = get_type_values(self.create_event(name="Plain"))
        assert not any(typ in values for typ in REQUEST_TYPES)


class TestApprovedText(ApproveRequestsTestCase):
    """The text of the event approved ends the approval email, or else the one of the event the request was sent to."""

    def test_own_event(self) -> None:
        """A request approved by its own event gets the text at the bottom."""
        add_text(self.owner, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Bring a cloak</p>")
        send_registration_request_accepted_email(self.signup_request)
        assert self.get_player_email().body.endswith("<br /><p>Bring a cloak</p>")

    def test_own_event_without_text(self) -> None:
        """Without a text the email is unchanged."""
        send_registration_request_accepted_email(self.signup_request)
        link = get_association_url("weekenda/register", self.association.id)
        assert self.get_player_email().body == (
            "Great news! Your request to register for <b>Weekend a</b> has been approved."
            f"<br /><br />Please <a href='{link}'>complete your registration</a>."
        )

    def test_linked_event_text(self) -> None:
        """A request approved into another event gets its text, not the one of the event it was sent to."""
        add_text(self.owner, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Owner text</p>")
        add_text(self.second, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Second text</p>")
        self.approve(self.run_b)
        body = self.get_player_email().body
        assert body.endswith("complete your registration</a>.<br /><p>Second text</p>")

    def test_linked_event_without_text(self) -> None:
        """An event without a text gets the one of the event the request was sent to."""
        add_text(self.owner, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Owner text</p>")
        self.approve(self.run_b)
        body = self.get_player_email().body
        assert body.endswith("complete your registration</a>.<br /><p>Owner text</p>")

    def test_several_events(self) -> None:
        """Each event approved gets its own text, or the one of the event the request was sent to."""
        add_text(self.owner, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Owner text</p>")
        add_text(self.second, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Second text</p>")
        self.approve(self.run_a, self.run_b, self.run_c)
        for run, expected in ((self.run_a, "Owner text"), (self.run_b, "Second text"), (self.run_c, "Owner text")):
            body = self.get_player_email(run).body
            assert body.endswith(f"complete your registration</a>.<br /><p>{expected}</p>")

    def test_text_of_other_event_not_used(self) -> None:
        """Without a text in the event approved and in the one the request was sent to, the email is unchanged."""
        add_text(self.second, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Second text</p>")
        self.approve(self.run_a, self.run_b, self.run_c)
        for run in (self.run_a, self.run_c):
            assert self.get_player_email(run).body.endswith("complete your registration</a>.")

    def test_default_text_of_linked_event(self) -> None:
        """The default text of the event approved wins even if the other event has one in the language of the player."""
        Member.objects.filter(pk=self.player.pk).update(language="it")
        add_text(self.owner, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Testo</p>", language="it")
        add_text(self.second, EventTextType.REGISTRATION_REQUEST_APPROVED, "<p>Second text</p>")
        self.approve(self.run_b)
        assert self.get_player_email().body.endswith("</a>.<br /><p>Second text</p>")


class TestDeclinedText(ApproveRequestsTestCase):
    """The text of the event the request was sent to ends the email declining it."""

    def reject(self) -> Any:
        """Reject the request sent by the player."""
        return self.submit(self.get_url("orga_registration_request_reject"), {})

    def test_text_added(self) -> None:
        """The text is added at the bottom."""
        add_text(self.owner, EventTextType.REGISTRATION_REQUEST_DECLINED, "<p>Try next year</p>")
        self.reject()
        assert self.get_player_email().body.endswith("<br /><p>Try next year</p>")

    def test_without_text(self) -> None:
        """Without a text the email is unchanged."""
        self.reject()
        assert self.get_player_email().body.endswith("was not accepted.")

    def test_player_language(self) -> None:
        """The text in the language of the player wins over the default one."""
        Member.objects.filter(pk=self.player.pk).update(language="it")
        add_text(self.owner, EventTextType.REGISTRATION_REQUEST_DECLINED, "<p>Try next year</p>")
        add_text(
            self.owner, EventTextType.REGISTRATION_REQUEST_DECLINED, "<p>Riprova</p>", language="it", default=False
        )
        self.reject()
        assert self.get_player_email().body.endswith("<br /><p>Riprova</p>")


class TestReceivedText(ApproveRequestsTestCase):
    """The text of the event the request was sent to ends the email confirming it was received."""

    def test_text_added(self) -> None:
        """The text is added at the bottom."""
        add_text(self.owner, EventTextType.REGISTRATION_APPROVAL, "<p>We answer within a week</p>")
        send_registration_request_received_email(self.signup_request)
        assert self.get_player_email().body.endswith("<br /><p>We answer within a week</p>")
