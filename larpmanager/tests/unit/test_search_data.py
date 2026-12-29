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

"""Tests for the data sent to the browser by the search page and the casting preferences widget."""

import json
import re
from http import HTTPStatus

from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.urls import reverse

from larpmanager.cache.character import reset_event_cache_all
from larpmanager.cache.config import save_single_config
from larpmanager.cache.feature import clear_event_features_cache, get_event_features
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus
from larpmanager.models.registration import RegistrationCharacterRel
from larpmanager.models.writing import Faction, FactionType
from larpmanager.tests.unit.base import BaseTestCase

MARKUP = "</script><script>window.injected = 1</script>"


class TestSearchData(BaseTestCase):
    """The search page sends only what its visitors can see, without breaking out of the script."""

    def setUp(self) -> None:
        """Create a character with a player, a public faction and a secret one."""
        super().setUp()
        self.run = self.get_run()
        self.event = self.run.event
        self.event.slug = "searchevent"
        self.event.save()
        self.run.development = DevelopStatus.SHOW
        self.run.save()
        for slug in ("character", "faction"):
            self.event.features.add(Feature.objects.get_or_create(slug=slug, defaults={"overall": False})[0])
        clear_event_features_cache(self.event.id)
        assert "faction" in get_event_features(self.event.id)

        self.hero = self.character(event=self.event, name=f"Hero {MARKUP}", teaser="Teaser of the hero")
        self.hidden = self.character(event=self.event, name="Hidden villain", hide=True)
        for name, typ in (("Public guild", FactionType.PRIM), ("Secret cult", FactionType.SECRET)):
            faction = Faction.objects.create(event=self.event, name=name, typ=typ)
            faction.characters.add(self.hero)

        user = User.objects.create_user(username="search_player", email="search_player@example.com")
        user.member.first_aid = "y"
        user.member.save()
        registration = self.create_registration(member=user.member, run=self.run)
        RegistrationCharacterRel.objects.create(
            registration=registration, character=self.hero, custom_private="Private note"
        )
        reset_event_cache_all(self.run.id)

    def _get(self) -> tuple[str, dict]:
        """Return the content of the page and the data sent to its script."""
        session = self.client.session
        session["debug_slug"] = self.get_association().slug
        session.save()
        response = self.client.get(reverse("search", args=[self.run.get_slug()]))
        assert response.status_code == HTTPStatus.OK
        content = response.content.decode()
        match = re.search(r'<script id="search-data" type="application/json">(.*?)</script>', content, re.DOTALL)
        return content, json.loads(match.group(1))

    def test_only_public_data_sent(self) -> None:
        """Private data of the player, hidden characters and secret factions are not sent."""
        content, data = self._get()

        hero = next(el for el in data["characters"].values() if el["uuid"] == str(self.hero.uuid))
        assert hero["player_uuid"]
        assert hero["teaser"] == "Teaser of the hero"
        assert not {"first_aid", "private", "player_id", "player_full"} & hero.keys()
        assert "Private note" not in content
        assert "Hidden villain" not in content
        assert "Secret cult" not in content
        assert "Public guild" in [faction["name"] for faction in data["factions"].values()]

    def test_teaser_sent_only_if_visible(self) -> None:
        """With the field visibility active, a teaser not shown to participants is not sent."""
        save_single_config(self.event, "writing_field_visibility", "True")
        save_single_config(self.run, "show_character", '["name"]')

        content, data = self._get()

        assert data["characters"]
        assert "Teaser of the hero" not in content

    def test_names_cannot_close_the_script(self) -> None:
        """A name containing markup is sent as data."""
        content, data = self._get()

        assert MARKUP not in content
        assert f"Hero {MARKUP}" in [el["name"] for el in data["characters"].values()]


class TestCastingWidgetData(BaseTestCase):
    """The casting preferences widget receives its data without breaking out of the script."""

    def test_names_cannot_close_the_script(self) -> None:
        """Names containing markup are sent as data."""
        choices = {"f1": {"c1": {"number": 1, "name": MARKUP}}}
        content = render_to_string(
            "elements/casting/preferences_widget.js.html",
            {
                "casting_max": 3,
                "casting_min": 1,
                "casting_factions": {"f1": MARKUP},
                "choices": choices,
                "already": ["c1"],
            },
        )

        assert MARKUP not in content
        match = re.search(r'<script id="casting-choices" type="application/json">(.*?)</script>', content)
        assert json.loads(match.group(1)) == choices
