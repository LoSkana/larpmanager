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

import secrets
from argparse import ArgumentParser
from pathlib import Path

from django.core.management import BaseCommand
from django.utils import timezone

from larpmanager.cache.feature import get_event_features
from larpmanager.models.event import DevelopStatus, Run
from larpmanager.utils.core.base import prepare_run
from larpmanager.utils.io.download import prepare_backup

# Bytes of randomness in the suffix of a backup file name (hex encoded: twice as many chars)
BACKUP_SUFFIX_BYTES = 16


class Command(BaseCommand):
    """Django management command."""

    help = "Backup events"

    def add_arguments(self, parser: ArgumentParser) -> None:
        """Add command line arguments for the backup command."""
        parser.add_argument("--path", type=str, required=True, help="Backup path")

    def handle(self, *args: tuple, **options: dict) -> None:  # noqa: ARG002
        """Database backup command with compression.

        Creates compressed backup files for all active runs (non-DONE, non-CANCELLED)
        of non-demo, non-template associations in an organized directory structure by event ID and date.

        Args:
            *args: Variable length argument list from command line
            **options: Keyword arguments from command options, must include 'path' key
                      for the output directory path

        Returns:
            None

        Side Effects:
            - Creates directory structure: {path}/{event_id}/{year}/{month}/{day}/
            - Names each file after the run slug plus a random suffix
            - Writes compressed ZIP backup files for each active run
            - Creates intermediate directories as needed

        """
        # Get current date for organizing backup files by date
        now_date = timezone.localdate()

        # Process all runs that are not done or cancelled, skipping demo and demo template associations
        runs = Run.objects.exclude(development__in=[DevelopStatus.DONE, DevelopStatus.CANC]).filter(
            event__association__demo_type__isnull=True,
            event__association__demo_types__isnull=True,
        )
        for run in runs:
            # Prepare context with run, event, and feature information
            context = {"run": run, "event": run.event, "features": get_event_features(run.event_id)}
            prepare_run(context)

            # Generate the backup content
            resp = prepare_backup(context)

            # Build hierarchical path: base_path/event_id/year/month/day/run_slug_suffix.zip,
            # with a random suffix so the file name cannot be guessed
            path = Path(
                options["path"],
                str(run.event_id),
                str(now_date.year),
                str(now_date.month).zfill(2),
                str(now_date.day).zfill(2),
                f"{run.get_slug()}_{secrets.token_hex(BACKUP_SUFFIX_BYTES)}.zip",
            )

            # Create directory structure if it doesn't exist
            path.parent.mkdir(mode=0o770, parents=True, exist_ok=True)

            # Write the compressed backup file to disk
            path.write_bytes(resp.content)
