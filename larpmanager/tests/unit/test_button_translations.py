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

"""Tests for translated button labels."""

from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string
from django.utils import translation


@pytest.mark.parametrize(
    ("language", "label"),
    [("de", "Senden"), ("en", "Submit"), ("it", "Invia")],
)
def test_upload_button_uses_active_language(language: str, label: str) -> None:
    """The upload button follows the active language, not the server language."""
    context = {
        "typ": "registration",
        "run": SimpleNamespace(search="Test", get_slug="test"),
        "csrf_token": "test",
    }
    with translation.override(language):
        html = render_to_string("larpmanager/orga/upload.html", context)
    assert f'type="submit" value="{label}"' in html


@pytest.mark.parametrize(
    ("language", "label"),
    [("de", "\u00dcbertragen"), ("en", "Transfer"), ("it", "Trasferisci")],
)
def test_inventory_transfer_button_uses_verb(language: str, label: str) -> None:
    """The transfer button is translated as an action, not the noun."""
    context = {
        "run": SimpleNamespace(search="Test", get_slug="test"),
        "inventory": SimpleNamespace(name="Item", id=1, uuid="1"),
        "pool_balances_list": [{"type": {"name": "Coins", "uuid": "2"}, "balance": {"amount": 5}}],
        "csrf_token": "test",
    }
    with translation.override(language):
        html = render_to_string("larpmanager/orga/ci/inventory.html", context)
    assert f">{label}</button>" in html


@pytest.mark.parametrize(
    ("language", "label"),
    [("de", "Seitenleiste ein- oder ausblenden"), ("en", "Toggle sidebar")],
)
def test_sidebar_button_has_translated_accessible_label(language: str, label: str) -> None:
    """Screen readers receive the sidebar button label in the active language."""
    with translation.override(language):
        html = render_to_string("elements/structure/sidebar-header.html", {})
    assert f'aria-label="{label}"' in html
