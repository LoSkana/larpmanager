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
import logging
import re
from html.entities import html5 as html5_entities
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING, Any

from allauth.utils import get_request_param
from bleach.css_sanitizer import CSSSanitizer
from django import template
from django.conf import settings as conf_settings
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.core.files.storage import default_storage
from django.db.models import Max
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import escape, format_html, mark_safe
from django.utils.http import urlencode
from django.utils.translation import gettext_lazy as _

from larpmanager.accounting.base import _format_decimal
from larpmanager.cache.larpmanager import get_recent_blogs
from larpmanager.models.casting import Trait
from larpmanager.models.utils import display_filename, get_option_form_text
from larpmanager.models.writing import Character, FactionType, get_event_elements
from larpmanager.utils.auth.sso import get_auth_next_url
from larpmanager.utils.core.common import clean_html, html_clean
from larpmanager.utils.core.headers import get_url
from larpmanager.utils.io.media import skin_css_storage
from larpmanager.utils.io.pdf import get_trait_character
from larpmanager.utils.larpmanager.versions import VERSIONS
from larpmanager.utils.services.association import get_hint_for_slug
from larpmanager.utils.services.easyverein_login import EASYVEREIN_PROVIDER, is_easyverein_login_enabled
from larpmanager.utils.services.experience import add_calls_tooltips

_VERSION_BODY_CLASS_START = min(v["number"] for v in VERSIONS)

if TYPE_CHECKING:
    from django.forms import BoundField, Form

    from larpmanager.models.event import Run

register = template.Library()
logger = logging.getLogger(__name__)


@register.filter
def modulo(num: int, val: int) -> int:
    """Template filter to calculate modulo operation."""
    return num % val


@register.filter
def basename(file_path: str | Path) -> str:
    """Template filter to extract basename from file path."""
    if not file_path:
        return ""
    return Path(file_path).name


@register.filter
def clean_tags(tx: str) -> str:
    """Template filter to clean HTML tags from text."""
    return clean_html(tx)


@register.filter
def calls_tooltip(text: str, calls: list) -> str:
    """Add a hover tooltip with the description to the calls found in the text."""
    return add_calls_tooltips(text, calls)


@register.filter
def get(value: dict[str, Any], arg: str) -> Any:
    """Template filter to get dictionary value by key."""
    if arg is not None and value:
        try:
            if arg in value:
                return value[arg]
        except TypeError:
            # arg is not hashable (e.g., dict), cannot be used as dict key
            # This can happen when iterating over cached data with dict keys
            return ""
    return ""


@register.simple_tag
def count_sheet_titles(
    fields: dict[str, Any],
    questions: dict[str, Any],
    screen: bool,  # noqa: FBT001
    text_content: str = "",
    show_text: bool = False,  # noqa: FBT001, FBT002
    visibility_e_only: bool = True,  # noqa: FBT001, FBT002
    teaser_content: str = "",
    show_teaser: bool = False,  # noqa: FBT001, FBT002
) -> int:
    """Count how many questions/text blocks would render a title header in a character sheet section."""
    count = 0
    for idx, question in questions.items():
        typ = question.get("typ")
        if typ in ("e", "p"):
            if visibility_e_only and question.get("visibility") != "e":
                continue
            if fields.get(idx) and (screen or question.get("printable")):
                count += 1
        elif (typ == "text" and text_content and show_text) or (typ == "teaser" and teaser_content and show_teaser):
            count += 1
    return count


@register.simple_tag
def sheet_section_has_content(
    fields: dict[str, Any],
    questions: dict[str, Any],
    screen: bool,  # noqa: FBT001
    text_content: str = "",
    show_text: bool = False,  # noqa: FBT001, FBT002
    teaser_content: str = "",
    show_teaser: bool = False,  # noqa: FBT001, FBT002
) -> bool:
    """Return whether a character sheet section (faction, guild) would render any content."""
    for idx, question in questions.items():
        typ = question.get("typ")
        if typ == "text":
            if text_content and show_text:
                return True
        elif typ == "teaser":
            if teaser_content and show_teaser:
                return True
        elif fields.get(idx) and (screen or question.get("printable")):
            return True
    return False


