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

"""Sanitization of the HTML written by users."""

from __future__ import annotations

import re
from html.entities import html5 as html5_entities
from html.parser import HTMLParser

from bleach.css_sanitizer import CSSSanitizer
from django.utils.html import escape

_ALLOWED_HTML_TAGS = {
    "p",
    "div",
    "span",
    "br",
    "hr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "ul",
    "ol",
    "li",
    "blockquote",
    "pre",
    "code",
    "strong",
    "em",
    "b",
    "i",
    "u",
    "s",
    "sub",
    "sup",
    "a",
    "img",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
    "details",
    "summary",
    "tfoot",
    "caption",
    "colgroup",
    "col",
    "figure",
    "figcaption",
    "small",
    "del",
    "ins",
    "strike",
    "mark",
    "center",
    "dl",
    "dt",
    "dd",
}

# Media tags kept only where the text is shown in a page of the platform
_EMBED_HTML_TAGS = {"video", "audio", "source"}

# Embedded pages: only the players and maps also allowed by the frame-src policy
_EMBED_URL_PATTERN = re.compile(
    r"(https:)?//(www\.youtube(-nocookie)?\.com/embed/|www\.google\.com/maps/embed)[^\s\\]*", re.IGNORECASE
)

# Tags whose content is code, never text to show
_CODE_HTML_TAGS = {"script", "style", "iframe"}

