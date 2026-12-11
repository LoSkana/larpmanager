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

"""Tests for the uploaded media stored on S3 (LM_S3_BUCKET)."""

import io
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import Http404
from django.test import RequestFactory, override_settings

from larpmanager.models.event import Event
from larpmanager.models.member import Member
from larpmanager.models.utils import UploadToPathAndRename
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.media import (
    SHARED_PREFIX,
    media_name,
    organization_path,
    resolve_association_slug,
    s3_enabled,
)
from larpmanager.utils.io.s3_storage import MediaS3Storage
from larpmanager.views.media import media_file


class TestOrganizationResolver(BaseTestCase):
    """Files are grouped by the organization of the instance they belong to."""

    def test_association_and_children_resolve_to_its_slug(self) -> None:
        """Association, event, run and registration resolve to the association slug."""
        association = self.get_association()
        run = self.get_run()
        registration = self.get_registration()
        self.assertEqual(resolve_association_slug(association), association.slug)
        self.assertEqual(resolve_association_slug(run.event), run.event.association.slug)
        self.assertEqual(resolve_association_slug(run), run.event.association.slug)
        self.assertEqual(resolve_association_slug(registration), registration.run.event.association.slug)

    def test_member_belongs_to_no_organization(self) -> None:
        """Members are shared by all the organizations."""
        self.assertIsNone(resolve_association_slug(self.get_member()))

    def test_paths_unchanged_without_s3(self) -> None:
        """Without S3 the storage names stay as before."""
        self.assertFalse(s3_enabled())
        self.assertEqual(organization_path("member/a.jpg", self.get_member()), "member/a.jpg")

    @override_settings(LM_S3_BUCKET="bucket")
    def test_paths_prefixed_with_s3(self) -> None:
        """With S3 files go below the organization slug, or below the shared prefix."""
        event = self.get_event()
        self.assertEqual(organization_path("event/a.jpg", event), f"{event.association.slug}/event/a.jpg")
        self.assertEqual(organization_path("member/a.jpg", self.get_member()), f"{SHARED_PREFIX}/member/a.jpg")
        self.assertEqual(organization_path("x.css", association_slug="org"), "org/x.css")

    def test_media_name_strips_local_root(self) -> None:
        """Legacy values holding the absolute local path become storage names."""
        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=root):
            self.assertEqual(media_name(str(Path(root) / "albums" / "a.jpg")), "albums/a.jpg")
            self.assertEqual(media_name("albums/a.jpg"), "albums/a.jpg")


class TestUploadPath(BaseTestCase):
    """The upload path of the model fields includes the organization on S3."""

    def test_upload_path_unchanged_without_s3(self) -> None:
        """Without S3 the upload path has no organization prefix."""
        event = Event(association=self.get_association(), slug="evt")
        name = UploadToPathAndRename("event/")(event, "cover.JPG")
        self.assertTrue(name.startswith("event/"))
        self.assertTrue(name.endswith(".jpg"))

    @override_settings(LM_S3_BUCKET="bucket")
    def test_upload_path_prefixed_with_s3(self) -> None:
        """With S3 the upload path starts with the organization slug, members with the shared prefix."""
        association = self.get_association()
        event = Event(association=association, slug="evt")
        self.assertTrue(UploadToPathAndRename("event/")(event, "cover.jpg").startswith(f"{association.slug}/event/"))
        member = Member(name="New")
        self.assertTrue(UploadToPathAndRename("member/")(member, "me.png").startswith(f"{SHARED_PREFIX}/member/"))

    @override_settings(LM_S3_BUCKET="bucket")
    def test_previous_file_moved_to_organization_backup(self) -> None:
        """On S3 the replaced file is moved below "<organization>/bkp/" through the storage."""
        member = self.get_member()
        Member.objects.filter(pk=member.pk).update(profile=f"{SHARED_PREFIX}/member/old.jpg")
        upload_to = Member._meta.get_field("profile").upload_to
        with mock.patch("larpmanager.models.utils.move_stored_file") as move:
            upload_to(member, "new.jpg")
        move.assert_called_once()
        old_name, bkp_name = move.call_args.args
        self.assertEqual(old_name, f"{SHARED_PREFIX}/member/old.jpg")
        self.assertTrue(bkp_name.startswith(f"{SHARED_PREFIX}/bkp/member/{member.pk}_"))


class TestMediaS3Storage(BaseTestCase):
    """The S3 storage gives stable URLs below MEDIA_URL."""

    def test_url_stays_below_media_url(self) -> None:
        """url() does not expose the bucket nor expire."""
        storage = MediaS3Storage(bucket_name="bucket", region_name="eu-central-1")
        self.assertEqual(storage.url("org/member/a b.jpg"), "/media/org/member/a%20b.jpg")


