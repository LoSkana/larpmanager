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
import os
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import Http404
from django.test import RequestFactory, override_settings

from larpmanager.forms.utils import css_delimeter
from larpmanager.models.event import Event
from larpmanager.models.member import Member
from larpmanager.models.utils import (
    REPLACED_MEDIA_FILES_ATTR,
    UploadToPathAndRename,
    delete_old_media_backups,
    delete_replaced_media_files,
)
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.media import (
    SHARED_PREFIX,
    cached_local_media,
    copy_stored_file,
    delete_old_cached_media,
    delete_old_stored_backups,
    is_backup_name,
    media_name,
    organization_path,
    resolve_association_slug,
    s3_enabled,
)
from larpmanager.utils.io.s3_storage import MediaS3Storage
from larpmanager.utils.io.upload.images import rotate_stored_image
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
    def test_previous_file_copied_to_organization_backup(self) -> None:
        """On S3 the replaced file is copied below "<organization>/bkp/" and queued for deletion."""
        member = self.get_member()
        old_name = f"{SHARED_PREFIX}/member/old.jpg"
        Member.objects.filter(pk=member.pk).update(profile=old_name)
        upload_to = Member._meta.get_field("profile").upload_to
        with mock.patch("larpmanager.models.utils.copy_stored_file", return_value="bkp") as copy:
            upload_to(member, "new.jpg")
        copy.assert_called_once()
        copied_name, bkp_name = copy.call_args.args
        self.assertEqual(copied_name, old_name)
        self.assertTrue(bkp_name.startswith(f"{SHARED_PREFIX}/bkp/member/{member.pk}_"))
        self.assertEqual(member.__dict__[REPLACED_MEDIA_FILES_ATTR], [old_name])

    def test_replaced_stored_file_deleted_after_commit(self) -> None:
        """Queued storage names are deleted from the storage only once the transaction commits."""
        member = self.get_member()
        member.__dict__[REPLACED_MEDIA_FILES_ATTR] = ["_shared/member/old.jpg"]
        with mock.patch("larpmanager.models.utils.default_storage") as storage:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                delete_replaced_media_files(member)
            storage.delete.assert_not_called()
            for callback in callbacks:
                callback()
        storage.delete.assert_called_once_with("_shared/member/old.jpg")

    @override_settings(LM_S3_BUCKET="bucket")
    def test_file_shared_with_other_instance_kept(self) -> None:
        """A file still referenced by another instance (e.g. a copied event) is neither copied nor deleted."""
        member = self.get_member()
        other = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        shared_name = f"{SHARED_PREFIX}/member/shared.jpg"
        Member.objects.filter(pk__in=[member.pk, other.pk]).update(profile=shared_name)
        upload_to = Member._meta.get_field("profile").upload_to
        with mock.patch("larpmanager.models.utils.copy_stored_file") as copy:
            upload_to(member, "new.jpg")
        copy.assert_not_called()
        self.assertNotIn(REPLACED_MEDIA_FILES_ATTR, member.__dict__)

    @override_settings(LM_S3_BUCKET="bucket")
    def test_s3_copy_made_by_bucket(self) -> None:
        """On S3 the backup is copied server-side, with the object parameters of the storage."""
        storage = mock.Mock()
        storage.bucket.name = "bucket"
        storage.get_object_parameters.return_value = {"ServerSideEncryption": "AES256"}
        with mock.patch("larpmanager.utils.io.media.default_storage", storage):
            self.assertEqual(copy_stored_file("org/a.jpg", "org/bkp/1_a.jpg"), "org/bkp/1_a.jpg")
        storage.bucket.Object.assert_called_once_with("org/bkp/1_a.jpg")
        storage.bucket.Object.return_value.copy_from.assert_called_once_with(
            CopySource={"Bucket": "bucket", "Key": "org/a.jpg"}, ServerSideEncryption="AES256"
        )
        storage.open.assert_not_called()

    @override_settings(LM_S3_BUCKET="bucket")
    def test_s3_copy_of_missing_file(self) -> None:
        """A missing source file gives None."""
        from botocore.exceptions import ClientError  # noqa: PLC0415

        storage = mock.Mock()
        storage.get_object_parameters.return_value = {}
        storage.bucket.Object.return_value.copy_from.side_effect = ClientError(
            {"Error": {"Code": "NoSuchKey"}}, "CopyObject"
        )
        with mock.patch("larpmanager.utils.io.media.default_storage", storage):
            self.assertIsNone(copy_stored_file("org/a.jpg", "org/bkp/1_a.jpg"))

    @override_settings(LM_S3_BUCKET="bucket")
    def test_old_stored_backups_deleted_in_batch(self) -> None:
        """Only old backups below the top-level folders are deleted, in one request."""
        from django.utils import timezone  # noqa: PLC0415

        now = timezone.now()
        old = mock.Mock(key="org/bkp/member/1_old.jpg", last_modified=now - timedelta(days=2))
        recent = mock.Mock(key="org/bkp/member/1_new.jpg", last_modified=now)
        storage = mock.Mock()
        storage.bucket.name = "bucket"
        storage.bucket.meta.client.get_paginator.return_value.paginate.return_value = [
            {"CommonPrefixes": [{"Prefix": "org/"}, {"Prefix": "_shared/"}]}
        ]
        storage.bucket.objects.filter.side_effect = lambda Prefix: [old, recent] if Prefix == "org/bkp/" else []  # noqa: N803
        with mock.patch("larpmanager.utils.io.media.default_storage", storage):
            self.assertEqual(delete_old_stored_backups(now - timedelta(days=1)), 1)
        storage.bucket.delete_objects.assert_called_once_with(
            Delete={"Objects": [{"Key": "org/bkp/member/1_old.jpg"}], "Quiet": True}
        )

    def test_remote_error_keeps_local_cleanup(self) -> None:
        """An error of the remote storage does not stop the cleanup of local backups."""
        from botocore.exceptions import BotoCoreError  # noqa: PLC0415

        with (
            tempfile.TemporaryDirectory() as root,
            override_settings(MEDIA_ROOT=str(Path(root) / "media"), MEDIA_BKP_ROOT=str(Path(root) / "bkp")),
            mock.patch("larpmanager.models.utils.delete_old_stored_backups", side_effect=BotoCoreError()),
        ):
            old_file = Path(root) / "bkp" / "member" / "1_old.jpg"
            old_file.parent.mkdir(parents=True)
            old_file.write_bytes(b"jpg")
            os.utime(old_file, (0, 0))
            self.assertEqual(delete_old_media_backups(), 1)
            self.assertFalse((Path(root) / "bkp" / "member").exists())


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
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            self.assertTrue(response["Content-Security-Policy"].startswith("sandbox"))
            self.assertTrue(response["Content-Disposition"].startswith("inline"))
            response.file_to_stream.close()

    def test_local_file_not_inline_is_attachment(self) -> None:
        """Local files the browser must not render are served as attachment."""
        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=root):
            (Path(root) / "a.html").write_bytes(b"<script></script>")
            response = media_file(self.request, "a.html")
            self.assertTrue(response["Content-Disposition"].startswith("attachment"))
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
        storage.presigned_url.assert_called_once_with("org/a.jpg", parameters=None)

    def test_s3_file_not_inline_is_downloaded(self) -> None:
        """Files the browser must not render (e.g. html, svg) are redirected as attachment."""
        storage = mock.Mock()
        storage.presigned_url.return_value = "https://bucket.s3.amazonaws.com/org/a.svg?sig=1"
        with (
            tempfile.TemporaryDirectory() as root,
            override_settings(MEDIA_ROOT=root),
            mock.patch("larpmanager.views.media.default_storage", storage),
        ):
            media_file(self.request, "org/a.svg")
        storage.presigned_url.assert_called_once_with(
            "org/a.svg", parameters={"ResponseContentDisposition": "attachment"}
        )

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

    @override_settings(LM_S3_BUCKET="bucket")
    def test_traversal_and_cache_rejected(self) -> None:
        """Parent references, the local S3 cache and the backups of replaced files are never served."""
        for name in ("../secret", "org/../../x", ".s3cache/org/a.jpg", "org/bkp/member/1_x.jpg"):
            with self.assertRaises(Http404):
                media_file(self.request, name)

    @override_settings(LM_S3_BUCKET="bucket")
    def test_organization_named_like_backup_dir_served(self) -> None:
        """Only the second segment marks a backup: an organization slug equal to it is served."""
        self.assertTrue(is_backup_name("org/bkp/a.jpg"))
        self.assertFalse(is_backup_name("bkp/member/a.jpg"))
        storage = mock.Mock()
        storage.presigned_url.return_value = "https://bucket.s3.amazonaws.com/bkp/a.jpg?sig=1"
        with (
            tempfile.TemporaryDirectory() as root,
            override_settings(MEDIA_ROOT=root),
            mock.patch("larpmanager.views.media.default_storage", storage),
        ):
            response = media_file(self.request, "bkp/member/a.jpg")
        self.assertEqual(response.status_code, 302)


