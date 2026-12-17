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

"""Unit tests for forwarding contact submissions rejected by the form checks."""

from unittest.mock import MagicMock, patch

from django.test import RequestFactory, override_settings

from larpmanager.forms.larpmanager import LarpManagerContact
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.views.larpmanager import _forward_rejected_contact

ADMINS = [("Admin", "admin@example.com")]


@override_settings(ADMINS=ADMINS)
class TestContactRejected(BaseTestCase):
    """Rejected contact submissions are logged and still sent to the administrators."""

    def _rejected_form(self, data: dict) -> tuple:
        """Return the request and the validated (invalid) contact form for the given data."""
        request = RequestFactory().post("/contact/", data)
        form = LarpManagerContact(request.POST, request=request)
        assert not form.is_valid()
        return request, form

    @patch("larpmanager.views.larpmanager.my_send_mail")
    def test_rejected_submission_is_forwarded(self, mock_send: MagicMock) -> None:
        """Wrong verification answer still forwards the message, flagged and escaped."""
        request, form = self._rejected_form(
            {"email": "player@example.com", "content": "Hello <b>team</b>", "verification": "wrong"}
        )
        with self.assertLogs("larpmanager.views.larpmanager", level="WARNING"):
            _forward_rejected_contact(request, form)

        mock_send.assert_called_once()
        subject, body, recipient = mock_send.call_args.args
        assert subject == "LarpManager contact (rejected) - player@example.com"
        assert recipient == "admin@example.com"
        assert "verification" in body
        assert "Hello &lt;b&gt;team&lt;/b&gt;" in body

    @patch("larpmanager.views.larpmanager.my_send_mail")
    def test_empty_content_is_not_forwarded(self, mock_send: MagicMock) -> None:
        """Submissions without content are dropped."""
        request, form = self._rejected_form({"email": "player@example.com", "content": "  ", "verification": "larp"})
        _forward_rejected_contact(request, form)
        mock_send.assert_not_called()
