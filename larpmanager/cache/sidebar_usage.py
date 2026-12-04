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
"""Per-member usage of manage pages, shown as a "Recent" section on top of the sidebar.

Usage is kept in cache as ``{"scopes": {"<association_id>_<scope>": {slug: [score, last_ts]}}, "dirty": bool}``,
where scope is ``event`` (all events of the organization together) or ``association``. Scores decay over
time, so pages used often and lately are picked first; they are shown in sidebar order. The automate
command persists dirty usage to MemberConfig.
"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any

from django.core.cache import cache

from larpmanager.cache.config import get_member_config, save_single_config_by_id
from larpmanager.models.member import Member, MemberConfig

if TYPE_CHECKING:
    from django.http import HttpRequest

logger = logging.getLogger(__name__)

SIDEBAR_USAGE_TIMEOUT = 60 * 60 * 24 * 30
SIDEBAR_USAGE_HALF_LIFE = 60 * 60 * 24 * 14
SIDEBAR_USAGE_MAX_SLUGS = 30
SIDEBAR_RECENT_SIZE = 5
SIDEBAR_RECENT_MIN_VISITS = 3
SIDEBAR_USAGE_FLUSH_BATCH = 500


def get_sidebar_usage_key(member_id: int) -> str:
    """Cache key of the usage data of a member."""
    return f"sidebar_usage_{member_id}"


def _decayed_score(entry: list, now: float) -> float:
    """Score of an entry decayed to the given time."""
    score, last_ts = entry
    return score * 0.5 ** ((now - last_ts) / SIDEBAR_USAGE_HALF_LIFE)


def _is_valid_usage(scopes: Any) -> bool:
    """Return whether the stored usage has the ``{scope: {slug: [score, last_ts]}}`` shape."""
    if not isinstance(scopes, dict):
        return False
    return all(
        isinstance(entries, dict)
        and all(
            isinstance(entry, list)
            and len(entry) == 2  # noqa: PLR2004  # score and last timestamp
            and all(isinstance(value, (int, float)) for value in entry)
            for entry in entries.values()
        )
        for entries in scopes.values()
    )


def _is_sidebar_recent_enabled(context: dict) -> bool:
    """Return whether the member has enabled the recent section of the sidebar."""
    member = context.get("member")
    if not member:
        return False
    return bool(get_member_config(member.id, "sidebar_recent", context=context))


def _load_sidebar_usage(context: dict) -> dict:
    """Load the member usage from context, cache or MemberConfig, in this order."""
    if "sidebar_usage_data" in context:
        return context["sidebar_usage_data"]

    member_id = context["member"].id
    usage = cache.get(get_sidebar_usage_key(member_id))
    if usage is None:
        raw_value = get_member_config(member_id, "sidebar_usage", context=context)
        try:
            scopes = json.loads(raw_value) if raw_value else {}
        except ValueError:
            scopes = None
        if not _is_valid_usage(scopes):
            logger.warning("Invalid sidebar usage for member %s, reset", member_id)
            scopes = {}
        usage = {"scopes": scopes, "dirty": False}
        cache.set(get_sidebar_usage_key(member_id), usage, SIDEBAR_USAGE_TIMEOUT)

    context["sidebar_usage_data"] = usage
    return usage


def record_sidebar_usage(
    request: HttpRequest, context: dict, scope: str, permission_slug: str | list[str] | None
) -> None:
    """Count a page load of the member on a manage page, if the recent section is enabled."""
    if request.method != "GET" or request.headers.get("x-requested-with") == "XMLHttpRequest":
        return
    if isinstance(permission_slug, list):
        permission_slug = permission_slug[0] if permission_slug else None
    if not permission_slug or not _is_sidebar_recent_enabled(context):
        return

    usage = _load_sidebar_usage(context)
    entries = usage["scopes"].setdefault(f"{context['association_id']}_{scope}", {})
    now = time.time()

    previous = entries.get(permission_slug)
    score = _decayed_score(previous, now) if previous else 0
    entries[permission_slug] = [round(score + 1, 3), int(now)]

    # Keep only the highest scores, to bound the stored size
    if len(entries) > SIDEBAR_USAGE_MAX_SLUGS:
        ranked = sorted(entries, key=lambda slug: _decayed_score(entries[slug], now), reverse=True)
        for slug in ranked[SIDEBAR_USAGE_MAX_SLUGS:]:
            del entries[slug]

    usage["dirty"] = True
    cache.set(get_sidebar_usage_key(context["member"].id), usage, SIDEBAR_USAGE_TIMEOUT)


def set_sidebar_recent(context: dict, scope: str, permissions_by_module: dict[Any, list[dict]]) -> None:
    """Put in context the most used sidebar pages, in sidebar order, as ``<scope>_recent`` and ``<scope>_recent_slugs``.

    Pages enter only after a few recent visits, so occasional clicks do not reshuffle the section.
    """
    if not _is_sidebar_recent_enabled(context):
        return

    entries = _load_sidebar_usage(context)["scopes"].get(f"{context['association_id']}_{scope}")
    if not entries:
        return

    visible = {
        permission["slug"]: permission
        for permissions in permissions_by_module.values()
        for permission in permissions
        if not permission["hidden"]
    }
    # Pick the most used pages, then list them in sidebar order so they keep their place
    now = time.time()
    scores = {slug: _decayed_score(entries[slug], now) for slug in entries if slug in visible}
    ranked = sorted(
        # Half a visit of tolerance absorbs the decay between close visits
        (slug for slug, score in scores.items() if score >= SIDEBAR_RECENT_MIN_VISITS - 0.5),
        key=scores.get,
        reverse=True,
    )
    chosen = set(ranked[:SIDEBAR_RECENT_SIZE])
    context[f"{scope}_recent"] = [permission for slug, permission in visible.items() if slug in chosen]
    context[f"{scope}_recent_slugs"] = chosen


def flush_sidebar_usage() -> None:
    """Persist to MemberConfig the usage changed since the last flush."""
    member_ids = list(
        MemberConfig.objects.filter(name="sidebar_recent", value="True").values_list("member_id", flat=True)
    )
    for start in range(0, len(member_ids), SIDEBAR_USAGE_FLUSH_BATCH):
        keys = {
            get_sidebar_usage_key(member_id): member_id
            for member_id in member_ids[start : start + SIDEBAR_USAGE_FLUSH_BATCH]
        }
        for key, usage in cache.get_many(list(keys)).items():
            if not usage.get("dirty"):
                continue
            save_single_config_by_id(Member, keys[key], "sidebar_usage", json.dumps(usage["scopes"]))
            usage["dirty"] = False
            cache.set(key, usage, SIDEBAR_USAGE_TIMEOUT)
