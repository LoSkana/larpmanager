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

"""Tests for the escaping of the cell content returned by the writing list quick edit."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from django.conf import settings as conf_settings

from larpmanager.models.form import BaseQuestionType, WritingQuestionType
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.views.orga.character import _get_question_update

PAYLOAD = "<img src=x onerror=alert(1)>"
ESCAPED = "&lt;img src=x onerror=alert(1)&gt;"


class TestQuestionUpdateEscape(BaseTestCase):
    """User-provided values are escaped, the markup of the popup link is not."""

    def _update(self, typ: str, value: Any) -> str:
        """Return the cell content for a submitted value of a question type."""
        key = "que_abc" if typ in BaseQuestionType.get_basic_types() else typ
        element = SimpleNamespace(id=1, uuid="elementuuid")
        context = {
            "question": SimpleNamespace(typ=typ, uuid="abc"),
            "form": SimpleNamespace(cleaned_data={key: value}),
            "element": element,
            "event": SimpleNamespace(id=1),
        }
        return _get_question_update(context, element)

    def test_text_values_are_escaped(self) -> None:
        """Plain text questions and the name do not return raw markup."""
        for typ in (BaseQuestionType.TEXT, BaseQuestionType.PARAGRAPH, WritingQuestionType.NAME):
            with self.subTest(typ=typ):
                assert self._update(typ, PAYLOAD) == ESCAPED

    def test_editor_entities_are_escaped(self) -> None:
        """Markup written as entities in an editor is not turned back into markup."""
        assert self._update(BaseQuestionType.EDITOR, f"<p>{ESCAPED}</p>") == ESCAPED

    def test_paragraph_tags_are_removed(self) -> None:
        """The paragraph tags stored by uploads are not shown, any other markup is escaped."""
        value = f"<p>line one</p><p>{PAYLOAD}</p>"
        assert self._update(BaseQuestionType.PARAGRAPH, value) == f"line one\n{ESCAPED}"

    def test_long_value_keeps_popup_link(self) -> None:
        """A long value is truncated and escaped, followed by a working popup link."""
        result = self._update(BaseQuestionType.TEXT, PAYLOAD + "a" * conf_settings.FIELD_SNIPPET_LIMIT)
        assert result.startswith(ESCAPED)
        assert "<img" not in result
        assert "... <a href='#' class='post_popup' pop='elementuuid'" in result

    def test_choice_names_are_escaped(self) -> None:
        """The names of the chosen options do not return raw markup."""
        with patch("larpmanager.views.orga.character.get_event_elements") as elements:
            elements.return_value.filter.return_value.order_by.return_value.values_list.return_value = [PAYLOAD, "B"]
            assert self._update(BaseQuestionType.SINGLE, "x") == f"{ESCAPED} | B"
