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

"""Tests for the ticket question shown read only to participants."""

from django.core.cache import cache

from larpmanager.forms.registration import OrgaRegistrationForm, OrgaRegistrationQuestionForm, RegistrationForm
from larpmanager.models.form import QuestionStatus, RegistrationChoice, RegistrationQuestion, RegistrationQuestionType
from larpmanager.tests.unit.base import BaseTestCase


class TestRegistrationTicketReadonly(BaseTestCase):
    """The ticket question can be read only: chosen at registration, then not changeable by the participant."""

    def setUp(self) -> None:
        """Create a run with two tickets and the ticket question."""
        super().setUp()
        cache.clear()
        self.event = self.get_event()
        self.run = self.get_run()
        self.member = self.get_member()
        self.standard = self.ticket(event=self.event, name="Standard", number=1)
        self.vip = self.ticket(event=self.event, name="VIP", number=2)
        # The event may already have its ticket question (created with the default form)
        self.question = RegistrationQuestion.objects.filter(
            event=self.event, typ=RegistrationQuestionType.TICKET
        ).first() or RegistrationQuestion.objects.create(
            event=self.event, typ=RegistrationQuestionType.TICKET, name="Ticket", order=1
        )

    def _context(self) -> dict:
        return {
            "event": self.event,
            "run": self.run,
            "member": self.member,
            "currency_symbol": "€",
            "features": [],
        }

    def test_status_offered_for_ticket(self) -> None:
        """The organizer can set the status of the ticket question, but not hide it."""
        form = OrgaRegistrationQuestionForm(instance=self.question, context=self._context())
        choices = {value for value, _label in form.fields["status"].choices}
        assert choices == {
            QuestionStatus.OPTIONAL,
            QuestionStatus.MANDATORY,
            QuestionStatus.DISABLED,
            QuestionStatus.LOCKED,
        }

        data = {
            "typ": RegistrationQuestionType.TICKET,
            "name": "Ticket",
            "description": "",
            "status": "d",
            "max_length": 0,
        }
        form = OrgaRegistrationQuestionForm(data=data, instance=self.question, context=self._context())
        assert form.is_valid(), form.errors
        form.save()
        self.question.refresh_from_db()
        assert self.question.status == QuestionStatus.DISABLED

    def test_readonly_ticket(self) -> None:
        """A read only ticket is chosen at registration, then kept when the participant changes the registration."""
        self.question.status = QuestionStatus.DISABLED
        self.question.save()

        form = RegistrationForm(context=self._context())
        assert not form.fields["ticket"].disabled

        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        form = RegistrationForm(context=self._context(), instance=registration)
        assert form.fields["ticket"].disabled

        data = {"ticket": str(self.vip.uuid)}
        form = RegistrationForm(data=data, context=self._context(), instance=registration)
        form.is_valid()
        assert form.cleaned_data.get("ticket") == self.standard

    def test_locked_question(self) -> None:
        """A locked question is final once answered: filled at registration, then shown read only."""
        question, hotel, camping = self.question_with_options(event=self.event, status=QuestionStatus.LOCKED)
        key = f"que_{question.uuid}"

        form = RegistrationForm(context=self._context())
        assert not form.fields[key].disabled
        assert form.has_final_choices
        assert "Final choice" in form.fields[key].help_text

        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        RegistrationChoice.objects.create(question=question, option=hotel, registration=registration)
        form = RegistrationForm(context=self._context(), instance=registration)
        assert form.fields[key].disabled
        assert not form.has_final_choices

        data = {"ticket": str(self.standard.uuid), key: str(camping.uuid)}
        form = RegistrationForm(data=data, context=self._context(), instance=registration)
        form.is_valid()
        assert form.cleaned_data.get(key) == str(hotel.uuid)

    def test_locked_question_without_answer(self) -> None:
        """A locked question added after the registration was saved can still be answered once."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        question, *_options = self.question_with_options(event=self.event, status=QuestionStatus.LOCKED)
        key = f"que_{question.uuid}"

        form = RegistrationForm(context=self._context(), instance=registration)
        assert not form.fields[key].disabled
        assert form.has_final_choices

    def test_locked_question_editable_by_organizer(self) -> None:
        """The organizer can still change an answered locked question."""
        question, hotel, _camping = self.question_with_options(event=self.event, status=QuestionStatus.LOCKED)
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        RegistrationChoice.objects.create(question=question, option=hotel, registration=registration)

        context = {**self._context(), "association_id": self.event.association_id}
        form = OrgaRegistrationForm(context=context, instance=registration)
        key = f"que_{question.uuid}"
        assert key in form.fields
        assert not form.fields[key].disabled

    def test_locked_ticket(self) -> None:
        """A locked ticket stays mandatory at registration, then is kept."""
        self.question.status = QuestionStatus.LOCKED
        self.question.save()
        form = RegistrationForm(context=self._context())
        assert form.fields["ticket"].required
        assert not form.fields["ticket"].disabled

        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        form = RegistrationForm(context=self._context(), instance=registration)
        assert form.fields["ticket"].disabled

        data = {"ticket": str(self.vip.uuid)}
        form = RegistrationForm(data=data, context=self._context(), instance=registration)
        form.is_valid()
        assert form.cleaned_data.get("ticket") == self.standard

    def test_locked_ticket_prefilled(self) -> None:
        """A ticket prefilled on a new registration (link with a ticket) can still be chosen."""
        self.question.status = QuestionStatus.LOCKED
        self.question.save()
        context = self._context()
        context["ticket"] = str(self.vip.uuid)
        form = RegistrationForm(context=context)
        assert form.initial["ticket"] == str(self.vip.uuid)
        assert not form.fields["ticket"].disabled
