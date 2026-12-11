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
"""Helpers for uploaded media files, stored locally or on S3 (LM_S3_BUCKET).

On S3 every file is stored below the slug of its organization ("<slug>/<path>");
files not belonging to an organization (e.g. member profiles) go below "_shared/".
Without S3 the paths stay as they always were.
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from django.apps import apps
from django.conf import settings as conf_settings
from django.core.files import File
from django.core.files.storage import FileSystemStorage, default_storage

if TYPE_CHECKING:
    from collections.abc import Iterator

SHARED_PREFIX = "_shared"

# Generated skin stylesheets always stay in the local media root (also with S3 storage):
# they are small, rewritten on every appearance change and served from the site's own origin.
skin_css_storage = FileSystemStorage()

# Local copies of S3 files needed by code working on paths (PDF generation)
S3_CACHE_DIR = ".s3cache"

# Relations followed to find the organization of an instance
_ORGANIZATION_RELATIONS = (
    "event",
    "run",
    "album",
    "upload",
    "registration",
    "character",
    "question",
    "handout_template",
    "parent",
)
_MAX_RELATION_DEPTH = 5


def s3_enabled() -> bool:
    """Return whether uploaded media files are stored on S3."""
    return bool(getattr(conf_settings, "LM_S3_BUCKET", ""))


def association_slug_by_id(association_id: int | None) -> str | None:
    """Return the slug of the association with the given id."""
    if not association_id:
        return None
    association_model = apps.get_model("larpmanager", "Association")
    return association_model.objects.filter(pk=association_id).values_list("slug", flat=True).first()


def resolve_association_slug(instance: Any, depth: int = 0) -> str | None:
    """Return the slug of the organization an instance belongs to, None if it belongs to none.

    Follows the association, then event, run, album, upload, registration, character and
    parent relations, so that e.g. an album image resolves through its album and run.
    """
    if instance is None or depth > _MAX_RELATION_DEPTH or not hasattr(instance, "_meta"):
        return None

    if instance._meta.model_name == "association":  # noqa: SLF001
        return instance.slug or None

    association_id = getattr(instance, "association_id", None)
    if association_id:
        return association_slug_by_id(association_id)

    for relation in _ORGANIZATION_RELATIONS:
        if not getattr(instance, f"{relation}_id", None):
            continue
        slug = resolve_association_slug(getattr(instance, relation, None), depth + 1)
        if slug:
            return slug

    return None


def organization_prefix(instance: Any = None, association_slug: str | None = None) -> str:
    """Return the storage prefix of the organization of the instance, or the shared prefix."""
    slug = association_slug if association_slug is not None else resolve_association_slug(instance)
    return slug or SHARED_PREFIX


def organization_path(name: str, instance: Any = None, association_slug: str | None = None) -> str:
    """Return the storage name of a file, below its organization when media are on S3.

    Args:
        name: Path of the file, relative to the media root (e.g. "member/1_abc.jpg").
        instance: Model instance the file belongs to, used to find the organization.
        association_slug: Slug of the organization, when already known.

    """
    name = str(name).lstrip("/")
    if not s3_enabled():
        return name
    return f"{organization_prefix(instance, association_slug)}/{name}"


def strip_organization_prefix(name: str, instance: Any = None) -> str:
    """Return the storage name without the organization prefix of the instance."""
    name = str(name)
    if not s3_enabled():
        return name
    prefix = organization_prefix(instance) + "/"
    return name.removeprefix(prefix)


def media_name(value: Any) -> str:
    """Return the storage name of a stored file value, also for legacy absolute local paths."""
    name = str(value or "")
    root = str(Path(conf_settings.MEDIA_ROOT).resolve())
    with contextlib.suppress(ValueError, OSError):
        if Path(name).is_absolute():
            name = str(Path(name).resolve().relative_to(root))
    return name.lstrip("/")


def local_media_path(name: str) -> Path | None:
    """Return the path of a file in the local media root, None if missing or outside the root."""
    root = Path(conf_settings.MEDIA_ROOT).resolve()
    try:
        path = (root / media_name(name)).resolve()
    except (OSError, ValueError):
        return None
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path


@contextlib.contextmanager
def open_local_media(name: str) -> Iterator[Path | None]:
    """Give a local path of a stored file for code needing a real file (e.g. Pillow, PDF libraries).

    Local files are used in place; S3 files are downloaded to a temporary file
    that is removed afterwards. Yields None when the file does not exist.
    """
    local_path = local_media_path(name)
    if local_path or not s3_enabled():
        yield local_path
        return

    name = media_name(name)
    if not name or not default_storage.exists(name):
        yield None
        return

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir) / Path(name).name
        with default_storage.open(name, "rb") as source, tmp_path.open("wb") as target:
            shutil.copyfileobj(source, target)
        yield tmp_path


def cached_local_media(name: str) -> Path | None:
    """Return a local path of a stored file that stays valid, downloading S3 files once.

    Used by the PDF generation, which resolves images and fonts by path while
    rendering. The copies live in the media root below S3_CACHE_DIR.
    """
    local_path = local_media_path(name)
    if local_path or not s3_enabled():
        return local_path

    name = media_name(name)
    root = Path(conf_settings.MEDIA_ROOT).resolve()
    cached = (root / S3_CACHE_DIR / name).resolve()
    if not cached.is_relative_to(root / S3_CACHE_DIR):
        return None
    if cached.is_file():
        return cached

    if not name or not default_storage.exists(name):
        return None
    cached.parent.mkdir(mode=0o770, parents=True, exist_ok=True)
    tmp_path = cached.with_name(cached.name + ".part")
    with default_storage.open(name, "rb") as source, tmp_path.open("wb") as target:
        shutil.copyfileobj(source, target)
    tmp_path.replace(cached)
    return cached


def save_local_file(local_path: Path | str, name: str) -> str:
    """Store a local file under the given name and return the name actually used."""
    with Path(local_path).open("rb") as source:
        return default_storage.save(name, File(source, name=Path(name).name))


def stored_size(prefix: str) -> int:
    """Return the total size in bytes of the stored files below a directory."""
    prefix = prefix.rstrip("/") + "/"
    if s3_enabled():
        return sum(obj.size for obj in default_storage.bucket.objects.filter(Prefix=prefix))
    directory = Path(conf_settings.MEDIA_ROOT) / prefix
    if not directory.exists():
        return 0
    return sum(f.stat().st_size for f in directory.rglob("*") if f.is_file())


def move_stored_file(name: str, new_name: str) -> str | None:
    """Move a stored file to a new name, returning the name used, None if the file is missing."""
    name = media_name(name)
    if not name or not default_storage.exists(name):
        return None
    with default_storage.open(name, "rb") as source:
        saved = default_storage.save(new_name, File(source, name=Path(new_name).name))
    default_storage.delete(name)
    return saved
