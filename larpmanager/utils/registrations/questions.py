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
"""Registration question ordering and per-registration answer/choice lookups.

get_ordered_registration_questions was split out of larpmanager.views.orga.form:
larpmanager.views.orga.registration needs this function, but importing
larpmanager.views.orga.form from there pulls in a long chain (options_inline ->
forms.character -> forms.writing -> services.character -> services.event ->
cache.wwyltd) that circles back to larpmanager.views.orga.registration itself. This
module has none of those dependencies, so both view modules can import it at the top
of the file.
"""

from __future__ import annotations

from typing import Any

from django.db.models import F, QuerySet

from larpmanager.cache.question import get_cached_registration_questions
from larpmanager.models.form import (
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
    RegistrationQuestionApplicable,
    RegistrationQuestionType,
)
from larpmanager.models.writing import get_event_elements


def ignores_sections(applicable: str | None, features: dict | list) -> bool:
    """Return whether the questions of a form are shown without their saved sections."""
    request_sections = "reg_que_sections" in features and "reg_que_request_sections" in features
    return applicable == RegistrationQuestionApplicable.REQUEST and not request_sections


def get_cached_form_questions(event_id: int, applicable: str, features: dict | list) -> list[dict]:
    """Get the cached questions of a form, without their sections when the form ignores them."""
    questions = get_cached_registration_questions(event_id, applicable=applicable)
    if not ignores_sections(applicable, features):
        return questions
    no_section = {"section_order": None, "section_name": None, "section_description": None}
    return sorted(({**question, **no_section} for question in questions), key=lambda question: question["order"])


def get_ordered_registration_questions(context: dict, applicable: str | None = None) -> QuerySet[RegistrationQuestion]:
    """Get registration questions ordered by section and question order.

    Signup request questions ignore their sections when request sections are disabled.

    Args:
        context: View context (must contain "event" and "features")
        applicable: Optional RegistrationQuestionApplicable value to filter by. Unfiltered when None.

    """
    questions = get_event_elements(context["event"].id, RegistrationQuestion, context=context)
    if applicable is not None:
        questions = questions.filter(applicable=applicable)
    if ignores_sections(applicable, context["features"]):
        return questions.order_by("order")
    return questions.order_by(F("section__order").asc(nulls_first=True), "order")


def get_registration_answers_by_question(
    question_ids: list[int], **registration_filter: Any
) -> dict[int, dict[int, str]]:
    """Map registration id -> question id -> answer text, for the given questions.

    Args:
        question_ids: Ids of the registration questions to collect answers for
        registration_filter: Extra filter kwargs scoping which registrations are considered
            (e.g. registration_id__in=[...] or registration__run=run)

    """
    answers_by_registration: dict[int, dict[int, str]] = {}
    for answer in RegistrationAnswer.objects.filter(question_id__in=question_ids, **registration_filter):
        answers_by_registration.setdefault(answer.registration_id, {})[answer.question_id] = answer.text
    return answers_by_registration


def get_answered_registration_ids(question_ids: list[int], **registration_filter: Any) -> set[int]:
    """Get ids of registrations that have at least one answer or choice for the given questions.

    Args:
        question_ids: Ids of the registration questions to check for answers
        registration_filter: Extra filter kwargs scoping which registrations are considered
            (e.g. registration_id__in=[...] or registration__run=run)

    """
    return set(
        RegistrationAnswer.objects.filter(question_id__in=question_ids, **registration_filter).values_list(
            "registration_id", flat=True
        )
    ) | set(
        RegistrationChoice.objects.filter(question_id__in=question_ids, **registration_filter).values_list(
            "registration_id", flat=True
        )
    )


def get_registration_choices_by_question(
    question_ids: list[int], **registration_filter: Any
) -> dict[int, dict[int, list[str]]]:
    """Map registration id -> question id -> selected choice option names, for the given questions.

    Args:
        question_ids: Ids of the registration questions to collect choices for
        registration_filter: Extra filter kwargs scoping which registrations are considered
            (e.g. registration_id__in=[...] or registration__run=run)

    """
    choices_by_registration: dict[int, dict[int, list[str]]] = {}
    for choice in RegistrationChoice.objects.filter(question_id__in=question_ids, **registration_filter).select_related(
        "option"
    ):
        choices_by_registration.setdefault(choice.registration_id, {}).setdefault(choice.question_id, []).append(
            choice.option.name
        )
    return choices_by_registration


def sanitize_ranking(value: str | None, valid_uuids: list[str], max_rank: int = 0) -> str:
    """Clean a submitted comma-separated ranking of uuids.

    Drops unknown and duplicate uuids, appends any valid uuid missing from the submission
    (so every item is always ranked), then keeps only the first ``max_rank`` (0 = all).
    """
    valid = set(valid_uuids)
    sanitized = list(dict.fromkeys(item_uuid for item_uuid in (value or "").split(",") if item_uuid in valid))
    sanitized.extend(item_uuid for item_uuid in valid_uuids if item_uuid not in sanitized)
    if max_rank:
        sanitized = sanitized[:max_rank]
    return ",".join(sanitized)


def get_ranking_names(value: str | None, names_by_uuid: dict[str, str]) -> list[str]:
    """Resolve a comma-separated ranking of uuids into the ordered list of names."""
    return [names_by_uuid[item_uuid] for item_uuid in (value or "").split(",") if item_uuid in names_by_uuid]


def remap_ranking(value: str | None, source_question_id: int, target_question: dict) -> str:
    """Translate a ranking of source option uuids into the target question options with the same name."""
    source_names = {
        str(option_uuid): name.lower()
        for option_uuid, name in RegistrationOption.objects.filter(question_id=source_question_id).values_list(
            "uuid", "name"
        )
    }
    target_uuids = {option["name"].lower(): str(option["uuid"]) for option in target_question["options"]}
    ranked = [
        target_uuids[source_names[item_uuid]]
        for item_uuid in (value or "").split(",")
        if source_names.get(item_uuid) in target_uuids
    ]
    ranked = list(dict.fromkeys(ranked))
    max_rank = target_question.get("max_length") or 0
    if max_rank:
        ranked = ranked[:max_rank]
    return ",".join(ranked)


def get_transferred_answer_text(answer: RegistrationAnswer, target_question: dict) -> str:
    """Return the answer text adapted to a matching question of another event, empty if it can't be kept.

    Likert and ranking answers are kept only on a question of the same type, with ranking
    options matched by name.
    """
    structured_types = {RegistrationQuestionType.LIKERT, RegistrationQuestionType.RANKING}
    source_typ = answer.question.typ
    if source_typ not in structured_types and target_question["typ"] not in structured_types:
        return answer.text
    if source_typ != target_question["typ"]:
        return ""
    if source_typ == RegistrationQuestionType.RANKING:
        return remap_ranking(answer.text, answer.question_id, target_question)
    return answer.text
