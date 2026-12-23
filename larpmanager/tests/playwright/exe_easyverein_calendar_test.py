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

"""
Test: Sessions published in the EasyVerein calendar.
Verifies the calendar configuration, and that saving a visible session publishes it and
cancelling it marks the calendar event as cancelled.
"""

import re
from datetime import date
from typing import Any
from unittest.mock import patch

import pytest

from larpmanager.models.event import DevelopStatus, Run
from larpmanager.tests.utils import go_to, login_orga, submit_confirm
from larpmanager.utils.services.easyverein.client import EasyvereinClient

pytestmark = pytest.mark.e2e


def test_exe_easyverein_calendar(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    with (
        patch.object(EasyvereinClient, "post", autospec=True, return_value={"id": 700}) as mock_post,
        patch.object(EasyvereinClient, "patch", autospec=True, return_value={}) as mock_patch,
        patch.object(EasyvereinClient, "get", autospec=True, return_value={"id": 700, "canceled": False}),
    ):
        login_orga(page, live_server)
        go_to(page, live_server, "/manage/features/easyverein/on")

        go_to(page, live_server, "/manage/config")
        page.locator("#main_form").get_by_role("link", name=re.compile(r"^EasyVerein")).click()
        page.locator("#id_easyverein_api_token").fill("token")
        page.locator("#id_easyverein_calendar_id").fill("42")
        submit_confirm(page)

        # The sessions already visible are published as soon as the calendar is set
        path, payload = mock_post.call_args.args[1:]
        assert path == "event"
        assert payload["calendar"] == 42

        run = Run.objects.get(event__slug="test", number=1)
        run.start = date(2027, 5, 1)
        run.end = date(2027, 5, 3)
        run.development = DevelopStatus.SHOW
        run.save()

        path, payload = mock_patch.call_args.args[1:]
        assert path == "event/700"
        assert payload["start"] == "2027-05-01T00:00:00"

        run.development = DevelopStatus.CANC
        run.save()
        path, payload = mock_patch.call_args.args[1:]
        assert path == "event/700"
        assert payload["canceled"]
