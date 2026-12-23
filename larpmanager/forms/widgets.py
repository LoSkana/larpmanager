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

from typing import Any, ClassVar

from django import forms
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _


def _inject_description(option: dict, label: Any, desc: str) -> None:
    """Inject description HTML into option label; no-op when desc is empty."""
    if not desc:
        return
    option["label"] = format_html(
        '<span class="opt-body"><span class="opt-name">{}</span><small class="opt-desc">{}</small></span>',
        label,
        desc,
    )


def _inject_card(option: dict, label: Any, desc: str, meta: dict) -> None:
    """Render option as a card with structured name, price, availability, and description."""
    name = meta.get("name") or label
    price = meta.get("price")
    available = meta.get("available")

    price_html = format_html('<span class="opt-card-price">{}</span>', price) if price else mark_safe("")
    desc_html = format_html('<div class="opt-card-desc">{}</div>', desc) if desc else mark_safe("")
    avail_html = (
        format_html('<div class="opt-card-avail">{} {}</div>', available, _("available"))
        if available is not None
        else mark_safe("")
    )

    option["label"] = format_html(
        '<div class="opt-card-body">'
        '<div class="opt-card-header"><span class="opt-card-name">{}</span>{}</div>'
        "{}{}"
        "</div>",
        name,
        price_html,
        desc_html,
        avail_html,
    )


class _DescriptionOptionsMixin:
    """Mixin that injects per-option description and card layout into each option label."""

    template_name = "forms/widgets/description_options.html"

    def __init__(
        self,
        *args: Any,
        descriptions: dict | None = None,
        metadata: dict | None = None,
        collapse_unselected: bool | None = None,
        collapse_min: int = 2,
        gated_options: set[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Prepare widget metadata.

        collapse_unselected drives the collapse toggle: None disables it, True renders the
        unselected options already collapsed, False renders them visible with the link to collapse.
        collapse_min is the minimum number of options required for the toggle to appear.
        gated_options are the values hidden by their unmet requirements, left out of that count.
        """
        super().__init__(*args, **kwargs)
        self.descriptions = descriptions or {}
        self.metadata = metadata or {}
        self.collapse_unselected = collapse_unselected
        self.collapse_min = max(2, collapse_min)
        self.gated_options: set[str] = gated_options or set()

    def get_context(self, name: str, value: Any, attrs: dict | None) -> dict:
        """Add flags telling the template which options can be collapsed, and the initial state."""
        context = super().get_context(name, value, attrs)
        widget_context = context["widget"]
        collapsible = False
        collapsed = False
        if self.collapse_unselected is not None:
            options = [
                option for _group, group_options, _index in widget_context["optgroups"] for option in group_options
            ]
            # the options gated by their unmet requirements are not on the page: they do not count
            options = [option for option in options if str(option["value"]) not in self.gated_options]
            selected_count = sum(1 for option in options if option["selected"])
            # below the minimum number of options there is nothing worth hiding
            collapsible = len(options) >= self.collapse_min
            # start collapsed only if some option would actually stay out of view
            collapsed = collapsible and self.collapse_unselected and selected_count < len(options)
        widget_context["collapsible"] = collapsible
        widget_context["collapse_unselected"] = collapsed
        return context

    def create_option(
        self,
        name: str,
        value: Any,
        label: Any,
        selected: bool,  # noqa: FBT001
        index: int,
        **kwargs: Any,
    ) -> dict:
        option = super().create_option(name, value, label, selected, index, **kwargs)
        meta = self.metadata.get(str(value))
        desc = self.descriptions.get(str(value), "")
        if meta:
            _inject_card(option, label, desc, meta)
        else:
            _inject_description(option, label, desc)
        return option


class DescriptionRadioSelect(_DescriptionOptionsMixin, forms.RadioSelect):
    """RadioSelect that shows option description below each option label."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Prepare RadioSelect metadata."""
        super().__init__(*args, **kwargs)
        self.attrs.setdefault("class", "")
        self.attrs["class"] = (self.attrs["class"] + " reg-radio-class").strip()


class DescriptionCheckboxSelectMultiple(_DescriptionOptionsMixin, forms.CheckboxSelectMultiple):
    """CheckboxSelectMultiple that shows option description below each option label."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Prepare CheckboxSelectMultiple metadata."""
        super().__init__(*args, **kwargs)
        self.attrs.setdefault("class", "")
        self.attrs["class"] = (self.attrs["class"] + " reg-checkbox-class").strip()


class RankingWidget(forms.Widget):
    """Drag-reorder list of items, backed by a hidden comma-separated UUID input.

    ``value`` is the comma-separated ordered UUID string (matches what's stored in
    ``RegistrationAnswer.text``); ``items`` is the ordered list of ``(uuid, name)``
    tuples to render as draggable rows. When ``max_rank`` is set, only the first
    ``max_rank`` rows are ranked, the others are shown as unranked. When ``needs_confirm``
    is set, the order is submitted only once changed or confirmed. Self-contained:
    dropped into a form field's widget, it renders its full UI wherever ``{{ field }}``
    is called.
    """

    template_name = "forms/widgets/ranking.html"

    class Media:
        js: ClassVar[list] = ["larpmanager/assets/js/ranking.js"]

    def __init__(
        self,
        *args: Any,
        items: list[tuple[str, str]] | None = None,
        max_rank: int = 0,
        needs_confirm: bool = False,
        **kwargs: Any,
    ) -> None:
        """Store the ordered (uuid, name) items to render, how many are ranked, and if the order needs a confirm."""
        super().__init__(*args, **kwargs)
        self.items = items or []
        self.max_rank = max_rank
        self.needs_confirm = needs_confirm

    def get_context(self, name: str, value: Any, attrs: dict | None) -> dict:
        """Build template context for the drag-reorder widget."""
        ctx = super().get_context(name, value, attrs)
        ctx["widget"]["items"] = self.items
        ctx["widget"]["max_rank"] = self.max_rank
        ctx["widget"]["needs_confirm"] = self.needs_confirm
        return ctx
