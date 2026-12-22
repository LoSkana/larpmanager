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
"""Display values of the answers stored for registration and writing questions.

Single place that knows how each question type stores its answer, and how to turn it into
text. It depends only on the models, so caches, mails, exports and views can all import it.
"""

from __future__ import annotations

import re
from enum import Enum, auto
from typing import TYPE_CHECKING, Any

from larpmanager.models.form import (
    BaseQuestionType,
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationQuestionType,
    WritingAnswer,
    WritingChoice,
    WritingQuestionType,
)
from larpmanager.models.utils import display_filename
from larpmanager.models.writing import Faction, get_event_elements

if TYPE_CHECKING:
    from collections.abc import Iterable


class AnswerKind(Enum):
    """How the answer to a question is stored."""

    TEXT = auto()  # answer text, displayable as is
    CHOICE = auto()  # one choice row for each selected option
    RANKING = auto()  # answer text, as comma-separated uuids of the ranked items
    FILE = auto()  # answer text, as path in the media storage
    EXTERNAL = auto()  # not stored as answer, but on the registration or writing element


ANSWER_KINDS: dict[str, AnswerKind] = {
    BaseQuestionType.SINGLE: AnswerKind.CHOICE,
    BaseQuestionType.MULTIPLE: AnswerKind.CHOICE,
    BaseQuestionType.TEXT: AnswerKind.TEXT,
    BaseQuestionType.PARAGRAPH: AnswerKind.TEXT,
    BaseQuestionType.EDITOR: AnswerKind.TEXT,
    BaseQuestionType.QUANTITY: AnswerKind.TEXT,
    RegistrationQuestionType.LIKERT: AnswerKind.TEXT,
    RegistrationQuestionType.RANKING: AnswerKind.RANKING,
    RegistrationQuestionType.FACTION_PREFERENCE: AnswerKind.RANKING,
    RegistrationQuestionType.TICKET: AnswerKind.EXTERNAL,
    RegistrationQuestionType.ADDITIONAL: AnswerKind.EXTERNAL,
    RegistrationQuestionType.PWYW: AnswerKind.EXTERNAL,
    RegistrationQuestionType.QUOTA: AnswerKind.EXTERNAL,
    RegistrationQuestionType.SURCHARGE: AnswerKind.EXTERNAL,
    WritingQuestionType.CONCEPT: AnswerKind.TEXT,
    WritingQuestionType.COMPUTED: AnswerKind.TEXT,
    WritingQuestionType.FILE: AnswerKind.FILE,
    WritingQuestionType.NAME: AnswerKind.EXTERNAL,
    WritingQuestionType.TEASER: AnswerKind.EXTERNAL,
    WritingQuestionType.SHEET: AnswerKind.EXTERNAL,
    WritingQuestionType.COVER: AnswerKind.EXTERNAL,
    WritingQuestionType.FACTIONS: AnswerKind.EXTERNAL,
    WritingQuestionType.TITLE: AnswerKind.EXTERNAL,
    WritingQuestionType.MIRROR: AnswerKind.EXTERNAL,
    WritingQuestionType.HIDE: AnswerKind.EXTERNAL,
    WritingQuestionType.LOCKED: AnswerKind.EXTERNAL,
    WritingQuestionType.PROGRESS: AnswerKind.EXTERNAL,
    WritingQuestionType.ASSIGNED: AnswerKind.EXTERNAL,
}


def get_answer_kind(typ: str) -> AnswerKind:
    """Return how the answers to a question type are stored, raising ValueError on an unknown type."""
    if typ not in ANSWER_KINDS:
        msg = f"Unknown question type: {typ}"
        raise ValueError(msg)
    return ANSWER_KINDS[typ]


def get_question_types(*kinds: AnswerKind) -> set[str]:
    """Return the question types whose answers are stored in one of the given ways."""
    return {typ for typ, kind in ANSWER_KINDS.items() if kind in kinds}


def strip_paragraph_tags(text: str) -> str:
    """Remove the paragraph tags that uploads may have stored in a plain text answer, keeping any other text."""
    return re.sub(r"</?p>", "", text.replace("</p><p>", "\n"))


def get_ranking_names(value: str | None, names_by_uuid: dict[str, str]) -> list[str]:
    """Resolve a comma-separated ranking of uuids into the ordered list of names."""
    return [names_by_uuid[item_uuid] for item_uuid in (value or "").split(",") if item_uuid in names_by_uuid]


