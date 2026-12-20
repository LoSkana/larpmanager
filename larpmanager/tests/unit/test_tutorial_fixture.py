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

"""Tests for the tutorial and guide fixtures loaded on deploy."""

import re
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

import yaml
from bs4 import BeautifulSoup
from django.conf import settings
from django.core.management import call_command
from django.test import override_settings

from larpmanager.models.larpmanager import LarpManagerGuide, LarpManagerTutorial
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.larpmanager.tutorial_translation import (
    TutorialTranslation,
    _load_translation,
    get_tutorial_translation,
    tutorial_heading_slugs,
    tutorial_source_hash,
)

ROOT = Path(settings.BASE_DIR).parent
FIXTURES = ROOT / "larpmanager" / "fixtures"
TUTORIAL_STATIC = ROOT / "larpmanager" / "static" / "tutorials"


def _fields(fixture: str) -> list[dict]:
    """Return the fields of every entry of a fixture."""
    with (FIXTURES / f"{fixture}.yaml").open(encoding="utf-8") as fixture_file:
        return [entry["fields"] for entry in yaml.safe_load(fixture_file)]


class TestTutorialFixture(BaseTestCase):
    """Content of tutorial.yaml and guide.yaml."""

    def test_tutorial_slugs_unique(self) -> None:
        """Every tutorial has a unique slug, a name and a description."""
        tutorials = _fields("tutorial")
        slugs = [tutorial["slug"] for tutorial in tutorials]
        assert len(slugs) == len(set(slugs))
        for tutorial in tutorials:
            assert tutorial["name"]
            assert tutorial["descr"]

    def test_tutorial_images_exist(self) -> None:
        """Every image is a static tutorial file that exists, and every file is used."""
        referenced = set()
        for tutorial in _fields("tutorial"):
            for src in re.findall(r'<img[^>]*src="([^"]*)"', tutorial["descr"]):
                assert src.startswith("/static/tutorials/"), f"{tutorial['slug']}: {src}"
                referenced.add(src.removeprefix("/static/tutorials/"))
        present = {path.name for path in TUTORIAL_STATIC.iterdir()}
        assert referenced - present == set(), "missing images"
        assert present - referenced == set(), "unused images"

    def test_tutorial_links_to_tutorials_exist(self) -> None:
        """Links to other tutorials point to existing slugs."""
        tutorials = _fields("tutorial")
        slugs = {tutorial["slug"] for tutorial in tutorials}
        for tutorial in tutorials:
            for slug in re.findall(r'href="/tutorials/([^/"#]+)', tutorial["descr"]):
                assert slug in slugs, f"{tutorial['slug']} links missing tutorial {slug}"

    def test_guides_have_video(self) -> None:
        """Every published guide has a YouTube video id."""
        for guide in _fields("guide"):
            if guide.get("published"):
                assert re.search(r"^[\w-]+$", guide.get("video_id") or ""), guide["slug"]

    def test_import_loads_and_prunes(self) -> None:
        """Importing loads every tutorial and guide video, and deletes tutorials not in the fixture."""
        LarpManagerTutorial.objects.create(name="Old", slug="old-tutorial", descr="<p>Old</p>")
        call_command("import_features", verbosity=0)
        assert not LarpManagerTutorial.objects.filter(slug="old-tutorial").exists()
        assert LarpManagerTutorial.objects.count() == len(_fields("tutorial"))
        assert LarpManagerGuide.objects.get(slug="xp").video_id == "eFpxNMqGq1c"

    def test_german_translations_match_sources(self) -> None:
        """Translations retain source links, screenshots, and the heading structure used for anchors."""
        translations = FIXTURES / "tutorial_de"
        tutorials = _fields("tutorial")
        assert {path.stem for path in translations.glob("*.yaml")} == {entry["slug"] for entry in tutorials}
        for tutorial in tutorials:
            path = translations / f"{tutorial['slug']}.yaml"
            with path.open(encoding="utf-8") as file:
                translated = yaml.safe_load(file)
            assert translated["name"], tutorial["slug"]
            assert translated["source_sha256"] == tutorial_source_hash(tutorial["name"], tutorial["descr"]), tutorial[
                "slug"
            ]
            source = BeautifulSoup(tutorial["descr"], "html.parser")
            target = BeautifulSoup(translated["descr"], "html.parser")
            assert not re.search(r"\b(?:Figur|Charakter)\w*", translated["name"] + " " + target.get_text(" ")), (
                tutorial["slug"]
            )
            if tutorial["slug"] == "characters":
                assert translated["name"] == "Characters"
            assert [heading.name for heading in source.find_all(["h2", "h3"])] == [
                heading.name for heading in target.find_all(["h2", "h3"])
            ], tutorial["slug"]
            assert [link.get("href") for link in source.find_all("a")] == [
                link.get("href") for link in target.find_all("a")
            ], tutorial["slug"]
            assert [(img.get("src"), img.get("width"), img.get("height")) for img in source.find_all("img")] == [
                (img.get("src"), img.get("width"), img.get("height")) for img in target.find_all("img")
            ], tutorial["slug"]
            for tag in ("code", "pre"):
                assert [element.get_text() for element in source.find_all(tag)] == [
                    element.get_text() for element in target.find_all(tag)
                ], tutorial["slug"]
            assert re.findall(r"{{.*?}}|{%.*?%}", tutorial["descr"]) == re.findall(
                r"{{.*?}}|{%.*?%}", translated["descr"]
            ), tutorial["slug"]


