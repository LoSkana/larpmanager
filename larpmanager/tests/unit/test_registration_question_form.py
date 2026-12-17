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

from http import HTTPStatus
from unittest.mock import patch

import pytest
from django import forms
from django.core.cache import cache
from django.http import Http404, HttpResponse
from django.test import RequestFactory
from django.urls import reverse

from larpmanager.cache.config import save_single_config
from larpmanager.cache.question import get_cached_registration_questions
from larpmanager.forms.registration import (
    DebriefForm,
    MatchmakerForm,
    OrgaRegistrationQuestionForm,
    OrgaRegistrationSectionForm,
    RegistrationForm,
    RequestApprovalForm,
)
from larpmanager.models.base import Feature
from larpmanager.models.form import BaseQuestionType, RegistrationQuestion, RegistrationQuestionApplicable
from larpmanager.models.registration import Registration, RegistrationSection
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.copy import copy_registration
from larpmanager.utils.edit.orga import _check_registration_type_element
from larpmanager.utils.edit.orga_action import OrgaAction
from larpmanager.utils.registrations.questions import get_ordered_registration_questions
from larpmanager.views.orga import form as orga_form_views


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

    def test_min_length_saved_and_checked_against_max_length(self) -> None:
        """The minimum length is saved, empty means 0, and it cannot be above the maximum length."""
        event = self.get_event()
        question = RegistrationQuestion.objects.create(event=event, name="Breakfast", typ=BaseQuestionType.QUANTITY)
        context = {"event": event, "run": self.get_run(), "features": []}
        data = {"name": "Breakfast", "typ": BaseQuestionType.QUANTITY, "status": "o", "max_length": 3}

        form = OrgaRegistrationQuestionForm(data={**data, "min_length": 4}, instance=question, context=context)
        self.assertFalse(form.is_valid())
        self.assertIn("min_length", form.errors)

        form = OrgaRegistrationQuestionForm(data={**data, "min_length": 1}, instance=question, context=context)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().min_length, 1)

        form = OrgaRegistrationQuestionForm(data={**data, "min_length": ""}, instance=question, context=context)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().min_length, 0)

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
REGISTRATION = RegistrationQuestionApplicable.REGISTRATION
MATCHMAKER = RegistrationQuestionApplicable.MATCHMAKER
REQUEST = RegistrationQuestionApplicable.REQUEST
DEBRIEF = RegistrationQuestionApplicable.DEBRIEF
FORMS = (REGISTRATION, REQUEST, MATCHMAKER, DEBRIEF)
FORM_FEATURES = [SECTIONS, "matchmaker", "debrief"]


