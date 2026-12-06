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

import os
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from django.conf import settings as conf_settings
from django.core.management.base import BaseCommand, CommandParser

from larpmanager.models.miscellanea import EmailContent

RANDOM_NAME = re.compile(r"[0-9a-f]{32}")
RANDOM_SUFFIX = re.compile(r"_[0-9a-f]{32}$")


class Command(BaseCommand):
    """Give receipts, volunteer registries and backups unguessable file names."""

    help = "Rename media files stored under guessable names (safe to run more than once)"

    def add_arguments(self, parser: CommandParser) -> None:
        """Add the dry-run option."""
        parser.add_argument("--dry-run", action="store_true", help="Only report what would change")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ARG002
        """Fix every directory and report the totals."""
        media_root = Path(conf_settings.MEDIA_ROOT)
        dry_run = options["dry_run"]
        removed = self._remove_volunteer_registries(media_root / "volunteer_registry", dry_run=dry_run)
        renamed = self._rename_receipts(media_root / "receipts", dry_run=dry_run)
        renamed += self._rename_backups(media_root / "bkp", dry_run=dry_run)
        self.stdout.write(f"Volunteer registries removed: {removed}, files renamed: {renamed}")

    def _remove_volunteer_registries(self, registry_dir: Path, *, dry_run: bool) -> int:
        """Remove registries named after the association, as they are generated on every request."""
        removed = 0
        for old_path in list(registry_dir.glob("*.pdf")):
            if RANDOM_NAME.fullmatch(old_path.stem):
                continue
            removed += 1
            if not dry_run:
                old_path.unlink(missing_ok=True)
        return removed

    def _rename_receipts(self, receipts_dir: Path, *, dry_run: bool) -> int:
        """Rename receipts named after the accounting item id, keeping pending emails pointed at them."""
        renamed = 0
        for old_path in list(receipts_dir.glob("*/*.pdf")):
            if not old_path.stem.isdigit():
                continue
            renamed += 1
            if dry_run:
                continue
            new_path = old_path.with_name(f"{old_path.stem}_{uuid4().hex}.pdf")
            old_path.rename(new_path)
            old_suffix = os.sep + str(Path("receipts") / old_path.parent.name / old_path.name)
            EmailContent.objects.filter(attachment_path__endswith=old_suffix).update(attachment_path=str(new_path))
        return renamed

    def _rename_backups(self, backup_dir: Path, *, dry_run: bool) -> int:
        """Add a random suffix to backups named only by primary key and timestamp."""
        renamed = 0
        for old_path in list(backup_dir.rglob("*")):
            if not old_path.is_file() or RANDOM_SUFFIX.search(old_path.stem):
                continue
            renamed += 1
            if not dry_run:
                old_path.rename(old_path.with_name(f"{old_path.stem}_{uuid4().hex}{old_path.suffix}"))
        return renamed
