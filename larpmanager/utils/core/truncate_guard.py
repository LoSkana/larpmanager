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
"""Thread-local guard that truncates over-long text values on save, collecting a warning for each.

Used by bulk uploads, so that a value longer than its column is stored up to the limit
instead of aborting the whole upload with a database error.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

from django.db import models

if TYPE_CHECKING:
    from collections.abc import Iterator

truncate_state = threading.local()


@contextmanager
def truncate_on_save() -> Iterator[list[str]]:
    """Truncate over-long CharField values of every instance saved in this thread, yielding the warnings."""
    warnings: list[str] = []
    previous = getattr(truncate_state, "warnings", None)
    truncate_state.warnings = warnings
    try:
        yield warnings
    finally:
        truncate_state.warnings = previous


def truncate_char_fields(instance: object) -> None:
    """Cut CharField values exceeding their max length, if the truncation guard is active."""
    warnings = getattr(truncate_state, "warnings", None)
    if warnings is None or not isinstance(instance, models.Model):
        return

    for field in instance._meta.concrete_fields:  # noqa: SLF001  # Django model metadata
        if not isinstance(field, models.CharField) or not field.max_length:
            continue
        value = getattr(instance, field.attname)
        if not isinstance(value, str) or len(value) <= field.max_length:
            continue
        setattr(instance, field.attname, value[: field.max_length])
        warnings.append(
            f"WARN - {instance._meta.verbose_name} {instance}: {field.name} truncated to "  # noqa: SLF001  # Django model metadata
            f"{field.max_length} characters (was {len(value)})"
        )