class FormAnswers:
    """Answers given to a set of questions, by registration or writing element.

    Build it with load_registration_answers or load_writing_answers. In the methods, element_id
    is the id of the registration or of the writing element.
    """

    def __init__(
        self,
        kinds: dict[int, AnswerKind],
        texts: dict[tuple[int, int], str],
        choices: dict[tuple[int, int], list[str]],
        ranking_items: dict[int, dict[str, str]],
    ) -> None:
        """Store the answers, with texts and choices keyed by (question id, element id)."""
        self._kinds = kinds
        self._texts = texts
        self._choices = choices
        self._ranking_items = ranking_items

    def has_answer(self, question_id: int, element_id: int) -> bool:
        """Check if an answer is stored, even if empty."""
        key = (question_id, element_id)
        return key in self._texts or key in self._choices

    def get_items(self, question_id: int, element_id: int) -> list[str]:
        """Return the display values of an answer: chosen options, ranked names in order, or the single text."""
        kind = self._kinds[question_id]
        if kind is AnswerKind.CHOICE:
            return self._choices.get((question_id, element_id), [])

        text = self.get_text(question_id, element_id)
        if kind is AnswerKind.RANKING:
            return get_ranking_names(text, self._ranking_items[question_id])
        if not text:
            return []
        return [display_filename(text) if kind is AnswerKind.FILE else text]

    def get_value(self, question_id: int, element_id: int, separator: str = ", ") -> str:
        """Return the display value of an answer, empty if missing."""
        return separator.join(self.get_items(question_id, element_id))

    def get_text(self, question_id: int, element_id: int) -> str:
        """Return the answer text as stored, empty if missing."""
        return self._texts.get((question_id, element_id)) or ""

    def get_ranking_items(self, question_id: int) -> dict[str, str]:
        """Return the rankable items of a ranking question, as uuid -> name in display order."""
        return self._ranking_items[question_id]


def load_registration_answers(
    event_id: int, questions: Iterable[Any], context: dict | None = None, **registration_filter: Any
) -> FormAnswers:
    """Load the answers of registrations to the given questions.

    Args:
        event_id: Id of the event of the questions
        questions: Registration questions, as model instances or cached dicts
        context: View context, to reuse its cached data
        registration_filter: Filter kwargs scoping the registrations
            (e.g. registration_id__in=[...] or registration__run=run)

    """
    return _load_answers(
        event_id, questions, context, RegistrationAnswer, RegistrationChoice, "registration_id", registration_filter
    )


def load_writing_answers(
    event_id: int, questions: Iterable[Any], element_ids: Iterable[int], context: dict | None = None
) -> FormAnswers:
    """Load the answers of writing elements to the given questions, as model instances or cached dicts."""
    return _load_answers(
        event_id, questions, context, WritingAnswer, WritingChoice, "element_id", {"element_id__in": element_ids}
    )


def _load_answers(
    event_id: int,
    questions: Iterable[Any],
    context: dict | None,
    answer_class: type[RegistrationAnswer | WritingAnswer],
    choice_class: type[RegistrationChoice | WritingChoice],
    element_field: str,
    element_filter: dict[str, Any],
) -> FormAnswers:
    """Fetch in bulk texts, choices and rankable items of the questions."""
    kinds = {}
    ranking_items = {}
    faction_names = None
    for question in questions:
        question_id, typ = _get_id_and_type(question)
        kinds[question_id] = get_answer_kind(typ)
        if typ == RegistrationQuestionType.FACTION_PREFERENCE:
            if faction_names is None:
                faction_names = _get_faction_names(event_id, context)
            ranking_items[question_id] = faction_names
        elif kinds[question_id] is AnswerKind.RANKING:
            ranking_items[question_id] = _get_option_names(question)

    choice_ids = [question_id for question_id, kind in kinds.items() if kind is AnswerKind.CHOICE]
    text_ids = [
        question_id for question_id, kind in kinds.items() if kind not in (AnswerKind.CHOICE, AnswerKind.EXTERNAL)
    ]

    texts = {}
    if text_ids:
        rows = answer_class.objects.filter(question_id__in=text_ids, **element_filter)
        for question_id, element_id, text in rows.values_list("question_id", element_field, "text"):
            texts[(question_id, element_id)] = text

    choices = {}
    if choice_ids:
        rows = choice_class.objects.filter(question_id__in=choice_ids, **element_filter).order_by("id")
        for question_id, element_id, name in rows.values_list("question_id", element_field, "option__name"):
            choices.setdefault((question_id, element_id), []).append(name)

    return FormAnswers(kinds, texts, choices, ranking_items)


def _get_id_and_type(question: Any) -> tuple[int, str]:
    """Return id and type of a question, as model instance or cached dict."""
    if isinstance(question, dict):
        return question["id"], question["typ"]
    return question.id, question.typ


def _get_option_names(question: Any) -> dict[str, str]:
    """Map option uuid to name, for a question as model instance or cached dict."""
    if isinstance(question, dict):
        return {str(option["uuid"]): option["name"] for option in question["options"]}
    return {str(option.uuid): option.name for option in question.options.all()}


def _get_faction_names(event_id: int, context: dict | None) -> dict[str, str]:
    """Map faction uuid to name, for all the factions of the event."""
    factions = get_event_elements(event_id, Faction, context=context).order_by("order")
    return {str(faction_uuid): name for faction_uuid, name in factions.values_list("uuid", "name")}
