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

"""Test: home page cards play the video of their guide, and the home page shows the reel and screenshots."""

import re
from typing import Any

import pytest
from django.core.cache import cache
from playwright.sync_api import expect

from larpmanager.cache.larpmanager import cache_larpmanager_home_key
from larpmanager.models.larpmanager import LarpManagerGuide, LarpManagerText
from larpmanager.tests.utils import login_orga

pytestmark = pytest.mark.e2e


def test_home_guide_video(pw_page: Any) -> None:
    """A card with a guide video opens it in a popup; a card without one links the guide."""
    page, live_server, _context = pw_page

    LarpManagerGuide.objects.all().delete()
    LarpManagerGuide.objects.create(
        number=1, title="Casting", slug="assign", video_id="abc-DEF_123", text="<p>Text</p>", published=True
    )
    LarpManagerGuide.objects.create(number=2, title="Campaigns", slug="campaign", text="<p>Text</p>", published=True)
    texts = {
        "whofor_title": "How do you run your larp?",
        "whofor1_tab": "Campaigns",
        "whofor3_tab": "Nordic and chamber larps",
        "screens_title": "What it looks like",
    }
    for name, value in texts.items():
        LarpManagerText.objects.update_or_create(name=name, defaults={"value": value})
    cache.delete(cache_larpmanager_home_key())

    # Reach the main site, where the home page lives
    login_orga(page, live_server)
    page.goto(f"{live_server}/debug/")
    page.goto(f"{live_server}/")

    # Only the guide with a video offers it, the other card links the guide page
    expect(page.locator(".home-style-watch")).to_have_count(1)
    campaign = page.locator(".home-style-card", has_text="Campaigns").first
    expect(campaign.get_by_role("link", name="Guide: Campaigns")).to_have_attribute("href", "/guide/campaign/")

    # Clicking anywhere on the card opens the video, loaded only on request, with a link to the guide
    frame = page.locator("#guide-video-frame")
    expect(frame).not_to_have_attribute("src", "https://www.youtube-nocookie.com/embed/abc-DEF_123?autoplay=1")
    page.locator(".home-style-card", has_text="Nordic and chamber larps").click()
    expect(page.locator("#guide-video-modal")).to_be_visible()
    expect(page.locator("#guide-video-title")).to_have_text("Casting")
    expect(frame).to_have_attribute("src", "https://www.youtube-nocookie.com/embed/abc-DEF_123?autoplay=1")
    expect(page.locator("#guide-video-link")).to_have_attribute("href", "/guide/assign/")

    # Closing unloads the player
    page.locator("#guide-video-close").click()
    expect(page.locator("#guide-video-modal")).to_be_hidden()
    expect(frame).to_have_attribute("src", "about:blank")

    # The reel and the screenshots are static files
    expect(page.locator("video.home-reel")).to_have_attribute("src", re.compile(r"^/static/home/reel-v\d+\.mp4$"))
    expect(page.locator("#screenStrip img")).to_have_count(7)
    expect(page.locator("#screenStrip img").first).to_have_attribute("src", "/static/home/event-signup.webp")