@register.simple_tag
def count_public_questions(questions: dict[str, Any]) -> int:
    """Count questions for the character, excluding the name question."""
    return len([q for q in questions.values() if q.get("typ") != "name"])


def get_tooltip(context: dict, character: dict[str, Any]) -> str:
    """Generate HTML tooltip for character display.

    Args:
        context: Template context
        character (dict): Character data dictionary

    Returns:
        str: HTML string for character tooltip with avatar and details

    """
    avatar_url = static("larpmanager/assets/blank-avatar.svg")
    if character.get("player_uuid") and character["player_prof"]:
        avatar_url = character["player_prof"]
    tooltip = f"<img src='{escape(avatar_url)}'>"

    tooltip = tooltip_fields(character, tooltip)

    tooltip = tooltip_factions(character, context, tooltip)

    if character["teaser"]:
        tooltip += "<span class='teaser'>" + escape(replace_chars(context, character["teaser"])) + " (...)</span>"

    return tooltip


def tooltip_fields(character: dict[str, Any], tooltip: str) -> str:
    """Add character name, title, and player information to tooltip.

    Args:
        character (dict): Character data dictionary
        tooltip (str): Current tooltip HTML string

    Returns:
        str: Updated tooltip HTML with character fields

    """
    tooltip += f"<span><b class='name'>{escape(character['name'])}</b>"

    if character["title"]:
        tooltip += " - <b class='title'>" + escape(character["title"]) + "</b>"

    if character.get("pronoun"):
        tooltip += " (" + escape(character["pronoun"]) + ")"

    tooltip += "</span>"

    if character.get("player_uuid"):
        tooltip += "<span>" + str(_("Player:")) + " <b>" + escape(character["player_full"]) + "</b></span>"

    return tooltip


def tooltip_factions(character: dict[str, Any], context: dict, tooltip: str) -> str:
    """Add faction information to character tooltip.

    Args:
        character (dict): Character data dictionary
        context: Template context with faction data
        tooltip (str): Current tooltip HTML string

    Returns:
        str: Updated tooltip HTML with faction information

    """
    faction_names = ""
    for faction_number in context["factions"]:
        faction_element = context["factions"][faction_number]
        if faction_element["typ"] == FactionType.SECRET:
            continue
        if faction_number in character["factions"]:
            if faction_names:
                faction_names += ", "
            faction_names += escape(faction_element["name"])
    if faction_names:
        tooltip += "<span>" + str(_("Factions:")) + " " + faction_names + "</span>"
    return tooltip


def _replace_reference(text: str, reference: str, replacement: str) -> str:
    """Replace a numbered reference (e.g. '@10') only where not followed by another digit (e.g. '@101')."""
    return re.sub(re.escape(reference) + r"(?!\d)", lambda _match: replacement, text)


@register.simple_tag(takes_context=True)
def replace_chars(context: dict, text: str, limit: int = 200) -> str:
    """Template tag to replace character number references with names.

    Replaces #XX, @XX, and ^XX patterns with character names in text.

    Args:
        context: Template context containing character data
        text (str): Text containing character references
        limit (int): Maximum length of returned text

    Returns:
        str: Text with character references replaced by names

    """
    text = html_clean(text)
    for character_number in range(context["max_ch_number"], 0, -1):
        if character_number not in context["chars"]:
            continue
        # Escape character name to prevent XSS when used in HTML contexts
        character_name = escape(context["chars"][character_number]["name"])
        text = _replace_reference(text, f"#{character_number}", character_name)
        text = _replace_reference(text, f"@{character_number}", character_name)

        first_name_parts = character_name.split()
        if first_name_parts:
            first_name = first_name_parts[0]
            text = _replace_reference(text, f"^{character_number}", first_name)
    return text[:limit]


