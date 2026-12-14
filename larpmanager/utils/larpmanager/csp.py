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
"""Aggregation of Content-Security-Policy violation reports into a weekly admin digest."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from django.core.cache import cache
from django.utils.html import escape

from larpmanager.utils.larpmanager.tasks import notify_admins

# Cache key holding the details of each distinct violation, keyed by signature
CSP_INDEX_KEY = "csp_report_index"

# Prefix of the per-signature hit counters
CSP_COUNT_PREFIX = "csp_report_count:"

# Reports are kept a bit longer than the weekly digest interval
CSP_REPORT_TIMEOUT = 9 * 24 * 60 * 60

# Distinct violations tracked between two digests; further ones are only counted if already known
CSP_MAX_SIGNATURES = 500

# Violations listed in the digest, the most frequent first
CSP_DIGEST_SIZE = 50

# Longest value kept for each report field
CSP_FIELD_MAX_LENGTH = 300

# Distinct script samples and browsers kept for each violation
CSP_MAX_DETAILS = 5

# In-app browsers, matched before the generic browsers since they embed them
CSP_IN_APP_BROWSERS = (
    ("FBAN", "Facebook app"),
    ("FBAV", "Facebook app"),
    ("Instagram", "Instagram app"),
    ("WhatsApp", "WhatsApp app"),
    ("TikTok", "TikTok app"),
    ("Line/", "Line app"),
    ("Telegram", "Telegram app"),
)

# Browser tokens with their display name, most specific first
CSP_BROWSERS = (
    ("SamsungBrowser/", "Samsung"),
    ("Edg/", "Edge"),
    ("EdgA/", "Edge"),
    ("OPR/", "Opera"),
    ("Firefox/", "Firefox"),
    ("FxiOS/", "Firefox"),
    ("CriOS/", "Chrome"),
    ("Chrome/", "Chrome"),
    ("Version/", "Safari"),
)

# Operating system tokens with their display name, most specific first
CSP_SYSTEMS = (
    ("iPhone", "iOS"),
    ("iPad", "iOS"),
    ("Android", "Android"),
    ("Windows", "Windows"),
    ("Mac OS X", "macOS"),
    ("CrOS", "ChromeOS"),
    ("Linux", "Linux"),
)

# Sources injected by browser extensions and userscript managers, which the site cannot fix
CSP_IGNORED_SCHEMES = (
    "chrome-extension",
    "moz-extension",
    "safari-extension",
    "safari-web-extension",
    "user-script",
)

# Placeholder source files reported for code run by extensions (Firefox) or injected by the
# Facebook/Instagram in-app browsers (iabjs), rather than by the page
CSP_IGNORED_SOURCES = ("sandbox eval code", "iabjs")

# Inline scripts injected by Cloudflare bot detection, which cannot carry the page nonce
CSP_IGNORED_SAMPLES = ("(function(){function c(){var b=a.content",)

# Resources injected by in-app browsers (Facebook/Instagram, the site never loads their SDK) or
# extensions (Scite), not by the page; Google Ads remarketing redirects to country-specific google
# domains, which cannot be listed
CSP_IGNORED_BLOCKED = (
    "https://connect.facebook.net",
    "https://cdn.scite.ai/",
    "https://www.google.com/rmkt/collect/",
)

# Framing by third-party sites: blocked by design, nothing to fix
CSP_IGNORED_DIRECTIVES = ("frame-ancestors",)

# Blank frames created by third-party scripts, whose inline code cannot carry the page nonce
CSP_IGNORED_DOCUMENT_SCHEMES = ("about",)

# Inline code and eval are always attributed to the page by the browser: without a source file
# they come from extensions, browser features or automation tools injecting into the page;
# with no blocked URL either (in-app browsers) there is nothing to locate
CSP_SOURCELESS_BLOCKED = ("inline", "eval", "")

# Plain text documents never run page scripts: violations there come from tools injecting a page
CSP_IGNORED_DOCUMENT_SUFFIXES = (".txt",)


def _strip_query(url: str) -> str:
    """Drop querystring and fragment from a URL, so tokens never end up in the digest."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _field(report: dict, name: str) -> str:
    """Return a report field as a bounded string."""
    return str(report.get(name, ""))[:CSP_FIELD_MAX_LENGTH]


def browser_family(user_agent: str) -> str:
    """Return a short browser, major version and system label from a user agent."""
    if not user_agent:
        return ""

    system = next((name for token, name in CSP_SYSTEMS if token in user_agent), "")
    browser = next((name for token, name in CSP_IN_APP_BROWSERS if token in user_agent), "")
    if not browser:
        for token, name in CSP_BROWSERS:
            match = re.search(re.escape(token) + r"(\d+)", user_agent)
            if match:
                browser = f"{name} {match.group(1)}"
                break

    return " ".join(part for part in (browser or "Other", system) if part)


