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

"""Tests for upload utility functions"""

from decimal import Decimal

import pytest
from django.db import DataError, transaction

from larpmanager.models.form import (
    BaseQuestionType,
    RegistrationOption,
    RegistrationQuestion,
    RegistrationQuestionType,
    WritingQuestion,
    WritingQuestionType,
)
from larpmanager.models.writing import Character
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.truncate_guard import truncate_on_save
from larpmanager.utils.io.upload import element_load
from larpmanager.utils.io.upload.forms import _questions_load


@pytest.mark.django_db(transaction=True)
class TestUploadFunctions(BaseTestCase):
    """Test cases for upload utility functions"""

    def test_element_load_character_without_campaign(self) -> None:
        """Test that characters are loaded in the event when no parent exists"""
        # Create event without parent
        event = self.create_event(name="Standalone Event", slug="standalone")
        member = self.get_member()

        # Prepare context for character upload
        context = {
            "association_id": self.get_association().id,
            "event": event,
            "typ": "character",
            "field_name": "name",
            "fields": {"name": "name"},
            "member": member,
        }

        # Prepare CSV row data
        csv_row = {"name": "Test Character"}

        # Load character
        result = element_load(context, csv_row, {})

        # Verify character was created successfully
        self.assertIn("OK", result)
        self.assertIn("Test Character", result)

        # Verify character exists in the event
        character = Character.objects.get(name="Test Character", event=event)
        self.assertEqual(character.event, event)

    def test_element_load_character_with_campaign(self) -> None:
        """Test that characters are loaded in parent event when event is part of campaign"""
        # Create parent event (campaign)
        parent_event = self.create_event(name="Campaign", slug="campaign")

        # Create child event with parent
        child_event = self.create_event(name="Campaign Chapter 1", slug="campaign-ch1", parent=parent_event)

        member = self.get_member()

        # Prepare context for character upload to child event
        context = {
            "association_id": self.get_association().id,
            "event": child_event,
            "typ": "character",
            "field_name": "name",
            "fields": {"name": "name"},
            "member": member,
        }

        # Prepare CSV row data
        csv_row = {"name": "Campaign Character"}

        # Load character
        result = element_load(context, csv_row, {})

        # Verify character was created successfully
        self.assertIn("OK", result)
        self.assertIn("Campaign Character", result)

        # Verify character exists in the PARENT event, not the child
        character = Character.objects.get(name="Campaign Character")
        self.assertEqual(character.event, parent_event)
        self.assertNotEqual(character.event, child_event)

    def test_element_load_character_campaign_with_independence(self) -> None:
        """Test that characters are loaded in child event when campaign independence is enabled"""
        from larpmanager.models.event import EventConfig

        # Create parent event (campaign)
        parent_event = self.create_event(name="Campaign", slug="campaign")

        # Create child event with parent
        child_event = self.create_event(name="Campaign Chapter 1", slug="campaign-ch1", parent=parent_event)

        # Enable campaign character independence on parent (campaign-level config)
        EventConfig.objects.create(event=parent_event, name="campaign_character_indep", value="True")

        member = self.get_member()

        # Prepare context for character upload to child event
        context = {
            "association_id": self.get_association().id,
            "event": child_event,
            "typ": "character",
            "field_name": "name",
            "fields": {"name": "name"},
            "member": member,
        }

        # Prepare CSV row data
        csv_row = {"name": "Independent Character"}

        # Load character
        result = element_load(context, csv_row, {})

        # Verify character was created successfully
        self.assertIn("OK", result)
        self.assertIn("Independent Character", result)

        # Verify character exists in the CHILD event due to independence setting
        character = Character.objects.get(name="Independent Character")
        self.assertEqual(character.event, child_event)
        self.assertNotEqual(character.event, parent_event)

    def test_element_load_character_update_in_campaign(self) -> None:
        """Test that updating a character in campaign updates the parent event character"""
        # Create parent event (campaign)
        parent_event = self.create_event(name="Campaign", slug="campaign")

        # Create child event with parent
        child_event = self.create_event(name="Campaign Chapter 1", slug="campaign-ch1", parent=parent_event)

        # Create existing character in parent event
        existing_character = self.character(event=parent_event, name="Existing Character", teaser="Old teaser")

        member = self.get_member()

        # Prepare context for character upload to child event
        context = {
            "association_id": self.get_association().id,
            "event": child_event,
            "typ": "character",
            "field_name": "name",
            "fields": {"name": "name", "teaser": "teaser"},
            "member": member,
        }

        # Prepare CSV row data with updated teaser
        csv_row = {"name": "Existing Character", "teaser": "New teaser"}

        # Load character (should update existing one)
        result = element_load(context, csv_row, {})

        # Verify character was updated successfully
        self.assertIn("OK", result)
        self.assertIn("Updated", result)

        # Verify character was updated in parent event
        existing_character.refresh_from_db()
        self.assertEqual(existing_character.teaser, "New teaser")
        self.assertEqual(existing_character.event, parent_event)

    def test_questions_load_keeps_computed_questions_separate(self) -> None:
        """Test that each computed row of the character form creates its own question."""
        event = self.create_event(name="Computed Event", slug="computed")
        context = {"event": event}

        for question_name in ("Hit Points", "Mana"):
            row = {"name": question_name, "typ": "c", "status": "optional", "applicable": "character"}
            result = _questions_load(context, row, is_registration=False)
            self.assertIn("OK", result)

        names = set(
            WritingQuestion.objects.filter(event=event, typ=WritingQuestionType.COMPUTED).values_list("name", flat=True)
        )
        self.assertEqual(names, {"Hit Points", "Mana"})

    def test_questions_load_matches_reserved_registration_types(self) -> None:
        """Test that reserved registration types are matched by type, not duplicated under another name."""
        event = self.create_event(name="Reserved Event", slug="reserved")
        context = {"event": event}

        row = {"name": "Biglietto", "typ": "ticket", "status": "optional"}
        result = _questions_load(context, row, is_registration=True)
        self.assertIn("Updated", result)

        tickets = RegistrationQuestion.objects.filter(event=event, typ=RegistrationQuestionType.TICKET)
        self.assertEqual(tickets.count(), 1)
        self.assertEqual(tickets.first().name, "Biglietto")

        row = {"name": "Donation", "typ": "pay_what_you_want", "status": "optional"}
        self.assertIn("Created", _questions_load(context, row, is_registration=True))
        row = {"name": "Free donation", "typ": "pay_what_you_want", "status": "optional"}
        self.assertIn("Updated", _questions_load(context, row, is_registration=True))
        self.assertEqual(RegistrationQuestion.objects.filter(event=event, typ=RegistrationQuestionType.PWYW).count(), 1)

    def test_questions_load_quantity_with_unit_price(self) -> None:
        """Test that quantity questions are imported with their maximum and unit price."""
        event = self.create_event(name="Quantity Event", slug="quantity")
        context = {"event": event}

        row = {"name": "Breakfast", "typ": "quantity", "status": "optional", "max_length": "4", "price": "8,50"}
        self.assertIn("Created", _questions_load(context, row, is_registration=True))

        question = RegistrationQuestion.objects.get(event=event, name="Breakfast")
        self.assertEqual(question.typ, BaseQuestionType.QUANTITY)
        self.assertEqual(question.max_length, 4)
        self.assertEqual(question.price, Decimal("8.50"))

        row = {"name": "Helper days", "typ": "quantity", "status": "optional", "max_length": "0", "price": "-5"}
        self.assertIn("ERR", _questions_load(context, row, is_registration=True))
        row["max_length"] = "3"
        self.assertIn("Created", _questions_load(context, row, is_registration=True))
        self.assertEqual(RegistrationQuestion.objects.get(event=event, name="Helper days").price, Decimal(-5))

        row = {"name": "Convention days", "typ": "quantity", "status": "optional", "applicable": "character"}
        self.assertIn("OK", _questions_load(context, row, is_registration=False))
        self.assertTrue(
            WritingQuestion.objects.filter(event=event, name="Convention days", typ=BaseQuestionType.QUANTITY).exists()
        )

    def test_questions_load_rejects_invalid_unit_price(self) -> None:
        """Test that a non numeric or too large unit price is reported without leaving a stray question behind."""
        event = self.create_event(name="Bad Price Event", slug="badprice")
        context = {"event": event}

        for price in ("abc", "123456789"):
            row = {"name": "Lunch", "typ": "quantity", "status": "optional", "max_length": "4", "price": price}
            result = _questions_load(context, row, is_registration=True)
            self.assertIn("ERR - invalid value", result)
            self.assertFalse(RegistrationQuestion.objects.filter(event=event, name="Lunch").exists())

    def test_questions_load_rejects_unknown_registration_type(self) -> None:
        """Test that an unknown type is rejected without leaving a stray question behind."""
        event = self.create_event(name="Unknown Type Event", slug="unknowntype")
        context = {"event": event}

        row = {"name": "Strange", "typ": "not-a-type", "status": "optional"}
        result = _questions_load(context, row, is_registration=True)
        self.assertIn("ERR", result)
        self.assertFalse(RegistrationQuestion.objects.filter(event=event, name="Strange").exists())

    def test_truncate_on_save_cuts_long_values_and_warns(self) -> None:
        """Test that values longer than their column are stored up to the limit while the guard is active"""
        event = self.create_event(name="Truncate Event", slug="truncate")
        question = RegistrationQuestion.objects.create(event=event, name="Question")

        with truncate_on_save() as warnings:
            option = RegistrationOption.objects.create(
                event=event, question=question, name="Option", description="d" * 700
            )

        option.refresh_from_db()
        self.assertEqual(len(option.description), 500)
        self.assertEqual(len(warnings), 1)
        self.assertIn("description truncated to 500 characters (was 700)", warnings[0])

        # Outside the guard the database still rejects the value
        option.description = "d" * 700
        with self.assertRaises(DataError), transaction.atomic():
            option.save()
