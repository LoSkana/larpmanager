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

"""Unit tests for the CSP violation report endpoint and the weekly digest."""

import json
import re
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from larpmanager.forms.utils import CSRFTinyMCE
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.larpmanager.csp import browser_family, pop_csp_reports, record_csp_report, send_csp_digest

CHROME_ANDROID = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
INSTAGRAM_IOS = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Mobile/15E148 Instagram 340.0.0.22.109"
)


def build_report(**fields):
    """Return a legacy report-uri payload with sensible defaults."""
    report = {
        "document-uri": "https://test.larpmanager.com/event/?token=secret",
        "effective-directive": "script-src-elem",
        "blocked-uri": "inline",
        "source-file": "https://test.larpmanager.com/event/",
        "line-number": 42,
    }
    report.update(fields)
    return {"csp-report": report}


class TestCspAggregation(BaseTestCase):
    """Tests that reports are grouped by violation and cleared by the digest."""

    def setUp(self):
        """Start from an empty cache."""
        cache.clear()

    def test_same_violation_is_counted_once(self):
        """Repeated reports of the same violation share a single counter."""
        for _unused in range(3):
            assert record_csp_report(build_report())
        record_csp_report(build_report(**{"line-number": 7}))

        violations = pop_csp_reports()

        assert [violation["count"] for violation in violations] == [3, 1]
        assert pop_csp_reports() == []

    def test_querystring_is_stripped(self):
        """Tokens in the page URL never reach the digest."""
        record_csp_report(build_report())

        assert pop_csp_reports()[0]["document"] == "https://test.larpmanager.com/event/"

    def test_extension_and_malformed_reports_are_discarded(self):
        """Browser extension noise and payloads without a report are ignored."""
        assert not record_csp_report(build_report(**{"blocked-uri": "chrome-extension://abc/inject.js"}))
        assert not record_csp_report({"other": {}})
        assert not record_csp_report([])
        assert not record_csp_report(build_report(**{"source-file": "sandbox eval code"}))
        assert not record_csp_report(build_report(**{"blocked-uri": "https://connect.facebook.net/en_US/pcm.js"}))
        assert not record_csp_report(
            build_report(**{"blocked-uri": "https://connect.facebook.net/en_US/iab.autofill.enhanced.js"})
        )
        assert not record_csp_report(
            build_report(**{"document-uri": "https://test.larpmanager.com/robots.txt", "source-file": ""})
        )
        assert not record_csp_report(
            build_report(
                **{
                    "document-uri": "https://test.larpmanager.com/robots.txt",
                    "source-file": "https://test.larpmanager.com/robots.txt",
                    "line-number": 1,
                }
            )
        )
        assert not record_csp_report(
            build_report(**{"effective-directive": "font-src", "blocked-uri": "https://cdn.scite.ai/assets/a.woff2"})
        )
        assert not record_csp_report(build_report(**{"effective-directive": "frame-ancestors"}))
        assert not record_csp_report(build_report(**{"source-file": "about", "document-uri": "about"}))
        assert not record_csp_report(build_report(**{"source-file": "user-script", "line-number": 1}))
        assert not record_csp_report(
            build_report(**{"blocked-uri": "https://connect.facebook.net/en_US/promo.v2.js", "source-file": "iabjs"})
        )
        assert not record_csp_report(
            build_report(**{"script-sample": "(function(){function c(){var b=a.content", "line-number": 74})
        )
        assert not record_csp_report(
            build_report(
                **{"effective-directive": "connect-src", "blocked-uri": "https://www.google.com/rmkt/collect/1/"}
            )
        )

        assert pop_csp_reports() == []

    def test_sourceless_injected_code_is_discarded(self):
        """Inline code and eval without a source file, and frames without a URL, are not page code."""
        assert not record_csp_report(build_report(**{"source-file": "", "line-number": 5}))
        assert not record_csp_report(build_report(**{"blocked-uri": "eval", "source-file": "", "line-number": 4}))
        assert not record_csp_report(build_report(**{"effective-directive": "frame-src", "blocked-uri": ""}))
        assert not record_csp_report(
            build_report(**{"effective-directive": "script-src", "blocked-uri": "", "source-file": ""})
        )

        # Page code and blocked external resources are still reported
        assert record_csp_report(build_report(**{"blocked-uri": "eval"}))
        assert record_csp_report(build_report(**{"blocked-uri": "https://evil.example/x.js", "source-file": ""}))
        assert record_csp_report(
            build_report(**{"effective-directive": "frame-src", "blocked-uri": "https://x.example/"})
        )

        assert len(pop_csp_reports()) == 3

    def test_digest_escapes_report_content(self):
        """Report fields are attacker controlled, so they are escaped in the email."""
        record_csp_report(build_report(**{"blocked-uri": "<script>alert(1)</script>"}))

        with patch("larpmanager.utils.larpmanager.csp.notify_admins") as notify:
            send_csp_digest()

        body = notify.call_args.args[1]
        assert "<script>" not in body
        assert "&lt;script&gt;" in body

    def test_samples_and_browsers_are_kept(self):
        """Script samples and browser families are collected per violation, without duplicates."""
        record_csp_report(build_report(**{"script-sample": "window.a = 1;"}), CHROME_ANDROID)
        record_csp_report(build_report(**{"script-sample": "window.a = 1;"}), CHROME_ANDROID)
        record_csp_report(build_report(**{"script-sample": "injected()"}), INSTAGRAM_IOS)

        violation = pop_csp_reports()[0]

        assert violation["count"] == 3
        assert violation["samples"] == ["window.a = 1;", "injected()"]
        assert violation["browsers"] == ["Chrome 131 Android", "Instagram app iOS"]

    def test_browser_family(self):
        """User agents are reduced to browser, major version and system."""
        assert browser_family(CHROME_ANDROID) == "Chrome 131 Android"
        assert browser_family(INSTAGRAM_IOS) == "Instagram app iOS"
        assert browser_family("") == ""
        assert browser_family("curl/8.0") == "Other"

    def test_digest_lists_samples_escaped(self):
        """Samples and browsers appear in the digest, escaped."""
        record_csp_report(build_report(**{"script-sample": "<b>x</b>"}), CHROME_ANDROID)

        with patch("larpmanager.utils.larpmanager.csp.notify_admins") as notify:
            send_csp_digest()

        body = notify.call_args.args[1]
        assert "Chrome 131 Android" in body
        assert "&lt;b&gt;x&lt;/b&gt;" in body

    def test_digest_skipped_without_reports(self):
        """No email is sent when nothing was reported."""
        with patch("larpmanager.utils.larpmanager.csp.notify_admins") as notify:
            send_csp_digest()

        notify.assert_not_called()


