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

"""Tests for the lite mode access block on management pages."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import RequestFactory

from larpmanager.utils.core.checks import _check_lite_mode
from larpmanager.utils.core.exceptions import RedirectError


class TestLiteModeAccess:
    """Advanced management pages are blocked until the activation checklist is completed."""

    @staticmethod
    def _check(permission_slug: str | list[str] | None, *, lite_mode: bool = True) -> None:
        request = RequestFactory().get("/manage/")
        with patch("larpmanager.utils.core.checks.messages.error"):
            _check_lite_mode(request, {"lite_mode": lite_mode}, permission_slug)

    @pytest.mark.parametrize("slug", ["exe_features", "orga_features", "exe_config", "orga_character_form"])
    def test_advanced_page_redirects_home(self, slug: str) -> None:
        """Pages outside the lite set redirect to home."""
        with pytest.raises(RedirectError) as exc_info:
            self._check(slug)
        assert exc_info.value.view == "home"

    @pytest.mark.parametrize("slug", ["exe_events", "exe_methods", "orga_registration_form", "exe_activation"])
    def test_lite_page_allowed(self, slug: str) -> None:
        """Essential pages and the activation checklist stay reachable."""
        self._check(slug)

    def test_list_with_lite_slug_allowed(self) -> None:
        """A permission list is allowed if any of its slugs is in the lite set."""
        self._check(["exe_features", "exe_events"])

    def test_not_lite_mode_allowed(self) -> None:
        """Without lite mode every page is reachable."""
        self._check("exe_features", lite_mode=False)

    def test_no_permission_slug_allowed(self) -> None:
        """Pages without a permission slug (dashboard) are reachable."""
        self._check(None)
