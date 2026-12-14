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

"""Tests for the first guide video shown to organizations in lite mode."""

from __future__ import annotations

from django.template.loader import render_to_string

from larpmanager.models.larpmanager import LarpManagerGuide
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.association import FIRST_GUIDE_SLUG, get_first_guide_video_id

VIDEO_ID = "abcDEF12345"


class TestFirstGuideVideo(BaseTestCase):
    """The video of the first guide is offered on the dashboard and activation page in lite mode."""

    @staticmethod
    def set_guide(video_id: str | None, *, published: bool = True) -> None:
        """Create or update the first guide with the given video."""
        LarpManagerGuide.objects.update_or_create(
            slug=FIRST_GUIDE_SLUG,
            defaults={"title": "Your first event", "video_id": video_id, "published": published},
        )

    def test_video_id_of_published_guide(self) -> None:
        """The id of the published guide is returned."""
        self.set_guide(VIDEO_ID)
        assert get_first_guide_video_id() == VIDEO_ID

    def test_no_video_without_id(self) -> None:
        """A guide without video, or unpublished, gives no id."""
        self.set_guide(None)
        assert get_first_guide_video_id() == ""
        self.set_guide("")
        assert get_first_guide_video_id() == ""
        self.set_guide(VIDEO_ID, published=False)
        assert get_first_guide_video_id() == ""

    def test_lite_mode_notice_links_video(self) -> None:
        """The lite mode notice of the dashboard links the video, only when there is one."""
        template = "larpmanager/manage/widgets/demo.html"
        html = render_to_string(template, {"lite_mode": True, "progress": 50, "first_guide_video_id": VIDEO_ID})
        assert f'data-video-id="{VIDEO_ID}"' in html
        html = render_to_string(template, {"lite_mode": True, "progress": 50, "first_guide_video_id": ""})
        assert "guide-video-link" not in html
