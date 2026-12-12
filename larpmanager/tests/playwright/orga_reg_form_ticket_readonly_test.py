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
Test: Read only ticket question.
Verifies that the organizer can set the ticket question of the registration form as read only.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.models.form import QuestionStatus, RegistrationQuestion, RegistrationQuestionType
from larpmanager.tests.utils import get_modal_iframe, go_to, login_orga, save_modal, sidebar

pytestmark = pytest.mark.e2e


def test_orga_reg_form_ticket_readonly(pw_page: Any) -> None:
    """The status of the ticket question is shown in the editor, without the hidden choice."""
    page, live_server, _ = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "test/manage")
    sidebar(page, "Form")

    page.locator('[id="u1"]').locator(".fa-edit").click()
    edit_iframe = get_modal_iframe(page)
    status = edit_iframe.locator("#id_status")
    # Let the editor script show or hide the fields of the question type
    page.wait_for_timeout(1000)
    expect(edit_iframe.locator("#id_status_tr")).to_be_visible()
    expect(status.locator('option[value="h"]')).to_have_count(0)
    status.select_option(QuestionStatus.DISABLED)
    save_modal(page, edit_iframe)

    question = RegistrationQuestion.objects.get(event__slug="test", typ=RegistrationQuestionType.TICKET)
    assert question.status == QuestionStatus.DISABLED
