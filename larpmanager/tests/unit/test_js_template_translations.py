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

"""Tests that the texts of the JavaScript templates are translated."""

from __future__ import annotations

from django.template.loader import render_to_string
from django.utils import translation


def test_mandatory_js_translated() -> None:
    """The messages of the mandatory fields check are rendered in the active language."""
    with translation.override("de"):
        script = render_to_string("elements/form/mandatory.js", {})
    assert "Bitte wähle einen Wert aus" in script
    assert "Bitte fülle dieses Feld aus" in script
    assert "Please select a value" not in script


def test_auto_save_js_translated() -> None:
    """The restored draft banner is rendered in the active language."""
    with translation.override("de"):
        script = render_to_string("elements/form/user-auto-save.js", {})
    assert "Ein nicht gespeicherter Entwurf wurde wiederhergestellt" in script
    assert "unsaved draft" not in script
