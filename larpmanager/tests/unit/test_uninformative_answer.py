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

"""Tests for detection of placeholder answers in nothing-to-report profile fields."""

from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.users.member import is_uninformative_answer


class TestUninformativeAnswer(BaseTestCase):
    """Placeholder answers are detected, real information is kept."""

    def test_placeholders_detected(self) -> None:
        """Empty, punctuation-only and 'nothing' answers in several languages are uninformative."""
        for text in [
            None,
            "",
            "  ",
            "-",
            "/",
            "No",
            "no.",
            "N/A",
            "NONE",
            "I don't have any",
            "Nessuna!",
            "Rien \u00e0 signaler",
        ]:
            assert is_uninformative_answer(text), text

    def test_information_kept(self) -> None:
        """Answers with content are kept, even when they start with a negation."""
        for text in ["vegan", "no gluten", "nessun problema, ma epilessia", "celiac", "\u6709\u8fc7\u654f"]:
            assert not is_uninformative_answer(text), text
