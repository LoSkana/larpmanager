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
"""Copy the uploaded media files from the local media root to S3, below their organization."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.apps import apps
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db.models import CharField, FileField, TextField
from imagekit.registry import cachefile_registry, generator_registry

from larpmanager.utils.io.media import (
    SHARED_PREFIX,
    local_media_path,
    media_name,
    organization_path,
    s3_enabled,
    save_local_file,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from django.db.models import Model

# Text columns holding the storage name of an uploaded file (config files, answers to file questions)
TEXT_REFERENCE_PREFIXES = ("element_config/", "writing_answer/")
TEXT_REFERENCE_FIELDS = ("value", "text")


@dataclass
class MediaMove:
    """A stored file to copy to S3 and the database reference to update."""

    model: type[Model]
    pk: Any
    attname: str
    old_name: str
    new_name: str


def _target_name(name: str, instance: Any = None, association_slug: str | None = None) -> str:
    """Return the S3 key of a stored file: the name below its organization, unchanged if already there."""
    prefix = organization_path("", instance, association_slug)
    if name.startswith(prefix):
        return name
    return f"{prefix}{name}"


def iter_file_field_moves() -> Iterator[MediaMove]:
    """Yield the files referenced by the file and image fields of all the models."""
    for model in apps.get_app_config("larpmanager").get_models():
        file_fields = [field for field in model._meta.concrete_fields if isinstance(field, FileField)]  # noqa: SLF001
        for field in file_fields:
            queryset = model._base_manager.exclude(**{field.attname: ""}).exclude(**{f"{field.attname}__isnull": True})  # noqa: SLF001
            for instance in queryset.iterator():
                name = media_name(getattr(instance, field.attname))
                if not name:
                    continue
                yield MediaMove(model, instance.pk, field.attname, name, _target_name(name, instance))


def iter_text_reference_moves() -> Iterator[MediaMove]:
    """Yield the files referenced by name in config values and answers of file questions."""
    for model in apps.get_app_config("larpmanager").get_models():
        for field in model._meta.concrete_fields:  # noqa: SLF001
            if field.name not in TEXT_REFERENCE_FIELDS or not isinstance(field, (TextField, CharField)):
                continue
            for prefix in TEXT_REFERENCE_PREFIXES:
                queryset = model._base_manager.filter(**{f"{field.attname}__startswith": prefix})  # noqa: SLF001
                for instance in queryset.iterator():
                    name = media_name(getattr(instance, field.attname))
                    yield MediaMove(model, instance.pk, field.attname, name, _target_name(name, instance))


class Command(BaseCommand):
    """Copy the local uploaded media files to S3 and point the database to the new keys."""

    help = (
        "Copy the uploaded media files from MEDIA_ROOT to the S3 bucket (LM_S3_BUCKET), below the slug of "
        "their organization, and update the database. Idempotent; local files are kept."
    )

    def add_arguments(self, parser: Any) -> None:
        """Add the command options."""
        parser.add_argument("--dry-run", action="store_true", help="Only list what would be copied.")
        parser.add_argument(
            "--no-thumbnails", action="store_true", help="Do not generate the missing thumbnails afterwards."
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ARG002
        """Copy the files and update the references."""
        if not s3_enabled():
            msg = "LM_S3_BUCKET is not set: media are stored locally"
            raise CommandError(msg)

        dry_run = options["dry_run"]
        stats = {"copied": 0, "updated": 0, "done": 0, "missing": 0}

        for move in self._moves():
            self._process(move, stats, dry_run=dry_run)

        prefix = "Would copy" if dry_run else "Copied"
        self.stdout.write(
            f"{prefix} {stats['copied']} files, updated {stats['updated']} references, "
            f"{stats['done']} already on S3, {stats['missing']} missing locally "
            f"(files of no organization go below {SHARED_PREFIX}/)"
        )

        if not dry_run and not options["no_thumbnails"]:
            self.stdout.write(f"Generated {self._generate_thumbnails()} missing thumbnails")

    @staticmethod
    def _moves() -> Iterator[MediaMove]:
        """Return all the stored files to move."""
        yield from iter_file_field_moves()
        yield from iter_text_reference_moves()

    def _process(self, move: MediaMove, stats: dict, *, dry_run: bool) -> None:
        """Copy one file to its S3 key and update its database reference."""
        if move.old_name == move.new_name and default_storage.exists(move.new_name):
            stats["done"] += 1
            return

        local_path = local_media_path(move.old_name)
        if not default_storage.exists(move.new_name):
            if not local_path:
                stats["missing"] += 1
                self.stderr.write(f"Missing locally: {move.old_name} ({move.model.__name__} {move.pk})")
                return
            stats["copied"] += 1
            if dry_run:
                self.stdout.write(f"{move.old_name} -> {move.new_name}")
            else:
                saved = save_local_file(local_path, move.new_name)
                if saved != move.new_name:
                    msg = f"S3 stored {move.old_name} as {saved} instead of {move.new_name}"
                    raise CommandError(msg)

        if move.attname and move.old_name != move.new_name:
            stats["updated"] += 1
            if not dry_run:
                move.model._base_manager.filter(pk=move.pk).update(**{move.attname: move.new_name})  # noqa: SLF001

    @staticmethod
    def _generate_thumbnails() -> int:
        """Generate the imagekit thumbnails missing from the storage, return how many."""
        generated = 0
        for generator_id in generator_registry.get_ids():
            for image_file in cachefile_registry.get(generator_id):
                try:
                    if not image_file.name or image_file.storage.exists(image_file.name):
                        continue
                    image_file.generate(force=True)
                    generated += 1
                except Exception:  # noqa: BLE001, S112 - a broken source must not stop the other images
                    continue
        return generated
