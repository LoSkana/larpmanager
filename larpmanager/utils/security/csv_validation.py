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
"""CSV security validation utilities.

Provides protection against:
- Formula injection attacks (=, +, -, @, | prefixes)
- Memory exhaustion from large files
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd

logger = logging.getLogger(__name__)

# Formula injection characters that need sanitization
FORMULA_PREFIXES = ("=", "+", "-", "@", "|", "\t", "\r")


def sanitize_csv_value(value: Any) -> Any:
    """Sanitize a CSV value to prevent formula injection attacks.

    When CSV files are opened in spreadsheet applications (Excel, LibreOffice),
    cells starting with =, +, -, @, | are treated as formulas and executed.
    This can lead to command execution, data exfiltration, and other attacks.

    Args:
        value: Value from CSV cell (string, number, etc.)

    Returns:
        Sanitized value with formula prefix escaped if necessary

    Examples:
        >>> sanitize_csv_value("=SUM(A1:A10)")
        "'=SUM(A1:A10)"
        >>> sanitize_csv_value("normal text")
        "normal text"
        >>> sanitize_csv_value("+1234567890")
        "'+1234567890"
        >>> sanitize_csv_value(123)
        123

    """
    # Only process string values
    if not isinstance(value, str):
        return value

    # Skip empty strings
    if not value:
        return value

    # Check if value starts with a formula character
    if value.startswith(FORMULA_PREFIXES):
        # Escape by prefixing with single quote
        # This forces spreadsheet apps to treat it as text
        sanitized = "'" + value
        logger.debug("Sanitized potential formula injection: %s -> %s", value[:50], sanitized[:50])
        return sanitized

    return value


def sanitize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Sanitize all string values in a pandas DataFrame to prevent formula injection."""
    # Apply sanitization to all cells in the dataframe
    return df.map(sanitize_csv_value)


def unescape_csv_value(value: Any) -> Any:
    """Remove the formula escape added by sanitize_csv_value, restoring the original cell value.

    Examples:
        >>> unescape_csv_value("'-15")
        "-15"
        >>> unescape_csv_value("'quoted")
        "'quoted"

    """
    if isinstance(value, str) and value.startswith("'") and value[1:].startswith(FORMULA_PREFIXES):
        return value[1:]
    return value


def unescape_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Remove the formula escape from all string values in a pandas DataFrame."""
    return df.map(unescape_csv_value)


class SanitizingCsvWriter:
    """csv.writer wrapper that sanitizes every cell against formula injection.

    Drop-in for a csv.writer: exposes writerow/writerows and escapes any cell
    that would be interpreted as a formula by a spreadsheet application.
    """

    def __init__(self, writer: Any) -> None:
        """Wrap an existing csv.writer-like object."""
        self._writer = writer

    def writerow(self, row: Any) -> Any:
        """Write a single sanitized row."""
        return self._writer.writerow([sanitize_csv_value(cell) for cell in row])

    def writerows(self, rows: Any) -> None:
        """Write multiple sanitized rows."""
        for row in rows:
            self.writerow(row)


class CsvSecurityError(Exception):
    """Raised when CSV file fails security validation."""
