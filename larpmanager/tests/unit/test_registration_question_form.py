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

"""Tests for registration question form section field handling"""

from unittest.mock import patch

import pytest
from django import forms

from larpmanager.forms.event import OrgaConfigForm
from larpmanager.forms.registration import OrgaRegistrationQuestionForm, RequestApprovalForm
from larpmanager.models.form import BaseQuestionType, RegistrationQuestion, RegistrationQuestionApplicable
from larpmanager.models.registration import Registration, RegistrationSection
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.download.forms import export_registration_form
from larpmanager.utils.registrations.questions import get_cached_form_questions, get_ordered_registration_questions


@pytest.mark.django_db
class TestRegistrationQuestionForm(BaseTestCase):
    """Test cases for registration question form"""

    def test_section_field_uses_queryset_not_choices(self) -> None:
        """Test that section field uses queryset instead of manually set choices"""
        event = self.get_event()
        run = self.get_run()

        # Create a section
        section = RegistrationSection.objects.create(
            event=event,
            name="Test Section",
            order=1,
        )

        # Initialize form with reg_que_sections feature enabled
        context = {
            "event": event,
            "run": run,
            "features": ["reg_que_sections"],
        }

        form = OrgaRegistrationQuestionForm(context=context)

        # Verify section field exists
        self.assertIn("section", form.fields)

        # Verify it's a ModelChoiceField
        self.assertIsInstance(form.fields["section"], forms.ModelChoiceField)

        # Verify it uses a queryset, not manually set choices
        self.assertIsNotNone(form.fields["section"].queryset)

        # Verify the queryset contains the correct section
        self.assertIn(section, form.fields["section"].queryset)

        # Verify the queryset filters by event
        self.assertEqual(form.fields["section"].queryset.count(), 1)
        self.assertEqual(form.fields["section"].queryset.first(), section)

    def test_section_field_preserves_value_on_edit(self) -> None:
        """Test that section field preserves its value when editing a question"""
        event = self.get_event()
        run = self.get_run()

        # Create sections
        section1 = RegistrationSection.objects.create(
            event=event,
            name="Section 1",
            order=1,
        )
        section2 = RegistrationSection.objects.create(
            event=event,
            name="Section 2",
            order=2,
        )

        # Create a question with section1
        question = RegistrationQuestion.objects.create(
            event=event,
            name="Test Question",
            typ=BaseQuestionType.TEXT,
            section=section1,
            order=1,
        )

        # Initialize form with the existing question
        context = {
            "event": event,
            "run": run,
            "features": ["reg_que_sections"],
        }

        form = OrgaRegistrationQuestionForm(instance=question, context=context)

        # Verify the section field is set to section1
        self.assertEqual(form.initial.get("section"), section1.uuid)

        # Simulate editing the question (changing name but not section)
        data = {
            "event": event.uuid,
            "name": "Updated Question",
            "typ": BaseQuestionType.TEXT,
            "section": str(section1.uuid),
            "status": "o",
            "max_length": 100,
        }

        form = OrgaRegistrationQuestionForm(data=data, instance=question, context=context)

        # Verify form is valid
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

        # Save the form
        saved_question = form.save()

        # Verify the section is preserved
        self.assertEqual(saved_question.section, section1)
        self.assertNotEqual(saved_question.section, section2)

    def test_section_field_can_be_changed(self) -> None:
        """Test that section field can be changed when editing a question"""
        event = self.get_event()
        run = self.get_run()

        # Create sections
        section1 = RegistrationSection.objects.create(
            event=event,
            name="Section 1",
            order=1,
        )
        section2 = RegistrationSection.objects.create(
            event=event,
            name="Section 2",
            order=2,
        )

        # Create a question with section1
        question = RegistrationQuestion.objects.create(
            event=event,
            name="Test Question",
            typ=BaseQuestionType.TEXT,
            section=section1,
            order=1,
        )

        # Initialize form and change section
        context = {
            "event": event,
            "run": run,
            "features": ["reg_que_sections"],
        }

        data = {
            "event": event.uuid,
            "name": "Test Question",
            "typ": BaseQuestionType.TEXT,
            "section": str(section2.uuid),
            "status": "o",
            "max_length": 100,
        }

        form = OrgaRegistrationQuestionForm(data=data, instance=question, context=context)

        # Verify form is valid
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

        # Save the form
        saved_question = form.save()

        # Verify the section was changed
        self.assertEqual(saved_question.section, section2)
        self.assertNotEqual(saved_question.section, section1)

    def test_section_field_can_be_cleared(self) -> None:
        """Test that section field can be set to None (empty)"""
        event = self.get_event()
        run = self.get_run()

        # Create a section
        section = RegistrationSection.objects.create(
            event=event,
            name="Test Section",
            order=1,
        )

        # Create a question with section
        question = RegistrationQuestion.objects.create(
            event=event,
            name="Test Question",
            typ=BaseQuestionType.TEXT,
            section=section,
            order=1,
        )

        # Initialize form and clear section
        context = {
            "event": event,
            "run": run,
            "features": ["reg_que_sections"],
        }

        data = {
            "event": event.uuid,
            "name": "Test Question",
            "typ": BaseQuestionType.TEXT,
            "section": "",  # Empty string to clear the section
            "status": "o",
            "max_length": 100,
        }

        form = OrgaRegistrationQuestionForm(data=data, instance=question, context=context)

        # Verify form is valid
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

        # Save the form
        saved_question = form.save()

        # Verify the section was cleared
        self.assertIsNone(saved_question.section)

    def test_section_field_filters_by_event(self) -> None:
        """Test that section field only shows sections from the same event"""
        event1 = self.get_event()
        event2 = self.create_event(name="Event 2")
        run = self.get_run()

        # Create sections for different events
        section1 = RegistrationSection.objects.create(
            event=event1,
            name="Event 1 Section",
            order=1,
        )
        section2 = RegistrationSection.objects.create(
            event=event2,
            name="Event 2 Section",
            order=1,
        )

        # Initialize form for event1
        context = {
            "event": event1,
            "run": run,
            "features": ["reg_que_sections"],
        }

        form = OrgaRegistrationQuestionForm(context=context)

        # Verify only event1's section is in the queryset
        self.assertIn(section1, form.fields["section"].queryset)
        self.assertNotIn(section2, form.fields["section"].queryset)

    def test_section_field_removed_when_feature_disabled(self) -> None:
        """Test that section field is removed when reg_que_sections feature is disabled"""
        event = self.get_event()
        run = self.get_run()

        # Initialize form without reg_que_sections feature
        context = {
            "event": event,
            "run": run,
            "features": [],  # Feature not enabled
        }

        form = OrgaRegistrationQuestionForm(context=context)

        # Verify section field is not present
        self.assertNotIn("section", form.fields)


