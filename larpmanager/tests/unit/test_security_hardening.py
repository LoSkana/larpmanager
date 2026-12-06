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

"""Tests for client IP resolution, one-shot login tokens and unguessable media file names."""

import re
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from axes.helpers import get_client_ip_address
from django.core.cache import cache
from django.core.management import call_command
from django.test import RequestFactory
from django.utils import timezone
from django_ratelimit.core import is_ratelimited

from larpmanager.middleware.token import TokenAuthMiddleware
from larpmanager.models.association import Association
from larpmanager.models.miscellanea import EmailContent
from larpmanager.utils.auth.sso import session_token_key
from larpmanager.utils.io.pdf.receipts import generate_payment_receipt
from larpmanager.utils.io.pdf.sheets import print_volunteer_registry
from larpmanager.utils.security.client_ip import get_client_ip
from larpmanager.views.exe.member import exe_volunteer_registry_print

PEER = "192.0.2.1"
HEX32 = "[0-9a-f]{32}"


def _create_association(slug: str) -> Association:
    """Create a minimal association."""
    return Association.objects.create(name=f"Association {slug}", slug=slug, main_mail=f"{slug}@example.com")


def _touch(path: Path) -> Path:
    """Create an empty file, with its directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


@pytest.mark.parametrize(
    ("proxies", "forwarded", "expected"),
    [
        (0, "203.0.113.9", PEER),
        (1, "", PEER),
        (1, "203.0.113.9", "203.0.113.9"),
        (1, "198.51.100.7, 203.0.113.9", "203.0.113.9"),
        (2, "198.51.100.7, 203.0.113.9", "198.51.100.7"),
        (2, "203.0.113.9", PEER),
        (1, "not-an-address", PEER),
        (1, "2001:DB8::1", "2001:db8::1"),
    ],
)
def test_client_ip_trusts_only_the_declared_proxies(settings: object, proxies: int, forwarded: str, expected: str) -> None:
    """Only the entries appended by the declared proxies are believed, counting from the right."""
    settings.LARPMANAGER_TRUSTED_PROXIES = proxies
    request = RequestFactory().get("/", REMOTE_ADDR=PEER, HTTP_X_FORWARDED_FOR=forwarded)
    assert get_client_ip(request) == expected


def test_rate_limit_buckets_follow_the_real_client(settings: object) -> None:
    """A client cannot dodge the rate limit by inventing X-Forwarded-For entries."""
    settings.LARPMANAGER_TRUSTED_PROXIES = 1

    def hit(real_client: str, invented: str) -> bool:
        request = RequestFactory().get("/", REMOTE_ADDR=PEER, HTTP_X_FORWARDED_FOR=f"{invented}, {real_client}")
        return is_ratelimited(request=request, group="client-ip-wiring", key="ip", rate="1/m", increment=True)

    with patch("django_ratelimit.core.time", SimpleNamespace(time=lambda: 1_700_000_000)):
        assert hit("203.0.113.10", "198.51.100.1") is False
        assert hit("203.0.113.10", "198.51.100.2") is True
        assert hit("203.0.113.11", "198.51.100.1") is False


def test_login_lockout_uses_the_real_client(settings: object) -> None:
    """The login lockout is keyed on the same address, not on a forged one."""
    settings.LARPMANAGER_TRUSTED_PROXIES = 1
    request = RequestFactory().get("/", REMOTE_ADDR=PEER, HTTP_X_FORWARDED_FOR="198.51.100.1, 203.0.113.10")
    assert get_client_ip_address(request) == "203.0.113.10"


def test_only_the_request_that_deletes_the_token_logs_in() -> None:
    """Two requests reading the same token log in only once, and neither caches the redirect."""
    middleware = TokenAuthMiddleware(Mock())
    requests = [RequestFactory().get("/after_login/?token=one-shot&next=%2Fhome") for _unused in range(2)]
    key = session_token_key("one-shot")
    cache.set(key, 3)
    # Both requests already read the same value before either tries to consume it.
    with (
        patch("larpmanager.middleware.token.cache.get", return_value=3),
        patch("larpmanager.middleware.token.get_user_model"),
        patch("larpmanager.middleware.token.get_user_backend"),
        patch("larpmanager.middleware.token.welcome_user"),
        patch("larpmanager.middleware.token.login") as login,
    ):
        for request in requests:
            response = middleware(request)
            assert response["Location"] == "/after_login/?next=%2Fhome"
            assert response["Referrer-Policy"] == "no-referrer"
            assert response["Cache-Control"] == "no-store"
    login.assert_called_once()
    assert cache.get(key) is None


def test_receipts_get_an_unguessable_name(settings: object, tmp_path: Path) -> None:
    """Two receipts of the same item never share a path, and the path cannot be derived from the id."""
    settings.MEDIA_ROOT = str(tmp_path)
    association = _create_association("receipt-names")
    item = SimpleNamespace(
        id=41,
        association_id=association.pk,
        association=association,
        member=None,
        inv=None,
        created=timezone.now(),
    )
    with patch("larpmanager.utils.io.pdf.receipts.xhtml_pdf") as render:
        first, _first_name = generate_payment_receipt(item)
        second, _second_name = generate_payment_receipt(item)
    assert Path(first).parent == tmp_path / "receipts" / str(association.pk)
    assert re.fullmatch(rf"41_{HEX32}\.pdf", Path(first).name)
    assert first != second
    assert render.call_args_list[0].args[2] == first


def test_volunteer_registry_gets_an_unguessable_name(settings: object, tmp_path: Path) -> None:
    """The registry is written under a random name, not under the association name."""
    settings.MEDIA_ROOT = str(tmp_path)
    with patch("larpmanager.utils.io.pdf.sheets.xhtml_pdf"):
        file_path = print_volunteer_registry({})
    assert Path(file_path).parent == tmp_path / "volunteer_registry"
    assert re.fullmatch(rf"{HEX32}\.pdf", Path(file_path).name)


def test_volunteer_registry_view_removes_the_file_it_generated(settings: object, tmp_path: Path) -> None:
    """The registry is sent in the response and is not left on disk."""
    settings.MEDIA_ROOT = str(tmp_path)
    association = _create_association("registry-view")
    request = RequestFactory().get("/")
    request.user = SimpleNamespace(is_authenticated=True)

    def render(_context: dict, _template: str, file_path: str) -> None:
        Path(file_path).write_bytes(b"%PDF-registry")

    with (
        patch("larpmanager.views.exe.member.check_association_context", return_value={"association_id": association.pk}),
        patch("larpmanager.utils.io.pdf.sheets.xhtml_pdf", side_effect=render),
    ):
        response = exe_volunteer_registry_print(request)
    assert response.status_code == 200
    assert response.content == b"%PDF-registry"
    assert list((tmp_path / "volunteer_registry").iterdir()) == []


def test_replaced_files_are_backed_up_under_an_unguessable_name(settings: object, tmp_path: Path) -> None:
    """The previous file goes to bkp/ with a random suffix, so the timestamp alone does not give it away."""
    settings.MEDIA_ROOT = str(tmp_path)
    association = _create_association("backup-names")
    previous = _touch(tmp_path / "association" / "previous.png")
    Association.objects.filter(pk=association.pk).update(profile="association/previous.png")
    # The stamp is replaced because the real one contains characters Windows forbids in file names.
    with patch("larpmanager.models.utils.timezone") as clock:
        clock.now.return_value = "2026-01-01"
        new_name = Association._meta.get_field("profile").upload_to(association, "new.png")  # noqa: SLF001
    backups = list((tmp_path / "bkp" / "association").iterdir())
    assert [backup.name for backup in backups if re.fullmatch(rf"{association.pk}_2026-01-01_{HEX32}\.png", backup.name)]
    assert len(backups) == 1
    assert not previous.exists()
    assert new_name.startswith("association")


def _populate_media(media_root: Path) -> SimpleNamespace:
    """Create old and new style files, and emails pointing at two receipts with the same file name."""
    old_receipt = _touch(media_root / "receipts" / "7" / "12.pdf")
    other_association_receipt = _touch(media_root / "receipts" / "8" / "12.pdf")
    return SimpleNamespace(
        old_receipt=old_receipt,
        new_receipt=_touch(media_root / "receipts" / "7" / f"13_{'a' * 32}.pdf"),
        old_registry=_touch(media_root / "volunteer_registry" / "My association.pdf"),
        new_registry=_touch(media_root / "volunteer_registry" / f"{'b' * 32}.pdf"),
        old_backup=_touch(media_root / "bkp" / "association" / "3_2026-01-01 10-00-00.png"),
        new_backup=_touch(media_root / "bkp" / "association" / f"3_2026-01-01_{'c' * 32}.png"),
        email=EmailContent.objects.create(subj="Receipt", body="Attached", attachment_path=str(old_receipt)),
        other_email=EmailContent.objects.create(
            subj="Other receipt", body="Attached", attachment_path=str(other_association_receipt)
        ),
        other_association_receipt=other_association_receipt,
    )


def test_command_renames_guessable_files(settings: object, tmp_path: Path) -> None:
    """Existing files get unguessable names, pending emails keep their attachment and new files are left alone."""
    settings.MEDIA_ROOT = str(tmp_path)
    files = _populate_media(tmp_path)

    output = StringIO()
    call_command("secure_media_paths", stdout=output)

    assert "removed: 1, files renamed: 3" in output.getvalue()
    renamed_receipts = [path for path in (tmp_path / "receipts" / "7").glob("12_*.pdf") if re.fullmatch(rf"12_{HEX32}", path.stem)]
    renamed_other = [path for path in (tmp_path / "receipts" / "8").glob("12_*.pdf") if re.fullmatch(rf"12_{HEX32}", path.stem)]
    assert len(renamed_receipts) == 1
    assert len(renamed_other) == 1
    assert not files.old_receipt.exists()
    assert files.new_receipt.exists()
    assert not files.other_association_receipt.exists()
    assert not files.old_registry.exists()
    assert files.new_registry.exists()
    assert not files.old_backup.exists()
    assert files.new_backup.exists()
    assert len(list((tmp_path / "bkp" / "association").glob("3_2026-01-01 10-00-00_*.png"))) == 1

    files.email.refresh_from_db()
    files.other_email.refresh_from_db()
    # Each email follows its own receipt, even though both had the same file name.
    assert files.email.attachment_path == str(renamed_receipts[0])
    assert files.other_email.attachment_path == str(renamed_other[0])


def test_command_is_safe_to_run_again(settings: object, tmp_path: Path) -> None:
    """A second run finds nothing to do."""
    settings.MEDIA_ROOT = str(tmp_path)
    _populate_media(tmp_path)
    call_command("secure_media_paths", stdout=StringIO())
    before = sorted(path.name for path in tmp_path.rglob("*") if path.is_file())

    output = StringIO()
    call_command("secure_media_paths", stdout=output)

    assert "removed: 0, files renamed: 0" in output.getvalue()
    assert sorted(path.name for path in tmp_path.rglob("*") if path.is_file()) == before


def test_command_dry_run_changes_nothing(settings: object, tmp_path: Path) -> None:
    """The dry run reports what it would do and touches neither files nor emails."""
    settings.MEDIA_ROOT = str(tmp_path)
    files = _populate_media(tmp_path)
    before = sorted(path.name for path in tmp_path.rglob("*") if path.is_file())

    output = StringIO()
    call_command("secure_media_paths", "--dry-run", stdout=output)

    assert "removed: 1, files renamed: 3" in output.getvalue()
    assert sorted(path.name for path in tmp_path.rglob("*") if path.is_file()) == before
    files.email.refresh_from_db()
    assert files.email.attachment_path == str(files.old_receipt)
