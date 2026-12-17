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
"""Tests for the backup of uploaded files replaced by a new upload."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction

from larpmanager.models.member import get_user_membership
from larpmanager.models.utils import MEDIA_BKP_RETENTION_DAYS, delete_old_media_backups, get_media_bkp_root
from larpmanager.tests.unit.base import BaseTestCase


class SaveFailedError(Exception):
    """Raised to roll back a save."""


class TestMediaBackup(BaseTestCase):
    """Test that replaced uploads are backed up outside MEDIA_ROOT."""

    def setUp(self) -> None:
        """Point MEDIA_ROOT and MEDIA_BKP_ROOT to two empty sibling folders, and upload a document."""
        super().setUp()
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.media = Path(tmp_dir.name) / "media"
        self.bkp = Path(tmp_dir.name) / "media_bkp"
        override = self.settings(MEDIA_ROOT=str(self.media), MEDIA_BKP_ROOT=str(self.bkp))
        override.enable()
        self.addCleanup(override.disable)

        self.membership = get_user_membership(self.get_member(), self.get_association())
        self.membership.document = SimpleUploadedFile("old.pdf", b"old")
        self.membership.save()

    def test_default_root_is_sibling_of_media(self) -> None:
        """Without MEDIA_BKP_ROOT the backups go next to MEDIA_ROOT, never inside it."""
        with self.settings(MEDIA_BKP_ROOT=None):
            assert get_media_bkp_root() == self.media.resolve().parent / "media_bkp"

    def test_replace_backs_up_and_deletes(self) -> None:
        """The replaced file is copied to the backup folder and removed from media after commit."""
        old_path = self.media / self.membership.document.name

        with self.captureOnCommitCallbacks(execute=True):
            self.membership.document = SimpleUploadedFile("new.pdf", b"new")
            self.membership.save()

        assert not old_path.exists()
        assert (self.media / self.membership.document.name).read_bytes() == b"new"
        backups = list((self.bkp / "document").iterdir())
        assert len(backups) == 1
        assert backups[0].read_bytes() == b"old"
        assert not (self.media / "bkp").exists()

    def test_rollback_keeps_original(self) -> None:
        """A save rolled back leaves the file referenced by the database in place."""
        old_name = self.membership.document.name

        try:
            with transaction.atomic():
                self.membership.document = SimpleUploadedFile("new.pdf", b"new")
                self.membership.save()
                raise SaveFailedError
        except SaveFailedError:
            pass

        self.membership.refresh_from_db()
        assert self.membership.document.name == old_name
        assert (self.media / old_name).read_bytes() == b"old"

    def test_old_backups_deleted(self) -> None:
        """Backups past the retention are deleted with their empty folders, recent ones are kept."""
        (self.bkp / "document" / "old").mkdir(parents=True)
        old_file = self.bkp / "document" / "old" / "1_old.pdf"
        old_file.write_bytes(b"old")
        expired = time.time() - (MEDIA_BKP_RETENTION_DAYS + 1) * 86400
        os.utime(old_file, (expired, expired))
        recent_file = self.bkp / "document" / "2_recent.pdf"
        recent_file.write_bytes(b"recent")

        assert delete_old_media_backups() == 1

        assert not (self.bkp / "document" / "old").exists()
        assert recent_file.read_bytes() == b"recent"
