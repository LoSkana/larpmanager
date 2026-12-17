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
from __future__ import annotations

import contextlib
import random
import re
from datetime import UTC, datetime, timedelta
from html import unescape

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count
from django.utils.timezone import localdate
from django.utils.translation import get_language

from larpmanager.models.accounting import PaymentInvoice
from larpmanager.models.association import Association
from larpmanager.models.event import Event, Run
from larpmanager.models.larpmanager import (
    LarpManagerBlog,
    LarpManagerCollaborator,
    LarpManagerFaq,
    LarpManagerGuide,
    LarpManagerHighlight,
    LarpManagerPartner,
    LarpManagerReview,
    LarpManagerText,
)
from larpmanager.models.member import Member
from larpmanager.models.registration import Registration
from larpmanager.models.writing import Character
from larpmanager.utils.core.common import get_coming_runs, round_to_two_significant_digits
from larpmanager.utils.core.headers import get_url
from larpmanager.utils.core.installation import is_multi_organization

# Path from each counted model to its Association, used to exclude demo organizations
NON_DEMO_PATHS = {
    Event: "association",
    Character: "event__association",
    Registration: "run__event__association",
    Member: "memberships__association",
    PaymentInvoice: "association",
}


def clear_larpmanager_home_cache() -> None:
    """Clear the cached larpmanager home page."""
    cache.delete(cache_larpmanager_home_key())
    clear_multi_organization_home_cache()


def cache_multi_organization_home_key(language: str) -> str:
    """Generate cache key for the main page of a multi-organization installation, in a language."""
    return f"cache_lm_multi_organization_home_{language}"


def clear_multi_organization_home_cache() -> None:
    """Clear the cached main page of a multi-organization installation, in every language."""
    if not is_multi_organization():
        return
    cache.delete_many([cache_multi_organization_home_key(code) for code, _name in settings.LANGUAGES])


def get_cache_multi_organization_home() -> dict:
    """Get the organizations and coming events of a multi-organization installation, computing if not cached."""
    cache_key = cache_multi_organization_home_key(get_language() or settings.LANGUAGE_CODE)
    cached_data = cache.get(cache_key)
    if cached_data is None:
        cached_data = update_cache_multi_organization_home()
        cache.set(cache_key, cached_data, timeout=300)
    return cached_data


def update_cache_multi_organization_home() -> dict[str, list]:
    """Return the organizations of the installation and the coming runs of all of them, in date order."""
    associations = Association.objects.filter(demo_type__isnull=True).select_related("skin").order_by("name")
    runs = (
        get_coming_runs(None)
        .filter(event__association__demo_type__isnull=True)
        .select_related("event__association__skin")
        .order_by("start", "end")
    )
    return {
        "associations": [
            {
                "name": association.name,
                "url": get_url("", association),
                "logo": association.profile.url if association.profile else "",
            }
            for association in associations
        ],
        "coming_events": [
            {
                "name": run.event.name,
                "tagline": run.event.tagline,
                "association": run.event.association.name,
                "dates": run.pretty_dates(),
                "image": _event_tile_image(run.event),
                "url": get_url(f"{run.get_slug()}/", run.event.association),
            }
            for run in runs
        ],
    }


def _event_tile_image(event: Event) -> str | None:
    """Return the URL of the image shown on the tile of an event: its carousel image, otherwise its cover."""
    if event.carousel_img:
        # The thumbnail is generated on first access, a missing original falls back to the cover
        with contextlib.suppress(OSError, ValueError):
            # noinspection PyUnresolvedReferences
            return event.carousel_thumb.url
    return event.get_cover_thumb_url()


def cache_larpmanager_home_key() -> str:
    """Generate cache key for larpmanager home data."""
    return "cache_lm_home"


def get_cache_lm_home() -> dict:
    """Get cached LM home data, computing if not cached.

    Returns:
        Cached or freshly computed home data.

    """
    # Get cache key and attempt to retrieve cached data
    cache_key = cache_larpmanager_home_key()
    cached_data = cache.get(cache_key)

    # If cache miss, compute fresh data and cache it
    if cached_data is None:
        cached_data = update_cache_lm_home()
        cache.set(cache_key, cached_data, timeout=300)

    return cached_data


