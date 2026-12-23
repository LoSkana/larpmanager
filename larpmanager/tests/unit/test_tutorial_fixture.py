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
import tempfile
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

import yaml
from bs4 import BeautifulSoup
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.translation import override as override_language

from larpmanager.models.larpmanager import LarpManagerGuide, LarpManagerTutorial
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.larpmanager.tutorial_translation import (
    TutorialTranslation,
    _load_translation,
    get_tutorial_translation,
    get_tutorial_translation_name,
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


class TestTutorialTranslation(BaseTestCase):
    """Language selection and outdated content."""

    @override_settings(TUTORIAL_TRANSLATION_DIRECTORIES={"de": FIXTURES, "fr": FIXTURES})
    def test_current_and_stale_translation(self) -> None:
        """Only matching translations are used and outdated ones are logged."""
        translation = TutorialTranslation(
            "Deutsch", "<h2>Abschnitt</h2>", tutorial_source_hash("English", "<h2>Section</h2>")
        )
        with patch(
            "larpmanager.utils.larpmanager.tutorial_translation._load_translation", return_value=translation
        ) as load:
            assert get_tutorial_translation("example", "English", "<h2>Section</h2>", "de-at") == translation
            assert get_tutorial_translation("example", "English", "<h2>Section</h2>", "fr") == translation
            assert get_tutorial_translation("example", "English", "<h2>Section</h2>", "es") is None
            assert get_tutorial_translation_name("example", "de-at") == "Deutsch"
            assert get_tutorial_translation_name("example", "es") is None
            assert load.call_count == 3
            with self.assertLogs("larpmanager.utils.larpmanager.tutorial_translation", level="WARNING"):
                assert get_tutorial_translation("example", "English", "<h2>Changed</h2>", "de") is None

    def test_missing_translation(self) -> None:
        """A missing file is reported and the source remains available."""
        with (
            tempfile.TemporaryDirectory() as directory,
            override_settings(TUTORIAL_TRANSLATION_DIRECTORIES={"de": directory}),
        ):
            _load_translation.cache_clear()
            with self.assertLogs("larpmanager.utils.larpmanager.tutorial_translation", level="WARNING"):
                assert get_tutorial_translation("missing", "English", "Text", "de") is None
            _load_translation.cache_clear()

    def test_unusable_translations_are_ignored(self) -> None:
        """Broken files and missing directories are logged without raising."""
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "incomplete.yaml").write_text("name: Title\n", encoding="utf-8")
            (root / "malformed.yaml").write_text("name: [\n", encoding="utf-8")
            (root / "encoding.yaml").write_bytes(b"name: \xff\n")
            cases = [(root, "incomplete"), (root, "malformed"), (root, "encoding"), (root / "nope", "example")]
            for directory, slug in cases:
                with (
                    self.subTest(slug=slug),
                    override_settings(TUTORIAL_TRANSLATION_DIRECTORIES={"de": directory}),
                    self.assertLogs("larpmanager.utils.larpmanager.tutorial_translation", level="ERROR"),
                ):
                    assert get_tutorial_translation_name(slug, "de") is None
                    assert get_tutorial_translation(slug, "English", "Text", "de") is None
            _load_translation.cache_clear()

    def test_configured_language_directories_are_independent(self) -> None:
        """Configured languages and regional variants load the appropriate file."""
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            for language in ("de", "fr"):
                directory = root / language
                directory.mkdir()
                (directory / "example.yaml").write_text(
                    yaml.safe_dump(
                        {"name": language, "descr": "Text", "source_sha256": tutorial_source_hash("English", "Text")}
                    ),
                    encoding="utf-8",
                )
            with override_settings(TUTORIAL_TRANSLATION_DIRECTORIES={"de": root / "de", "fr": root / "fr"}):
                assert get_tutorial_translation("example", "English", "Text", "de-at").name == "de"
                assert get_tutorial_translation("example", "English", "Text", "fr").name == "fr"
                assert get_tutorial_translation("example", "English", "Text", "es") is None
            _load_translation.cache_clear()

    def test_english_anchor_algorithm(self) -> None:
        """The generated anchors match the existing JavaScript algorithm."""
        assert tutorial_heading_slugs("<h2>Menu</h2><h2>Caf\u00e9 &amp; tea</h2><h3>One / two</h3>") == {
            "h2": ["", "cafe-tea"],
            "h3": ["one-two"],
        }