def go_character(
    context: dict,
    search_pattern: str,
    character_number: int,
    text: str,
    run: Run,
    *,
    include_tooltip: bool,
    simple: bool = False,
) -> str:
    """Replace character reference with formatted link or name.

    Processes text containing character references (like '#1', '@1', '^1') and replaces
    them with either formatted HTML links or simple bold names, depending on the simple
    parameter. Optionally includes tooltips for character information.

    Args:
        context: Template context dictionary containing character data under 'chars' key.
        search_pattern: Pattern to search for in the text (e.g., '#1', '@1', '^1').
        character_number: Character number/ID to look up in the context chars dictionary.
        text: Input text that may contain the search pattern to be replaced.
        run: Run instance used for generating character URLs via get_slug() method.
        include_tooltip: If True, includes hover tooltip with character information.
        simple: If True, returns character name in bold; if False, returns clickable link.

    Returns:
        The input text with character references replaced by formatted HTML, or
        unchanged text if search pattern not found or character data unavailable.

    Example:
        >>> go_character(context, '#1', 1, 'See character #1', run_obj, True, False)
        'See character <a class="link_show_char" href="/run/char/1">John Doe</a>'

    """
    # Check if character data exists in context
    if "chars" not in context:
        return text

    # Verify specific character number exists
    if character_number not in context["chars"]:
        return text

    # Early return if search pattern not in text
    if search_pattern not in text:
        return text

    # Get character data from context
    character_data = context["chars"][character_number]

    # Generate character URL using run slug and character uuid
    character_url = get_url(
        reverse("character", args=[run.get_slug(), character_data["uuid"]]),
        context["association_slug"],
    ).replace('"', "")

    # Create either simple bold name or full link based on simple flag
    if simple:
        name_parts = character_data["name"].split()
        first_name = name_parts[0] if name_parts else ""
        formatted_link = f"<b>{escape(first_name)}</b>"
    else:
        formatted_link = (
            f"<a class='link_show_char' href='{escape(character_url)}'>{escape(character_data['name'])}</a>"
        )

        # Add tooltip wrapper if tooltips are enabled
        if include_tooltip:
            tooltip_content = get_tooltip(context, character_data)
            formatted_link = (
                "<span class='has_show_char'>"
                + formatted_link
                + f"</span><span class='hide show_char'>{tooltip_content}</span>"
            )

    # Replace search pattern with generated link/name
    return _replace_reference(text, search_pattern, formatted_link)


def _remove_unimportant_prefix(text: str) -> str:
    """Remove first occurrence of $unimportant from text and clean up empty HTML tags at start.

    This function removes the first occurrence of the '$unimportant' marker from the input text.
    If the marker was found and removed, it then proceeds to clean up any empty HTML tags
    and whitespace characters that appear at the beginning of the resulting text.

    Args:
        text: Text that may contain $unimportant prefix. Can be None or empty string.

    Returns:
        The processed text with $unimportant removed and empty HTML tags cleaned up.
        Returns the original text if it's None or empty, or if no $unimportant marker was found.

    Example:
        >>> _remove_unimportant_prefix("$unimportant<p></p>Hello world")
        "Hello world"
        >>> _remove_unimportant_prefix("Regular text")
        "Regular text"

    """
    # Return early if text is None or empty
    if not text:
        return text

    # Store original text to check if replacement occurred
    original_text = text
    # Remove first occurrence of $unimportant marker
    text = text.replace("$unimportant", "", 1)

    # Only clean up empty tags if $unimportant was actually replaced
    if text != original_text:
        # Iteratively remove empty HTML tags and whitespace from the beginning
        while True:
            # Remove leading whitespace before checking for empty tags
            text_without_leading_whitespace = text.lstrip()

            # Match empty HTML tags like <p></p>, <div></div>, <span></span>, etc.
            # Also match \r, \n, &nbsp; and other whitespace characters inside tags
            empty_tag_match = re.match(
                r"^<(\w+)(?:\s[^>]*)?>(?:\s|&nbsp;){0,500}</\1>",
                text_without_leading_whitespace,
            )

            # If empty tag found, remove it and continue loop
            if empty_tag_match:
                text = text_without_leading_whitespace[empty_tag_match.end() :]
            else:
                # No more empty tags found, use stripped text and exit loop
                text = text_without_leading_whitespace
                break

    return text


CHARACTER_REFERENCE_RE = re.compile(r"([#@^])(\d+)(?!\d)")


def _get_hidden_characters(context: dict, run: Run) -> dict[int, tuple[str, str]]:
    """Return number -> (name, uuid) of event characters missing from the context chars."""
    if "hidden_chars" not in context:
        visible_chars = context["chars"]
        context["hidden_chars"] = {
            number: (name, uuid)
            for number, name, uuid in get_event_elements(run.event_id, Character, context=context).values_list(
                "number", "name", "uuid"
            )
            if number not in visible_chars
        }
    return context["hidden_chars"]


