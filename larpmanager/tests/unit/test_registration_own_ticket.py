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

"""Tests that a registration keeps its own ticket when it is changed."""

from django.core.cache import cache

from larpmanager.forms.registration import RegistrationForm
from larpmanager.models.event import Run
from larpmanager.models.form import QuestionStatus, RegistrationQuestion, RegistrationQuestionType
from larpmanager.models.registration import TicketTier
from larpmanager.tests.unit.base import BaseTestCase


class TestRegistrationOwnTicket(BaseTestCase):
    """The ticket of a registration stays offered, even when no rule would offer it anymore."""

    def setUp(self) -> None:
        """Create a run whose member registered with a new player ticket, then registered to another run."""
        super().setUp()
        cache.clear()
        self.event = self.get_event()
        self.run = self.get_run()
        self.member = self.get_member()
        self.standard = self.ticket(event=self.event, name="Standard", number=1)
        self.new_player = self.ticket(event=self.event, name="New player", number=2, tier=TicketTier.NEW_PLAYER)
        self.registration = self.create_registration(member=self.member, run=self.run, ticket=self.new_player)

        # A registration to another run hides the new player tickets to the member
        other_run = Run.objects.create(event=self.event, number=99)
        self.create_registration(member=self.member, run=other_run, ticket=self.standard)

    def _context(self) -> dict:
        return {
            "event": self.event,
            "run": self.run,
            "member": self.member,
            "currency_symbol": "€",
            "features": [],
            "run_status": {},
        }

    def test_new_player_ticket_hidden_on_new_registration(self) -> None:
        """A member with other registrations is not offered new player tickets"""
        form = RegistrationForm(context=self._context())
        assert str(self.new_player.uuid) not in dict(form.fields["ticket"].choices)

    def test_own_ticket_offered(self) -> None:
        """The registration's own ticket is offered and chosen, in the order of the event's tickets"""
        form = RegistrationForm(context=self._context(), instance=self.registration)
        values = [value for value, _label in form.fields["ticket"].choices]
        assert str(self.new_player.uuid) in values
        assert values.index(str(self.standard.uuid)) < values.index(str(self.new_player.uuid))
        assert form.initial["ticket"] == str(self.new_player.uuid)

    def test_read_only_ticket_kept(self) -> None:
        """A read only ticket the rules no longer offer is kept when the registration is saved"""
        question = RegistrationQuestion.objects.filter(
            event=self.event, typ=RegistrationQuestionType.TICKET
        ).first() or RegistrationQuestion.objects.create(
            event=self.event, typ=RegistrationQuestionType.TICKET, name="Ticket", order=1
        )
        question.status = QuestionStatus.DISABLED
        question.save()

        form = RegistrationForm(data={}, context=self._context(), instance=self.registration)
        assert form.fields["ticket"].disabled
        form.is_valid()
        assert "ticket" not in form.errors
        assert form.cleaned_data["ticket"] == self.new_player
