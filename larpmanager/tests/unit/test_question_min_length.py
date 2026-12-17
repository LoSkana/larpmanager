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

"""Tests of the minimum length of questions: characters of text answers, selected options, lowest quantity."""

from django import forms
from django.core.exceptions import ValidationError

from larpmanager.forms.base import (
    BaseRegistrationForm,
    min_length_validator,
    min_selections_validator,
    text_length_validators,
    validate_min_max_length,
)
from larpmanager.tests.unit.base import BaseTestCase


class TestMinLengthValidators:
    """Validators of the minimum length."""

    def test_text_minimum_ignores_html_and_spaces(self) -> None:
        """Only the visible characters count towards the minimum."""
        validator = min_length_validator(5)
        validator("hello")
        validator("<p>hello world</p>")
        try:
            validator("<p><b>hey</b>   </p>")
        except ValidationError:
            pass
        else:
            msg = "Three visible characters must not reach a minimum of five"
            raise AssertionError(msg)

    def test_selection_minimum(self) -> None:
        """At least the minimum number of options must be selected."""
        validator = min_selections_validator(2)
        validator(["a", "b"])
        validator(["a", "b", "c"])
        try:
            validator(["a"])
        except ValidationError:
            pass
        else:
            msg = "One selected option must not reach a minimum of two"
            raise AssertionError(msg)

    def test_text_length_validators(self) -> None:
        """Validators are added only for the limits that are set."""
        assert text_length_validators({"min_length": 0, "max_length": 0}) == []
        assert len(text_length_validators({"min_length": 3, "max_length": 0})) == 1
        assert len(text_length_validators({"min_length": 0, "max_length": 10})) == 1
        assert len(text_length_validators({"min_length": 3, "max_length": 10})) == 2
        assert text_length_validators({}) == []

    def test_minimum_above_maximum(self) -> None:
        """The minimum cannot be higher than the maximum, unless one of them is not set."""
        validate_min_max_length({"min_length": 2, "max_length": 5})
        validate_min_max_length({"min_length": 5, "max_length": 5})
        validate_min_max_length({"min_length": 8, "max_length": 0})
        validate_min_max_length({"min_length": 0, "max_length": 3})
        validate_min_max_length({})
        try:
            validate_min_max_length({"min_length": 6, "max_length": 5})
        except ValidationError as error:
            assert "min_length" in error.message_dict
        else:
            msg = "A minimum above the maximum must be refused"
            raise AssertionError(msg)


class TestMinLengthFields(BaseTestCase):
    """Form fields of questions with a minimum length."""

    def _form(self) -> BaseRegistrationForm:
        form = BaseRegistrationForm.__new__(BaseRegistrationForm)
        form.fields = {}
        form.initial = {}
        form.answers = {}
        form.show_link = []
        form.params = {"currency_symbol": "EUR"}
        return form

    def _question(self, **kwargs: object) -> dict:
        question = {"id": 1, "name": "Question", "description": "", "min_length": 0, "max_length": 0, "price": 0}
        question.update(kwargs)
        return question

    def test_quantity_minimum(self) -> None:
        """A quantity question accepts numbers from the minimum to the maximum."""
        form = self._form()
        form.init_quantity("q1", self._question(min_length=1, max_length=3), is_required=False)

        field = form.fields["q1"]
        assert field.min_value == 1
        assert field.widget.attrs["min"] == 1
        assert field.clean("1") == 1
        assert field.clean("3") == 3
        assert field.clean("") is None
        for value in ("0", "-2", "4"):
            with self.assertRaises(forms.ValidationError):
                field.clean(value)

    def test_quantity_without_minimum_refuses_negative_numbers(self) -> None:
        """Without minimum a quantity still starts from zero."""
        form = self._form()
        form.init_quantity("q1", self._question(), is_required=False)

        field = form.fields["q1"]
        assert field.min_value == 0
        assert field.clean("0") == 0
        with self.assertRaises(forms.ValidationError):
            field.clean("-2")

    def test_text_minimum(self) -> None:
        """A short text answer needs at least the minimum number of characters, an empty optional one is fine."""
        form = self._form()
        form.init_text("q1", self._question(min_length=4, max_length=8), is_required=False)

        field = form.fields["q1"]
        assert field.widget.attrs["minlength"] == 4
        assert field.clean("abcd") == "abcd"
        assert field.clean("") == ""
        for value in ("abc", "abcdefghi"):
            with self.assertRaises(forms.ValidationError):
                field.clean(value)

    def test_paragraph_minimum(self) -> None:
        """A long text answer needs at least the minimum number of characters."""
        form = self._form()
        form.init_paragraph("q1", self._question(min_length=10), is_required=True)

        field = form.fields["q1"]
        assert field.widget.attrs["minlength"] == 10
        assert field.clean("long enough text") == "long enough text"
        with self.assertRaises(forms.ValidationError):
            field.clean("too short")

    def test_editor_minimum(self) -> None:
        """An advanced text answer counts the characters without the HTML tags."""
        form = self._form()
        form.init_editor("q1", self._question(min_length=6), is_required=True)

        field = form.fields["q1"]
        assert field.clean("<p>enough</p>") == "<p>enough</p>"
        with self.assertRaises(forms.ValidationError):
            field.clean("<p><strong>short</strong></p>")

    def test_without_minimum_no_widget_limit(self) -> None:
        """Without minimum the text widgets get no minlength."""
        form = self._form()
        form.init_text("q1", self._question(), is_required=False)
        form.init_paragraph("q2", self._question(id=2), is_required=False)

        assert "minlength" not in form.fields["q1"].widget.attrs
        assert "minlength" not in form.fields["q2"].widget.attrs
        assert form.fields["q1"].clean("a") == "a"