def _replace_hidden_characters(context: dict, text: str, run: Run) -> str:
    """Replace references to hidden characters.

    Organizer pages show the name linked to the character with a hidden marker,
    other pages show a placeholder that does not reveal the character.
    """
    if "chars" not in context or not text:
        return text

    hidden_chars = _get_hidden_characters(context, run)
    if not hidden_chars:
        return text

    is_orga_page = bool(context.get("orga_page"))

    def _replace(match: re.Match[str]) -> str:
        number = int(match.group(2))
        if number not in hidden_chars:
            return match.group(0)

        if not is_orga_page:
            return f"<span class='unknown_char'>[{escape(_('Unknown character'))}]</span>"

        name, uuid = hidden_chars[number]
        if match.group(1) == "^":
            name_parts = name.split()
            name = name_parts[0] if name_parts else name
        character_url = reverse("orga_characters_view", args=[run.get_slug(), uuid])
        hidden_label = escape(_("Hidden character"))
        return (
            f"<a class='hidden_char' href='{escape(character_url)}' title='{hidden_label}'>"
            f"{escape(name)} <i class='fa-solid fa-eye-slash'></i></a>"
        )

    return CHARACTER_REFERENCE_RE.sub(_replace, text)


@register.simple_tag(takes_context=True)
def show_char(context: dict, element: dict | str | None, run: Run, include_tooltip: int) -> str:
    """Template tag to process text and convert character references to links.

    This function processes text content and converts character references (prefixed with
    #, @, or ^) into clickable links. It also handles character tooltips and removes
    unimportant tags from the processed text.

    Args:
        context: Template context dictionary containing rendering state
        element: Text element to process - can be a string, dict with 'text' key, or None
        run: Run instance used for character lookup and event context
        include_tooltip: Whether to include character tooltips in generated links

    Returns:
        Safe HTML string with character references converted to links and unimportant
        tags removed

    """
    # Extract text content from various input types and sanitize to prevent XSS
    if isinstance(element, dict) and "text" in element:
        text = _sanitize_html(element["text"]) + " "
    elif element is not None:
        text = _sanitize_html(str(element)) + " "
    else:
        text = ""

    # Cache the maximum character number for this run's event to avoid repeated queries
    if "max_ch_number" not in context:
        context["max_ch_number"] = get_event_elements(run.event_id, Character, context=context).aggregate(
            Max("number")
        )["number__max"]

    # Handle case where no characters exist in the event
    if not context["max_ch_number"]:
        context["max_ch_number"] = 0

    # Process character references in descending order to avoid partial matches
    # #XX creates relationships, @XX counts as character in faction/plot, ^XX is simple reference
    for character_number in range(context["max_ch_number"], 0, -1):
        text = go_character(
            context, f"#{character_number}", character_number, text, run, include_tooltip=include_tooltip
        )
        text = go_character(
            context, f"@{character_number}", character_number, text, run, include_tooltip=include_tooltip
        )
        text = go_character(
            context, f"^{character_number}", character_number, text, run, include_tooltip=include_tooltip, simple=True
        )

    # References left are to characters not shown to players (hidden ones)
    text = _replace_hidden_characters(context, text, run)

    # Clean up unimportant tags by removing $unimportant prefix and empty tags
    text = _remove_unimportant_prefix(text)

    # Text is already HTML-safe from character link processing, so we can mark it as such
    return format_html("{}", mark_safe(text))  # noqa: S308


