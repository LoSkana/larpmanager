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

"""Tests of the numeric parsing of uploaded cells."""

from decimal import Decimal

import pytest

from larpmanager.utils.io.upload.parsing import _to_decimal, _to_int
from larpmanager.utils.security.csv_validation import sanitize_csv_value


class TestUploadNumericParsing:
    """Numbers escaped against formula injection are parsed back to their value."""

    def test_escaped_negative_numbers(self) -> None:
        """A sanitized negative number keeps its sign."""
        assert _to_int(sanitize_csv_value("-15")) == -15
        assert _to_decimal(sanitize_csv_value("-2,5")) == Decimal("-2.5")
        assert _to_int(sanitize_csv_value("+3")) == 3

    def test_plain_numbers(self) -> None:
        """Numbers without escape are parsed as before."""
        assert _to_int("15") == 15
        assert _to_int(" 7 ") == 7
        assert _to_decimal("1.25") == Decimal("1.25")

    def test_escaped_text_is_still_rejected(self) -> None:
        """An escaped formula is not turned into a number."""
        with pytest.raises(ValueError, match="could not convert"):
            _to_int(sanitize_csv_value("=1+1"))
