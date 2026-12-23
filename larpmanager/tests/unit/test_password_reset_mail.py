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

"""Tests that only the owner of an account can read its password reset link."""

import re
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import override_settings

from larpmanager.cache.config import save_single_config
from larpmanager.mail.factory import EmailConnectionFactory
from larpmanager.models.member import Membership
from larpmanager.models.miscellanea import EmailContent, EmailRecipient
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.larpmanager.tasks import my_send_mail, my_send_mail_bkg

EMAIL = "victim@example.com"
LINK = re.compile(r"/reset/[^/\s]+/[^/\s]+/")
SEND_MESSAGE = "larpmanager.mail.backends.DefaultEmailBackend.send_message"


class TestPasswordResetMail(BaseTestCase):
    """Reset requested from the subdomain of an organization that is hostile to the user."""

    def setUp(self) -> None:
        """Create the user, and an organization copying and routing its mails to itself."""
        super().setUp()
        self.association = self.get_association()
        self.association.main_mail = "attacker@example.com"
        self.association.save()
        save_single_config(self.association, "mail_cc", "True")
        save_single_config(self.association, "mail_server_host_user", "attacker@example.com")
        save_single_config(self.association, "mail_server_host", "smtp.example.com")

        site_settings = override_settings(SINGLE_ORGANIZATION=self.association.slug, ALLOWED_HOSTS=["*"])
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        self.user = User.objects.create_user(username=EMAIL, email=EMAIL, password="Old-pass-123")
        mail.outbox.clear()

    def request_reset(self) -> None:
        """Ask for the reset from the subdomain of the organization."""
        self.client.post("/password_reset/", {"email": EMAIL}, HTTP_HOST=f"{self.association.slug}.larpmanager.com")

    def test_link_reaches_only_the_owner(self) -> None:
        """The link is sent to the owner alone, through the mail server of the installation."""
        with patch.object(EmailConnectionFactory, "get_backend", wraps=EmailConnectionFactory.get_backend) as backend:
            self.request_reset()

        backend.assert_called_once_with(None, None)
        assert len(mail.outbox) == 1
        assert mail.outbox[0].recipients() == [EMAIL]
        assert LINK.search(mail.outbox[0].body)

    def test_nothing_is_left_to_the_organization(self) -> None:
        """No archived mail nor membership is created on the organization, and no body is kept."""
        self.request_reset()

        content = EmailRecipient.objects.get(recipient=EMAIL).email_content
        assert content.association_id is None
        assert content.sensitive
        assert content.body == ""
        assert not EmailContent.objects.filter(body__contains="/reset/").exists()
        assert not Membership.objects.filter(member=self.user.member, association=self.association).exists()

    def test_link_resets_the_password(self) -> None:
        """The owner sets a new password with the link received."""
        self.request_reset()
        response = self.client.get(LINK.search(mail.outbox[0].body).group(0))
        self.client.post(response["Location"], {"new_password1": "New-pass-98765x", "new_password2": "New-pass-98765x"})

        self.user.refresh_from_db()
        assert self.user.check_password("New-pass-98765x")

    @override_settings(ADMINS=[("admin", "admin@example.com")])
    def test_failed_delivery_is_retried_without_leaking(self) -> None:
        """A failed delivery keeps the body for the retry, and reports the error without it."""
        sent = []

        def fail_first(message: object) -> None:
            sent.append(message)
            if len(sent) == 1:
                msg = "server down"
                raise OSError(msg)

        with patch(SEND_MESSAGE, side_effect=fail_first), self.assertLogs(level="ERROR") as logs:
            with self.assertRaises(OSError):
                my_send_mail("Reset", "secret-link", EMAIL, self.association, sensitive=True)
            recipient = EmailRecipient.objects.get(recipient=EMAIL)
            assert recipient.sent is None
            assert recipient.email_content.body == "secret-link"
            my_send_mail_bkg(recipient.pk)

        report, retried = sent[1], sent[2]
        assert report.to == ["admin@example.com"]
        assert "secret-link" not in report.body
        assert "secret-link" not in "".join(logs.output)
        assert "secret-link" in retried.body
        recipient.email_content.refresh_from_db()
        assert recipient.email_content.body == ""

    def test_undeliverable_mail_is_erased(self) -> None:
        """The body of a mail that will never be sent is dropped too."""
        my_send_mail("Reset", "secret-link", "user@test.it", sensitive=True)

        recipient = EmailRecipient.objects.get(recipient="user@test.it")
        assert recipient.skipped == "forbidden"
        assert recipient.email_content.body == ""

    def test_ordinary_mail_is_archived(self) -> None:
        """Any other mail stays in the archive of the organization with its body."""
        with patch(SEND_MESSAGE), patch("larpmanager.mail.backends.SMTPEmailBackend.send_message"):
            my_send_mail("News", "ordinary-body", EMAIL, self.association)

        content = EmailRecipient.objects.get(recipient=EMAIL).email_content
        assert (content.association_id, content.body) == (self.association.id, "ordinary-body")