def go_trait(
    context: dict,
    search: str,
    trait_number: int,
    text: str,
    run: Run,
    *,
    include_tooltip: bool,
    simple: bool = False,
) -> str:
    """Replace trait reference with character link.

    Searches for a pattern in text and replaces it with either a character name
    or a clickable link to the character page, depending on the simple flag.

    Args:
        context: Template context dictionary containing trait and character data
        search: Pattern string to search for in the text
        trait_number: Trait number identifier to look up the associated character
        text: Input text containing the search pattern to be replaced
        run: Run instance used for character lookup operations
        include_tooltip: Whether to include hover tooltip in the generated link
        simple: If True, returns bold character name; if False, returns full HTML link

    Returns:
        Modified text string with trait reference replaced by character link or name,
        or original text if pattern not found or character data unavailable

    """
    # Early return if search pattern not found in text
    if search not in text:
        return text

    # Initialize traits cache if not present in context
    if "traits" not in context:
        context["traits"] = {}

    # Get character number from cached traits or fetch from database
    if trait_number in context["traits"]:
        character_number = context["traits"][trait_number]["char"]
    else:
        character = get_trait_character(run, trait_number)
        if not character:
            return text
        character_number = character.number

    # Verify character exists in context data
    if character_number not in context["chars"]:
        return text

    # Get character data from context
    character_data = context["chars"][character_number]

    # Generate appropriate output based on simple flag
    if simple:
        # Simple mode: return bold first name only
        name_parts = character_data["name"].split()
        first_name = name_parts[0] if name_parts else ""
        link = f"<b>{escape(first_name)}</b>"
    else:
        # Full mode: generate clickable link with optional tooltip
        tooltip = ""
        if include_tooltip:
            tooltip = get_tooltip(context, character_data)

        # Build character page URL
        character_url = get_url(
            reverse("character", args=[run.get_slug(), character_data["uuid"]]),
            context["slug"],
        )

        # Create HTML link with hover functionality
        link = (
            f"<span class='has_show_char'><a href='{escape(character_url)}'>{escape(character_data['name'])}</a></span>"
            f"<span class='hide show_char'>{tooltip}</span>"
        )

    # Replace search pattern with generated link/name
    return _replace_reference(text, search, link)


@register.simple_tag(takes_context=True)
def show_trait(context: dict, text: str, run: Run, include_tooltip: bool) -> str:  # noqa: FBT001
    """Template tag to process text and convert trait references to character links.

    Args:
        context: Template context
        text (str): Text containing trait references
        run: Run instance for trait lookup
        include_tooltip (bool): Whether to include character tooltips

    Returns:
        str: Safe HTML with trait references converted to character links

    """
    # Sanitize input text to prevent XSS
    text = _sanitize_html(text)

    if "max_trait" not in context:
        context["max_trait"] = Trait.objects.filter(event_id=run.event_id).aggregate(Max("number"))["number__max"]

    if not context["max_trait"]:
        context["max_trait"] = 0

    for trait_number in range(context["max_trait"], 0, -1):
        text = go_trait(context, f"#{trait_number}", trait_number, text, run, include_tooltip=include_tooltip)
        text = go_trait(context, f"@{trait_number}", trait_number, text, run, include_tooltip=include_tooltip)
        text = go_trait(
            context, f"^{trait_number}", trait_number, text, run, include_tooltip=include_tooltip, simple=True
        )

    # Text is already HTML-safe from trait link processing, so we can mark it as such
    return format_html("{}", mark_safe(text))  # noqa: S308


@register.simple_tag
def key(d: Any, key_name: Any, s_key_name: Any = None) -> Any:
    """Template tag to safely get dictionary value by key.

    Args:
        d (dict): Dictionary to look up
        key_name: Primary key name
        s_key_name: Optional secondary key to append

    Returns:
        any: Dictionary value or empty string if not found

    """
    if not key_name:
        return ""
    if s_key_name:
        key_name = str(key_name) + "_" + str(s_key_name)
    if key_name in d:
        return d[key_name]
    key_name = str(key_name)
    if key_name in d:
        return d[key_name]
    return ""


@register.simple_tag
def get_field(form: Form, field_name: str) -> BoundField | str:
    """Template tag to safely get form field by name."""
    if field_name in form:
        return form[field_name]
    return ""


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
}

