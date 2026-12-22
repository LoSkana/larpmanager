# LarpManager - https://larpmanager.com
# Copyright (C) 2025 Scanagatta Mauro
#
# SPDX-License-Identifier: AGPL-3.0-or-later OR Proprietary

"""Load optional, separately maintained translations of tutorial content."""

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from bs4 import BeautifulSoup
from django.conf import settings

logger = logging.getLogger(__name__)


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
def _load_translation(directory: Path, slug: str) -> TutorialTranslation | None:
    """Read a translation file, or return None if it is missing or unusable."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", slug):
        logger.error("Invalid tutorial slug: %r", slug)
        return None
    path = directory / f"{slug}.yaml"
    try:
        with path.open(encoding="utf-8") as file:
            data = yaml.safe_load(file)
    except FileNotFoundError:
        if not directory.is_dir():
            logger.exception("Tutorial translation directory not found: %s", directory)
        return None
    except (OSError, ValueError, yaml.YAMLError):
        logger.exception("Unreadable tutorial translation: %s", path)
        return None
    if not isinstance(data, dict) or not all(
        isinstance(data.get(key), str) and data[key] for key in ("name", "descr", "source_sha256")
    ):
        logger.error("Invalid tutorial translation: %s", path)
        return None
    return TutorialTranslation(data["name"], data["descr"], data["source_sha256"])


def tutorial_translation_directory(language: str) -> Path | None:
    """Resolve a configured language or its base language to a translation directory."""
    directories = getattr(settings, "TUTORIAL_TRANSLATION_DIRECTORIES", {})
    language = language.lower().replace("_", "-")
    directory = directories.get(language) or directories.get(language.split("-")[0])
    return Path(directory) if directory else None


def get_tutorial_translation(slug: str, name: str, descr: str, language: str) -> TutorialTranslation | None:
    """Return a current translation, or None when the source should be displayed."""
    directory = tutorial_translation_directory(language)
    if directory is None:
        return None
    translation = _load_translation(directory, slug)
    if translation is None:
        logger.warning("Missing %s translation for tutorial %s", language, slug)
        return None
    if translation.source_sha256 != tutorial_source_hash(name, descr):
        logger.warning("Outdated %s translation for tutorial %s", language, slug)
        return None
    return translation


def get_tutorial_translation_name(slug: str, language: str) -> str | None:
    """Return a tutorial title for navigation without checking its content freshness."""
    directory = tutorial_translation_directory(language)
    if directory is None:
        return None
    translation = _load_translation(directory, slug)
    return translation.name if translation else None


def _heading_slug(text: str) -> str:
    text = unicodedata.normalize("NFD", text)
    text = "".join(char for char in text if not "\u0300" <= char <= "\u036f")
    text = re.sub(r"\s+", "-", text.lower().strip())
    text = re.sub(r"[^\w-]+", "", text, flags=re.ASCII)
    return re.sub(r"-+", "-", text).strip("-")


def tutorial_heading_slugs(descr: str) -> dict[str, list[str]]:
    """Preserve English section anchors when headings are translated."""
    soup = BeautifulSoup(descr, "html.parser")
    return {
        tag: [
            "" if tag == "h2" and heading.get_text() == "Menu" else _heading_slug(heading.get_text())
            for heading in soup.find_all(tag)
        ]
        for tag in ("h2", "h3")
    }
