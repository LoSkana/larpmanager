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
Test: Profile of a member linked to EasyVerein.
Verifies that the fields synchronized from EasyVerein are read-only, and that the profile can still be saved.
"""

import json
from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.cache.config import save_single_config
from larpmanager.models.member import Member
from larpmanager.tests.utils import go_to, login_orga, submit, submit_confirm

pytestmark = pytest.mark.e2e


def test_user_easyverein_profile(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    login_orga(page, live_server)

    go_to(page, live_server, "/manage/features/easyverein/on")
    go_to(page, live_server, "/manage/profile")
    page.locator("#id_residence_address").select_option("m")
    page.locator("#id_diet").select_option("o")
    submit_confirm(page)

    # Link the organizer to an EasyVerein member, as done at login
    member = Member.objects.get(user__email="orga@test.it")
    Member.objects.filter(pk=member.pk).update(
        name="Erika", surname="Muster", residence_address="CH|CH-BE|Bern|3000|Musterweg|12a"
    )
    save_single_config(member, "easyverein_member_id", "1001")
    save_single_config(member, "easyverein_fields", json.dumps(["name", "residence_address"]))

    go_to(page, live_server, "/profile")
    expect(page.locator("#id_name")).to_be_disabled()
    expect(page.locator("#id_residence_address_0")).to_be_disabled()
    expect(page.get_by_text("Managed in EasyVerein").first).to_be_visible()
    # Not provided by EasyVerein: the member can correct it
    expect(page.locator("#id_surname")).to_be_enabled()

    # Other fields stay editable, and the profile is saved with the locked values
    page.locator("#id_diet").fill("vegetarian")
    authorisation = page.get_by_role("checkbox", name="Authorisation")
    if authorisation.count():
        authorisation.check()
    submit(page)

    member.refresh_from_db()
    assert member.diet == "vegetarian"
    assert (member.name, member.surname) == ("Erika", "Muster")
    assert member.residence_address == "CH|CH-BE|Bern|3000|Musterweg|12a"
