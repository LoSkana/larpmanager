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

"""Tests for the static files storage adding the content hash to the names."""

import re
from pathlib import Path

import pytest
from django.test import override_settings

from larpmanager.utils.io.static_storage import HashedStaticFilesStorage


@pytest.fixture
def storage(tmp_path: Path) -> HashedStaticFilesStorage:
    """Collect a script, and a stylesheet referring to an existing image and to a missing one."""
    (tmp_path / "app.js").write_text("first")
    (tmp_path / "logo.svg").write_text("<svg></svg>")
    (tmp_path / "app.css").write_text('a { background: url("logo.svg") } b { background: url("missing.svg") }')
    return HashedStaticFilesStorage(location=tmp_path, base_url="/static/")


def _collect(storage: HashedStaticFilesStorage) -> list:
    """Hash the files, returning the errors."""
    paths = {name: (storage, name) for name in ("app.js", "logo.svg", "app.css")}
    return [error for _name, _hashed, error in storage.post_process(paths) if isinstance(error, Exception)]


@override_settings(DEBUG=False)
def test_name_changes_with_content(storage: HashedStaticFilesStorage) -> None:
    """A changed file gets a new url."""
    assert _collect(storage) == []
    first = storage.url("app.js")
    assert re.fullmatch(r"/static/app\.[0-9a-f]{12}\.js", first)

    Path(storage.path("app.js")).write_text("second")
    _collect(storage)
    assert storage.url("app.js") != first


@override_settings(DEBUG=False)
def test_missing_files_keep_their_name(storage: HashedStaticFilesStorage) -> None:
    """A missing file raises no error, both when referred by a stylesheet and when requested by a page."""
    # Nothing collected yet
    assert storage.url("app.js") == "/static/app.js"

    assert _collect(storage) == []
    assert storage.url("missing.js") == "/static/missing.js"

    stylesheet = Path(storage.path(storage.stored_name("app.css"))).read_text()
    assert re.search(r"logo\.[0-9a-f]{12}\.svg", stylesheet)
    assert 'url("missing.svg")' in stylesheet
