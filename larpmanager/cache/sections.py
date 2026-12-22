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
"""Declarative sections of the relationship caches, and the engine that keeps them fresh.

A cache namespace (``"exp"``, ``"rels"``) declares its sections: the cached model, the M2M fields
its entries are built from, the builder of an entry and the background task that refreshes it.
:class:`RelationshipCache` handles every M2M change of the declared fields, in both directions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.db.models.signals import m2m_changed

from larpmanager.cache.dirty import mark_dirty, resolve_dirty_section

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from django.db.models import Model


@dataclass(frozen=True)
class CacheSection:
    """One section of a relationship cache.

    Attributes:
        name: Section name in the cached dict.
        model: Model whose instances are cached; must have an ``event_id``.
        builder: Function ``(item) -> dict`` that builds the entry of one item.
        relations: M2M fields declared on ``model`` whose changes make the entry stale.
        refresh_task: Dirty-aware background task ``(item_ids) -> None``; required with ``relations``.
        feature: Slug of the event feature the section depends on.
        on_related_changed: Function ``(event_id, related_ids) -> None`` that refreshes the objects
            on the other side of the relation, when they cache it too.
    """

    name: str
    model: type[Model]
    builder: Callable[[Any], dict[str, Any]]
    relations: tuple[str, ...] = ()
    refresh_task: Callable[[list[int]], None] | None = None
    feature: str = ""
    on_related_changed: Callable[[int, list[int]], None] | None = None


class RelationshipCache:
    """Engine that applies relationship changes to the sections of one cache namespace."""

    def __init__(self, cache_ns: str, sections: Iterable[CacheSection]) -> None:
        """Index the sections by name, and their relations by M2M through model."""
        self.cache_ns = cache_ns
        self.sections = {section.name: section for section in sections}
        self._relations = {
            getattr(section.model, field).through: (section, field)
            for section in self.sections.values()
            for field in section.relations
        }

    def connect(self) -> None:
        """Listen to the changes of every declared relation."""
        for through in self._relations:
            m2m_changed.connect(self.on_m2m_changed, sender=through)

    def refresh(self, name: str, item_ids: list[int], event_id: int | None) -> None:
        """Mark items of a section as dirty and schedule their refresh."""
        if not item_ids:
            return
        mark_dirty(self.cache_ns, name, item_ids, event_id)
        self.sections[name].refresh_task(item_ids)

    def resolve_dirty(self, event_id: int, cached_data: dict[str, Any]) -> bool:
        """Recompute in-place the dirty items of all sections, returning whether any was found."""
        resolved = [
            resolve_dirty_section(self.cache_ns, event_id, cached_data, section.name, section.model, section.builder)
            for section in self.sections.values()
        ]
        return any(resolved)

    def on_m2m_changed(
        self,
        sender: type,
        instance: Any,
        action: str,
        pk_set: set[int] | None,
        reverse: bool = False,  # noqa: FBT001, FBT002
        **kwargs: object,  # noqa: ARG002
    ) -> None:
        """Refresh the items affected by a change of a declared relation.

        Args:
            sender: The M2M through model
            instance: The section item, or the related object if reverse
            action: The M2M action (pre_add, post_add, etc.)
            pk_set: IDs on the other side of the relation; None on clear
            reverse: True if the change was made from the related object
            **kwargs: Additional signal arguments

        """
        section, field = self._relations[sender]
        store_attr = f"_cleared_{self.cache_ns}_{section.name}_{field}"

        # The rows are already gone on post_clear, so what they linked is captured beforehand
        if action == "pre_clear":
            if reverse:
                setattr(instance, store_attr, self._get_item_events(section, **{field: instance}))
            elif section.on_related_changed:
                setattr(instance, store_attr, list(getattr(instance, field).values_list("pk", flat=True)))
            return

        if action not in ("post_add", "post_remove", "post_clear"):
            return

        cleared = instance.__dict__.pop(store_attr, []) if action == "post_clear" else []

        if reverse:
            item_events = cleared or self._get_item_events(section, id__in=pk_set or ())
            related_ids = [instance.pk]
        else:
            item_events = [(instance.pk, instance.event_id)]
            related_ids = cleared or list(pk_set or ())

        # Items can belong to a different event than the related object, as in campaigns
        ids_by_event: dict[int, list[int]] = {}
        for item_id, event_id in item_events:
            ids_by_event.setdefault(event_id, []).append(item_id)

        for event_id, item_ids in ids_by_event.items():
            self.refresh(section.name, item_ids, event_id)
            if section.on_related_changed and related_ids:
                section.on_related_changed(event_id, related_ids)

    @staticmethod
    def _get_item_events(section: CacheSection, **filters: Any) -> list[tuple[int, int]]:
        """Return the (id, event_id) pairs of the section items matching the filters."""
        return list(section.model.objects.filter(**filters).values_list("id", "event_id").distinct())
