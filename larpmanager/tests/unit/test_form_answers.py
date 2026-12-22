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
"""Tests for the display values of form answers, in the module and in every screen showing them."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import RequestFactory

from larpmanager.cache.feature import get_event_features
from larpmanager.cache.fields import clear_event_fields_cache
from larpmanager.cache.question import clear_registration_questions_cache, clear_writing_questions_cache
from larpmanager.mail.templates import get_registration_options
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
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
from larpmanager.models.member import Membership, MembershipStatus
from larpmanager.models.writing import Character, Faction, Guild, GuildMembership, GuildMembershipStatus
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.exceptions import ReturnNowError
from larpmanager.utils.edit.backend import _version_applicable
from larpmanager.utils.io.download.writing import _get_applicable_row, _prepare_export
from larpmanager.utils.io.upload.registration import registrations_load
from larpmanager.utils.io.upload.writing import _assign_choice_answer, _get_questions, _writing_load_field
from larpmanager.utils.services.answers import (
    AnswerKind,
    get_answer_kind,
    get_question_types,
    load_registration_answers,
    load_writing_answers,
)
from larpmanager.utils.services.bulk import Operations, handle_bulk_registrations
from larpmanager.utils.services.character import get_character_sheet_factions, get_character_sheet_guilds
from larpmanager.utils.services.writing import writing_popup
from larpmanager.views.orga import (
    character as character_views,
    checkin as checkin_views,
    form as form_views,
    registration as registration_views,
)

FILE_PATH = "answers/abcdefghijklmnop_map.pdf"


class TestAnswerKinds(BaseTestCase):
    """Test the mapping of question types to the way their answers are stored"""

    def test_every_type_is_mapped(self) -> None:
        """A new question type must declare how its answers are stored"""
        for typ in [*RegistrationQuestionType.values, *WritingQuestionType.values]:
            with self.subTest(typ=typ):
                assert get_answer_kind(typ) in AnswerKind

    def test_unknown_type_fails(self) -> None:
        """An unknown question type raises instead of showing a blank answer"""
        with pytest.raises(ValueError, match="unheard"):
            get_answer_kind("unheard")
        with pytest.raises(ValueError, match="unheard"):
            load_registration_answers(1, [{"id": 1, "typ": "unheard", "options": []}], registration_id=1)


class TestFormAnswers(BaseTestCase):
    """Test the answers of each question type, in the module and in the screens"""

    def setUp(self) -> None:
        """Create a registration, and the factions to rank"""
        super().setUp()
        self.registration = self.get_registration()
        self.run_instance = self.registration.run
        self.event = self.run_instance.event
        self.wolves = Faction.objects.create(event=self.event, name="Wolves", number=901, order=1)
        self.ravens = Faction.objects.create(event=self.event, name="Ravens", number=902, order=2)

    def answer_all(self, applicable: str = RegistrationQuestionApplicable.REGISTRATION) -> dict[str, Any]:
        """Create a question for each type with a stored answer, with its answer, and return them by name"""
        questions = {}
        answers = {
            BaseQuestionType.TEXT: "Hello",
            BaseQuestionType.PARAGRAPH: "Long text",
            BaseQuestionType.EDITOR: "<p>Rich</p>",
            BaseQuestionType.QUANTITY: "3",
            RegistrationQuestionType.LIKERT: "4",
            RegistrationQuestionType.FACTION_PREFERENCE: f"{self.ravens.uuid},{self.wolves.uuid}",
        }
        for order, (typ, text) in enumerate(answers.items(), start=10):
            question = self.question(
                event=self.event, name=typ.name, typ=typ, order=order, applicable=applicable, status="o"
            )
            RegistrationAnswer.objects.create(question=question, registration=self.registration, text=text)
            questions[typ.name] = question

        for order, typ in enumerate(
            [BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE, RegistrationQuestionType.RANKING], start=20
        ):
            question = self.question(
                event=self.event, name=typ.name, typ=typ, order=order, applicable=applicable, status="o"
            )
            first, second = (
                RegistrationOption.objects.create(event=self.event, question=question, name=name, order=position)
                for position, name in enumerate(["Alpha", "Beta"], start=1)
            )
            if typ == RegistrationQuestionType.RANKING:
                RegistrationAnswer.objects.create(
                    question=question, registration=self.registration, text=f"{second.uuid},gone,{first.uuid}"
                )
            else:
                chosen = [first] if typ == BaseQuestionType.SINGLE else [first, second]
                for option in chosen:
                    RegistrationChoice.objects.create(question=question, registration=self.registration, option=option)
            questions[typ.name] = question

        clear_registration_questions_cache(self.event.id)
        return questions

    def view_context(self) -> dict:
        """Return the context of an organizer view on the run"""
        return {
            "event": self.event,
            "run": self.run_instance,
            "features": get_event_features(self.event.id),
            "all_runs": {self.run_instance.id: {1: 1}},
            "member": self.registration.member,
            "association_id": self.event.association_id,
        }

    def call_view(self, module: Any, view: Any, *args: Any, data: dict | None = None) -> tuple[HttpResponse, dict]:
        """Call a view bypassing permissions, and return its response with the rendered context"""
        request = RequestFactory().post("/", data or {})
        request.user = SimpleNamespace(is_authenticated=True)
        context = self.view_context()
        with (
            patch.object(module, "check_event_context", return_value=context),
            patch.object(module, "render", return_value=HttpResponse()),
        ):
            return view(request, "test", *args), context

    expected = {  # noqa: RUF012  # constant of the test case
        "TEXT": "Hello",
        "PARAGRAPH": "Long text",
        "EDITOR": "<p>Rich</p>",
        "QUANTITY": "3",
        "LIKERT": "4",
        "FACTION_PREFERENCE": "Ravens, Wolves",
        "SINGLE": "Alpha",
        "MULTIPLE": "Alpha, Beta",
        "RANKING": "Beta, Alpha",
    }

    def test_registration_values(self) -> None:
        """Every type resolves to its display value, from questions as instances or cached dicts"""
        questions = self.answer_all()
        for variant in (list(questions.values()), [question.as_dict() for question in questions.values()]):
            answers = load_registration_answers(self.event.id, variant, registration=self.registration)
            for name, question in questions.items():
                with self.subTest(name=name, variant=type(variant[0])):
                    assert answers.has_answer(question.id, self.registration.id)
                    assert answers.get_value(question.id, self.registration.id) == self.expected[name]
                    assert not answers.has_answer(question.id, 0)
                    assert answers.get_value(question.id, 0) == ""

    def test_all_stored_types_are_covered(self) -> None:
        """The values above cover every registration type stored as answer"""
        stored = set(RegistrationQuestionType.values) - get_question_types(AnswerKind.EXTERNAL)
        assert {RegistrationQuestionType[name].value for name in self.expected} == stored

    def test_writing_values(self) -> None:
        """Texts, files and choices of writing elements resolve to their display value"""
        cases = {
            WritingQuestionType.COMPUTED: ("12", "12"),
            WritingQuestionType.CONCEPT: ("Spy", "Spy"),
            WritingQuestionType.FILE: (FILE_PATH, "map.pdf"),
        }
        for typ, (text, value) in cases.items():
            with self.subTest(typ=typ):
                question = WritingQuestion.objects.create(event=self.event, name=typ.name, typ=typ)
                WritingAnswer.objects.create(question=question, element_id=55, text=text)
                answers = load_writing_answers(self.event.id, [question], [55])
                assert answers.get_value(question.id, 55) == value

    def test_export(self) -> None:
        """The export has the value of every type"""
        self.answer_all()
        context = self.view_context()
        _prepare_export(context, "registration", [self.registration])
        values, headers = _get_applicable_row(context, self.registration, "registration")
        row = dict(zip(headers, values, strict=True))
        assert {name: row[name] for name in self.expected} == self.expected

    def test_mail(self) -> None:
        """The mail lists the value of every type, with choices separated only by a comma"""
        self.answer_all()
        options = dict(get_registration_options(self.registration))
        expected = {**self.expected, "MULTIPLE": "Alpha,Beta"}
        assert {name: options.get(name) for name in expected} == expected

    def test_checkin(self) -> None:
        """The check-in details have the value of every type, and leave out blank answers"""
        self.answer_all()
        self.question(event=self.event, name="Blank", typ=BaseQuestionType.TEXT)
        details = checkin_views._registration_details(self.view_context(), [self.registration])
        addons = {addon["name"]: addon["value"] for addon in details[self.registration.id]["addons"]}
        assert addons == self.expected

    def test_registrations_list(self) -> None:
        """The registrations list loads the value of every type, with choices as list"""
        questions = self.answer_all()
        expected = {
            **self.expected,
            "EDITOR": "Rich",
            "SINGLE": ["Alpha"],
            "MULTIPLE": ["Alpha", "Beta"],
        }
        for name, question in questions.items():
            with self.subTest(name=name):
                response, _context = self.call_view(
                    registration_views,
                    registration_views.orga_registration_form_list,
                    data={"q_uuid": str(question.uuid)},
                )
                content = json.loads(response.content)
                assert content["res"] == {str(self.registration.uuid): expected[name]}
                assert content["popup"] == []

    def test_registrations_list_long_text(self) -> None:
        """Long texts are cut, and marked to be opened in a popup"""
        question = self.question(event=self.event, name="Long", typ=BaseQuestionType.TEXT)
        RegistrationAnswer.objects.create(question=question, registration=self.registration, text="x" * 150)
        clear_registration_questions_cache(self.event.id)
        response, _context = self.call_view(
            registration_views, registration_views.orga_registration_form_list, data={"q_uuid": str(question.uuid)}
        )
        content = json.loads(response.content)
        assert content["res"] == {str(self.registration.uuid): "x" * 100}
        assert content["popup"] == [str(self.registration.uuid)]

    def test_registrations_list_hides_markup(self) -> None:
        """Tags of paragraph and editor answers are neither shown nor counted, and typed symbols are kept"""
        cases = (
            (BaseQuestionType.PARAGRAPH, "<p>Peanut allergy</p>", "Peanut allergy", False),
            (BaseQuestionType.PARAGRAPH, "<p>One</p><p>a < b</p>", "One\na &lt; b", False),
            (BaseQuestionType.PARAGRAPH, f"<p>{'x' * 95}</p>", "x" * 95, False),
            (BaseQuestionType.EDITOR, "<p>Fish &amp; <b>chips</b></p>", "Fish &amp; chips", False),
            (BaseQuestionType.EDITOR, "<p>&lt;img src=x&gt;</p>", "&lt;img src=x&gt;", False),
            (BaseQuestionType.EDITOR, f"<p><b>{'x' * 150}</b></p>", "x" * 100, True),
        )
        key = str(self.registration.uuid)
        for order, (typ, text, expected, truncated) in enumerate(cases, start=40):
            with self.subTest(typ=typ, text=text):
                question = self.question(event=self.event, name=f"Markup {order}", typ=typ, order=order)
                RegistrationAnswer.objects.create(question=question, registration=self.registration, text=text)
                clear_registration_questions_cache(self.event.id)
                response, _context = self.call_view(
                    registration_views,
                    registration_views.orga_registration_form_list,
                    data={"q_uuid": str(question.uuid)},
                )
                content = json.loads(response.content)
                assert content["res"] == {key: expected}
                assert content["popup"] == ([key] if truncated else [])

    def popup(self, question: Any, context: dict) -> dict:
        """Return the content of the answer popup of the registrations list"""
        request = RequestFactory().post("/", {"idx": str(self.registration.uuid), "tp": str(question.uuid)})
        return json.loads(registration_views.registrations_popup(request, context).content)

    def test_registrations_list_escapes_markup(self) -> None:
        """Markup in answers and option names never reaches the page as HTML"""
        attack = "<img src=x onerror=alert(1)>"
        text = self.question(event=self.event, name="Text", typ=BaseQuestionType.TEXT)
        editor = self.question(event=self.event, name="Editor", typ=BaseQuestionType.EDITOR)
        for question in (text, editor):
            RegistrationAnswer.objects.create(
                question=question, registration=self.registration, text=f"<b>Hi</b>{attack}"
            )
        choice = self.question(event=self.event, name="Choice", typ=BaseQuestionType.SINGLE)
        option = RegistrationOption.objects.create(event=self.event, question=choice, name=attack, order=1)
        RegistrationChoice.objects.create(question=choice, registration=self.registration, option=option)
        clear_registration_questions_cache(self.event.id)

        for question in (text, choice):
            response, _context = self.call_view(
                registration_views, registration_views.orga_registration_form_list, data={"q_uuid": str(question.uuid)}
            )
            value = json.loads(response.content)["res"][str(self.registration.uuid)]
            assert "&lt;img" in "".join(value)
            assert "<" not in "".join(value)

        assert "&lt;img" in self.popup(text, self.view_context())["v"]
        editor_html = self.popup(editor, self.view_context())["v"]
        assert "<b>Hi</b>" in editor_html
        assert "onerror" not in editor_html

    def test_character_list_escapes_markup(self) -> None:
        """Markup in character answers and option names never reaches the page as HTML"""
        attack = "<img src=x onerror=alert(1)>"
        character = self.character(event=self.event, number=952, name=f"Cleo {attack}")
        text = WritingQuestion.objects.create(event=self.event, name="Text", typ=BaseQuestionType.TEXT)
        WritingAnswer.objects.create(question=text, element_id=character.id, text=attack + "x" * 100)
        choice = WritingQuestion.objects.create(event=self.event, name="Choice", typ=BaseQuestionType.SINGLE)
        option = WritingOption.objects.create(event=self.event, question=choice, name=attack)
        WritingChoice.objects.create(question=choice, option=option, element_id=character.id)
        clear_writing_questions_cache(self.event.id)

        for question in (text, choice):
            with patch.object(character_views, "check_writing_form_type"):
                response, _context = self.call_view(
                    character_views,
                    character_views.orga_writing_form_list,
                    "character",
                    data={"q_uuid": str(question.uuid)},
                )
            content = json.loads(response.content)
            value = "".join(content["res"][str(character.uuid)])
            assert "&lt;img" in value
            assert "<" not in value
            assert content["popup"] == ([str(character.uuid)] if question == text else [])

        request = RequestFactory().post("/", {"idx": str(character.uuid), "tp": str(text.uuid)})
        html = json.loads(writing_popup(request, self.view_context(), Character).content)["v"]
        assert "&lt;img" in html
        assert "<img" not in html

        context = {**self.view_context(), "chars": {952: {"name": character.name, "number": 952}}}
        groups = character_views._process_character_choices(context, self.event, {character.id: 952}, choice)
        assert "<" not in groups[option.id]["characters"][0]

    def test_uploaded_character_answers(self) -> None:
        """Uploaded plain texts are stored without markup, and tags stored by older uploads are not shown"""
        character = self.character(event=self.event, number=953, name="Dana")
        job = WritingQuestion.objects.create(event=self.event, name="Job", typ=BaseQuestionType.TEXT)
        story = WritingQuestion.objects.create(event=self.event, name="Story", typ=BaseQuestionType.PARAGRAPH)
        amount = WritingQuestion.objects.create(event=self.event, name="Amount", typ=BaseQuestionType.QUANTITY)
        clear_writing_questions_cache(self.event.id)
        questions = _get_questions([question.as_dict() for question in (job, story, amount)])
        context = {**self.view_context(), "fields": {"job": job.typ, "story": story.typ, "amount": amount.typ}}
        logs = []
        for field, value in (("job", "Smith"), ("story", "One\nTwo"), ("amount", "3")):
            _writing_load_field(context, character, field, value, questions, logs)
        assert logs == []
        stored = dict(WritingAnswer.objects.filter(element_id=character.id).values_list("question__name", "text"))
        assert stored == {"Job": "Smith", "Story": "<p>One</p><p>Two</p>", "Amount": "3"}

        WritingAnswer.objects.filter(element_id=character.id, question=job).update(text="<p>Smith</p>")
        with patch.object(character_views, "check_writing_form_type"):
            response, _context = self.call_view(
                character_views, character_views.orga_writing_form_list, "character", data={"q_uuid": str(job.uuid)}
            )
        assert json.loads(response.content)["res"] == {str(character.uuid): "Smith"}
        request = RequestFactory().post("/", {"idx": str(character.uuid), "tp": str(job.uuid)})
        html = json.loads(writing_popup(request, self.view_context(), Character).content)["v"]
        assert html.endswith("</h2>Smith")

    def test_restricted_question_changes(self) -> None:
        """Uploads and bulk operations change a restricted question only for who may see it"""
        text = self.question(event=self.event, name="Medical", typ=BaseQuestionType.TEXT)
        choice = self.question(event=self.event, name="Diet", typ=BaseQuestionType.SINGLE)
        option = RegistrationOption.objects.create(event=self.event, question=choice, name="Vegan", order=1)
        allowed = self.create_member(self.create_user(username="allowed", email="allowed@test.it"))
        for question in (text, choice):
            question.allowed.add(allowed)
        clear_registration_questions_cache(self.event.id)
        member = self.registration.member
        Membership.objects.update_or_create(
            member=member, association_id=self.event.association_id, defaults={"status": MembershipStatus.JOINED}
        )

        staff = {self.run_instance.id: {2: 1}}
        for name, overrides, permitted in (
            ("staff", {"all_runs": staff}, False),
            ("allowed", {"all_runs": staff, "member": allowed}, True),
            ("organizer", {}, True),
        ):
            with self.subTest(name=name):
                RegistrationChoice.objects.filter(question=choice).delete()
                RegistrationAnswer.objects.filter(question=text).delete()
                RegistrationAnswer.objects.create(question=text, registration=self.registration, text="Allergy")
                context = {**self.view_context(), "typ": "registration", **overrides}
                context["features"] = {**context["features"], "reg_que_allowed": 1}

                upload = SimpleUploadedFile("reg.csv", f"email,Medical\n{member.user.email},Healthy\n".encode())
                logs = registrations_load(context, SimpleNamespace(cleaned_data={"first": upload}))
                assert ("WARN - columns ignored: medical" in logs) is not permitted
                answer = RegistrationAnswer.objects.get(question=text, registration=self.registration)
                assert (answer.text != "Allergy") is permitted

                operation = f"{int(Operations.SET_REG_QUESTION)}_{choice.uuid}"
                request = RequestFactory().get("/")
                handle_bulk_registrations(request, context)
                assert (operation in [op["idx"] for op in context["bulk"]]) is permitted
                data = {"operation": operation, "target": str(option.uuid), "uuids[]": [str(self.registration.uuid)]}
                with pytest.raises(ReturnNowError):
                    handle_bulk_registrations(RequestFactory().post("/", data), context)
                assert RegistrationChoice.objects.filter(question=choice).exists() is permitted

    def test_restricted_question_reserved_columns(self) -> None:
        """Restricted questions named as the structural columns do not affect the registration upload"""
        allowed = self.create_member(self.create_user(username="allowed", email="allowed@test.it"))
        questions = []
        for name in ("Email", "Characters"):
            question = self.question(event=self.event, name=name, typ=BaseQuestionType.TEXT, status="o")
            question.allowed.add(allowed)
            questions.append(question)
        clear_registration_questions_cache(self.event.id)

        member = self.registration.member
        Membership.objects.update_or_create(
            member=member, association_id=self.event.association_id, defaults={"status": MembershipStatus.ACCEPTED}
        )
        character = Character.objects.create(event=self.event, name="Uploaded Hero", number=950)
        context = {**self.view_context(), "typ": "registration", "all_runs": {self.run_instance.id: {2: 1}}}
        context["features"] = {**context["features"], "reg_que_allowed": 1}

        content = f"email,characters\n{member.user.email},{character.name}\n".encode()
        upload = SimpleUploadedFile("reg.csv", content)
        logs = registrations_load(context, SimpleNamespace(cleaned_data={"first": upload}))

        assert not [log for log in logs if log.startswith(("ERR", "KO", "WARN"))], logs
        assert self.registration.characters.filter(pk=character.pk).exists()
        assert not RegistrationAnswer.objects.filter(question__in=questions).exists()

    def test_email_table_escapes_markup(self) -> None:
        """Markup in member and option names never reaches the email table as HTML"""
        attack = "<img src=x onerror=alert(1)>"
        choice = self.question(event=self.event, name="Choice", typ=BaseQuestionType.SINGLE)
        option = RegistrationOption.objects.create(event=self.event, question=choice, name=attack, order=1)
        RegistrationChoice.objects.create(question=choice, registration=self.registration, option=option)
        member = self.registration.member
        member.nickname = attack
        member.save()
        response, _context = self.call_view(
            registration_views, registration_views.orga_registration_form_email, data={"q_uuid": str(choice.uuid)}
        )
        content = json.loads(response.content)
        assert list(content) == ["&lt;img src=x onerror=alert(1)&gt;"]
        assert "<" not in "".join(next(iter(content.values()))["names"])

    def test_restricted_answer_pages(self) -> None:
        """Signup requests, matchmaker and debrief leave out the restricted questions"""
        allowed = self.create_member(self.create_user(username="allowed", email="allowed@test.it"))
        pages = (
            (RegistrationQuestionApplicable.REQUEST, registration_views, "orga_registration_requests"),
            (RegistrationQuestionApplicable.MATCHMAKER, form_views, "orga_matchmaker_answers"),
            (RegistrationQuestionApplicable.DEBRIEF, form_views, "orga_debrief_answers"),
        )
        features = {**get_event_features(self.event.id), "reg_que_allowed": 1}
        staff = {self.run_instance.id: {2: 1}}
        for applicable, module, view_name in pages:
            for name, restricted in (("Open", False), ("Medical", True)):
                question = self.question(event=self.event, name=name, typ=BaseQuestionType.TEXT, applicable=applicable)
                if restricted:
                    question.allowed.add(allowed)
            for overrides, expected in (
                ({"all_runs": staff}, {"Open"}),
                ({"all_runs": staff, "member": allowed}, {"Open", "Medical"}),
                ({}, {"Open", "Medical"}),
            ):
                view_context = {**self.view_context(), "features": features, **overrides}
                with (
                    self.subTest(view=view_name, expected=expected),
                    patch.object(self, "view_context", return_value=view_context),
                ):
                    _response, context = self.call_view(module, getattr(module, view_name))
                    assert {question.name for question in context["questions"]} == expected

    def test_restricted_question(self) -> None:
        """Answers to a restricted question are shown only to main organizers and allowed members"""
        question = self.question(event=self.event, name="Medical", typ=BaseQuestionType.TEXT)
        RegistrationAnswer.objects.create(question=question, registration=self.registration, text="Allergy")
        allowed = self.create_member(self.create_user(username="allowed", email="allowed@test.it"))
        question.allowed.add(allowed)
        clear_registration_questions_cache(self.event.id)

        staff = {self.run_instance.id: {2: 1}}
        cases = (
            ("staff", {"all_runs": staff}, False),
            ("allowed", {"all_runs": staff, "member": allowed}, True),
            ("organizer", {}, True),
        )
        for name, overrides, visible in cases:
            with self.subTest(name=name):
                context = {**self.view_context(), **overrides}
                context["features"] = {**context["features"], "reg_que_allowed": 1}

                _prepare_export(context, "registration", [self.registration])
                _values, headers = _get_applicable_row(context, self.registration, "registration")
                assert ("Medical" in headers) is visible

                details = checkin_views._registration_details(context, [self.registration])
                addons = [addon["name"] for addon in details[self.registration.id]["addons"]]
                assert ("Medical" in addons) is visible

                assert self.popup(question, context)["k"] == int(visible)

                _prepare_export(context, "registration", [self.registration], all_questions=True)
                assert "Medical" in [el["name"] for el in context["questions"]]

    def test_restricted_special_questions(self) -> None:
        """The export leaves out the columns of the special questions the member may not see"""
        special_types = [
            RegistrationQuestionType.TICKET,
            RegistrationQuestionType.ADDITIONAL,
            RegistrationQuestionType.PWYW,
            RegistrationQuestionType.QUOTA,
            RegistrationQuestionType.SURCHARGE,
        ]
        RegistrationQuestion.objects.filter(event=self.event, typ__in=special_types).delete()
        allowed = self.create_member(self.create_user(username="allowed", email="allowed@test.it"))
        for typ in special_types:
            self.question(event=self.event, name=f"Special {typ.name}", typ=typ).allowed.add(allowed)
        clear_registration_questions_cache(self.event.id)

        names = {f"Special {typ.name}" for typ in special_types}
        defaults = {"Ticket", "Additional tickets", "PWYW", "Next quota", "Surcharge"}
        staff = {self.run_instance.id: {2: 1}}
        cases = (
            ("staff", {}, False, set()),
            ("allowed", {"member": allowed}, False, names),
            ("backup", {}, True, names),
        )
        for name, overrides, all_questions, expected in cases:
            with self.subTest(name=name):
                context = {**self.view_context(), "all_runs": staff, **overrides}
                extra = ("reg_que_allowed", "pay_what_you_want", "surcharge", "reg_quotas")
                context["features"] = {**context["features"], **dict.fromkeys(extra, 1)}
                _prepare_export(context, "registration", [self.registration], all_questions=all_questions)
                values, headers = _get_applicable_row(context, self.registration, "registration")
                assert len(values) == len(headers)
                assert {str(header) for header in headers} & (names | defaults) == expected

    def test_signup_requests(self) -> None:
        """The signup requests show the value of every type"""
        self.registration.pending = True
        self.registration.save()
        self.answer_all(RegistrationQuestionApplicable.REQUEST)
        _response, context = self.call_view(registration_views, registration_views.orga_registration_requests)
        registration = next(el for el in context["list"] if el.id == self.registration.id)
        cells = {question.name: cell for question, cell in zip(context["questions"], registration.request_cells)}
        assert cells == self.expected

    def test_matchmaker_answers(self) -> None:
        """The matchmaker answers number the ranked items, and feed the charts"""
        self.answer_all(RegistrationQuestionApplicable.MATCHMAKER)
        _response, context = self.call_view(form_views, form_views.orga_matchmaker_answers)
        row = next(row for row in context["rows"] if row["registration"].id == self.registration.id)
        cells = {question.name: cell for question, cell in zip(context["questions"], row["cells"])}
        assert cells == {**self.expected, "FACTION_PREFERENCE": "1. Ravens, 2. Wolves", "RANKING": "1. Beta, 2. Alpha"}

        assert context["likert_charts"][0]["counts"][3] == 1
        charts = {chart["question"].name: chart["items"] for chart in context["ranking_charts"]}
        assert [(item["name"], item["average"]) for item in charts["RANKING"]] == [("Beta", 1.0), ("Alpha", 2.0)]
        assert [item["name"] for item in charts["FACTION_PREFERENCE"]] == ["Ravens", "Wolves"]

    def test_faction_and_guild_sheets(self) -> None:
        """The faction and guild sections of the character sheet show choices, texts and files"""
        character = self.character(event=self.event, number=950, name="Ari")
        self.wolves.characters.add(character)
        guild = Guild.objects.create(event=self.event, name="Smiths", number=901)
        GuildMembership.objects.create(guild=guild, character=character, status=GuildMembershipStatus.ACCEPTED)

        cases = (
            (QuestionApplicable.FACTION, self.wolves, get_character_sheet_factions, "faction"),
            (QuestionApplicable.GUILD, guild, get_character_sheet_guilds, "guild"),
        )
        for applicable, element, collect, name in cases:
            with self.subTest(name=name):
                banner = WritingQuestion.objects.create(
                    event=self.event, name="Banner", typ=BaseQuestionType.SINGLE, applicable=applicable
                )
                option = WritingOption.objects.create(event=self.event, question=banner, name="Crimson")
                WritingChoice.objects.create(question=banner, option=option, element_id=element.id)
                for typ, text in ((BaseQuestionType.TEXT, "To the end"), (WritingQuestionType.FILE, FILE_PATH)):
                    question = WritingQuestion.objects.create(
                        event=self.event, name=typ.name, typ=typ, applicable=applicable
                    )
                    WritingAnswer.objects.create(question=question, element_id=element.id, text=text)
                clear_event_fields_cache(self.event.id)
                clear_writing_questions_cache(self.event.id)

                context = {**self.view_context(), "character": character, "show_all": "1", "screen": True}
                context["features"] = {**context["features"], name: 1}
                collect(context)
                html = render_to_string(f"elements/sheet/{name}s.html", context)
                assert "Crimson" in html
                assert "To the end" in html
                assert ">map.pdf</a>" in html

    def test_version_history(self) -> None:
        """The version history of a character has the value of every stored type"""
        character = self.character(event=self.event, number=951, name="Bea")
        answers = {
            BaseQuestionType.TEXT: ("Hello", "Hello"),
            BaseQuestionType.QUANTITY: ("3", "3"),
            WritingQuestionType.COMPUTED: ("12", "12"),
            WritingQuestionType.CONCEPT: ("Spy", "Spy"),
            WritingQuestionType.FILE: (FILE_PATH, "map.pdf"),
        }
        for typ, (text, _shown) in answers.items():
            question = WritingQuestion.objects.create(event=self.event, name=typ.name, typ=typ)
            WritingAnswer.objects.create(question=question, element_id=character.id, text=text)
        question = WritingQuestion.objects.create(event=self.event, name="MULTIPLE", typ=BaseQuestionType.MULTIPLE)
        for name in ("Alpha", "Beta"):
            option = WritingOption.objects.create(event=self.event, question=question, name=name)
            WritingChoice.objects.create(question=question, option=option, element_id=character.id)
        clear_writing_questions_cache(self.event.id)

        lines = _version_applicable(character, QuestionApplicable.CHARACTER).split("\n")
        for typ, (_stored, value) in answers.items():
            assert f"{typ.name}: {value}" in lines
        assert "MULTIPLE: Alpha, Beta" in lines

    def test_read_only_upload(self) -> None:
        """Values exported only for reference are ignored on upload, keeping the current answer"""
        for typ, text, value in (
            (WritingQuestionType.FILE, FILE_PATH, "map.pdf"),
            (WritingQuestionType.COMPUTED, "12", "15"),
        ):
            with self.subTest(typ=typ):
                question = WritingQuestion.objects.create(event=self.event, name=typ.name, typ=typ)
                WritingAnswer.objects.create(question=question, element_id=self.wolves.id, text=text)
                logs = []
                _assign_choice_answer(self.wolves, typ.name, value, _get_questions([question.as_dict()]), logs)
                assert logs == []
                assert WritingAnswer.objects.get(question=question).text == text

        typ = RegistrationQuestionType.FACTION_PREFERENCE
        question = self.question(event=self.event, name=typ.name, typ=typ)
        logs = []
        _assign_choice_answer(
            self.registration, typ.name, "Ravens", _get_questions([question.as_dict()]), logs, is_registration=True
        )
        assert logs == []

    def test_likert_upload(self) -> None:
        """An uploaded Likert value is stored if within the scale, and cleared if blank"""
        question = self.question(event=self.event, name="Mood", typ=RegistrationQuestionType.LIKERT, max_length=0)
        questions = _get_questions([question.as_dict()])
        answers = RegistrationAnswer.objects.filter(question=question, registration=self.registration)

        def upload(value: str) -> list[str]:
            logs = []
            _assign_choice_answer(self.registration, "Mood", value, questions, logs, is_registration=True)
            return logs

        assert upload("4.0") == []
        assert answers.get().text == "4"
        for value in ("0", "6", "-1", "2.5", "good"):
            with self.subTest(value=value):
                assert upload(value) == [f"ERR - invalid scale value: {value}"]
                assert answers.get().text == "4"
        assert upload("2") == []
        assert answers.get().text == "2"
        assert upload(" ") == []
        assert not answers.exists()