class TestMediaView(BaseTestCase):
    """/media/ serves local files and redirects to S3 for the others."""

    def setUp(self) -> None:
        """Create a request factory."""
        super().setUp()
        self.request = RequestFactory().get("/media/x")

    def test_local_file_served(self) -> None:
        """Generated files in the local media root are served directly."""
        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=root):
            (Path(root) / "checkin_qr").mkdir()
            (Path(root) / "checkin_qr" / "a.png").write_bytes(b"png")
            response = media_file(self.request, "checkin_qr/a.png")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b"".join(response.streaming_content), b"png")
            response.file_to_stream.close()

    def test_s3_file_redirects_to_presigned_url(self) -> None:
        """Files not stored locally redirect to a presigned URL with a short cache."""
        storage = mock.Mock()
        storage.presigned_url.return_value = "https://bucket.s3.amazonaws.com/org/a.jpg?sig=1"
        with (
            tempfile.TemporaryDirectory() as root,
            override_settings(MEDIA_ROOT=root),
            mock.patch("larpmanager.views.media.default_storage", storage),
        ):
            response = media_file(self.request, "org/a.jpg")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "https://bucket.s3.amazonaws.com/org/a.jpg?sig=1")
        self.assertIn("max-age=300", response["Cache-Control"])
        storage.presigned_url.assert_called_once_with("org/a.jpg")

    def test_stylesheet_served_from_own_origin(self) -> None:
        """Stylesheets on S3 are streamed by the site, the CSP allows them only from 'self'."""
        storage = mock.Mock()
        storage.exists.return_value = True
        storage.open.return_value = io.BytesIO(b"body{}")
        with (
            tempfile.TemporaryDirectory() as root,
            override_settings(MEDIA_ROOT=root),
            mock.patch("larpmanager.views.media.default_storage", storage),
        ):
            response = media_file(self.request, "org/css/org_abc.css")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/css")
        self.assertEqual(b"".join(response.streaming_content), b"body{}")
        storage.presigned_url.assert_not_called()

    def test_missing_stylesheet_is_404(self) -> None:
        """A stylesheet missing in the bucket is not found instead of redirected."""
        storage = mock.Mock()
        storage.exists.return_value = False
        with (
            tempfile.TemporaryDirectory() as root,
            override_settings(MEDIA_ROOT=root),
            mock.patch("larpmanager.views.media.default_storage", storage),
            self.assertRaises(Http404),
        ):
            media_file(self.request, "org/fonts/a.woff2")

    def test_missing_without_s3_is_404(self) -> None:
        """Without S3 a missing file is not found."""
        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=root), self.assertRaises(Http404):
            media_file(self.request, "org/a.jpg")

    def test_traversal_and_cache_rejected(self) -> None:
        """Parent references and the local S3 cache are never served."""
        for name in ("../secret", "org/../../x", ".s3cache/org/a.jpg"):
            with self.assertRaises(Http404):
                media_file(self.request, name)


class TestMediaToS3Command(BaseTestCase):
    """media_to_s3 copies the local files below their organization and updates the database."""

    def setUp(self) -> None:
        """Create a member profile and an event cover stored locally."""
        super().setUp()
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        root = Path(self.root.name)
        (root / "member").mkdir()
        (root / "member" / "p.jpg").write_bytes(b"jpg")
        (root / "event").mkdir()
        (root / "event" / "c.jpg").write_bytes(b"jpg")
        self.member = self.get_member()
        self.event = self.get_event()
        Member.objects.filter(pk=self.member.pk).update(profile="member/p.jpg")
        Event.objects.filter(pk=self.event.pk).update(cover="event/c.jpg")

    def _call(self, *args: str) -> str:
        """Run the command with S3 enabled, nothing yet in the bucket."""
        out = StringIO()
        storage = mock.Mock()
        storage.exists.return_value = False
        with (
            override_settings(MEDIA_ROOT=self.root.name, LM_S3_BUCKET="bucket"),
            mock.patch("larpmanager.management.commands.media_to_s3.default_storage", storage),
            mock.patch(
                "larpmanager.management.commands.media_to_s3.save_local_file", side_effect=lambda _path, name: name
            ) as save,
        ):
            call_command("media_to_s3", *args, "--no-thumbnails", stdout=out, stderr=StringIO())
        self.save_calls = [call.args[1] for call in save.call_args_list]
        return out.getvalue()

    def test_requires_s3(self) -> None:
        """Without a bucket the command refuses to run."""
        with self.assertRaises(CommandError):
            call_command("media_to_s3", "--dry-run")

    def test_dry_run_changes_nothing(self) -> None:
        """The dry run lists the copies without storing nor updating."""
        output = self._call("--dry-run")
        self.assertIn(f"member/p.jpg -> {SHARED_PREFIX}/member/p.jpg", output)
        self.assertIn(f"event/c.jpg -> {self.event.association.slug}/event/c.jpg", output)
        self.assertEqual(self.save_calls, [])
        self.member.refresh_from_db()
        self.assertEqual(self.member.profile.name, "member/p.jpg")

    def test_copies_and_updates_references(self) -> None:
        """Files are stored under the organization keys and the fields point to them."""
        self._call()
        self.assertIn(f"{SHARED_PREFIX}/member/p.jpg", self.save_calls)
        self.assertIn(f"{self.event.association.slug}/event/c.jpg", self.save_calls)
        self.member.refresh_from_db()
        self.event.refresh_from_db()
        self.assertEqual(self.member.profile.name, f"{SHARED_PREFIX}/member/p.jpg")
        self.assertEqual(self.event.cover.name, f"{self.event.association.slug}/event/c.jpg")


class TestSkinCssStaysLocal:
    """Generated skin stylesheets stay in the local media root, also with S3 storage."""

    def test_css_url_and_save_are_local(self) -> None:
        """The stylesheet is written to MEDIA_ROOT/css and linked below MEDIA_URL without organization prefix."""
        from django.core.files.base import ContentFile  # noqa: PLC0415

        from larpmanager.templatetags.show_tags import skin_css_url  # noqa: PLC0415
        from larpmanager.utils.io.media import skin_css_storage  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=root, MEDIA_URL="/media/"):
            name = skin_css_storage.save("css/org_abc.css", ContentFile("a{}/*@#§*/b{}".encode()))
            assert name == "css/org_abc.css"
            assert (Path(root) / "css" / "org_abc.css").read_text(encoding="utf-8") == "a{}/*@#§*/b{}"
            assert skin_css_url("org", "abc") == "/media/css/org_abc.css"
