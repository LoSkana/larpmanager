# LarpManager - https://larpmanager.com
# Copyright (C) 2025 Scanagatta Mauro
#
# SPDX-License-Identifier: AGPL-3.0-or-later OR Proprietary

"""Load separately maintained German translations of tutorial content."""

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)
TRANSLATION_DIRECTORY = Path(__file__).resolve().parents[2] / "fixtures" / "tutorial_de"


@dataclass(frozen=True)
class TutorialTranslation:
    """Translated text and the fingerprint of its English source."""

    name: str
    descr: str
    source_sha256: str


def tutorial_source_hash(name: str, descr: str) -> str:
    """Fingerprint the source so an outdated translation is never presented as current."""
    return hashlib.sha256(f"{name}\n{descr}".encode()).hexdigest()


@lru_cache(maxsize=256)
def _load_translation(slug: str) -> TutorialTranslation | None:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", slug):
        msg = f"Invalid tutorial slug: {slug!r}"
        raise ValueError(msg)
    path = TRANSLATION_DIRECTORY / f"{slug}.yaml"
    try:
        with path.open(encoding="utf-8") as file:
            data = yaml.safe_load(file)
    except FileNotFoundError:
        logger.warning("Missing German translation for tutorial %s", slug)
        return None
    if not isinstance(data, dict) or not all(
        isinstance(data.get(key), str) and data[key] for key in ("name", "descr", "source_sha256")
    ):
        msg = f"Invalid German tutorial translation: {path}"
        raise ValueError(msg)
    return TutorialTranslation(data["name"], data["descr"], data["source_sha256"])


def get_tutorial_translation(slug: str, name: str, descr: str, language: str) -> TutorialTranslation | None:
    """Return a current German translation, or the English source for other languages."""
    if language.lower().split("-")[0] != "de":
        return None
    translation = _load_translation(slug)
    if translation and translation.source_sha256 != tutorial_source_hash(name, descr):
        logger.warning("Outdated German translation for tutorial %s", slug)
        return None
    return translation


def _heading_slug(text: str) -> str:
    text = unicodedata.normalize("NFD", text)
    text = "".join(char for char in text if not "\u0300" <= char <= "\u036f")
    text = re.sub(r"\s+", "-", text.lower().strip())
    text = re.sub(r"[^\w-]+", "", text, flags=re.ASCII)
    return re.sub(r"-+", "-", text).strip("-")


def tutorial_heading_slugs(descr: str) -> dict[str, list[str]]:
    """Preserve English section anchors when headings are displayed in German."""
    soup = BeautifulSoup(descr, "html.parser")
    return {
        tag: [
            "" if tag == "h2" and heading.get_text() == "Menu" else _heading_slug(heading.get_text())
            for heading in soup.find_all(tag)
        ]
        for tag in ("h2", "h3")
    }
