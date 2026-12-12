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

"""Tests for blog post visibility by publication date"""

from datetime import timedelta

from django.core.cache import cache
from django.utils.timezone import localdate

# Import signals module to register signal handlers
import larpmanager.models.signals  # noqa: F401
from larpmanager.cache.larpmanager import RECENT_BLOG_DAYS, get_recent_blogs
from larpmanager.models.larpmanager import LarpManagerBlog
from larpmanager.tests.unit.base import BaseTestCase


class TestRecentBlogs(BaseTestCase):
    """Test which blog posts are visible and listed as recent"""

    def setUp(self) -> None:
        """Clear cache before each test."""
        super().setUp()
        cache.clear()

    def _post(self, slug: str, days_ago: int, *, published: bool = True) -> LarpManagerBlog:
        """Create a blog post dated the given number of days before today."""
        return LarpManagerBlog.objects.create(
            title=slug,
            slug=slug,
            published=published,
            publication_date=localdate() - timedelta(days=days_ago),
        )

    def test_future_and_unpublished_posts_are_hidden(self) -> None:
        """Posts dated in the future or not published are not visible."""
        self._post("today", 0)
        self._post("future", -5)
        self._post("draft", 1, published=False)

        self.assertEqual(list(LarpManagerBlog.visible().values_list("slug", flat=True)), ["today"])

    def test_recent_posts_newest_first_and_limited(self) -> None:
        """The three newest visible posts are listed, newest first."""
        for days_ago in (1, 10, 20, 30):
            self._post(f"post{days_ago}", days_ago)
        self._post("future", -3)

        self.assertEqual([post["slug"] for post in get_recent_blogs()], ["post1", "post10", "post20"])

    def test_no_recent_posts_when_newest_is_old(self) -> None:
        """Nothing is listed when the newest visible post is older than the recent window."""
        self._post("old", RECENT_BLOG_DAYS + 1)

        self.assertEqual(get_recent_blogs(), [])

    def test_saving_a_post_refreshes_recent_posts(self) -> None:
        """A new post shows up at once, without waiting for the cache to expire."""
        self.assertEqual(get_recent_blogs(), [])

        self._post("fresh", 0)

        self.assertEqual([post["slug"] for post in get_recent_blogs()], ["fresh"])
