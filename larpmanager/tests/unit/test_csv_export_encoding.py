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
"""CSV exports start with a UTF-8 byte order mark, and the backup restore reads it."""

from __future__ import annotations

import io
import zipfile

from larpmanager.utils.io.download.core import CSV_BOM, _temp_csv_file, csv_response
from larpmanager.utils.io.restore import _read_df


class TestCsvExportEncoding:
    """Spreadsheet programs need the byte order mark to read accented letters correctly."""

    def test_zipped_csv_starts_with_bom(self) -> None:
        """The CSV files of the ZIP exports start with the byte order mark."""
        content = _temp_csv_file(["Name"], [["J\u00fcrgen \u00d6zt\u00fcrk"]])
        assert content.startswith(CSV_BOM)
        assert "J\u00fcrgen \u00d6zt\u00fcrk" in content

    def test_csv_response_starts_with_bom(self) -> None:
        """Direct CSV downloads declare UTF-8 and start with the encoded byte order mark."""
        response = csv_response("export.csv")
        response.write("Stra\u00dfe\n")
        assert response["Content-Type"] == "text/csv; charset=utf-8"
        assert response["Content-Disposition"] == 'attachment; filename="export.csv"'
        assert response.content.startswith(b"\xef\xbb\xbf")
        assert response.content.decode("utf-8-sig") == "Stra\u00dfe\n"

    def test_restore_reads_exported_csv(self) -> None:
        """A backup ZIP with byte order marks is read with clean column names."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zip_file:
            zip_file.writestr("members.csv", _temp_csv_file(["Email", "Name"], [["a@example.org", "Zo\u00eb"]]))
        with zipfile.ZipFile(buffer) as zip_file:
            df = _read_df(zip_file, "members.csv")
        assert df is not None
        assert list(df.columns) == ["email", "name"]
        assert df.iloc[0]["name"] == "Zo\u00eb"