class TestTutorialTranslationView(BaseTestCase):
    """Same-origin tutorial rendering in configured languages."""

    @override_language("en")
    @override_settings(MULTI_ORGANIZATION=True, TUTORIAL_TRANSLATION_DIRECTORIES={})
    def test_unconfigured_language_is_entirely_english(self) -> None:
        """Without translations the interface and the declared language match the English text."""
        LarpManagerTutorial.objects.create(name="First", slug="first", descr="<p>English text</p>", order=1)
        LarpManagerTutorial.objects.create(name="Second", slug="second", descr="<p>Other text</p>", order=2)
        content = self.client.get("/tutorials/second/", HTTP_ACCEPT_LANGUAGE="it").content.decode()
        assert '<html lang="en">' in content
        assert "Prev:" in content

    @override_language("en")
    @override_settings(MULTI_ORGANIZATION=True)
    def test_broken_translation_does_not_affect_other_tutorials(self) -> None:
        """A broken file leaves every tutorial reachable, with the English text marked as such."""
        for order, slug in enumerate(("first", "second"), 1):
            LarpManagerTutorial.objects.create(name=slug, slug=slug, descr="<p>English text</p>", order=order)
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "second.yaml").write_text("name: Title\n", encoding="utf-8")
            with override_settings(TUTORIAL_TRANSLATION_DIRECTORIES={"de": directory}):
                for slug in ("first", "second"):
                    response = self.client.get(f"/tutorials/{slug}/", HTTP_ACCEPT_LANGUAGE="de")
                    assert response.status_code == HTTPStatus.OK
                    soup = BeautifulSoup(response.content, "html.parser")
                    assert soup.html["lang"] == "de"
                    assert soup.select_one("#tutorial-descr")["lang"] == "en"
        _load_translation.cache_clear()

    @override_language("en")
    @override_settings(MULTI_ORGANIZATION=True, TUTORIAL_TRANSLATION_DIRECTORIES={"de": FIXTURES})
    def test_tutorial_is_accessible_on_association_domain_in_selected_language(self) -> None:
        """A same-origin iframe shows the chosen language and warns on stale content."""
        association = self.get_association()
        session = self.client.session
        session["debug_slug"] = association.slug
        session.save()
        source = "<h2>Original heading</h2><p>English text</p>"
        LarpManagerTutorial.objects.create(name="English title", slug="example", descr=source, order=1)
        LarpManagerTutorial.objects.create(
            name="Other English title", slug="other-example", descr="<p>Other text</p>", order=2
        )
        translated = TutorialTranslation(
            "Plots",
            "<h2>\u00dcberschrift</h2><p>Deutscher Text</p>",
            tutorial_source_hash("English title", source),
        )
        with patch("larpmanager.utils.larpmanager.tutorial_translation._load_translation", return_value=translated):
            with (
                CaptureQueriesContext(connection) as queries,
                self.assertNoLogs("larpmanager.utils.larpmanager.tutorial_translation", level="WARNING"),
            ):
                response = self.client.get("/tutorials/example/?in_iframe=1", HTTP_ACCEPT_LANGUAGE="de")
            assert response.status_code == HTTPStatus.OK
            tutorial_queries = [
                query["sql"].lower()
                for query in queries
                if f'from "{LarpManagerTutorial._meta.db_table}"' in query["sql"].lower()
            ]
            assert len(tutorial_queries) == 2
            assert sum('"descr"' in query.split(" from ")[0] for query in tutorial_queries) == 1
            assert BeautifulSoup(response.content, "html.parser").select_one("h1").get_text(strip=True) == "Plots"
            assert "Deutscher Text" in response.content.decode()
            assert "original-heading" in response.content.decode()
            assert response.headers.get("X-Frame-Options") == "SAMEORIGIN"

            response = self.client.get("/tutorials/example/?in_iframe=1", HTTP_ACCEPT_LANGUAGE="en")
            assert response.status_code == HTTPStatus.OK
            assert "English text" in response.content.decode()
            assert "Deutscher Text" not in response.content.decode()
            assert "No up-to-date translation" not in response.content.decode()

            with override_settings(TUTORIAL_TRANSLATION_DIRECTORIES={}):
                response = self.client.get("/tutorials/example/?in_iframe=1", HTTP_ACCEPT_LANGUAGE="de")
            assert "English text" in response.content.decode()
            assert "keine aktuelle deutsche \u00dcbersetzung" not in response.content.decode()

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