@pytest.mark.django_db
class TestFormSections(BaseTestCase):
    """Test that every form (registration, request, matchmaker, debrief) has its own sections."""

    def setUp(self) -> None:
        """Start from an empty cache, as cached features outlive the rolled back data."""
        super().setUp()
        cache.clear()

    def enable_sections(self) -> None:
        """Activate the Sections feature on the event."""
        event = self.get_event()
        feature, _created = Feature.objects.get_or_create(slug=SECTIONS, defaults={"name": "Sections"})
        event.features.add(feature)
        cache.clear()

    def create_section(self, name: str, applicable: str, order: int = 1) -> RegistrationSection:
        """Create a section of the given form."""
        return RegistrationSection.objects.create(
            event=self.get_event(), name=name, description=f"{name} intro", order=order, applicable=applicable
        )

    def create_question(
        self, name: str, applicable: str, section: RegistrationSection | None = None, order: int = 1
    ) -> RegistrationQuestion:
        """Create a text question of the given form."""
        return RegistrationQuestion.objects.create(
            event=self.get_event(),
            name=name,
            typ=BaseQuestionType.TEXT,
            applicable=applicable,
            section=section,
            order=order,
        )

    def question_context(self, applicable: str | None, features: list[str]) -> dict:
        """Build the context of the question editor for a form."""
        context = {
            "event": self.get_event(),
            "run": self.get_run(),
            "features": features,
            "elementTyp": RegistrationQuestion,
        }
        if applicable:
            context["registration_typ"] = applicable
        return context

    def question_data(self, name: str, section: RegistrationSection) -> dict:
        """Build the post data of a text question placed in a section."""
        return {
            "event": self.get_event().uuid,
            "name": name,
            "typ": BaseQuestionType.TEXT,
            "section": str(section.uuid),
            "status": "o",
            "max_length": 100,
        }

    def player_form(self, applicable: str, features: list[str]) -> forms.Form:
        """Build the player-facing form of the given form type."""
        run = self.get_run()
        member = self.get_member()
        context = {"event": run.event, "run": run, "features": features, "member": member, "currency_symbol": "EUR"}
        if applicable == REGISTRATION:
            return RegistrationForm(context=context, instance=Registration(run=run, member=member))
        form_class = {REQUEST: RequestApprovalForm, MATCHMAKER: MatchmakerForm, DEBRIEF: DebriefForm}[applicable]
        return form_class(instance=Registration(run=run, member=member), context=context)

    def section_request(self, path: str = "/") -> object:
        """Build a request of the organizer."""
        request = RequestFactory().get(path)
        request.user = self.get_user()
        return request

    def sections_context(self, features: list[str]) -> dict:
        """Build the context of the orga views."""
        run = self.get_run()
        return {
            "event": run.event,
            "run": run,
            "member": self.get_member(),
            "features": features,
            "association_id": run.event.association_id,
        }

    def test_section_field_by_form_and_feature(self) -> None:
        """Test that the section field is offered in all four forms with the feature on, and in none without it."""
        for applicable in FORMS:
            for features, expected in (([SECTIONS], True), ([], False)):
                with self.subTest(applicable=applicable, features=features):
                    form = OrgaRegistrationQuestionForm(context=self.question_context(applicable, features))
                    self.assertEqual("section" in form.fields, expected)

    def test_section_dropdown_offers_only_sections_of_the_form(self) -> None:
        """Test that the section dropdown of a form lists the sections of that form only."""
        sections = {applicable: self.create_section(f"{applicable} section", applicable) for applicable in FORMS}

        for applicable in FORMS:
            with self.subTest(applicable=applicable):
                form = OrgaRegistrationQuestionForm(context=self.question_context(applicable, [SECTIONS]))
                self.assertEqual(list(form.fields["section"].queryset), [sections[applicable]])

    def test_section_dropdown_of_saved_question_follows_its_form(self) -> None:
        """Test that a saved question is offered the sections of its own form, whatever the page it is opened in."""
        request_section = self.create_section("Request section", REQUEST)
        self.create_section("Registration section", REGISTRATION)
        question = self.create_question("Experience", REQUEST, request_section)

        form = OrgaRegistrationQuestionForm(instance=question, context=self.question_context(None, [SECTIONS]))

        self.assertEqual(list(form.fields["section"].queryset), [request_section])
        self.assertEqual(form.initial["section"], request_section.uuid)

    def test_section_validation_rejects_section_of_another_form(self) -> None:
        """Test that a question cannot be saved in a section of another form, but can in one of its own."""
        sections = {applicable: self.create_section(f"{applicable} section", applicable) for applicable in FORMS}

        for applicable in FORMS:
            others = [section for other, section in sections.items() if other != applicable]
            context = self.question_context(applicable, FORM_FEATURES)
            for section in others:
                with self.subTest(applicable=applicable, section=section.applicable, valid=False):
                    form = OrgaRegistrationQuestionForm(data=self.question_data("Rejected", section), context=context)
                    self.assertFalse(form.is_valid())
                    self.assertIn("section", form.errors)

            with self.subTest(applicable=applicable, section=applicable, valid=True):
                form = OrgaRegistrationQuestionForm(
                    data=self.question_data(f"{applicable} question", sections[applicable]), context=context
                )
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.save().section, sections[applicable])

    def test_new_section_defaults_to_registration(self) -> None:
        """Test that sections created without a form stay on the registration form."""
        section = RegistrationSection.objects.create(event=self.get_event(), name="Legacy", order=1)

        self.assertEqual(section.applicable, REGISTRATION)

    def test_section_takes_the_form_of_the_page_and_keeps_it(self) -> None:
        """Test that a new section takes the form of its page, and editing it cannot change the form."""
        context = {
            "event": self.get_event(),
            "run": self.get_run(),
            "features": [SECTIONS],
            "elementTyp": RegistrationSection,
        }

        form = OrgaRegistrationSectionForm(
            data={"event": self.get_event().uuid, "name": "Gear"}, context={**context, "registration_typ": MATCHMAKER}
        )
        self.assertNotIn("applicable", form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        section = form.save()
        self.assertEqual(section.applicable, MATCHMAKER)

        form = OrgaRegistrationSectionForm(
            data={"event": self.get_event().uuid, "name": "Gear 2", "applicable": REQUEST},
            instance=section,
            context={**context, "registration_typ": REQUEST},
        )
        self.assertTrue(form.is_valid(), form.errors)
        section = form.save()
        section.refresh_from_db()
        self.assertEqual((section.name, section.applicable), ("Gear 2", MATCHMAKER))

    def test_player_forms_group_only_their_own_questions(self) -> None:
        """Test that each player form groups its questions into the sections of its own form."""
        self.enable_sections()
        for applicable in FORMS:
            section = self.create_section(f"{applicable} section", applicable)
            self.create_question(f"{applicable} question", applicable, section)

        for applicable in FORMS:
            with self.subTest(applicable=applicable):
                form = self.player_form(applicable, FORM_FEATURES)
                self.assertEqual(list(form.sections.values()), [f"{applicable} section"])
                self.assertEqual(form.section_descriptions, {f"{applicable} section": f"{applicable} section intro"})
                names = [question["name"] for question in form.questions]
                self.assertIn(f"{applicable} question", names)
                self.assertFalse({f"{other} question" for other in FORMS if other != applicable} & set(names))

    def test_player_form_orders_questions_by_section(self) -> None:
        """Test that the questions of a form follow the order of their sections."""
        self.enable_sections()
        later = self.create_section("Later", REQUEST, order=2)
        earlier = self.create_section("Earlier", REQUEST, order=1)
        self.create_question("In later", REQUEST, later)
        self.create_question("Free", REQUEST)
        self.create_question("In earlier", REQUEST, earlier)

        names = [question["name"] for question in get_cached_registration_questions(self.get_event().id, REQUEST)]

        self.assertEqual(names, ["Free", "In earlier", "In later"])

    def test_sections_left_out_without_the_feature(self) -> None:
        """Test that with the Sections feature off every form shows its questions without sections, by their order."""
        for applicable in FORMS:
            section = self.create_section(f"{applicable} section", applicable)
            self.create_question(f"{applicable} in section", applicable, section, order=10)
            self.create_question(f"{applicable} free", applicable, order=20)

        def names(applicable: str) -> list[str]:
            questions = get_cached_registration_questions(self.get_event().id, applicable)
            return [question["name"] for question in questions if question["name"].startswith(applicable)]

        for applicable in FORMS:
            with self.subTest(applicable=applicable, sections=False):
                form = self.player_form(applicable, ["matchmaker", "debrief"])
                self.assertEqual((form.sections, form.section_descriptions), ({}, {}))
                self.assertEqual(names(applicable), [f"{applicable} in section", f"{applicable} free"])

        self.enable_sections()
        for applicable in FORMS:
            with self.subTest(applicable=applicable, sections=True):
                form = self.player_form(applicable, FORM_FEATURES)
                self.assertEqual(list(form.sections.values()), [f"{applicable} section"])
                self.assertEqual(names(applicable), [f"{applicable} free", f"{applicable} in section"])

    def test_organizer_lists_follow_sections_only_with_the_feature(self) -> None:
        """Test that the organizer lists order the questions by section only with the Sections feature on."""
        section = self.create_section("Logistics", REQUEST)
        self.create_question("In section", REQUEST, section, order=10)
        self.create_question("Free", REQUEST, order=20)

        for features, expected in (([SECTIONS], ["Free", "In section"]), ([], ["In section", "Free"])):
            with self.subTest(features=features):
                context = {"event": self.get_event(), "features": features}
                questions = get_ordered_registration_questions(context, applicable=REQUEST)
                self.assertEqual([question.name for question in questions], expected)

    def test_request_form_mandatory_includes_confirmation(self) -> None:
        """Test that the request form checks its confirmation checkbox together with the mandatory questions."""
        form = self.player_form(REQUEST, [])

        self.assertEqual(form.mandatory[0], "id_confirm")

    def test_request_form_shows_question_images(self) -> None:
        """Test that the request form shows the question images, with the confirmation checkbox first."""
        self.create_question("Costume", REQUEST)
        questions = get_cached_registration_questions(self.get_event().id, REQUEST)
        questions[0]["profile_thumb_url"] = "/media/costume.jpg"

        with patch("larpmanager.forms.registration.get_cached_registration_questions", return_value=questions):
            form = self.player_form(REQUEST, [])

        self.assertEqual(list(form.profiles.values()), ["/media/costume.jpg"])
        self.assertEqual(next(iter(form.fields)), "confirm")

    def test_sections_list_shows_only_the_form_sections(self) -> None:
        """Test that the Sections page of a form lists the sections of that form only."""
        for applicable in FORMS:
            self.create_section(f"{applicable} section", applicable)
        context = self.sections_context(FORM_FEATURES)
        save_single_config(self.get_event(), "registration_approval_process", True)

        for applicable, slug in ((REGISTRATION, "registration"), (REQUEST, "request"), (DEBRIEF, "debrief")):
            with self.subTest(form=slug):
                with (
                    patch.object(orga_form_views, "check_event_context", return_value=dict(context)),
                    patch.object(orga_form_views, "render", return_value=HttpResponse()) as render,
                ):
                    orga_form_views.orga_registration_sections(self.section_request(), "test", slug)
                shown = render.call_args.args[2]
                self.assertEqual([section.name for section in shown["list"]], [f"{applicable} section"])
                self.assertEqual(shown["typ"], slug)

    def test_request_sections_page_shows_shared_requests_note(self) -> None:
        """Test that the request Sections page tells when another event handles the signup requests."""
        context = self.sections_context(FORM_FEATURES)
        save_single_config(self.get_event(), "registration_approval_process", True)
        owner_run = self.get_run()

        for slug, owner in (("request", owner_run), ("request", None), ("registration", owner_run)):
            with self.subTest(form=slug, owner=bool(owner)):
                with (
                    patch.object(orga_form_views, "check_event_context", return_value=dict(context)),
                    patch.object(orga_form_views, "render", return_value=HttpResponse()) as render,
                    patch.object(orga_form_views, "get_requests_owner_run", return_value=owner),
                    patch.object(orga_form_views, "get_pointing_event_names", return_value="Other event"),
                ):
                    orga_form_views.orga_registration_sections(self.section_request(), "test", slug)
                shown = render.call_args.args[2]
                if slug != "request":
                    self.assertNotIn("requests_owner_run", shown)
                elif owner:
                    self.assertEqual(shown["requests_owner_run"], owner)
                else:
                    self.assertEqual(shown["requests_pointing_events"], "Other event")

    def test_sections_page_rejects_unavailable_form(self) -> None:
        """Test that the Sections page of a form that is not active for the event is not found."""
        context = self.sections_context([SECTIONS])

        for slug in ("matchmaker", "debrief", "request", "new", "unknown"):
            with (
                self.subTest(form=slug),
                patch.object(orga_form_views, "check_event_context", return_value=dict(context)),
            ):
                with self.assertRaises(Http404):
                    orga_form_views.orga_registration_sections(self.section_request(), "test", slug)

    def test_old_sections_url_redirects_to_registration(self) -> None:
        """Test that the Sections page without a form redirects to the one of the registration form."""
        response = orga_form_views.orga_registration_sections(self.section_request("/test/manage/sections/"), "test")

        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertEqual(
            response.url,
            reverse("orga_registration_sections", kwargs={"event_slug": "test", "registration_type": "registration"}),
        )
        self.assertEqual(response.url, "/test/manage/sections/registration/")
        self.assertEqual(reverse("orga_registration_sections", args=["test"]), "/test/manage/sections/")

    def test_section_urls_carry_the_form(self) -> None:
        """Test the URLs to create, edit and delete the sections of a form."""
        uuid = "abc123"
        self.assertEqual(
            reverse("orga_registration_sections_new", args=["test", "request"]), "/test/manage/sections/request/new/"
        )
        self.assertEqual(
            reverse("orga_registration_sections_edit", args=["test", "request", uuid]),
            f"/test/manage/sections/request/{uuid}/edit/",
        )
        self.assertEqual(
            reverse("orga_registration_sections_delete", args=["test", "request", uuid]),
            f"/test/manage/sections/request/{uuid}/delete/",
        )

    def test_section_actions_check_the_form_of_the_section(self) -> None:
        """Test that a section can be changed only from the page of its own form."""
        section = self.create_section("Gear", MATCHMAKER)
        action_data = OrgaAction.REGISTRATION_SECTIONS.config

        context = {"event": self.get_event(), "features": ["matchmaker"]}
        _check_registration_type_element(context, action_data, "matchmaker", str(section.uuid))
        self.assertEqual((context["registration_typ"], context["redirect_args"]), (MATCHMAKER, ("matchmaker",)))

        context = {"event": self.get_event(), "features": ["matchmaker"]}
        with self.assertRaises(Http404):
            _check_registration_type_element(context, action_data, "registration", str(section.uuid))

        context = {"event": self.get_event(), "features": []}
        with self.assertRaises(Http404):
            _check_registration_type_element(context, action_data, "matchmaker", None)

    def test_copy_keeps_sections_of_each_form_apart(self) -> None:
        """Test that copying the questions of a form brings only the sections of that form, with their form."""
        source = self.get_event()
        target = self.create_event(name="Target", slug="target")
        for applicable in (REGISTRATION, MATCHMAKER):
            section = self.create_section("Shared name", applicable)
            self.create_question(f"{applicable} question", applicable, section)
        target_section = RegistrationSection.objects.create(event=target, name="Shared name", applicable=REGISTRATION)

        copy_registration(target.id, source.id, ["matchmaker_question"], {})

        target_sections = RegistrationSection.objects.filter(event=target)
        self.assertCountEqual(
            [(section.name, section.applicable) for section in target_sections],
            [("Shared name", REGISTRATION), ("Shared name", MATCHMAKER)],
        )
        target_section.refresh_from_db()
        self.assertEqual(target_section.applicable, REGISTRATION)
        copied = RegistrationQuestion.objects.get(event=target, applicable=MATCHMAKER)
        self.assertEqual((copied.applicable, copied.section.applicable), (MATCHMAKER, MATCHMAKER))

    def test_registration_type_of_question(self) -> None:
        """Test the form type used by the edit links of the Sections page."""
        self.assertEqual(RegistrationQuestion(applicable=REQUEST).registration_type, "request")
