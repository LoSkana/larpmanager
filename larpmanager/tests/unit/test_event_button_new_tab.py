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

"""Tests for the event navigation buttons opening in a new tab."""

from __future__ import annotations

from typing import Any

from larpmanager.cache.button import clear_event_button_cache, get_event_button_cache
from larpmanager.models.event import EventButton
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.nav import _add_extra_items


class TestEventButtonNewTab(BaseTestCase):
    """Test that the new tab option of the navigation buttons reaches the navigation."""

    def _items(self, event_id: int) -> list[dict[str, Any]]:
        """Return the navigation entries built from the buttons of the event."""
        items: list[dict[str, Any]] = []
        _add_extra_items(items, "test", set(), {"buttons": get_event_button_cache(event_id)}, None, None)
        return items

    def test_target_only_for_new_tab_buttons(self) -> None:
        """Buttons set to open in a new tab get target _blank, the others open in the same tab."""
        event = self.get_event()
        EventButton.objects.create(event=event, number=1, name="Rules", tooltip="Rules", link="https://example.com/rules")
        EventButton.objects.create(
            event=event, number=2, name="Shop", tooltip="Shop", link="https://example.com/shop", new_tab=True
        )
        clear_event_button_cache(event.id)

        targets = {item["label"]: item.get("target") for item in self._items(event.id)}
        assert targets == {"Rules": None, "Shop": "_blank"}

    def test_buttons_cached_without_flag(self) -> None:
        """Buttons cached before the new tab option open in the same tab."""
        items: list[dict[str, Any]] = []
        context = {"buttons": [("Rules", "Rules", "https://example.com/rules", "")]}
        _add_extra_items(items, "test", set(), context, None, None)
        assert "target" not in items[0]