def update_cache_lm_home() -> dict[str, int | list]:
    """Update and return cached data for the LarpManager home page.

    Collects statistics for various models including events, characters,
    registrations, members, and payment invoices. Also gathers data about
    active runs, promoters, and reviews.

    Returns:
        dict[str, int | list]: Dictionary containing:
            - cnt_<model>: Rounded count for each model type
            - cnt_run: Count of runs with more than 5 registrations
            - promoters: List of promoter data
            - reviews: List of review data

    """
    context = {}

    # Count objects for main models, excluding demo organizations, rounded to two significant digits
    for model_class, assoc_path in NON_DEMO_PATHS.items():
        model_name = str(model_class.__name__).lower()
        model_count = model_class.objects.filter(**{f"{assoc_path}__demo_type__isnull": True}).distinct().count()
        context[f"cnt_{model_name}"] = int(round_to_two_significant_digits(model_count))

    # Count runs that have more than 5 registrations
    runs_query = (
        Run.objects.filter(event__association__demo_type__isnull=True)
        .annotate(num_registration=Count("registrations"))
        .filter(num_registration__gt=5)
    )
    context["cnt_run"] = int(round_to_two_significant_digits(runs_query.count()))

    # Gather additional display data
    # context["promoters"] = _get_promoters() # noqa: ERA001
    context["reviews"] = _get_reviews()
    context["partners"] = _get_partners()
    context["highlights"] = _get_highlights()
    context["screenshots"] = _get_screenshots()
    context["faqs"] = _get_faqs()
    context["home_guides"] = _get_home_guides()

    return context


# Guides linked by the "How do you run your larp?" cards of the home page
HOME_GUIDES = ("campaign", "assign", "creation", "payment-plans", "membership", "first")


def _get_home_guides() -> dict[str, dict]:
    """Get the published guides of the home page cards, keyed by slug with underscores for template lookups."""
    guides = LarpManagerGuide.objects.filter(slug__in=HOME_GUIDES, published=True)
    return {
        guide.slug.replace("-", "_"): {"slug": guide.slug, "title": guide.title, "video_id": guide.video_id or ""}
        for guide in guides
    }


def _get_faqs() -> list[dict]:
    """Get all LarpManager FAQs as question and answer dictionaries, in display order."""
    return [
        {"question": faq.question, "answer": faq.answer or ""}
        for faq in LarpManagerFaq.objects.order_by("typ__order", "number")
    ]


def _get_highlights() -> list[dict]:
    """Get all LarpManager highlights as dictionaries, in random order."""
    highlights = list(LarpManagerHighlight.objects.all())
    random.shuffle(highlights)
    return [highlight.as_dict() for highlight in highlights]


# Home page screenshots, static files under Git LFS in larpmanager/static/home/
HOME_SCREENSHOTS = (
    ("event-signup", "Event signup", 864),
    ("event-presentation", "Event presentation", 869),
    ("character-writing", "Character writing", 971),
    ("character-sheet", "Detailed character sheets", 886),
    ("accounting-report", "Detailed accounting reports", 663),
    ("registrations-accounting", "Full control over registrations and accounting", 687),
    ("event-dashboard", "Event dashboard", 667),
)
HOME_SCREENSHOT_WIDTH = 1600


def _get_screenshots() -> list[dict]:
    """Get the home page screenshots as static paths with caption and size, in display order."""
    return [
        {"file": f"home/{name}.webp", "caption": caption, "width": HOME_SCREENSHOT_WIDTH, "height": height}
        for name, caption, height in HOME_SCREENSHOTS
    ]


def _get_reviews() -> list[dict]:
    """Get all LARP manager reviews as dictionaries."""
    # Convert each review object to dictionary representation
    return [review.as_dict() for review in LarpManagerReview.objects.all()]


def _get_partners() -> list[dict]:
    """Get all LarpManager partners as dictionaries."""
    return [partner.as_dict() for partner in LarpManagerPartner.objects.all()]


def _get_promoters() -> list[dict]:
    """Get all promoters from associations that have promoter data."""
    # Filter associations that have promoter data
    associations_queryset = Association.objects.exclude(promoter__isnull=True)
    associations_queryset = associations_queryset.exclude(promoter__exact="")

    # Convert each association's promoter to dictionary format
    return [association.promoter_dict() for association in associations_queryset]


def get_blog_content_with_images(blog_id: int, html_content: str) -> list[dict]:
    """Split blog content by h2/h3 headings and assign random daily images.

    Args:
        blog_id: ID of the blog post
        html_content: HTML content to split

    Returns:
        List of sections with format: [
            {"heading": "Title", "content": "HTML content", "image": highlight_dict},
            ...
        ]

    """
    cache_key = get_blog_cache_key(blog_id)
    cached_sections = cache.get(cache_key)

    if cached_sections:
        return cached_sections

    # Split content by h2 tags
    sections = _split_content_by_headings(html_content)

    # Get random highlights for today
    highlights = list(LarpManagerHighlight.objects.all())
    if highlights:
        random.shuffle(highlights)

        # Assign one highlight to each section (cycle if needed)
        for idx, section in enumerate(sections):
            section["image"] = highlights[idx % len(highlights)].as_dict()

    # Cache for 24 hours (86400 seconds)
    cache.set(cache_key, sections, timeout=86400)

    return sections


