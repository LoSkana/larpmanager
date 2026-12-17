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

"""Tests of the minimum length of questions: characters, selected options and quantity."""

import pytest
from django import forms
from django.core.exceptions import ValidationError

from larpmanager.forms.base import (
    BaseRegistrationForm,
    min_length_validator,
    min_quantity_validator,
    min_selections_validator,
    text_length_validators,
)
from larpmanager.forms.registration import OrgaRegistrationQuestionForm
from larpmanager.models.form import BaseQuestionType, RegistrationQuestion, WritingQuestion, WritingQuestionType
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.upload.forms import _validate_question


class TestMinValidators:
    """Validators of the minimum, accepting answers left empty."""

    def test_min_length_ignores_html_and_empty_text(self) -> None:
        """Characters are counted without HTML tags, and an empty text is accepted."""
        validator = min_length_validator(5)
        validator("<p>abcde</p>")
        validator("")
        validator("<p> </p>")
        with pytest.raises(ValidationError):
            validator("<p>abc</p>")

    def test_min_selections(self) -> None:
        """Fewer options than the minimum are rejected."""
        validator = min_selections_validator(2)
        validator(["a", "b"])
        with pytest.raises(ValidationError):
            validator(["a"])

    def test_min_quantity_accepts_zero(self) -> None:
        """Zero means not answered, a positive quantity has to reach the minimum."""
        validator = min_quantity_validator(3)
        validator(0)
        validator(3)
        with pytest.raises(ValidationError):
            validator(2)

    def test_text_length_validators(self) -> None:
        """Maximum and minimum add a validator each, only when set."""
        assert text_length_validators({"max_length": 0, "min_length": 0}) == []
        assert len(text_length_validators({"max_length": 10, "min_length": 0})) == 1
        assert len(text_length_validators({"max_length": 10, "min_length": 2})) == 2


class TestMinFields(BaseTestCase):
    """Form fields of the questions with a minimum."""

    def _form(self) -> BaseRegistrationForm:
        form = BaseRegistrationForm.__new__(BaseRegistrationForm)
        form.fields = {}
        form.initial = {}
        form.answers = {}
        form.params = {"currency_symbol": "EUR"}
        return form

    def _question(self, **kwargs: object) -> dict:
        question = {"id": 1, "name": "Question", "description": "", "max_length": 0, "min_length": 0, "price": 0}
        question.update(kwargs)
        return question

    def test_text_field_minimum(self) -> None:
        """A short text is rejected, an empty optional one is accepted."""
        form = self._form()
        form.init_text("q1", self._question(min_length=4), is_required=False)
        field = form.fields["q1"]
        assert field.clean("") == ""
        assert field.clean("abcd") == "abcd"
        with self.assertRaises(forms.ValidationError):
            field.clean("abc")

    def test_read_only_field_ignores_minimum(self) -> None:
        """A read only answer below a minimum set later does not block the form."""
        form = self._form()
        form.init_text("q1", self._question(min_length=4), is_required=False, is_field_active=False)
        form._apply_field_state("q1", is_field_active=False)
        field = form.fields["q1"]
        assert field.disabled
        assert field.clean("abc") == "abc"

        form.init_quantity("q2", self._question(id=2, min_length=3), is_required=False, is_field_active=False)
        form._apply_field_state("q2", is_field_active=False)
        assert form.fields["q2"].clean("1") == 1

    def test_paragraph_field_minimum_and_maximum(self) -> None:
        """A paragraph has to stay between minimum and maximum."""
        form = self._form()
        form.init_paragraph("q1", self._question(min_length=2, max_length=4), is_required=False)
        field = form.fields["q1"]
        assert field.clean("abc") == "abc"
        with self.assertRaises(forms.ValidationError):
            field.clean("a")
        with self.assertRaises(forms.ValidationError):
            field.clean("abcde")

    def test_quantity_field_minimum(self) -> None:
        """A quantity is 0 or at least the minimum, which is shown in the help text."""
        form = self._form()
        form.init_quantity("q1", self._question(min_length=2, max_length=5), is_required=False)
        field = form.fields["q1"]
        assert field.clean("0") == 0
        assert field.clean("2") == 2
        assert "2" in str(field.help_text)
        with self.assertRaises(forms.ValidationError):
            field.clean("1")


class TestMinQuestionValidation(BaseTestCase):
    """Validation of the minimum when saving a question."""

    def _context(self) -> dict:
        return {"event": self.get_event(), "run": self.get_run(), "features": [], "elementTyp": RegistrationQuestion}

    def test_minimum_over_maximum_rejected_in_question_form(self) -> None:
        """The question form rejects a minimum greater than the maximum."""
        data = {"name": "Motivation", "typ": BaseQuestionType.TEXT, "status": "o", "max_length": 5, "min_length": 10}
        form = OrgaRegistrationQuestionForm(data=data, context=self._context())
        assert not form.is_valid()
        assert "min_length" in form.errors

        data["min_length"] = 3
        form = OrgaRegistrationQuestionForm(data=data, context=self._context())
        assert form.is_valid(), form.errors
        assert form.cleaned_data["min_length"] == 3

    def test_minimum_reset_for_types_without_it(self) -> None:
        """Single choice questions have no minimum: any value is reset to zero."""
        data = {"name": "Color", "typ": BaseQuestionType.SINGLE, "status": "o", "max_length": 1, "min_length": 4}
        form = OrgaRegistrationQuestionForm(data=data, context=self._context())
        assert form.is_valid(), form.errors
        assert form.cleaned_data["min_length"] == 0

    def test_writing_question_minimum_over_maximum(self) -> None:
        """A writing question with a minimum greater than the maximum is invalid, also in uploads."""
        question = WritingQuestion(
            event=self.get_event(), name="Background", typ=WritingQuestionType.SHEET, max_length=100, min_length=200
        )
        with self.assertRaises(ValidationError):
            question.clean()
        assert _validate_question(question).startswith("ERR")

        question.min_length = 50
        question.clean()
        assert _validate_question(question) is None
