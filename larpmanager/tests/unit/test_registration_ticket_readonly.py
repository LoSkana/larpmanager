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

from larpmanager.forms.character import CharacterForm
from larpmanager.forms.registration import (
    DebriefForm,
    OrgaRegistrationForm,
    OrgaRegistrationQuestionForm,
    RegistrationForm,
    RegistrationGiftForm,
)
from larpmanager.forms.utils import ReadOnlyChoiceWidget
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    QuestionStatus,
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
    RegistrationQuestionApplicable,
    RegistrationQuestionType,
    WritingAnswer,
    WritingChoice,
    WritingOption,
    WritingQuestion,
    WritingQuestionType,
)
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.models.writing import Character, Faction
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

    def test_registration_option_defaults_only_apply_to_new_registrations(self) -> None:
        question, hotel, camping = self.question_with_options(event=self.event)
        hotel.default = True
        hotel.save()
        key = f"que_{question.uuid}"
        form = RegistrationForm(context=self._context())
        assert form.initial[key] == str(hotel.uuid)
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        form = RegistrationForm(context=self._context(), instance=registration)
        assert key not in form.initial
        RegistrationChoice.objects.create(question=question, option=camping, registration=registration)
        form = RegistrationForm(context=self._context(), instance=registration)
        assert form.initial[key] == str(camping.uuid)

    def test_multiple_options_can_be_preselected(self) -> None:
        question, hotel, camping = self.question_with_options(
            event=self.event, typ=BaseQuestionType.MULTIPLE, status=QuestionStatus.OPTIONAL
        )
        hotel.default = camping.default = True
        hotel.save()
        camping.save()
        form = RegistrationForm(context=self._context())
        assert set(form.initial[f"que_{question.uuid}"]) == {str(hotel.uuid), str(camping.uuid)}

        form = RegistrationForm(data={"ticket": str(self.standard.uuid)}, context=self._context())
        form.is_valid()
        assert form.cleaned_data[f"que_{question.uuid}"] == []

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

    def test_locked_ranking(self) -> None:
        """The default order of an unanswered ranking does not lock it, a saved order does."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        question, hotel, camping = self.question_with_options(
            event=self.event, status=QuestionStatus.LOCKED, typ=RegistrationQuestionType.RANKING
        )
        key = f"que_{question.uuid}"

        form = RegistrationForm(context=self._context(), instance=registration)
        assert not form.fields[key].disabled
        assert form.has_final_choices

        order = f"{camping.uuid},{hotel.uuid}"
        RegistrationAnswer.objects.create(question=question, registration=registration, text=order)
        form = RegistrationForm(context=self._context(), instance=registration)
        assert form.fields[key].disabled
        assert form.initial[key] == order

    def test_locked_multiple_choice_shown_as_text(self) -> None:
        """An answered multiple choice has no checkboxes, nor a selection limit that would enable them again."""
        question, hotel, _camping = self.question_with_options(
            event=self.event, status=QuestionStatus.LOCKED, typ=BaseQuestionType.MULTIPLE, max_length=2
        )
        key = f"que_{question.uuid}"
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)

        form = RegistrationForm(context=self._context(), instance=registration)
        assert f"id_{key}" in form.max_lengths

        RegistrationChoice.objects.create(question=question, option=hotel, registration=registration)
        form = RegistrationForm(context=self._context(), instance=registration)
        assert isinstance(form.fields[key].widget, ReadOnlyChoiceWidget)
        assert f"id_{key}" not in form.max_lengths

    def test_registration_without_ticket(self) -> None:
        """A registration without ticket (approved signup request) can choose it, whatever the link suggests."""
        registration_id = self.create_registration(member=self.member, run=self.run, ticket=None).pk
        for status in (QuestionStatus.DISABLED, QuestionStatus.LOCKED):
            self.question.status = status
            self.question.save()
            for link_ticket in (None, self.vip):
                with self.subTest(status=status, link_ticket=link_ticket):
                    # Reload the registration, as the validation of a form sets the ticket on it
                    registration = Registration.objects.get(pk=registration_id)
                    context = {**self._context(), "run_status": {"primary": True}}
                    if link_ticket:
                        context["ticket"] = str(link_ticket.uuid)
                    data = {"ticket": str(self.standard.uuid)}
                    form = RegistrationForm(data=data, context=context, instance=registration)
                    assert not form.fields["ticket"].disabled
                    assert form.fields["ticket"].required
                    form.is_valid()
                    assert form.cleaned_data.get("ticket") == self.standard

    def test_read_only_character_file(self) -> None:
        """A character with a file that cannot be changed anymore can still be saved."""
        WritingQuestion.objects.get_or_create(
            event=self.event,
            applicable=QuestionApplicable.CHARACTER,
            typ=WritingQuestionType.NAME,
            defaults={"name": "Name", "order": 1},
        )
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        question = WritingQuestion.objects.create(
            event=self.event,
            applicable=QuestionApplicable.CHARACTER,
            typ=WritingQuestionType.FILE,
            name="Portrait",
            order=2,
        )
        answer = WritingAnswer.objects.create(
            question=question, element_id=character.id, text="writing_answer/abcdefgh12345678_portrait.pdf"
        )
        context = {**self._context(), "association_id": self.event.association_id}

        for status in (QuestionStatus.DISABLED, QuestionStatus.LOCKED):
            with self.subTest(status=status):
                question.status = status
                question.save()
                form = CharacterForm({"name": "Original"}, instance=character, context=dict(context))
                assert form.fields[f"que_{question.uuid}"].disabled
                assert form.is_valid(), form.errors
                form.save()
                answer.refresh_from_db()
                assert answer.text == "writing_answer/abcdefgh12345678_portrait.pdf"

    def test_locked_ranking_needs_confirm(self) -> None:
        """The default order of a locked ranking is saved only once confirmed."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        question, hotel, camping = self.question_with_options(
            event=self.event, status=QuestionStatus.LOCKED, typ=RegistrationQuestionType.RANKING
        )
        key = f"que_{question.uuid}"
        answers = RegistrationAnswer.objects.filter(question=question, registration=registration)

        form = RegistrationForm(context=self._context(), instance=registration)
        assert not form.initial[key]
        assert "ranking-confirm" in str(form[key])

        order = f"{hotel.uuid},{camping.uuid}"
        for value, expected in (("", []), ("removed1,removed2", []), (order, [order])):
            data = {"ticket": str(self.standard.uuid), key: value}
            form = RegistrationForm(data=data, context=self._context(), instance=registration)
            assert form.is_valid(), form.errors
            form.save_registration_questions(registration, is_organizer=False)
            assert list(answers.values_list("text", flat=True)) == expected

    def test_locked_likert_over_reduced_scale(self) -> None:
        """An answer over the reduced scale is kept, and does not block the save."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        question, *_options = self.question_with_options(
            event=self.event, status=QuestionStatus.LOCKED, typ=RegistrationQuestionType.LIKERT, max_length=5
        )
        answer = RegistrationAnswer.objects.create(question=question, registration=registration, text="8")

        form = RegistrationForm(
            data={"ticket": str(self.standard.uuid)}, context=self._context(), instance=registration
        )
        assert form.is_valid(), form.errors
        form.save_registration_questions(registration, is_organizer=False)
        answer.refresh_from_db()
        assert answer.text == "8"

    def test_locked_quantity_zero(self) -> None:
        """Zero is an answer: it locks the quantity."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        question, *_options = self.question_with_options(
            event=self.event, status=QuestionStatus.LOCKED, typ=BaseQuestionType.QUANTITY
        )
        RegistrationAnswer.objects.create(question=question, registration=registration, text="0")
        form = RegistrationForm(context=self._context(), instance=registration)
        assert form.fields[f"que_{question.uuid}"].disabled

    def test_locked_quantity_ignores_text_of_previous_type(self) -> None:
        """A text left from a previous type is not shown as zero, which would lock the question once saved."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        question, *_options = self.question_with_options(
            event=self.event, status=QuestionStatus.LOCKED, typ=BaseQuestionType.QUANTITY
        )
        answer = RegistrationAnswer.objects.create(question=question, registration=registration, text="vegetarian")
        field_key = f"que_{question.uuid}"
        form = RegistrationForm(context=self._context(), instance=registration)
        assert not form.fields[field_key].disabled
        assert form.initial.get(field_key) is None

        answer.text = "3"
        answer.save()
        form = RegistrationForm(context=self._context(), instance=registration)
        assert form.fields[field_key].disabled
        assert form.initial[field_key] == 3

    def test_mandatory_question_of_read_only_ticket(self) -> None:
        """The questions of a read only ticket stay mandatory, even if the ticket is not submitted."""
        self.question.status = QuestionStatus.LOCKED
        self.question.save()
        question, *_options = self.question_with_options(event=self.event, status=QuestionStatus.MANDATORY)
        question.tickets.set([self.vip])
        cache.clear()
        key = f"que_{question.uuid}"
        context = {**self._context(), "features": ["reg_que_tickets"]}

        registration = self.create_registration(member=self.member, run=self.run, ticket=self.vip)
        form = RegistrationForm(data={}, context=context, instance=registration)
        form.sel_ticket_map("")
        assert form.fields[key].required

    def test_read_only_ticket_configured_on_new_registration(self) -> None:
        """A new registration shows the ticket as configured by the organizer, even when read only."""
        self.question.status = QuestionStatus.DISABLED
        self.question.name = "Participation type"
        self.question.save()
        form = RegistrationForm(context=self._context())
        assert form.fields["ticket"].label.startswith("Participation type")
        assert form.fields["ticket"].required
        assert not form.fields["ticket"].disabled

    def _character_form(self, character: Character, data: dict, features: set) -> CharacterForm:
        """Bind the player form of the character."""
        context = {**self._context(), "association_id": self.event.association_id, "features": features}
        return CharacterForm({"name": "Original", **data}, instance=character, context=context)

    def _character_question(self, typ: str, **kwargs: object) -> WritingQuestion:
        """Create a character question, next to the name one."""
        WritingQuestion.objects.get_or_create(
            event=self.event,
            applicable=QuestionApplicable.CHARACTER,
            typ=WritingQuestionType.NAME,
            defaults={"name": "Name", "order": 1},
        )
        return WritingQuestion.objects.create(
            event=self.event, applicable=QuestionApplicable.CHARACTER, typ=typ, **{"name": typ, "order": 2, **kwargs}
        )

    def test_locked_multiple_choice_not_offered(self) -> None:
        """A chosen option that is no longer offered is not lost when the character is saved."""
        question = self._character_question(BaseQuestionType.MULTIPLE, status=QuestionStatus.LOCKED)
        option = WritingOption.objects.create(event=self.event, question=question, name="Noble", order=1)
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        WritingChoice.objects.create(question=question, option=option, element_id=character.id)
        option.tickets.set([self.vip])
        cache.clear()

        context = {
            **self._context(),
            "association_id": self.event.association_id,
            "features": {"character", "wri_que_tickets"},
            "registration": registration,
        }
        form = CharacterForm({"name": "Original"}, instance=character, context=context)
        assert form.fields[f"que_{question.uuid}"].disabled
        assert form.initial[f"que_{question.uuid}"] == [str(option.uuid)]
        assert "Noble" in str(form[f"que_{question.uuid}"])
        assert form.is_valid(), form.errors
        form.save()
        assert WritingChoice.objects.filter(question=question, element_id=character.id).exists()

    def test_locked_answer_keeps_its_requirement(self) -> None:
        """The option required by a read only answer cannot be deselected, unless it was already missing."""
        origin = self._character_question(BaseQuestionType.SINGLE, name="Origin")
        bunker = WritingOption.objects.create(event=self.event, question=origin, name="Bunker", order=1)
        other = WritingOption.objects.create(event=self.event, question=origin, name="Other", order=2)
        third = WritingOption.objects.create(event=self.event, question=origin, name="Third", order=3)
        question = self._character_question(BaseQuestionType.TEXT, status=QuestionStatus.LOCKED, order=3)
        question.requirements.set([bunker])
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        choice = WritingChoice.objects.create(question=origin, option=bunker, element_id=character.id)
        answer = WritingAnswer.objects.create(question=question, element_id=character.id, text="secret")

        key = f"que_{origin.uuid}"
        for status in (QuestionStatus.LOCKED, QuestionStatus.DISABLED):
            for saved, submitted, errors in (
                (bunker, bunker, set()),
                (bunker, other, {key}),
                (bunker, None, {key}),
                (other, third, set()),
            ):
                with self.subTest(status=status, saved=saved, submitted=submitted):
                    question.status = status
                    question.save()
                    choice.option = saved
                    choice.save()
                    cache.clear()
                    data = {key: str(submitted.uuid) if submitted else ""}
                    form = self._character_form(character, data, {"character", "wri_que_requirements"})
                    assert form.question_dependencies
                    form.is_valid()
                    assert set(form.errors) == errors
                    if errors:
                        continue
                    form.save()
                    choice.refresh_from_db()
                    assert choice.option_id == submitted.id
                    answer.refresh_from_db()
                    assert answer.text == "secret"

    def test_locked_factions_with_staff_faction(self) -> None:
        """A faction assigned by the staff neither locks the question nor blocks the save, and is kept."""
        self._character_question(WritingQuestionType.FACTIONS, status=QuestionStatus.LOCKED)
        staff = Faction.objects.create(event=self.event, name="Staff only", number=1, selectable=False)
        chosen = Faction.objects.create(event=self.event, name="Chosen", number=2, selectable=True)
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        character.factions_list.add(staff)

        form = self._character_form(character, {}, {"character", "faction"})
        assert not form.fields["factions_list"].disabled

        character.factions_list.add(chosen)
        form = self._character_form(character, {}, {"character", "faction"})
        assert form.fields["factions_list"].disabled
        assert form.is_valid(), form.errors
        form.save()
        assert set(character.factions_list.all()) == {staff, chosen}

    def test_locked_single_choice_not_offered(self) -> None:
        """A chosen option restricted to other tickets is still shown in the read only field."""
        question = self._character_question(BaseQuestionType.SINGLE, status=QuestionStatus.LOCKED)
        option = WritingOption.objects.create(event=self.event, question=question, name="Noble", order=1)
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        WritingChoice.objects.create(question=question, option=option, element_id=character.id)
        option.tickets.set([self.vip])
        cache.clear()

        context = {
            **self._context(),
            "association_id": self.event.association_id,
            "features": {"character", "wri_que_tickets"},
            "registration": registration,
        }
        form = CharacterForm({"name": "Original"}, instance=character, context=context)
        key = f"que_{question.uuid}"
        assert form.initial[key] == str(option.uuid)
        assert "Noble" in str(form[key])
        assert form.is_valid(), form.errors

    def test_locked_option_with_unmet_prerequisite(self) -> None:
        """A prerequisite added to a locked option does not block the save, one of an editable option does."""
        origin = self._character_question(BaseQuestionType.SINGLE, name="Origin")
        bunker = WritingOption.objects.create(event=self.event, question=origin, name="Bunker", order=1)
        other = WritingOption.objects.create(event=self.event, question=origin, name="Other", order=2)
        question = self._character_question(BaseQuestionType.SINGLE, name="Skill", order=3)
        skill = WritingOption.objects.create(event=self.event, question=question, name="Medic", order=1)
        skill.requirements.set([bunker])
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        WritingChoice.objects.create(question=question, option=skill, element_id=character.id)
        data = {f"que_{origin.uuid}": str(other.uuid), f"que_{question.uuid}": str(skill.uuid)}

        for status, valid in ((QuestionStatus.OPTIONAL, False), (QuestionStatus.LOCKED, True)):
            with self.subTest(status=status):
                question.status = status
                question.save()
                cache.clear()
                form = self._character_form(character, data, {"character", "wri_que_requirements"})
                assert form.dependencies
                assert form.is_valid() is valid, form.errors

    def test_locked_single_choice_not_preselected(self) -> None:
        """An unanswered locked single choice shown as a select has an empty entry, that saves nothing."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        question, *_options = self.question_with_options(
            event=self.event, status=QuestionStatus.LOCKED, applicable=RegistrationQuestionApplicable.DEBRIEF
        )
        key = f"que_{question.uuid}"
        form = DebriefForm({key: ""}, context=self._context(), instance=registration)
        assert not form._use_inline_widgets_v20
        assert next(iter(form.fields[key].choices))[0] == ""
        assert form.is_valid(), form.errors
        form.save()
        assert not RegistrationChoice.objects.filter(question=question, registration=registration).exists()

    def test_locked_ranking_shows_saved_order(self) -> None:
        """An option added after the ranking was saved is not shown as ranked."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        question, hotel, camping = self.question_with_options(
            event=self.event, status=QuestionStatus.LOCKED, typ=RegistrationQuestionType.RANKING
        )
        order = f"{camping.uuid},{hotel.uuid}"
        RegistrationAnswer.objects.create(question=question, registration=registration, text=order)
        RegistrationOption.objects.create(event=self.event, question=question, name="Castle", order=3)
        cache.clear()

        form = RegistrationForm(context=self._context(), instance=registration)
        key = f"que_{question.uuid}"
        assert form.initial[key] == order
        assert "Camping" in str(form[key])
        assert "Castle" not in str(form[key])

    def test_final_ticket_warning(self) -> None:
        """The ticket is marked as final while it can be chosen, also when leaving the waiting list."""
        waiting = self.ticket(event=self.event, name="Waiting", number=3, tier=TicketTier.WAITING)
        registration = self.create_registration(member=self.member, run=self.run, ticket=waiting)
        for status, final in (
            (QuestionStatus.MANDATORY, False),
            (QuestionStatus.DISABLED, True),
            (QuestionStatus.LOCKED, True),
        ):
            self.question.status = status
            self.question.save()
            cache.clear()
            for instance in (None, registration):
                with self.subTest(status=status, waiting=bool(instance)):
                    context = {**self._context(), "run_status": {"primary": True}}
                    form = RegistrationForm(context=context, instance=instance)
                    assert not form.fields["ticket"].disabled
                    assert form.has_final_choices is final
                    assert ("Final choice" in form.fields["ticket"].help_text) is final

        # Nothing is final while only the waiting ticket is available
        for instance in (None, registration):
            with self.subTest(only_waiting=True, waiting=bool(instance)):
                context = {**self._context(), "run_status": {"waiting": True}}
                form = RegistrationForm(context=context, instance=instance)
                assert [value for value, _label in form.fields["ticket"].choices] == [str(waiting.uuid)]
                assert not form.has_final_choices

    def test_gift_keeps_ticket_not_giftable(self) -> None:
        """A gift keeps its ticket when it is no longer giftable, whatever the other giftable ones."""
        self.question.status = QuestionStatus.LOCKED
        self.question.giftable = True
        self.question.save()
        self.vip.giftable = True
        self.vip.save()
        cache.clear()
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)

        data = {"ticket": str(self.vip.uuid)}
        form = RegistrationGiftForm(data=data, context=self._context(), instance=registration)
        assert form.initial["ticket"] == str(self.standard.uuid)
        assert form.is_valid(), form.errors
        assert form.cleaned_data["ticket"] == self.standard

    def test_locked_question_ignores_answer_of_previous_type(self) -> None:
        """An answer left from a previous type of the question does not lock it."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        for typ in (
            BaseQuestionType.SINGLE,
            BaseQuestionType.MULTIPLE,
            BaseQuestionType.QUANTITY,
            RegistrationQuestionType.LIKERT,
            RegistrationQuestionType.RANKING,
        ):
            with self.subTest(typ=typ):
                question, *_options = self.question_with_options(
                    event=self.event, status=QuestionStatus.LOCKED, typ=typ
                )
                RegistrationAnswer.objects.create(question=question, registration=registration, text="old text")
                cache.clear()
                form = RegistrationForm(context=self._context(), instance=registration)
                assert not form.fields[f"que_{question.uuid}"].disabled

    def test_read_only_choice_exposes_options(self) -> None:
        """The page knows the options of a read only choice, to check the requirements pointing to them."""
        origin = self._character_question(BaseQuestionType.SINGLE, name="Origin", status=QuestionStatus.LOCKED)
        bunker = WritingOption.objects.create(event=self.event, question=origin, name="Bunker", order=1)
        other = WritingOption.objects.create(event=self.event, question=origin, name="Other", order=2)
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        WritingChoice.objects.create(question=origin, option=other, element_id=character.id)
        cache.clear()

        form = self._character_form(character, {}, {"character", "wri_que_requirements"})
        html = str(form[f"que_{origin.uuid}"])
        assert f'data-options="{bunker.uuid},{other.uuid}"' in html
        assert f'data-selected="{other.uuid}"' in html

    def test_locked_file_needs_an_uploaded_file(self) -> None:
        """Only an uploaded file locks a file question, not a text left from its previous type."""
        question = self._character_question(WritingQuestionType.FILE, status=QuestionStatus.LOCKED)
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        answer = WritingAnswer.objects.create(question=question, element_id=character.id, text="none")
        key = f"que_{question.uuid}"
        for text, is_locked in (
            ("none", False),
            ("writing_answer/none", False),
            ("writing_answer/abcdefgh12345678_portrait.pdf", True),
            ("org/writing_answer/abcdefgh12345678_portrait.pdf", True),
        ):
            with self.subTest(text=text):
                answer.text = text
                answer.save()
                cache.clear()
                form = self._character_form(character, {}, {"character"})
                assert form.fields[key].disabled is is_locked
                assert ("<a href" in form.fields[key].help_text) is is_locked

    def test_locked_rich_text_needs_a_visible_content(self) -> None:
        """A rich text without any visible content does not lock its question."""
        question = self._character_question(BaseQuestionType.EDITOR, status=QuestionStatus.LOCKED)
        sheet = self._character_question(WritingQuestionType.SHEET, status=QuestionStatus.LOCKED, order=3)
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        answer = WritingAnswer.objects.create(question=question, element_id=character.id, text="-")
        for text, is_locked in (
            ("<p>&nbsp;</p>", False),
            ("<p> </p>\n<p><br></p>", False),
            ("<p>Story</p>", True),
            ('<p><img src="/media/map.png"></p>', True),
        ):
            with self.subTest(text=text):
                answer.text = text
                answer.save()
                character.text = text
                character.save()
                cache.clear()
                form = self._character_form(character, {}, {"character"})
                assert form.fields[f"que_{question.uuid}"].disabled is is_locked
                assert form.fields[sheet.typ].disabled is is_locked

    def test_locked_text_ignores_file_or_ranking(self) -> None:
        """A file or a ranking left from a previous type neither locks nor fills a text question, and is kept."""
        registration = self.create_registration(member=self.member, run=self.run, ticket=self.standard)
        for typ in (BaseQuestionType.TEXT, BaseQuestionType.PARAGRAPH, BaseQuestionType.EDITOR):
            question, hotel, camping = self.question_with_options(
                event=self.event, status=QuestionStatus.LOCKED, typ=typ
            )
            answer = RegistrationAnswer.objects.create(question=question, registration=registration, text="-")
            key = f"que_{question.uuid}"
            for text, is_locked in (
                (f"{hotel.uuid},{camping.uuid}", False),
                (f"{hotel.uuid},removed1", False),
                ("writing_answer/abcdefgh12345678_portrait.pdf", False),
                ("independence", True),
                ("one,two", True),
            ):
                with self.subTest(typ=typ, text=text):
                    answer.text = text
                    answer.save()
                    cache.clear()
                    data = {"ticket": str(self.standard.uuid), key: ""}
                    form = RegistrationForm(data=data, context=self._context(), instance=registration)
                    assert form.fields[key].disabled is is_locked
                    assert (key in form.initial) is is_locked
                    assert form.is_valid(), form.errors
                    form.save_registration_questions(registration, is_organizer=False)
                    answer.refresh_from_db()
                    assert answer.text == text

    def test_locked_option_keeps_its_prerequisite(self) -> None:
        """The prerequisite of a locked option cannot be removed once met."""
        origin = self._character_question(BaseQuestionType.SINGLE, name="Origin")
        bunker = WritingOption.objects.create(event=self.event, question=origin, name="Bunker", order=1)
        other = WritingOption.objects.create(event=self.event, question=origin, name="Other", order=2)
        question = self._character_question(
            BaseQuestionType.SINGLE, name="Skill", order=3, status=QuestionStatus.LOCKED
        )
        skill = WritingOption.objects.create(event=self.event, question=question, name="Medic", order=1)
        skill.requirements.set([bunker])
        character = Character.objects.create(event=self.event, player=self.member, name="Original")
        WritingChoice.objects.create(question=origin, option=bunker, element_id=character.id)
        WritingChoice.objects.create(question=question, option=skill, element_id=character.id)
        cache.clear()

        key = f"que_{origin.uuid}"
        for value, errors in ((str(bunker.uuid), set()), (str(other.uuid), {key}), ("", {key})):
            with self.subTest(value=value):
                form = self._character_form(character, {key: value}, {"character", "wri_que_requirements"})
                assert form.fields[f"que_{question.uuid}"].disabled
                form.is_valid()
                assert set(form.errors) == errors

    def test_locked_answer_requiring_an_option_already_lost(self) -> None:
        """The player is not blocked by a prerequisite lost before the edit, when the organizer changed the form."""
        faith = self._character_question(BaseQuestionType.SINGLE, name="Faith", status=QuestionStatus.LOCKED)
        old = WritingOption.objects.create(event=self.event, question=faith, name="Old", order=1)
        new = WritingOption.objects.create(event=self.event, question=faith, name="New", order=2)
        role = self._character_question(BaseQuestionType.SINGLE, name="Role", order=3)
        priest = WritingOption.objects.create(event=self.event, question=role, name="Priest", order=1)
        rite = self._character_question(BaseQuestionType.SINGLE, name="Rite", order=4, status=QuestionStatus.LOCKED)
        blessing = WritingOption.objects.create(event=self.event, question=rite, name="Blessing", order=1)
        role_key = f"que_{role.uuid}"
        features = {"character", "wri_que_requirements"}

        # Both the role question and its option can get the new requirement, and both the rite ones can need the role
        for gated in (role, priest):
            for dependent in (rite, blessing):
                with self.subTest(gated=gated, dependent=dependent):
                    character = Character.objects.create(event=self.event, player=self.member, name="Original")
                    for question, option in ((faith, old), (role, priest), (rite, blessing)):
                        WritingChoice.objects.create(question=question, option=option, element_id=character.id)
                    dependent.requirements.set([priest])
                    cache.clear()
                    form = self._character_form(character, {role_key: ""}, features)
                    form.is_valid()
                    assert set(form.errors) == {role_key}

                    gated.requirements.set([new])
                    cache.clear()
                    form = self._character_form(character, {role_key: ""}, features)
                    assert form.is_valid(), form.errors
                    form.save()
                    chosen = WritingChoice.objects.filter(element_id=character.id)
                    assert set(chosen.values_list("option_id", flat=True)) >= {old.id, blessing.id}

                    gated.requirements.clear()
                    dependent.requirements.clear()
