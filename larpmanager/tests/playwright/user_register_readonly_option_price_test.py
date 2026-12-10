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
Test: Registration summary with a read only paid option.
Verifies that the updated total still counts the price of an option chosen in a question
that became read only.
"""

from typing import Any

import pytest

from larpmanager.models.event import Event
from larpmanager.models.form import QuestionStatus, RegistrationOption, RegistrationQuestion
from larpmanager.models.registration import RegistrationTicket
from larpmanager.tests.utils import _wait_lm_ready, expect_normalized, go_to, login_orga, submit_register

pytestmark = pytest.mark.e2e


def test_user_register_readonly_option_price(pw_page: Any) -> None:
    """The summary total counts the 20 of a read only option next to the ticket price of 75."""
    page, live_server, _ = pw_page

    event = Event.objects.get(slug="test")
    RegistrationTicket.objects.filter(event=event).update(price=75)
    question = RegistrationQuestion.objects.create(event=event, typ="s", name="Tables", order=50)
    RegistrationOption.objects.create(event=event, question=question, name="Table", price=20, order=1)

    login_orga(page, live_server)
    go_to(page, live_server, "/test/register")
    _wait_lm_ready(page)
    page.locator(f"#id_que_{question.uuid}").get_by_text("Table", exact=True).click()
    submit_register(page)

    question.status = QuestionStatus.DISABLED
    question.save()

    go_to(page, live_server, "/test/register")
    _wait_lm_ready(page)
    page.get_by_role("button", name="Continue").click()
    expect_normalized(page, page.locator("#riepilogo"), "95€")
