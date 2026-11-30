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

"""Tests for character references with numbers sharing a prefix (e.g. @10 and @101)."""

from larpmanager.models.event import Run
from larpmanager.templatetags.show_tags import _replace_reference, replace_chars, show_char
from larpmanager.tests.unit.base import BaseTestCase


class TestCharReferenceDigits(BaseTestCase):
    """A reference must match the whole number, never a prefix of a longer one."""

    def test_replace_reference_skips_longer_number(self) -> None:
        """'@10' does not match inside '@101'."""
        assert _replace_reference("@101 and @10.", "@10", "Bob") == "@101 and Bob."

    def test_replace_reference_literal_replacement(self) -> None:
        """Backslashes in the replacement are kept literally."""
        assert _replace_reference("#5", "#5", r"A\1B") == r"A\1B"

    def test_replace_chars_three_digits(self) -> None:
        """Every reference style resolves to the right character with three digit numbers."""
        context = {"max_ch_number": 101, "chars": {10: {"name": "Bob Ten"}, 101: {"name": "Alice Hundred"}}}
        result = replace_chars(context, "#101 @101 ^101 #10 @10 ^10")
        assert result == "Alice Hundred Alice Hundred Alice Bob Ten Bob Ten Bob"

    def test_replace_chars_missing_long_number(self) -> None:
        """An unknown three digit reference is left untouched instead of matching a shorter one."""
        context = {"max_ch_number": 10, "chars": {10: {"name": "Bob"}}}
        assert replace_chars(context, "@101 @10") == "@101 Bob"


class TestHiddenCharReference(BaseTestCase):
    """References to hidden characters do not leak them to players."""

    def setUp(self) -> None:
        """Create an event with a visible #10 and a hidden #101."""
        super().setUp()
        event = self.create_event()
        self.run = Run.objects.filter(event=event).first() or self.create_run(event=event)
        self.visible = self.character(event=event, number=10, name="Marwyn")
        self.hidden = self.character(event=event, number=101, name="Tybrus Beesbury", hide=True)

    def _context(self, **extra: object) -> dict:
        """Build a render context where only the visible character is cached."""
        context = {
            "chars": {10: {"name": "Marwyn", "uuid": self.visible.uuid}},
            "association_slug": self.run.event.association.slug,
            "event": self.run.event,
        }
        context.update(extra)
        return context

    def test_player_sees_unknown_character(self) -> None:
        """Player pages show a placeholder, not the hidden name nor the shorter #10."""
        result = str(show_char(self._context(), "Lord @101 met @10", self.run, 0))
        assert "[Unknown character]" in result
        assert "Tybrus" not in result
        assert "Marwyn1" not in result
        assert "Marwyn</a>" in result

    def test_orga_sees_hidden_name(self) -> None:
        """Organizer pages show the hidden name with a marker."""
        result = str(show_char(self._context(orga_page=1), "Lord @101 and ^101", self.run, 0))
        assert result.count("hidden_char") == 2
        assert "Tybrus Beesbury" in result
        assert "unknown_char" not in result

    def test_nonexistent_number_untouched(self) -> None:
        """A number with no character at all is left as written."""
        result = str(show_char(self._context(), "Room @555", self.run, 0))
        assert "@555" in result
