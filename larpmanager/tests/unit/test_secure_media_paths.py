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
"""Tests for the migration giving unguessable names to generated files already on disk."""

from __future__ import annotations

import importlib
import re
from typing import TYPE_CHECKING, Any

import pytest
from django.apps import apps

from larpmanager.models.miscellanea import EmailContent

if TYPE_CHECKING:
    from pathlib import Path

RECEIPT_RE = re.compile(r"^7_[0-9a-f]{32}\.pdf$")
BACKUP_RE = re.compile(r"^run-slug_[0-9a-f]{32}\.zip$")

migration = importlib.import_module("larpmanager.migrations.0209_secure_media_paths")


def run_migration() -> None:
    """Run the data migration on the current MEDIA_ROOT."""
    migration.secure_media_paths(apps, None)


@pytest.fixture
def media(tmp_path: Path, settings: Any) -> Path:
    """Point MEDIA_ROOT to an empty folder holding one file of each kind with its old name."""
    settings.MEDIA_ROOT = str(tmp_path)
    (tmp_path / "receipts" / "1").mkdir(parents=True)
    (tmp_path / "receipts" / "1" / "7.pdf").write_bytes(b"receipt")
    (tmp_path / "backup" / "3" / "2026" / "12" / "16").mkdir(parents=True)
    (tmp_path / "backup" / "3" / "2026" / "12" / "16" / "run-slug.zip").write_bytes(b"backup")
    (tmp_path / "volunteer_registry").mkdir()
    (tmp_path / "volunteer_registry" / "test.pdf").write_bytes(b"registry")
    return tmp_path


@pytest.mark.django_db
class TestSecureMediaPathsMigration:
    """Test renaming and removal of generated files stored with guessable names."""

    def test_renames_and_removes(self, media: Path) -> None:
        """Receipts and backups get a random part in their name, old registries are deleted."""
        old_receipt = media / "receipts" / "1" / "7.pdf"
        email = EmailContent.objects.create(subj="s", body="b", attachment_path=str(old_receipt))

        run_migration()

        receipts = list((media / "receipts" / "1").iterdir())
        assert len(receipts) == 1
        assert RECEIPT_RE.match(receipts[0].name)
        assert receipts[0].read_bytes() == b"receipt"
        backups = list((media / "backup" / "3" / "2026" / "12" / "16").iterdir())
        assert len(backups) == 1
        assert BACKUP_RE.match(backups[0].name)
        assert not list((media / "volunteer_registry").iterdir())
        email.refresh_from_db()
        assert email.attachment_path == str(receipts[0])

    def test_run_again_changes_nothing(self, media: Path) -> None:
        """Files that already have an unguessable name are left as they are."""
        run_migration()
        before = sorted(path for path in media.rglob("*") if path.is_file())

        run_migration()

        assert sorted(path for path in media.rglob("*") if path.is_file()) == before

    def test_moves_replaced_uploads(self, media: Path, settings: Any, tmp_path_factory: Any) -> None:
        """Copies of replaced uploads leave MEDIA_ROOT for the backup folder, merging with it."""
        bkp_root = tmp_path_factory.mktemp("media_bkp")
        settings.MEDIA_BKP_ROOT = str(bkp_root)
        (media / "bkp" / "document").mkdir(parents=True)
        (media / "bkp" / "document" / "1_old.pdf").write_bytes(b"old")
        (bkp_root / "document").mkdir(parents=True)
        (bkp_root / "document" / "2_old.pdf").write_bytes(b"other")

        run_migration()

        assert not (media / "bkp").exists()
        assert (bkp_root / "document" / "1_old.pdf").read_bytes() == b"old"
        assert (bkp_root / "document" / "2_old.pdf").read_bytes() == b"other"

    def test_missing_folders(self, tmp_path: Path, settings: Any) -> None:
        """A media folder without generated files is not an error."""
        settings.MEDIA_ROOT = str(tmp_path)

        run_migration()
