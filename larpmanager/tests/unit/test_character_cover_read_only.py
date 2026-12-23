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

"""Unit tests for the cover question of the character form when it is read only."""

import pytest
from django import forms
from django.core.cache import cache

from larpmanager.forms.character import CharacterForm
from larpmanager.models.form import QuestionApplicable, QuestionStatus, WritingQuestion, WritingQuestionType
from larpmanager.models.writing import Character, CharacterStatus
from larpmanager.tests.unit.base import BaseTestCase

# Path of a file that does not exist on the storage: reading it raises an error
MISSING_COVER = "character/cover/missing.png"


@pytest.mark.django_db
class TestCharacterCoverReadOnly(BaseTestCase):
    """Check that a read only cover is kept without reading its file."""

    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.run = self.get_run()
        self.event = self.run.event

        for order, typ in enumerate((WritingQuestionType.NAME, WritingQuestionType.COVER), start=1):
            WritingQuestion.objects.update_or_create(
                event=self.event,
                applicable=QuestionApplicable.CHARACTER,
                typ=typ,
                defaults={"name": typ, "order": order, "status": QuestionStatus.OPTIONAL},
            )

    def _set_cover_status(self, status: str) -> None:
        question = WritingQuestion.objects.get(
            event=self.event, applicable=QuestionApplicable.CHARACTER, typ=WritingQuestionType.COVER
        )
        question.status = status
        question.save()

    def _character(self, cover: str = "") -> Character:
        character = Character.objects.create(
            event=self.event, player=self.get_member(), name="Original", status=CharacterStatus.CREATION
        )
        if cover:
            Character.objects.filter(pk=character.pk).update(cover=cover)
            character = Character.objects.get(pk=character.pk)
        return character

    def _form(self, character: Character, data: dict | None = None) -> CharacterForm:
        context = {
            "event": self.event,
            "run": self.run,
            "member": self.get_member(),
            "features": {"character", "user_character", "cover"},
            "association_id": self.event.association_id,
        }
        return CharacterForm(data, instance=character, context=context)

    def _check_kept(self, status: str) -> None:
        self._set_cover_status(status)
        character = self._character(MISSING_COVER)

        form = self._form(character, {"name": "Renamed", "cover": "character/cover/forged.png"})
        assert form.is_valid(), form.errors
        form.save()

        character = Character.objects.get(pk=character.pk)
        assert character.name == "Renamed"
        assert character.cover.name == MISSING_COVER

    def test_locked_cover_kept_when_file_is_missing(self) -> None:
        self._check_kept(QuestionStatus.LOCKED)

    def test_disabled_cover_kept_when_file_is_missing(self) -> None:
        self._check_kept(QuestionStatus.DISABLED)

    def test_read_only_cover_links_the_file(self) -> None:
        self._set_cover_status(QuestionStatus.LOCKED)
        character = self._character(MISSING_COVER)

        field = self._form(character).fields["cover"]

        assert field.disabled
        assert character.cover.url in field.help_text

    def test_locked_cover_without_file_can_be_uploaded(self) -> None:
        self._set_cover_status(QuestionStatus.LOCKED)

        field = self._form(self._character()).fields["cover"]

        assert isinstance(field, forms.FileField)
        assert not field.disabled

    def test_disabled_cover_without_file_does_not_block_the_save(self) -> None:
        self._set_cover_status(QuestionStatus.DISABLED)
        character = self._character()

        form = self._form(character, {"name": "Renamed"})
        assert form.is_valid(), form.errors
        form.save()

        assert not Character.objects.get(pk=character.pk).cover
