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
"""Tests for validation and naming of files uploaded through form questions."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from larpmanager.models.utils import display_filename, upload_storage_name
from larpmanager.utils.core.validators import upload_file_validator

JPEG_CONTENT = (Path(__file__).parent.parent / "image.jpg").read_bytes()


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("x.html", b"<html><script>alert(1)</script></html>"),
        ("x.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
        ("x.html", JPEG_CONTENT),
        ("x.png", b"<html><script>alert(1)</script></html>"),
    ],
)
def test_upload_validator_rejects_active_content(name: str, content: bytes) -> None:
    """Files with a not allowed extension or content type are refused."""
    with pytest.raises(ValidationError):
        upload_file_validator()(SimpleUploadedFile(name, content))


def test_upload_validator_accepts_image() -> None:
    """An image with a matching extension is accepted."""
    upload_file_validator()(SimpleUploadedFile("photo.JPG", JPEG_CONTENT))


def test_upload_storage_name_is_random_and_safe() -> None:
    """The stored name has a random prefix, a sanitized stem and a lowercase extension."""
    path = upload_storage_name("writing_answer", "..my <photo>!.PNG")

    assert path.startswith("writing_answer/")
    assert "/" not in path.removeprefix("writing_answer/")
    assert path.endswith(".png")
    assert display_filename(path) == "my-photo.png"
    assert upload_storage_name("writing_answer", "a.png") != upload_storage_name("writing_answer", "a.png")