def _split_content_by_headings(html_content: str) -> list[dict]:
    """Split HTML content by h2 and h3 headings.

    Args:
        html_content: HTML content to split

    Returns:
        List of sections: [{"heading": "Title", "content": "HTML"}, ...]

    """
    if not html_content:
        return []

    sections = []

    # Check if there's content before the first h2 tag
    first_h2_match = re.search(r"<h[2]", html_content, re.IGNORECASE)
    if first_h2_match:
        initial_content = html_content[: first_h2_match.start()].strip()
        if initial_content:
            # Add initial content as first section with no heading
            sections.append(
                {
                    "heading": "",
                    "heading_level": "h2",
                    "content": initial_content,
                }
            )

    # Pattern to match h2 tags and capture content until next heading
    pattern = r"<(h[2])[^>]*>(.*?)</\1>(.*?)(?=<h[2]|$)"
    matches = re.findall(pattern, html_content, re.DOTALL | re.IGNORECASE)

    for match in matches:
        heading_level = match[0]  # h2 or h3
        heading_text = unescape(re.sub(r"<[^>]+>", "", match[1])).strip()
        content_html = match[2].strip()

        if heading_text or content_html:
            sections.append(
                {
                    "heading": heading_text,
                    "heading_level": heading_level,
                    "content": content_html,
                }
            )

    return sections


def clear_blog_cache(blog_id: int) -> None:
    """Clear cached blog content for a specific blog post, and the list of recent posts."""
    cache_key = get_blog_cache_key(blog_id)
    cache.delete(cache_key)
    cache.delete(cache_recent_blogs_key())


# Days after which the newest post no longer counts as recent
RECENT_BLOG_DAYS = 60


def cache_recent_blogs_key() -> str:
    """Get key for the recent blog posts, renewed every day."""
    return f"lm_recent_blogs_{localdate()}"


def get_recent_blogs() -> list[dict]:
    """Return the three newest visible blog posts, or none if the newest is older than RECENT_BLOG_DAYS."""
    cache_key = cache_recent_blogs_key()
    recent_posts = cache.get(cache_key)

    if recent_posts is None:
        recent_posts = list(
            LarpManagerBlog.visible()
            .order_by("-publication_date", "-id")
            .values("slug", "title", "description", "publication_date")[:3]
        )
        if recent_posts and recent_posts[0]["publication_date"] < localdate() - timedelta(days=RECENT_BLOG_DAYS):
            recent_posts = []
        cache.set(cache_key, recent_posts, timeout=86400)

    return recent_posts


def get_blog_cache_key(blog_id: int) -> str:
    """Get key for a blog content cache."""
    return f"blog_content_{blog_id}_{datetime.now(tz=UTC).date()}"


def cache_larpmanager_texts_key() -> str:
    """Generate cache key for larpmanager texts."""
    return "cache_lm_texts"


def get_larpmanager_texts() -> dict[str, str]:
    """Get cached LarpManager texts as a dictionary.

    Returns:
        Dictionary mapping text names to their values.

    """
    cache_key = cache_larpmanager_texts_key()
    cached_texts = cache.get(cache_key)

    if cached_texts is None:
        cached_texts = {text.name: text.value for text in LarpManagerText.objects.all()}
        cache.set(cache_key, cached_texts, timeout=86400)

    return cached_texts


def clear_larpmanager_texts_cache() -> None:
    """Clear the cached larpmanager texts."""
    cache.delete(cache_larpmanager_texts_key())


def cache_larpmanager_collaborators_key() -> str:
    """Generate cache key for larpmanager collaborators."""
    return "cache_lm_collaborators"


def get_cache_lm_collaborators() -> list[dict]:
    """Get cached LarpManager collaborators, in shuffled order.

    Returns:
        Cached or freshly computed list of collaborator dictionaries.

    """
    cache_key = cache_larpmanager_collaborators_key()
    cached_data = cache.get(cache_key)

    if cached_data is None:
        collaborators = list(LarpManagerCollaborator.objects.all())
        random.shuffle(collaborators)
        cached_data = [collaborator.as_dict() for collaborator in collaborators]
        cache.set(cache_key, cached_data, timeout=300)

    return cached_data


def clear_larpmanager_collaborators_cache() -> None:
    """Clear the cached larpmanager collaborators."""
    cache.delete(cache_larpmanager_collaborators_key())
