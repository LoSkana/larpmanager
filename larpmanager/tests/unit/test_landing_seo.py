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

"""Tests for the search engine metadata of the landing pages."""

from unittest.mock import MagicMock, PropertyMock

from larpmanager.models.larpmanager import LarpManagerBlog, LarpManagerGuide, LarpManagerTutorial
from larpmanager.models.utils import safe_image_url
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.urls.sitemap import _render_sitemap, larpmanager_sitemap
from larpmanager.views.larpmanager import set_seo, set_seo_texts


class TestSitemap(BaseTestCase):
    """Pages listed in the main site sitemap."""

    def test_lists_pages_with_last_modification(self) -> None:
        """Static pages, published guides, tutorials and visible posts are listed, drafts are not."""
        LarpManagerGuide.objects.create(number=1, title="Guide", slug="guide", published=True)
        LarpManagerGuide.objects.create(number=2, title="Draft", slug="draft", published=False)
        LarpManagerTutorial.objects.create(name="Tutorial", slug="tutorial", order=1)
        LarpManagerBlog.objects.create(title="Post", slug="post", published=True)

        xml = _render_sitemap(larpmanager_sitemap()).getvalue()

        assert "<loc>https://larpmanager.com/</loc>" in xml
        assert "https://larpmanager.com//" not in xml
        for path in ("guides/", "tutorials/", "concepts/", "discover/", "guide/guide/", "tutorials/tutorial/"):
            assert f"<loc>https://larpmanager.com/{path}</loc>" in xml
        assert "guide/draft/" not in xml
        assert "<loc>https://larpmanager.com/blog/post/</loc><lastmod>" in xml
        assert "<loc>https://larpmanager.com/blog/</loc>" in xml

    def test_blog_list_hidden_without_visible_posts(self) -> None:
        """The blog list is not listed when no post is visible."""
        LarpManagerBlog.objects.create(title="Draft", slug="draft", published=False)

        xml = _render_sitemap(larpmanager_sitemap()).getvalue()

        assert "https://larpmanager.com/blog/" not in xml


class TestSeoContext(BaseTestCase):
    """Title and description set by the landing views."""

    def test_texts_by_prefix(self) -> None:
        """Page title and description come from the texts with the given prefix, the home ones without."""
        context = {"texts": {"page_title": "Home", "meta_description": "Main", "blog_page_title": "Blog"}}
        set_seo_texts(context, "blog")
        assert context["seo_title"] == "Blog"
        assert context["seo_description"] == ""
        set_seo_texts(context, "")
        assert context["seo_title"] == "Home"
        assert context["seo_description"] == "Main"

    def test_article_description_is_plain_and_short(self) -> None:
        """The article description loses its markup and is cut to the length of search results."""
        context = {}
        set_seo(context, "Title", "<p>" + "word " * 100 + "</p>")
        assert "<p>" not in context["seo_description"]
        assert len(context["seo_description"]) <= 155
        assert context["og_type"] == "article"


class TestSafeImageUrl(BaseTestCase):
    """Url of images whose file may be missing."""

    def test_missing_file_gives_empty_url(self) -> None:
        """A missing source file gives an empty url instead of an error."""
        image = MagicMock()
        type(image).url = PropertyMock(side_effect=FileNotFoundError)
        assert safe_image_url(image) == ""
        assert safe_image_url(None) == ""

        image = MagicMock()
        image.url = "/media/photo.webp"
        assert safe_image_url(image) == "/media/photo.webp"
