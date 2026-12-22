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


"""Tests for the display of question answers in exports, check-in, mails and character sheets."""

from types import SimpleNamespace

from django.template.loader import render_to_string

from larpmanager.cache.question import get_cached_registration_questions
from larpmanager.mail.templates import get_registration_options
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    RegistrationAnswer,
    RegistrationQuestionApplicable,
    RegistrationQuestionType,
    WritingChoice,
    WritingOption,
    WritingQuestion,
)
from larpmanager.models.writing import Faction
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.download.writing import _get_question_cell
from larpmanager.utils.registrations.questions import get_ranking_names_by_question
from larpmanager.utils.services.character import _get_factions_answers_choices, _get_guilds_answers_choices
from larpmanager.views.orga.checkin import _registration_addons


class TestQuestionAnswerDisplay(BaseTestCase):
    """Test that stored answers are shown as readable values"""

    def test_export_text_answers(self) -> None:
        """Every type stored as text is exported with its answer"""
        element = SimpleNamespace(id=1)
        for typ in [*BaseQuestionType.get_answer_types(), RegistrationQuestionType.LIKERT]:
            with self.subTest(typ=typ):
                question = {"id": 7, "typ": str(typ.value), "options": []}
                assert _get_question_cell(question, element, {7: {1: "3"}}, {}) == "3"

    def test_mail_includes_likert(self) -> None:
        """The Likert answers are listed among the registration options"""
        registration = self.get_registration()
        event = registration.run.event
        question = self.question(event=event, name="Mood", typ=RegistrationQuestionType.LIKERT)
        RegistrationAnswer.objects.create(question=question, registration=registration, text="4")
        assert question.id in [cached["id"] for cached in get_cached_registration_questions(event.id)]
        assert ("Mood", "4") in get_registration_options(registration)

    def test_checkin_faction_preference(self) -> None:
        """Faction preferences are shown at check-in by name, in order of preference"""
        event = self.get_event()
        first = Faction.objects.create(event=event, name="Wolves", number=901)
        second = Faction.objects.create(event=event, name="Ravens", number=902)
        question = self.question(
            event=event,
            name="Side",
            typ=RegistrationQuestionType.FACTION_PREFERENCE,
            applicable=RegistrationQuestionApplicable.MATCHMAKER,
        )
        names = get_ranking_names_by_question({"event": event, "features": {}}, [question])
        addons = _registration_addons([question], {question.id: f"{second.uuid},{first.uuid}"}, {}, names)
        assert addons == [{"name": "Side", "value": "Ravens, Wolves"}]

    def test_sheet_choices_match_options(self) -> None:
        """Faction and guild sheets show the names of the chosen options"""
        event = self.get_event()
        cases = (
            (QuestionApplicable.FACTION, _get_factions_answers_choices, "factions", "sheet_factions"),
            (QuestionApplicable.GUILD, _get_guilds_answers_choices, "guilds", "sheet_guilds"),
        )
        for applicable, collect, template, context_key in cases:
            with self.subTest(template=template):
                question = WritingQuestion.objects.create(
                    event=event, name="Banner", typ=BaseQuestionType.SINGLE, applicable=applicable
                )
                option = WritingOption.objects.create(event=event, question=question, name="Crimson")
                WritingChoice.objects.create(question=question, option=option, element_id=55)
                question_uuid = str(question.uuid)
                questions = {question_uuid: {"name": "Banner", "typ": "s", "printable": True, "visibility": "c"}}

                fields = collect({"show_all": "1"}, {"questions": questions}, [55])[55]
                group = {
                    "uuid": "abc",
                    "fields": fields,
                    "questions": questions,
                    "options": {str(option.uuid): {"name": "Crimson"}},
                }
                context = {context_key: [group], "screen": True, "run": self.get_run()}
                html = render_to_string(f"elements/sheet/{template}.html", context)
                assert "Crimson" in html