class TestTutorialTranslation(BaseTestCase):
    """Language selection, outdated content and same-origin tutorial rendering."""

    def test_current_and_stale_translation(self) -> None:
        """Only matching translations are used and outdated ones are logged."""
        translation = TutorialTranslation(
            "Deutsch", "<h2>Abschnitt</h2>", tutorial_source_hash("English", "<h2>Section</h2>")
        )
        with patch(
            "larpmanager.utils.larpmanager.tutorial_translation._load_translation", return_value=translation
        ) as load:
            assert get_tutorial_translation("example", "English", "<h2>Section</h2>", "de-at") == translation
            assert get_tutorial_translation("example", "English", "<h2>Section</h2>", "fr") is None
            assert load.call_count == 1
            with self.assertLogs("larpmanager.utils.larpmanager.tutorial_translation", level="WARNING"):
                assert get_tutorial_translation("example", "English", "<h2>Changed</h2>", "de") is None

    def test_missing_translation(self) -> None:
        """A missing file is reported and the source remains available."""
        with patch("larpmanager.utils.larpmanager.tutorial_translation.TRANSLATION_DIRECTORY", FIXTURES / "missing"):
            _load_translation.cache_clear()
            with self.assertLogs("larpmanager.utils.larpmanager.tutorial_translation", level="WARNING"):
                assert get_tutorial_translation("missing", "English", "Text", "de") is None
            _load_translation.cache_clear()

    def test_english_anchor_algorithm(self) -> None:
        """The generated anchors match the existing JavaScript algorithm."""
        assert tutorial_heading_slugs("<h2>Menu</h2><h2>Caf\u00e9 &amp; tea</h2><h3>One / two</h3>") == {
            "h2": ["", "cafe-tea"],
            "h3": ["one-two"],
        }

    @override_settings(MULTI_ORGANIZATION=True)
    def test_tutorial_is_accessible_on_association_domain_in_selected_language(self) -> None:
        """A same-origin iframe shows the chosen language and warns on stale content."""
        association = self.get_association()
        session = self.client.session
        session["debug_slug"] = association.slug
        session.save()
        source = "<h2>Original heading</h2><p>English text</p>"
        LarpManagerTutorial.objects.create(name="English title", slug="example", descr=source, order=1)
        translated = TutorialTranslation(
            "Plots",
            "<h2>\u00dcberschrift</h2><p>Deutscher Text</p>",
            tutorial_source_hash("English title", source),
        )
        with patch("larpmanager.utils.larpmanager.tutorial_translation._load_translation", return_value=translated):
            response = self.client.get("/tutorials/example/?in_iframe=1", HTTP_ACCEPT_LANGUAGE="de")
            assert response.status_code == HTTPStatus.OK
            assert BeautifulSoup(response.content, "html.parser").select_one("h1").get_text(strip=True) == "Plots"
            assert "Deutscher Text" in response.content.decode()
            assert "original-heading" in response.content.decode()
            assert response.headers.get("X-Frame-Options") == "SAMEORIGIN"

            response = self.client.get("/tutorials/example/?in_iframe=1", HTTP_ACCEPT_LANGUAGE="en")
            assert response.status_code == HTTPStatus.OK
            assert "English text" in response.content.decode()
            assert "Deutscher Text" not in response.content.decode()

            session = self.client.session
            session["debug_slug"] = "main-domain-without-organization"
            session.save()
            response = self.client.get("/tutorials/example/?in_iframe=1", HTTP_ACCEPT_LANGUAGE="de")
            assert response.status_code == HTTPStatus.OK
            assert "Deutscher Text" in response.content.decode()

            LarpManagerTutorial.objects.filter(slug="example").update(descr="<h2>Changed source</h2>")
            with self.assertLogs("larpmanager.utils.larpmanager.tutorial_translation", level="WARNING"):
                response = self.client.get("/tutorials/example/?in_iframe=1", HTTP_ACCEPT_LANGUAGE="de")
            assert response.status_code == HTTPStatus.OK
            assert "Changed source" in response.content.decode()
            assert "keine aktuelle deutsche \u00dcbersetzung" in response.content.decode()
