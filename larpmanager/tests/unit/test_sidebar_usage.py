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

"""Unit tests for the recent pages section of the manage sidebar."""

import json

from django.core.cache import cache
from django.test import RequestFactory, override_settings
from django.urls import reverse

from larpmanager.cache.config import get_member_config, save_single_config
from larpmanager.cache.sidebar_usage import (
    SIDEBAR_PINNED_MAX,
    SIDEBAR_RECENT_MIN_VISITS,
    SIDEBAR_RECENT_SIZE,
    SIDEBAR_USAGE_HALF_LIFE,
    flush_sidebar_usage,
    get_sidebar_usage_key,
    record_sidebar_usage,
    set_sidebar_pin,
    set_sidebar_shortcuts,
)
from larpmanager.models.access import EventPermission, PermissionModule
from larpmanager.models.base import Feature
from larpmanager.tests.unit.base import BaseTestCase


def _permissions(*slugs: str, hidden: tuple[str, ...] = ()) -> dict:
    """Build a sidebar permissions structure with one module."""
    return {("Module", "icon"): [{"slug": slug, "name": slug, "icon": "", "hidden": slug in hidden} for slug in slugs]}


class TestSidebarUsage(BaseTestCase):
    """Usage of manage pages is counted per member and shown as recent pages."""

    def setUp(self) -> None:
        """Enable the recent section for the member."""
        super().setUp()
        cache.clear()
        self.member = self.get_member()
        self.association_id = self.get_association().id
        save_single_config(self.member, "sidebar_recent", "True")

    def _context(self) -> dict:
        """Build a fresh request context, as each request does."""
        return {"member": self.member, "association_id": self.association_id}

    def _visit(self, scope: str, slug: str, times: int = SIDEBAR_RECENT_MIN_VISITS) -> None:
        """Visit a page the given number of times, each in its own request."""
        for _unused in range(times):
            record_sidebar_usage(RequestFactory().get("/"), self._context(), scope, slug)

    def _recent(self, scope: str, permissions: dict) -> list[str]:
        """Return the slugs of the recent pages shown in the sidebar."""
        context = self._context()
        set_sidebar_shortcuts(context, scope, permissions)
        return [permission["slug"] for permission in context.get(f"{scope}_recent", [])]

    def test_disabled_does_nothing(self) -> None:
        """Without the preference nothing is stored nor shown."""
        save_single_config(self.member, "sidebar_recent", "False")
        self._visit("event", "orga_characters")
        self.assertIsNone(cache.get(get_sidebar_usage_key(self.member.id)))
        self.assertEqual(self._recent("event", _permissions("orga_characters")), [])

    def test_only_page_loads_counted(self) -> None:
        """Form submissions and ajax calls are not counted."""
        factory = RequestFactory()
        record_sidebar_usage(factory.post("/"), self._context(), "event", "orga_characters")
        record_sidebar_usage(
            factory.get("/", headers={"x-requested-with": "XMLHttpRequest"}),
            self._context(),
            "event",
            "orga_characters",
        )
        self.assertIsNone(cache.get(get_sidebar_usage_key(self.member.id)))

    def test_most_used_in_sidebar_order(self) -> None:
        """The most used pages are picked, capped, and listed in sidebar order."""
        slugs = [f"orga_page_{index}" for index in range(SIDEBAR_RECENT_SIZE + 2)]
        for index, slug in enumerate(slugs):
            self._visit("event", slug, times=SIDEBAR_RECENT_MIN_VISITS + index)
        sidebar_order = list(reversed(slugs))
        expected = [slug for slug in sidebar_order if slug in slugs[2:]]
        self.assertEqual(self._recent("event", _permissions(*sidebar_order)), expected)

    def test_order_stable_on_use(self) -> None:
        """Using a page more does not move it within the section."""
        self._visit("event", "orga_characters")
        self._visit("event", "orga_factions")
        permissions = _permissions("orga_characters", "orga_factions")
        self._visit("event", "orga_factions", times=10)
        self.assertEqual(self._recent("event", permissions), ["orga_characters", "orga_factions"])

    def test_min_score(self) -> None:
        """A page enters the section only after a few visits."""
        permissions = _permissions("orga_characters")
        self._visit("event", "orga_characters", times=SIDEBAR_RECENT_MIN_VISITS - 1)
        self.assertEqual(self._recent("event", permissions), [])
        self._visit("event", "orga_characters", times=1)
        self.assertEqual(self._recent("event", permissions), ["orga_characters"])

    def test_scopes_are_separate(self) -> None:
        """Event and organization pages are ranked separately."""
        self._visit("event", "orga_characters")
        self._visit("association", "exe_members")
        permissions = _permissions("orga_characters", "exe_members")
        self.assertEqual(self._recent("event", permissions), ["orga_characters"])
        self.assertEqual(self._recent("association", permissions), ["exe_members"])

    def test_only_visible_pages(self) -> None:
        """Pages not available in the sidebar, or hidden, are not shown."""
        self._visit("event", "orga_characters")
        self._visit("event", "orga_factions")
        self._visit("event", "orga_hidden")
        permissions = _permissions("orga_characters", "orga_hidden", hidden=("orga_hidden",))
        self.assertEqual(self._recent("event", permissions), ["orga_characters"])

    def test_old_usage_decays(self) -> None:
        """A page used often long ago drops out of the section."""
        self._visit("event", "orga_old", times=20)
        key = get_sidebar_usage_key(self.member.id)
        usage = cache.get(key)
        usage["scopes"][f"{self.association_id}_event"]["orga_old"][1] -= 10 * SIDEBAR_USAGE_HALF_LIFE
        cache.set(key, usage)
        self._visit("event", "orga_new")
        self.assertEqual(self._recent("event", _permissions("orga_old", "orga_new")), ["orga_new"])

    def test_flush_persists_and_reloads(self) -> None:
        """Flushed usage is saved on the member and reloaded after the cache is lost."""
        self._visit("event", "orga_characters")
        flush_sidebar_usage()

        stored = json.loads(get_member_config(self.member.id, "sidebar_usage", bypass_cache=True))
        self.assertIn("orga_characters", stored[f"{self.association_id}_event"])
        self.assertFalse(cache.get(get_sidebar_usage_key(self.member.id))["dirty"])

        cache.delete(get_sidebar_usage_key(self.member.id))
        self.assertEqual(self._recent("event", _permissions("orga_characters")), ["orga_characters"])

    def test_invalid_stored_usage_is_reset(self) -> None:
        """Stored usage that is not valid json, or has another shape, is discarded."""
        for raw_value in ("not json", "[]", '{"x": []}', '{"x": {"orga_characters": "bad"}}'):
            cache.delete(get_sidebar_usage_key(self.member.id))
            save_single_config(self.member, "sidebar_usage", raw_value)
            self.assertEqual(self._recent("event", _permissions("orga_characters")), [])
            self._visit("event", "orga_characters")
            self.assertEqual(self._recent("event", _permissions("orga_characters")), ["orga_characters"])

    def test_pinned_shown_and_not_recent(self) -> None:
        """Pinned pages are shown in pin order, and left out of the recent ones."""
        self._visit("event", "orga_characters")
        self._visit("event", "orga_factions")
        set_sidebar_pin(self.member, self.association_id, "event", "orga_factions", pinned=True)
        set_sidebar_pin(self.member, self.association_id, "event", "orga_plots", pinned=True)
        permissions = _permissions("orga_characters", "orga_plots", "orga_factions")

        context = self._context()
        set_sidebar_shortcuts(context, "event", permissions)
        self.assertEqual(
            [permission["slug"] for permission in context["event_pinned"]], ["orga_factions", "orga_plots"]
        )
        self.assertEqual([permission["slug"] for permission in context["event_recent"]], ["orga_characters"])
        self.assertEqual(context["event_shortcut_slugs"], {"orga_characters", "orga_factions", "orga_plots"})

        set_sidebar_pin(self.member, self.association_id, "event", "orga_factions", pinned=False)
        self.assertEqual(self._recent("event", permissions), ["orga_characters", "orga_factions"])

    def test_pinned_without_recent(self) -> None:
        """Pinned pages are shown even with the recent section disabled, only if visible."""
        save_single_config(self.member, "sidebar_recent", "False")
        set_sidebar_pin(self.member, self.association_id, "association", "exe_members", pinned=True)
        set_sidebar_pin(self.member, self.association_id, "association", "exe_hidden", pinned=True)
        context = self._context()
        set_sidebar_shortcuts(context, "association", _permissions("exe_members", "exe_hidden", hidden=("exe_hidden",)))
        self.assertEqual([permission["slug"] for permission in context["association_pinned"]], ["exe_members"])
        self.assertNotIn("association_recent", context)

    def test_pinned_max(self) -> None:
        """No more pages are pinned past the maximum."""
        for index in range(SIDEBAR_PINNED_MAX):
            self.assertTrue(set_sidebar_pin(self.member, self.association_id, "event", f"orga_{index}", pinned=True))
        self.assertFalse(set_sidebar_pin(self.member, self.association_id, "event", "orga_extra", pinned=True))

    def test_pin_view(self) -> None:
        """The pin view accepts only known pages and scopes."""
        feature = Feature.objects.create(name="Characters", slug="characters_feature")
        permission_module = PermissionModule.objects.create(name="Writing", slug="writing_perms", icon="pen")
        EventPermission.objects.create(
            name="Characters", slug="orga_characters", descr="Characters", feature=feature, module=permission_module
        )
        self.client.force_login(self.member.user)
        site_settings = override_settings(SLUG_ASSOC=self.get_association().slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)
        response = self.client.post(reverse("sidebar_pin"), {"scope": "event", "slug": "orga_characters", "pin": "1"})
        self.assertEqual(response.json()["res"], "ok")
        stored = json.loads(get_member_config(self.member.id, "sidebar_pinned", bypass_cache=True))
        self.assertEqual(stored[f"{self.association_id}_event"], ["orga_characters"])

        response = self.client.post(reverse("sidebar_pin"), {"scope": "event", "slug": "not_a_page", "pin": "1"})
        self.assertEqual(response.json()["res"], "ko")
        response = self.client.post(reverse("sidebar_pin"), {"scope": "other", "slug": "orga_characters", "pin": "1"})
        self.assertEqual(response.json()["res"], "ko")

    def test_pinned_full_drops_not_visible(self) -> None:
        """Once the pinned pages are full, the ones no longer visible are dropped to free room."""
        for index in range(SIDEBAR_PINNED_MAX):
            set_sidebar_pin(self.member, self.association_id, "event", f"orga_{index}", pinned=True)
        set_sidebar_shortcuts(self._context(), "event", _permissions("orga_0", "orga_1"))
        stored = json.loads(get_member_config(self.member.id, "sidebar_pinned", bypass_cache=True))
        self.assertEqual(stored[f"{self.association_id}_event"], ["orga_0", "orga_1"])
        self.assertTrue(set_sidebar_pin(self.member, self.association_id, "event", "orga_extra", pinned=True))