class TestLocalCopies(BaseTestCase):
    """Local copies of remote files used by PDF generation and image rotation."""

    @override_settings(LM_S3_BUCKET="bucket")
    def test_backup_never_cached(self) -> None:
        """The PDF generation cannot pull the backups of replaced files."""
        with (
            tempfile.TemporaryDirectory() as root,
            override_settings(MEDIA_ROOT=root),
            mock.patch("larpmanager.utils.io.media.default_storage") as storage,
        ):
            self.assertIsNone(cached_local_media("org/bkp/member/1_x.jpg"))
        storage.open.assert_not_called()

    def test_old_cached_copies_deleted(self) -> None:
        """Copies older than the threshold are deleted, recent ones kept."""
        from django.utils import timezone  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=root):
            cache_dir = Path(root) / ".s3cache" / "org"
            cache_dir.mkdir(parents=True)
            (cache_dir / "a.jpg").write_bytes(b"jpg")
            self.assertEqual(delete_old_cached_media(timezone.now() - timedelta(days=1)), 0)
            self.assertEqual(delete_old_cached_media(timezone.now() + timedelta(days=1)), 1)
            self.assertFalse((cache_dir / "a.jpg").exists())

    def test_rotate_local_file_without_folder(self) -> None:
        """A local image is rotated into a new file next to it, also when it has no folder."""
        from PIL import Image  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=root):
            image = Image.new("RGB", (2, 2))
            image.putpixel((1, 0), (255, 0, 0))
            image.save(Path(root) / "a.png")
            new_name = rotate_stored_image("a.png", 1, 7)
            self.assertTrue(new_name.startswith("7_"))
            with Image.open(Path(root) / new_name) as rotated:
                self.assertEqual(rotated.getpixel((0, 0)), (255, 0, 0))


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
            css = f"a{{}}{css_delimeter}b{{}}"
            name = skin_css_storage.save("css/org_abc.css", ContentFile(css.encode()))
            assert name == "css/org_abc.css"
            assert (Path(root) / "css" / "org_abc.css").read_text(encoding="utf-8") == css
            assert skin_css_url("org", "abc") == "/media/css/org_abc.css"
