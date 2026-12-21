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

"""Unit tests for the collapsing of the rich text fields in the player character form."""

import pytest

from larpmanager.forms.character import COLLAPSE_TEXT_LENGTH, CharacterForm, OrgaCharacterForm
from larpmanager.models.form import QuestionApplicable, QuestionStatus, WritingQuestion, WritingQuestionType
from larpmanager.models.writing import Character
from larpmanager.tests.unit.base import BaseTestCase

LONG_TEXT = f"<p>{'a' * (COLLAPSE_TEXT_LENGTH + 1)}</p>"


@pytest.mark.django_db
class TestCharacterCollapseText(BaseTestCase):
    """Check which fields start behind the "Show" link."""

    def _form(self, form_class: type = CharacterForm, data: dict | None = None, **character: str) -> CharacterForm:
        run = self.get_run()
        for order, typ in enumerate(
            (WritingQuestionType.NAME, WritingQuestionType.TEASER, WritingQuestionType.SHEET), start=1
        ):
            WritingQuestion.objects.update_or_create(
                event=run.event,
                applicable=QuestionApplicable.CHARACTER,
                typ=typ,
                defaults={"name": typ, "order": order, "status": QuestionStatus.MANDATORY, "max_length": 1000},
            )
        context = {
            "event": run.event,
            "run": run,
            "member": self.get_member(),
            "features": {"character", "user_character"},
            "association_id": run.event.association_id,
        }
        instance = Character.objects.create(event=run.event, player=self.get_member(), name="Hero", **character)
        return form_class(data, instance=instance, context=context)

    def test_empty_and_short_texts_are_expanded(self) -> None:
        assert self._form(teaser="<p>short</p>").show_link == []

    def test_markup_is_not_counted(self) -> None:
        assert self._form(teaser="<p><b></b></p>" * COLLAPSE_TEXT_LENGTH).show_link == []

    def test_long_text_is_collapsed(self) -> None:
        assert self._form(teaser="<p>short</p>", text=LONG_TEXT).show_link == ["id_text"]

    def test_submitted_text_is_used(self) -> None:
        form = self._form(data={"name": "Hero", "teaser": LONG_TEXT, "text": "short"}, text=LONG_TEXT)
        assert form.show_link == ["id_teaser"]

    def test_field_with_errors_is_expanded(self) -> None:
        too_long = f"<p>{'a' * 2000}</p>"
        form = self._form(data={"name": "Hero", "teaser": too_long, "text": LONG_TEXT})
        assert "id_teaser" in form.show_link
        assert "teaser" in form.errors
        assert form.show_link == ["id_text"]

    def test_organizer_form_keeps_texts_collapsed(self) -> None:
        form = self._form(OrgaCharacterForm)
        assert {"id_teaser", "id_text"} <= set(form.show_link)
