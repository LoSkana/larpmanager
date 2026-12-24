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

"""Tests for the upload of a zip of photos to an album."""

import io
import tempfile
import zipfile
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from PIL import Image

from larpmanager.models.miscellanea import Album, AlbumImage, AlbumUpload
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.views.orga.miscellanea import orga_albums_upload


def make_picture(image_format: str = "PNG") -> bytes:
    """Return the content of a small image."""
    picture = io.BytesIO()
    Image.new("RGB", (4, 3)).save(picture, image_format)
    return picture.getvalue()


def make_zip(files: dict[str, bytes]) -> bytes:
    """Return the content of a zip with the given files."""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zip_file:
        for name, content in files.items():
            zip_file.writestr(name, content)
    return archive.getvalue()


class TestAlbumUpload(BaseTestCase):
    """The directories of the zip become nested albums."""

    def setUp(self) -> None:
        """Create an album, and a temporary media folder."""
        super().setUp()
        self.run_obj = self.create_event(name="Photos", slug="photos").runs.first()
        self.album = Album.objects.create(name="Main", run=self.run_obj, association=self.run_obj.event.association)
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.media_root = Path(media.name)

    def upload(self, content: bytes) -> tuple[int, int]:
        """Upload a zip to the album, returning the response status and the number of warnings."""
        file = SimpleUploadedFile("photos.zip", content, content_type="application/zip")
        request = RequestFactory().post("/upload/", {"file": file})
        request.user = self.get_user()
        view = "larpmanager.views.orga.miscellanea"
        with (
            override_settings(MEDIA_ROOT=str(self.media_root)),
            patch(f"{view}.check_event_context", return_value={"run": self.run_obj}),
            patch(f"{view}.render", return_value=HttpResponse()),
            patch(f"{view}.messages") as messages,
        ):
            status = orga_albums_upload(request, "test", self.album.cod).status_code
        assert not list(self.media_root.glob("zip/*"))
        return status, messages.warning.call_count

    def test_nested(self) -> None:
        """Photos are placed in the album of their directory, even if nested."""
        content = make_zip(dict.fromkeys(("root.png", "day/night/deep.png", "day/sun.png"), make_picture()))
        assert self.upload(content) == (HTTPStatus.FOUND, 0)

        placed = {upload.name: upload.album for upload in AlbumUpload.objects.select_related("album__parent")}
        assert placed["root.png"] == self.album
        assert placed["sun.png"].name == "day"
        assert placed["sun.png"].parent == self.album
        assert placed["deep.png"].name == "night"
        assert placed["deep.png"].parent == placed["sun.png"]
        assert placed["deep.png"].association_id == self.album.association_id

    def test_invalid_files_are_skipped(self) -> None:
        """Files that are not images are skipped, without creating anything for them."""
        content = make_zip({"__MACOSX/._a.png": b"x", "movie.mp4": b"video", "a.png": make_picture()})
        assert self.upload(content) == (HTTPStatus.FOUND, 1)
        assert list(AlbumUpload.objects.values_list("name", flat=True)) == ["a.png"]
        assert not self.album.sub_albums.exists()

    def test_extension_from_content(self) -> None:
        """The stored extension is the one of the image format, not the one in the zip."""
        self.upload(make_zip({"page.html": make_picture("GIF") + b"<script></script>"}))
        original = AlbumImage.objects.get().original.name
        assert original.endswith(".gif")
        assert (self.media_root / original).exists()

    def test_long_names(self) -> None:
        """Long names are shortened, staying distinct, and are recognized in a second upload."""
        names = [f"{'d' * 80}/{'f' * 80}{number}.png" for number in range(2)]
        content = make_zip(dict.fromkeys(names, make_picture()))
        for _attempt in range(2):
            assert self.upload(content) == (HTTPStatus.FOUND, 0)
        assert AlbumUpload.objects.count() == len(names)
        assert self.album.sub_albums.count() == 1

    def test_refused_zip(self) -> None:
        """A malicious zip gives an error in the form."""
        assert self.upload(make_zip({"../evil.png": make_picture()})) == (HTTPStatus.OK, 0)
        assert not AlbumUpload.objects.exists()

    def test_zip_unknown_to_libmagic(self) -> None:
        """A zip is accepted even if libmagic does not recognize it, other files are not."""
        with patch("larpmanager.utils.core.validators.magic.from_buffer", return_value="application/octet-stream"):
            assert self.upload(make_zip({"a.png": make_picture()})) == (HTTPStatus.FOUND, 0)
            assert self.upload(b"PK\x03\x04 not a zip") == (HTTPStatus.OK, 0)
        assert AlbumUpload.objects.count() == 1
