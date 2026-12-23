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
Test: EasyVerein login button on mobile browsers.
Verifies that the button stays visible on mobile browsers other than Chrome (only Google needs Chrome).
"""

from typing import Any

import pytest
from playwright.sync_api import expect

from larpmanager.cache.config import save_single_config
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.association import Association
from larpmanager.models.base import Feature
from larpmanager.utils.services.easyverein.client import encrypt_easyverein_token

pytestmark = pytest.mark.e2e

IPHONE_SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)


def test_user_easyverein_login_mobile(pw_page: Any) -> None:
    page, live_server, _ = pw_page

    # The organization sets the client of its own EasyVerein login application
    association = Association.objects.get()
    feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
    association.features.add(feature)
    reset_association_features(association.id)
    save_single_config(association, "easyverein_oidc_client_id", "client")
    save_single_config(association, "easyverein_oidc_secret", encrypt_easyverein_token(association.id, "secret"))

    context = page.context.browser.new_context(user_agent=IPHONE_SAFARI)
    mobile_page = context.new_page()
    try:
        mobile_page.goto(f"{live_server}/login/")
        expect(mobile_page.locator("#easyverein_login")).to_be_visible()
    finally:
        context.close()