_ALLOWED_HTML_ATTRS: dict[str, set[str]] = {
    "*": {"class", "id", "style"},
    "a": {"href", "title", "target"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan", "scope"},
}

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

    def __init__(self, extra_attrs: dict[str, set[str]] | None = None) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: list[str] = []
        self._extra_attrs = extra_attrs or {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _ALLOWED_HTML_TAGS:
            return
        allowed = _ALLOWED_HTML_ATTRS.get("*", set()) | _ALLOWED_HTML_ATTRS.get(tag, set())
        allowed |= self._extra_attrs.get("*", set()) | self._extra_attrs.get(tag, set())
        safe_attrs = []
        has_target = False
        for attr, raw_val in attrs:
            if attr not in allowed or raw_val is None:
                continue
            if attr in ("href", "src") and not _is_safe_url(raw_val):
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
        if tag in _ALLOWED_HTML_TAGS:
            self._parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self._parts.append(escape(data))

    def handle_entityref(self, name: str) -> None:
        self._parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._parts.append(f"&#{name};")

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


def _sanitize_html(text: str, extra_attrs: dict[str, set[str]] | None = None) -> str:
    """Sanitize HTML to prevent XSS while preserving safe formatting tags.

    extra_attrs allows further attributes by tag ("*" for all tags), e.g. the style
    attribute, whose CSS is still checked against dangerous patterns.
    """
    if not text:
        return text
    sanitizer = _HtmlSanitizer(extra_attrs)
    sanitizer.feed(_escape_plain_symbols(text))
    sanitizer.close()
    return sanitizer.get_html()


@register.filter
def sanitize_html(text: str) -> str:
    """Template filter to sanitize HTML and return safe string."""
    return mark_safe(_sanitize_html(str(text)) if text else "")  # noqa: S308


@register.simple_tag(takes_context=True)
def get_field_show_char(context: dict, form: Form, name: str, run: Run, tooltip: bool) -> str:  # noqa: FBT001
    """Template tag to get form field and process character references."""
    if name in form:
        v = form[name]
        if isinstance(v, dict) and "text" in v:
            v = {**v, "text": _sanitize_html(v["text"])}
        elif v is not None:
            v = _sanitize_html(str(v))
        return show_char(context, v, run, include_tooltip=tooltip)
    return ""


@register.simple_tag
def get_deep_field(form: Form | dict, key1: str, key2: str) -> Any:
    """Template tag to get nested form field value."""
    if key2 in form.get(key1, {}):
        return form[key1][key2]
    return ""


@register.filter
def get_form_field(form: Form, name: str) -> BoundField | str:
    """Template filter to get form field by name."""
    if name in form.fields:
        return form[name]
    return ""


@register.simple_tag
def lookup(obj: Any, prop: str) -> Any:
    """Template tag to safely get object attribute."""
    if hasattr(obj, prop):
        value = getattr(obj, prop)
        if value:
            return value
    return ""


@register.simple_tag
def get_registration_option(registration: Any, number: Any) -> Any:
    """Template tag to get registration option form text."""
    v = getattr(registration, f"option_{number}")
    if v:
        return get_option_form_text(v)
    return ""


@register.simple_tag
def gt(value: Any, arg: Any) -> Any:
    """Template tag for greater than comparison."""
    return value > int(arg)


@register.simple_tag
def lt(value: Any, arg: Any) -> Any:
    """Template tag for less than comparison."""
    return value < int(arg)


@register.simple_tag
def gte(value: Any, arg: Any) -> Any:
    """Template tag for greater than or equal comparison."""
    return value >= int(arg)


@register.simple_tag
def lte(value: Any, arg: Any) -> Any:
    """Template tag for less than or equal comparison."""
    return value <= int(arg)


@register.simple_tag
def length_gt(value: Any, arg: Any) -> Any:
    """Template tag for length greater than comparison."""
    return len(value) > int(arg)


@register.simple_tag
def length_lt(value: Any, arg: Any) -> Any:
    """Template tag for length less than comparison."""
    return len(value) < int(arg)


@register.simple_tag
def length_gte(value: Any, arg: Any) -> Any:
    """Template tag for length greater than or equal comparison."""
    return len(value) >= int(arg)


@register.simple_tag
def length_lte(value: Any, arg: Any) -> Any:
    """Template tag for length less than or equal comparison."""
    return len(value) <= int(arg)


@register.simple_tag
def define(val: Any = None) -> Any:
    """Template tag to define/store a value in templates."""
    return val


@register.filter(name="template_trans")
def template_trans(text: Any) -> Any:
    """Template filter for safe translation of text."""
    try:
        return _(text)
    except (TypeError, ValueError, AttributeError) as e:
        logger.debug("Translation failed for text: %s", e)
        return text


@register.simple_tag(takes_context=True)
def get_char_profile(context: Any, char: Any) -> Any:
    """Template tag to get character profile image URL."""
    if char.get("player_prof"):
        return char["player_prof"]
    if "cover" in context["features"]:
        if "cover_orig" in context and "cover" in char:
            return char["cover"]
        if "thumb" in char:
            return char["thumb"]
    return "/static/larpmanager/assets/blank-avatar.svg"


@register.simple_tag(takes_context=True)
def get_login_url(context: dict, provider: str, **params: Any) -> str:
    """Template tag to generate OAuth login URL with parameters.

    This function constructs a complete OAuth login URL by combining the provider's
    login endpoint with query parameters. It handles redirect URLs, scope, and
    authentication parameters while cleaning up empty values.

    Args:
        context: Template context dictionary containing the request object
        provider: OAuth provider name (e.g., 'google', 'facebook')
        **params: Additional URL parameters to include in the login URL

    Returns:
        Complete login URL with properly encoded query parameters

    Example:
        >>> get_login_url(context, 'google', scope='email', process='redirect')
        '/accounts/google/login/?scope=email&process=redirect&next=%2Fdashboard%2F'

    """
    request = context.get("request")
    query = dict(params)

    # Extract and validate authentication-specific parameters
    auth_params = query.get("auth_params")
    scope = query.get("scope")
    process = query.get("process")

    # Clean up empty string parameters to avoid cluttering the URL
    if scope == "":
        del query["scope"]
    if auth_params == "":
        del query["auth_params"]

    # Handle redirect URL logic based on current request and process type
    if REDIRECT_FIELD_NAME not in query:
        redirect = get_request_param(request, REDIRECT_FIELD_NAME)
        if redirect:
            query[REDIRECT_FIELD_NAME] = redirect
        elif process == "redirect":
            # Use current page as redirect target for redirect process
            query[REDIRECT_FIELD_NAME] = request.get_full_path()
    elif not query[REDIRECT_FIELD_NAME]:
        # Remove redirect field if it exists but is empty
        del query[REDIRECT_FIELD_NAME]

    # Construct the final URL with provider endpoint and encoded parameters
    url = _provider_login_path(provider)
    return url + "?" + urlencode(query)


def _oidc_provider_ids() -> set[str]:
    """Return the ids of the configured OpenID Connect apps."""
    apps = getattr(conf_settings, "SOCIALACCOUNT_PROVIDERS", {}).get("openid_connect", {}).get("APPS", [])
    return {app.get("provider_id") for app in apps if app.get("client_id")}


def _provider_login_path(provider: str) -> str:
    """Return the login path of a social provider (OpenID Connect apps live under their provider id)."""
    if provider == EASYVEREIN_PROVIDER or provider in _oidc_provider_ids():
        return reverse("openid_connect_login", kwargs={"provider_id": provider})
    return reverse(provider + "_login")


@register.simple_tag(takes_context=True)
def oidc_provider_enabled(context: dict, provider_id: str) -> bool:
    """Return whether an OpenID Connect login provider is configured (EasyVerein: by the current organization)."""
    if provider_id == EASYVEREIN_PROVIDER:
        return is_easyverein_login_enabled((context.get("association") or {}).get("id"))
    return provider_id in _oidc_provider_ids()


@register.simple_tag(takes_context=True)
def get_social_login_url(context: dict, provider: str) -> str:
    """Build the OAuth login URL, routing subdomain logins through the main domain.

    Google's OAuth redirect URI is only registered for the main domain, so a login
    started on an association subdomain must begin on the main domain instead,
    carrying a 'next' pointing back to /after_login/<slug>/ to return afterwards,
    which in turn carries the page to land on in the subdomain.
    This must be resolved server-side (not via client JS) so it can't race with
    the page load and silently fall back to a same-domain login.
    """
    association = context.get("association") or {}
    if not association.get("id"):
        return get_login_url(context, provider)

    main_domain = association["main_domain"]
    next_url = f"https://{main_domain}/after_login/{association['slug']}/"
    destination = get_auth_next_url(context.get("request"))
    if destination:
        next_url += "?" + urlencode({REDIRECT_FIELD_NAME: destination})
    url = _provider_login_path(provider)
    return f"https://{main_domain}{url}?{urlencode({REDIRECT_FIELD_NAME: next_url})}"


@register.simple_tag(takes_context=True)
def auth_next_query(context: dict) -> str:
    """Return the '?next=...' query for login/signup links, so the user comes back here."""
    next_url = get_auth_next_url(context.get("request"))
    if not next_url:
        return ""
    return "?" + urlencode({REDIRECT_FIELD_NAME: next_url})


@register.filter
def replace_underscore(value: Any) -> Any:
    """Template filter to replace underscores with spaces."""
    return value.replace("_", " ")


@register.filter
def remove(value: Any, args: Any) -> Any:
    """Template filter to remove specific text from string."""
    args = args.replace("_", " ")
    txt = re.sub(re.escape(args), "", value, flags=re.IGNORECASE)
    return txt.strip()


@register.simple_tag
def skin_css_url(*parts: Any) -> str:
    """Return the URL of a generated skin CSS file, named "css/<parts joined by _>.css" (always local)."""
    name = "_".join(str(part) for part in parts)
    return skin_css_storage.url(f"css/{name}.css")


@register.filter
def storage_url(path: Any, obj: object = None) -> Any:
    """Template filter to resolve a stored file path to its downloadable URL.

    Storage backends serving files from a relative path (e.g. local filesystem)
    return a domain-less URL, which only works embedded in the page it was
    rendered on. Passing obj (an Association, or anything carrying one) makes
    the URL absolute, so it also works out of that context, e.g. in a PDF.
    """
    if not path:
        return ""
    url = default_storage.url(path)
    if obj and not url.startswith(("http://", "https://")):
        url = get_url(url.lstrip("/"), obj)
    return url


@register.filter
def storage_filename(path: Any) -> Any:
    """Template filter to extract the display filename from a stored file path."""
    if not path:
        return ""
    return display_filename(path)


@register.simple_tag
def get_character_field(value: Any, options: Any) -> Any:
    """Template tag to format character field values using options."""
    if isinstance(value, str):
        return value
    result = []
    for idx in value:
        with contextlib.suppress(IndexError, KeyError, TypeError):
            result.append(options[idx]["name"])
    return ", ".join(result)


@register.filter
def format_decimal(decimal_value: Any) -> Any:
    """Template filter to format decimal values for display."""
    return _format_decimal(decimal_value)


@register.filter
def get_attributes(obj: Any) -> dict[str, Any]:
    """Template filter to get object attributes as dictionary."""
    return {k: v for k, v in vars(obj).items() if not k.startswith("_")}


@register.filter
def not_in(value: Any, arg: Any) -> Any:
    """Template filter to check if value is not in comma-separated list."""
    return value not in arg.split(",")


@register.filter
def abs_value(value: Any) -> Any:
    """Template filter to get absolute value."""
    try:
        return abs(value)
    except (TypeError, ValueError):
        return value


@register.filter
def concat(val1: Any, val2: Any) -> str:
    """Template filter to concatenate two values."""
    return f"{val1}{val2}"


@register.filter
def pretty_url(value: Any) -> str:
    """Template filter to display an url without scheme, www prefix and trailing slash."""
    if not value:
        return ""
    text = str(value)
    for prefix in ("https://", "http://", "www."):
        text = text.removeprefix(prefix)
    return text.rstrip("/")


@register.simple_tag
def activation_hint(slug: str) -> str:
    """Return the translated hint text for an activation checklist slug."""
    return get_hint_for_slug(slug)


@register.filter
def version_body_classes(effective_version: int) -> str:
    """Return CSS body classes for interface version gating."""
    if not effective_version:
        return ""
    return " ".join(f"new_v{v}" for v in range(_VERSION_BODY_CLASS_START, int(effective_version) + 1))


@register.simple_tag(takes_context=True)
def module_badges(context: dict, module: dict) -> dict[str, int]:
    """Return the pending-work counts of a sidebar module: of its children, and of all its pages."""
    badges = context.get("sidebar_badges")
    if not badges:
        return {"children": 0, "total": 0}
    children = sum(badges.get(permission["slug"], 0) for permission in module["children"])
    head = badges.get(module["head"]["slug"], 0) if module["head"] else 0
    return {"children": children, "total": children + head}


@register.simple_tag
def recent_blog_posts() -> list[dict]:
    """Return the recent blog posts, empty when the blog has no recent post."""
    return get_recent_blogs()