def _add_detail(entry: dict, key: str, value: str) -> bool:
    """Add a value to a bounded list of the violation entry, returning True if it changed."""
    values = entry.setdefault(key, [])
    if not value or value in values or len(values) >= CSP_MAX_DETAILS:
        return False
    values.append(value)
    return True


def record_csp_report(payload: Any, user_agent: str = "") -> bool:
    """Count a violation report sent by the browser, returning False if it was discarded."""
    if not isinstance(payload, dict):
        return False
    report = payload.get("csp-report")
    if not isinstance(report, dict):
        return False

    directive = _field(report, "effective-directive") or _field(report, "violated-directive")
    blocked = _strip_query(_field(report, "blocked-uri")) or _field(report, "blocked-uri")
    source = _strip_query(_field(report, "source-file"))
    line = _field(report, "line-number")
    document = _strip_query(_field(report, "document-uri"))
    sample = _field(report, "script-sample")
    browser = browser_family(user_agent)

    is_extension = source in CSP_IGNORED_SOURCES or any(
        value.startswith(CSP_IGNORED_SCHEMES) for value in (blocked, source)
    )
    is_noise = (
        directive in CSP_IGNORED_DIRECTIVES
        or blocked.startswith(CSP_IGNORED_BLOCKED)
        or any(value.startswith(CSP_IGNORED_DOCUMENT_SCHEMES) for value in (source, document))
        or document.endswith(CSP_IGNORED_DOCUMENT_SUFFIXES)
        or (not source and blocked in CSP_SOURCELESS_BLOCKED)
        # Frames with no blocked URL are spawned by the browser itself (e.g. the built-in PDF viewer)
        or (directive == "frame-src" and not blocked)
        or sample.startswith(CSP_IGNORED_SAMPLES)
    )
    if not directive or is_extension or is_noise:
        return False

    signature = hashlib.md5(f"{directive}|{blocked}|{source}|{line}".encode(), usedforsecurity=False).hexdigest()
    count_key = CSP_COUNT_PREFIX + signature

    index = cache.get(CSP_INDEX_KEY) or {}
    changed = False

    # First hit of a new violation: register it in the index, unless the index is full
    if cache.add(count_key, 0, CSP_REPORT_TIMEOUT):
        if len(index) >= CSP_MAX_SIGNATURES:
            cache.delete(count_key)
            return False
        index[signature] = {
            "directive": directive,
            "blocked": blocked,
            "source": source,
            "line": line,
            "document": document,
        }
        changed = True

    # Keep a few script samples and browsers to tell page code from injected code
    entry = index.get(signature)
    if entry is not None:
        changed = _add_detail(entry, "samples", sample) or changed
        changed = _add_detail(entry, "browsers", browser) or changed
    if changed:
        cache.set(CSP_INDEX_KEY, index, CSP_REPORT_TIMEOUT)

    try:
        cache.incr(count_key)
    except ValueError:
        # Counter expired between add and incr
        return False
    return True


def pop_csp_reports() -> list[dict]:
    """Return the collected violations sorted by frequency, clearing them."""
    index = cache.get(CSP_INDEX_KEY) or {}
    cache.delete(CSP_INDEX_KEY)
    if not index:
        return []

    count_keys = {CSP_COUNT_PREFIX + signature: signature for signature in index}
    counts = cache.get_many(list(count_keys))
    cache.delete_many(list(count_keys))

    violations = [{**index[signature], "count": counts.get(key, 0)} for key, signature in count_keys.items()]
    violations = [violation for violation in violations if violation["count"]]
    return sorted(violations, key=lambda violation: violation["count"], reverse=True)


def send_csp_digest() -> None:
    """Email admins the most frequent violations collected since the last digest."""
    violations = pop_csp_reports()
    if not violations:
        return

    total = sum(violation["count"] for violation in violations)
    lines = [f"{total} reports, {len(violations)} distinct violations"]
    for violation in violations[:CSP_DIGEST_SIZE]:
        location = escape(violation["source"])
        if violation["line"]:
            location += f":{escape(violation['line'])}"
        line = (
            f"<b>{violation['count']}x</b> {escape(violation['directive'])} - blocked {escape(violation['blocked'])}"
            f"<br />at {location or '-'}<br />page {escape(violation['document']) or '-'}"
        )
        if violation.get("browsers"):
            line += f"<br />browsers {escape(', '.join(violation['browsers']))}"
        for sample in violation.get("samples", []):
            line += f"<br />sample <code>{escape(sample)}</code>"
        lines.append(line)
    notify_admins("CSP violations weekly digest", "<br /><br />".join(lines))
