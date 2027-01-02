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
Test: Registration summary with options named by a number.
Verifies that the updated total adds the option price, not the option name glued to it
(an option "2" costing 40 must add 40, not 240).
"""

from typing import Any

import pytest

from larpmanager.models.event import Event
from larpmanager.models.form import RegistrationOption, RegistrationQuestion
from larpmanager.models.registration import RegistrationTicket
from larpmanager.tests.utils import _wait_lm_ready, expect_normalized, go_to, login_orga

pytestmark = pytest.mark.e2e


def test_user_register_option_price(pw_page: Any) -> None:
    """The summary total of an option named "2" costing 40 adds 40 to the ticket price."""
    page, live_server, _ = pw_page

    event = Event.objects.get(slug="test")
    RegistrationTicket.objects.filter(event=event).update(price=75)
    question = RegistrationQuestion.objects.create(event=event, typ="s", name="Tables", order=50)
    for order, (name, price) in enumerate([("1", 20), ("2", 40)], start=1):
        RegistrationOption.objects.create(event=event, question=question, name=name, price=price, order=order)

    login_orga(page, live_server)
    go_to(page, live_server, "/test/register")
    _wait_lm_ready(page)

    page.locator(f"#id_que_{question.uuid}").get_by_text("2", exact=True).click()
    page.get_by_role("button", name="Continue").click()
    expect_normalized(page, page.locator("#riepilogo"), "115€")


def test_default_and_discount_option(pw_page: Any) -> None:
    """The preselected bed is included, and choosing home reduces the displayed total."""
    page, live_server, _ = pw_page
    event = Event.objects.get(slug="test")
    RegistrationTicket.objects.filter(event=event).update(price=75)
    question = RegistrationQuestion.objects.create(event=event, typ="s", name="Sleeping", order=50)
    RegistrationOption.objects.create(event=event, question=question, name="Bed", default=True, order=1)
    RegistrationOption.objects.create(event=event, question=question, name="Home", price=-20, order=2)

    login_orga(page, live_server)
    go_to(page, live_server, "/test/register")
    _wait_lm_ready(page)
    field = page.locator(f"#id_que_{question.uuid}")
    assert field.get_by_label("Bed").is_checked()
    field.get_by_text("Home", exact=True).click()
    page.get_by_role("button", name="Continue").click()
    expect_normalized(page, page.locator("#riepilogo"), "55€")
