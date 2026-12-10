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
Test: Removing all payment methods.
Verifies that an organization can uncheck its last payment method and save, and that the
page does not check wire transfer again afterwards.
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.models.association import Association
from larpmanager.tests.utils import go_to, login_orga, submit_confirm

pytestmark = pytest.mark.e2e


def test_exe_payment_methods_remove(pw_page: Any) -> None:
    """The last payment method can be removed."""
    page, live_server, _ = pw_page

    login_orga(page, live_server)
    go_to(page, live_server, "/manage/features/payment/on")

    go_to(page, live_server, "/manage/methods")
    wire = page.get_by_role("checkbox", name="Wire")
    wire.check()
    page.locator("#id_wire_descr").fill("test wire")
    page.locator("#id_wire_fee").fill("0")
    page.locator("#id_wire_payee").fill("test beneficiary")
    page.locator("#id_wire_iban").fill("test iban")
    page.locator("#id_wire_bic").fill("test bic")
    submit_confirm(page)

    association = Association.objects.get(slug="def")
    assert list(association.payment_methods.values_list("slug", flat=True)) == ["wire"]

    go_to(page, live_server, "/manage/methods")
    expect(wire).to_be_checked()
    wire.uncheck()
    submit_confirm(page)

    assert not association.payment_methods.exists()

    # The page shows the saved state, without checking wire transfer again
    go_to(page, live_server, "/manage/methods")
    expect(wire).not_to_be_checked()
