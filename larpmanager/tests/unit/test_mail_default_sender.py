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

"""Tests for the sender of the mails of organizations without their own mail server."""

from django.test import override_settings

from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.larpmanager.tasks import MailHeaders, _prepare_email_metadata


class TestMailDefaultSender(BaseTestCase):
    """The installation sender replaces the larpmanager.com ones, replies going to the organization."""

    def setUp(self) -> None:
        """Give the test organization a main mail."""
        super().setUp()
        self.association = self.get_association()
        self.association.main_mail = "orga@example.com"
        self.association.save()

    def test_subdomain_sender_by_default(self) -> None:
        """Without an installation sender, the organization sends from its larpmanager.com subdomain."""
        metadata = _prepare_email_metadata(self.association.id, None)
        assert metadata["sender_email"] == f"{self.association.slug}@larpmanager.com"
        assert "Reply-To" not in metadata["headers"]

    @override_settings(MAIL_DEFAULT_SENDER="events@example.org", MAIL_DEFAULT_SENDER_NAME="Events")
    def test_installation_sender(self) -> None:
        """With an installation sender, the organization sends from it, replies going to its main mail."""
        metadata = _prepare_email_metadata(self.association.id, None)
        assert (metadata["sender_email"], metadata["sender_name"]) == ("events@example.org", self.association.name)
        assert metadata["headers"]["Reply-To"] == "orga@example.com"
        metadata = _prepare_email_metadata(None, None)
        assert (metadata["sender_email"], metadata["sender_name"]) == ("events@example.org", "Events")

        # An explicit reply-to is kept
        metadata = _prepare_email_metadata(self.association.id, None, MailHeaders(reply_to="staff@example.com"))
        assert metadata["headers"]["Reply-To"] == "staff@example.com"
