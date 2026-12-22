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
"""Helpers for uploaded media files, stored in the local media root or in a remote storage.

In the remote storage (LM_S3_BUCKET) every file is stored below the slug of its organization
("<slug>/<path>"), files belonging to no organization (e.g. member profiles) below "_shared/".
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError
from django.conf import settings as conf_settings
from django.core.exceptions import ObjectDoesNotExist
from django.core.files import File
from django.core.files.storage import FileSystemStorage, default_storage

from larpmanager.cache.basic import get_association_basic_cache, get_event_basic_cache, get_run_basic_cache

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime

SHARED_PREFIX = "_shared"

# Generated skin stylesheets always stay in the local media root: they are small,
# rewritten on every appearance change and served from the site's own origin.
skin_css_storage = FileSystemStorage()

# Local copies of stored files needed by code working on paths (PDF generation)
S3_CACHE_DIR = ".s3cache"

# Directory, below the organization, of the copies of replaced uploads in the storage
BACKUP_DIR = "bkp"

# Most keys deleted by a single S3 request
_S3_DELETE_BATCH = 1000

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
    """Return whether uploaded media files are stored in the remote (S3) storage."""
    return bool(getattr(conf_settings, "LM_S3_BUCKET", ""))


def _cached_association_slug(instance: Any) -> str | None:
    """Return the organization slug from the basic caches of the association, event or run ids."""
    try:
        association_id = getattr(instance, "association_id", None)
        if association_id:
            return get_association_basic_cache(association_id)["slug"]
        event_id = getattr(instance, "event_id", None)
        if event_id:
            return get_event_basic_cache(event_id)["association_slug"]
        run_id = getattr(instance, "run_id", None)
        if run_id:
            return get_run_basic_cache(run_id)["association_slug"]
    except ObjectDoesNotExist:
        return None
    return None


def resolve_association_slug(instance: Any, depth: int = 0) -> str | None:
    """Return the slug of the organization an instance belongs to, None if it belongs to none.

    Uses the basic caches of the association, event and run ids, then follows the album,
    upload, registration, character and parent relations, so that e.g. an album image
    resolves through its album and run.
    """
    if instance is None or depth > _MAX_RELATION_DEPTH or not hasattr(instance, "_meta"):
        return None

    if instance._meta.model_name == "association":  # noqa: SLF001
        return instance.slug or None

    slug = _cached_association_slug(instance)
    if slug:
        return slug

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
    """Return the storage name of a file, below its organization in the remote storage.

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
    if is_backup_name(name):
        return None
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


def copy_stored_file(name: str, new_name: str) -> str | None:
    """Copy a stored file to a new name, returning the name used, None if the file is missing.

    In the remote storage the copy is made by the bucket itself, without downloading the file.
    """
    name = media_name(name)
    if not name:
        return None
    if s3_enabled():
        bucket = default_storage.bucket
        try:
            bucket.Object(new_name).copy_from(
                CopySource={"Bucket": bucket.name, "Key": name},
                **default_storage.get_object_parameters(new_name),
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"404", "NoSuchKey"}:
                return None
            raise
        return new_name
    if not default_storage.exists(name):
        return None
    with default_storage.open(name, "rb") as source:
        return default_storage.save(new_name, File(source, name=Path(new_name).name))


def is_backup_name(name: str) -> bool:
    """Return whether a storage name is a copy of a replaced upload ("<organization>/bkp/...")."""
    parts = media_name(name).split("/")
    return s3_enabled() and len(parts) > 1 and parts[1] == BACKUP_DIR


def delete_old_stored_backups(threshold: datetime) -> int:
    """Delete the copies of replaced uploads in the remote storage modified before threshold, return how many."""
    if not s3_enabled():
        return 0
    bucket = default_storage.bucket
    # Top-level folders of the bucket: one per organization, plus SHARED_PREFIX
    pages = bucket.meta.client.get_paginator("list_objects_v2").paginate(Bucket=bucket.name, Delimiter="/")
    prefixes = [entry["Prefix"] for page in pages for entry in page.get("CommonPrefixes", [])]

    old_keys = [
        obj.key
        for prefix in prefixes
        for obj in bucket.objects.filter(Prefix=f"{prefix}{BACKUP_DIR}/")
        if obj.last_modified < threshold
    ]
    for start in range(0, len(old_keys), _S3_DELETE_BATCH):
        batch = old_keys[start : start + _S3_DELETE_BATCH]
        bucket.delete_objects(Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True})
    return len(old_keys)


def delete_empty_dirs(root: Path) -> None:
    """Remove the empty folders below root, deepest first so emptied parents go too."""
    for dir_path in sorted((path for path in root.rglob("*") if path.is_dir()), reverse=True):
        if not any(dir_path.iterdir()):
            dir_path.rmdir()


def delete_old_cached_media(threshold: datetime) -> int:
    """Delete the local copies of remote files (S3_CACHE_DIR) downloaded before threshold, return how many."""
    cache_root = Path(conf_settings.MEDIA_ROOT) / S3_CACHE_DIR
    if not cache_root.is_dir():
        return 0
    deleted = 0
    for file_path in cache_root.rglob("*"):
        if file_path.is_file() and file_path.stat().st_mtime < threshold.timestamp():
            file_path.unlink(missing_ok=True)
            deleted += 1
    delete_empty_dirs(cache_root)
    return deleted