class TestCspReportEndpoint(BaseTestCase):
    """Tests the public endpoint receiving browser reports."""

    def setUp(self):
        """Start from an empty cache, with CSRF enforced as for a real browser."""
        cache.clear()
        self.client = Client(enforce_csrf_checks=True)

    def test_report_is_recorded(self):
        """A valid report is accepted without a CSRF token."""
        response = self.client.post(
            reverse("csp_report"),
            json.dumps(build_report()),
            content_type="application/csp-report",
            headers={"user-agent": CHROME_ANDROID},
        )

        assert response.status_code == HTTPStatus.NO_CONTENT
        violation = pop_csp_reports()[0]
        assert violation["count"] == 1
        assert violation["browsers"] == ["Chrome 131 Android"]

    def test_invalid_body_is_rejected(self):
        """A body that is not JSON is refused."""
        response = self.client.post(reverse("csp_report"), "not json", content_type="application/csp-report")

        assert response.status_code == HTTPStatus.BAD_REQUEST

    def test_get_not_allowed(self):
        """Only POST is accepted."""
        assert self.client.get(reverse("csp_report")).status_code == HTTPStatus.METHOD_NOT_ALLOWED


class TestCspNonce(BaseTestCase):
    """Tests that inline scripts carry the nonce announced in the policy header."""

    def test_page_nonce_matches_header(self):
        """Every inline script of a rendered page uses the nonce of the report-only policy."""
        response = Client().get("/accounts/login/")

        assert response.status_code == HTTPStatus.OK
        header_nonces = re.findall(r"'nonce-([^']+)'", response.headers["Content-Security-Policy-Report-Only"])
        page_nonces = set(re.findall(r'<script nonce="([^"]+)"', response.content.decode()))
        assert len(header_nonces) == 1
        assert page_nonces == {header_nonces[0]}

    def test_server_error_page_nonce_matches_header(self):
        """The 500 page rendered by the root urlconf handler uses the nonce of the report-only policy."""
        client = Client(raise_request_exception=False)
        with (
            patch("larpmanager.views.base.lm_home", side_effect=RuntimeError("boom")),
            patch("larpmanager.views.base.calendar", side_effect=RuntimeError("boom")),
        ):
            response = client.get("/")

        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        header_nonces = re.findall(r"'nonce-([^']+)'", response.headers["Content-Security-Policy-Report-Only"])
        page_nonces = set(re.findall(r'<script nonce="([^"]*)"', response.content.decode()))
        assert len(header_nonces) == 1
        assert page_nonces == {header_nonces[0]}


class TestTinymceWithoutEval(BaseTestCase):
    """The TinyMCE upload handler must work under a policy without unsafe-eval."""

    def test_upload_handler_is_resolved_by_name_before_init(self) -> None:
        """The handler is a global name, whose script loads before init_tinymce.js."""
        widget = CSRFTinyMCE()

        handler = widget.get_mce_config({"id": "id_text"})["images_upload_handler"]
        media = str(widget.media)

        assert "(" not in handler
        assert media.index("tinymce-upload.js") < media.index("init_tinymce.js")

    def test_upload_handler_name_is_defined_by_script(self) -> None:
        """The configured name is the global assigned by tinymce-upload.js."""
        handler = CSRFTinyMCE().get_mce_config({"id": "id_text"})["images_upload_handler"]
        script = Path(finders.find("larpmanager/assets/js/tinymce-upload.js")).read_text()

        assert f"window.{handler} = " in script