_ALLOWED_HTML_ATTRS: dict[str, set[str]] = {
    "*": {"class", "id", "style"},
    "a": {"href", "title", "target"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan", "scope"},
    "table": {"border", "cellpadding", "cellspacing"},
    "col": {"span"},
    "ol": {"start", "type"},
    "i": {"title", "aria-hidden"},
    "details": {"open"},
    "iframe": {"src", "width", "height", "title", "allowfullscreen", "frameborder"},
    "video": {"src", "width", "height", "poster", "controls"},
    "audio": {"src", "controls"},
    "source": {"src", "type"},
}

_URL_ATTRS = {"href", "src", "poster"}
_BOOLEAN_ATTRS = {"open", "controls", "allowfullscreen"}

_DANGEROUS_CSS_PATTERN = re.compile(r"javascript:|expression\s*\(|url\s*\(", re.IGNORECASE)

# Visual and box-model properties only: positioning (position, top, z-index, ...)
# is excluded so custom texts cannot overlay or spoof other parts of the page.
_ALLOWED_CSS_PROPERTIES = frozenset(
    {
        "align-items",
        "align-self",
        "background",
        "background-color",
        "border",
        "border-bottom",
        "border-collapse",
        "border-color",
        "border-left",
        "border-radius",
        "border-right",
        "border-spacing",
        "border-style",
        "border-top",
        "border-width",
        "box-shadow",
        "box-sizing",
        "clear",
        "color",
        "column-gap",
        "display",
        "flex",
        "flex-basis",
        "flex-direction",
        "flex-grow",
        "flex-shrink",
        "flex-wrap",
        "float",
        "font",
        "font-family",
        "font-size",
        "font-style",
        "font-variant",
        "font-weight",
        "gap",
        "grid-column",
        "grid-row",
        "grid-template-columns",
        "grid-template-rows",
        "height",
        "justify-content",
        "letter-spacing",
        "line-height",
        "list-style-type",
        "margin",
        "margin-bottom",
        "margin-left",
        "margin-right",
        "margin-top",
        "max-height",
        "max-width",
        "min-height",
        "min-width",
        "opacity",
        "overflow",
        "padding",
        "padding-bottom",
        "padding-left",
        "padding-right",
        "padding-top",
        "row-gap",
        "text-align",
        "text-decoration",
        "text-indent",
        "text-shadow",
        "text-transform",
        "vertical-align",
        "white-space",
        "width",
        "word-break",
    }
)

_CSS_SANITIZER = CSSSanitizer(allowed_css_properties=_ALLOWED_CSS_PROPERTIES, allowed_svg_properties=frozenset())


def _sanitize_style(value: str) -> str:
    """Keep only allowed CSS declarations; drop the whole style if any value loads or runs code."""
    cleaned = _CSS_SANITIZER.sanitize_css(value)
    if _DANGEROUS_CSS_PATTERN.search(cleaned):
        return ""
    return cleaned


_SAFE_URL_SCHEMES = {"http", "https", "mailto", "tel"}


def _is_safe_url(value: str) -> bool:
    r"""Check a href/src value against a scheme allowlist.

    Normalizes out whitespace and control characters (browsers strip them
    inside schemes, e.g. "jav\tascript:") before extracting the scheme.
    Relative URLs and fragment anchors are allowed.
    """
    cleaned = re.sub(r"[\x00-\x20]+", "", value).lower()
    scheme, sep, _rest = cleaned.partition(":")
    if not sep:
        return True
    if any(ch in scheme for ch in "/?#"):
        return True
    return scheme in _SAFE_URL_SCHEMES


class _HtmlSanitizer(HTMLParser):
    """HTML sanitizer that strips dangerous tags and attributes to prevent XSS."""

    def __init__(self, extra_attrs: dict[str, set[str]] | None = None, *, embeds: bool = False) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: list[str] = []
        self._extra_attrs = extra_attrs or {}
        self._embeds = embeds
        self._allowed_tags = _ALLOWED_HTML_TAGS | _EMBED_HTML_TAGS if embeds else _ALLOWED_HTML_TAGS
        # Tag whose content is being skipped
        self._skipped_tag: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skipped_tag:
            return
        if tag in _CODE_HTML_TAGS:
            self._skipped_tag = tag
            if tag == "iframe" and self._embeds and _EMBED_URL_PATTERN.fullmatch(dict(attrs).get("src") or ""):
                self._add_tag(tag, attrs)
                self._parts.append("</iframe>")
            return
        if tag in self._allowed_tags:
            self._add_tag(tag, attrs)

    def _add_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Write the opening tag, with its allowed attributes only."""
        allowed = _ALLOWED_HTML_ATTRS.get("*", set()) | _ALLOWED_HTML_ATTRS.get(tag, set())
        allowed |= self._extra_attrs.get("*", set()) | self._extra_attrs.get(tag, set())
        safe_attrs = []
        has_target = False
        for attr, raw_val in attrs:
            if attr in allowed and attr in _BOOLEAN_ATTRS:
                safe_attrs.append(f" {attr}")
                continue
            if attr not in allowed or raw_val is None:
                continue
            if attr in _URL_ATTRS and not _is_safe_url(raw_val):
                continue
            val = _sanitize_style(raw_val) if attr == "style" else raw_val
            if not val and attr == "style":
                continue
            if tag == "a" and attr == "target":
                has_target = True
            safe_attrs.append(f' {attr}="{escape(val)}"')
        # Prevent reverse tabnabbing
        if tag == "a" and has_target:
            safe_attrs.append(' rel="noopener noreferrer"')
        self._parts.append(f"<{tag}{''.join(safe_attrs)}>")

    def handle_endtag(self, tag: str) -> None:
        if self._skipped_tag:
            if tag == self._skipped_tag:
                self._skipped_tag = None
            return
        if tag in self._allowed_tags:
            self._parts.append(f"</{tag}>")

    def _add_text(self, text: str) -> None:
        """Write a piece of text, unless it is the content of a skipped tag."""
        if not self._skipped_tag:
            self._parts.append(text)

    def handle_data(self, data: str) -> None:
        self._add_text(escape(data))

    def handle_entityref(self, name: str) -> None:
        self._add_text(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._add_text(f"&#{name};")

    def get_html(self) -> str:
        return "".join(self._parts)


_AMPERSAND_PATTERN = re.compile(r"&(?!#[0-9]+;|#[xX][0-9a-fA-F]+;)(?P<name>[a-zA-Z][a-zA-Z0-9]*;)?")


def _escape_plain_symbols(text: str) -> str:
    """Escape the ampersands not starting a valid entity, and the angle brackets never closed."""
    text = _AMPERSAND_PATTERN.sub(
        lambda match: match[0] if match["name"] in html5_entities else f"&amp;{match['name'] or ''}", text
    )
    head, closing, tail = text.rpartition(">")
    return head + closing + tail.replace("<", "&lt;")


def _sanitize_html(text: str, extra_attrs: dict[str, set[str]] | None = None, *, embeds: bool = False) -> str:
    """Sanitize HTML to prevent XSS while preserving safe formatting tags.

    extra_attrs allows further attributes by tag ("*" for all tags), e.g. the style
    attribute, whose CSS is still checked against dangerous patterns. embeds keeps
    the videos, the audio files, and the pages embedded from the allowed sites.
    """
    if not text:
        return text
    sanitizer = _HtmlSanitizer(extra_attrs, embeds=embeds)
    sanitizer.feed(_escape_plain_symbols(text))
    sanitizer.close()
    return sanitizer.get_html()