SECTIONS = "reg_que_sections"
REQUEST_SECTIONS = "reg_que_request_sections"
BOTH = [SECTIONS, REQUEST_SECTIONS]
REQUEST = RegistrationQuestionApplicable.REQUEST


@pytest.mark.django_db
class TestRequestQuestionSections(BaseTestCase):
    """Test the sections of the signup request questions, gated by the request sections setting."""

    def get_request_form(self, features: list[str]) -> RequestApprovalForm:
        """Build the player signup request form."""
        run = self.get_run()
        context = {"event": run.event, "run": run, "features": features, "member": self.get_member()}
        return RequestApprovalForm(instance=Registration(run=run, member=self.get_member()), context=context)

    def create_request_question(self, name: str, order: int, section: RegistrationSection | None = None) -> None:
        """Create a text question of the signup request form."""
        RegistrationQuestion.objects.create(
            event=self.get_event(),
            name=name,
            typ=BaseQuestionType.TEXT,
            applicable=REQUEST,
            section=section,
            order=order,
        )

    def test_section_field_by_form_and_flags(self) -> None:
        """Test that registration questions, and request ones with both flags on, get the section field."""
        registration = RegistrationQuestionApplicable.REGISTRATION
        cases = [
            (REQUEST, BOTH, True),
            (REQUEST, [SECTIONS], False),
            (REQUEST, [REQUEST_SECTIONS], False),
            (REQUEST, [], False),
            (registration, [SECTIONS], True),
            (registration, BOTH, True),
            (registration, [REQUEST_SECTIONS], False),
            (RegistrationQuestionApplicable.MATCHMAKER, BOTH, False),
            (RegistrationQuestionApplicable.DEBRIEF, BOTH, False),
        ]
        for typ, features, expected in cases:
            with self.subTest(typ=typ, features=features):
                context = {"event": self.get_event(), "run": self.get_run(), "features": features}
                form = OrgaRegistrationQuestionForm(context={**context, "registration_typ": typ})
                self.assertEqual("section" in form.fields, expected)

    def test_request_form_sections_need_both_flags(self) -> None:
        """Test that the player request form groups questions into sections only with both flags on."""
        section = RegistrationSection.objects.create(event=self.get_event(), name="About", description="Intro", order=1)
        self.create_request_question("Experience", order=1, section=section)

        form = self.get_request_form(BOTH)
        self.assertEqual((list(form.sections.values()), form.section_descriptions), (["About"], {"About": "Intro"}))
        for features in ([SECTIONS], [REQUEST_SECTIONS], []):
            with self.subTest(features=features):
                form = self.get_request_form(features)
                self.assertEqual((form.sections, form.section_descriptions), ({}, {}))

    def test_request_order_ignores_sections_when_off(self) -> None:
        """Test that the player form, organizer list and download follow sections only with both flags on."""
        section = RegistrationSection.objects.create(event=self.get_event(), name="Later", order=2)
        self.create_request_question("First", order=1, section=section)
        self.create_request_question("Second", order=2)

        def orders(features: list[str]) -> list[list[str]]:
            context = {"event": self.get_event(), "features": features}
            _sheet, headers, rows = export_registration_form(context, REQUEST)[0]
            return [
                [question["name"] for question in self.get_request_form(features).questions],
                [question.name for question in get_ordered_registration_questions(context, applicable=REQUEST)],
                [row[list(headers).index("name")] for row in rows],
            ]

        self.assertEqual(orders(BOTH), [["Second", "First"]] * 3)
        self.assertEqual(orders([SECTIONS]), [["First", "Second"]] * 3)

    def test_setting_shown_only_with_sections_feature(self) -> None:
        """Test that the request sections setting is offered only when the sections feature is on."""
        event = self.get_event()
        for features, expected in (([SECTIONS], True), ([], False)):
            context = {"features": features, "association_id": event.association_id}
            form = OrgaConfigForm(instance=event, context=context)
            self.assertEqual("registration_reg_que_request_sections" in form.fields, expected)

    def test_request_form_shows_question_images(self) -> None:
        """Test that the request form shows the question images, with the confirmation checkbox first."""
        self.create_request_question("Costume", order=1)
        questions = get_cached_form_questions(self.get_event().id, REQUEST, [])
        questions[0]["profile_thumb_url"] = "/media/costume.jpg"

        with patch("larpmanager.forms.registration.get_cached_form_questions", return_value=questions):
            form = self.get_request_form([])

        self.assertEqual(list(form.profiles.values()), ["/media/costume.jpg"])
        self.assertEqual(next(iter(form.fields)), "confirm")

    def test_registration_type_of_question(self) -> None:
        """Test the form type used by the edit links of the Sections page."""
        self.assertEqual(RegistrationQuestion(applicable=REQUEST).registration_type, "request")
