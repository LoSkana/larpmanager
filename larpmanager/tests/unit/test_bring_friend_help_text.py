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

"""Tests for the help text of the 'bring a friend' code in the registration form."""

from types import SimpleNamespace

from django.test import TestCase

from larpmanager.forms.registration import RegistrationForm


class TestBringFriendHelpText(TestCase):
    """The discount of the 'bring a friend' code is shown in the help text of the field."""

    def _help_text(self, discount: object) -> str:
        form = RegistrationForm.__new__(RegistrationForm)
        form.params = {"features": {"bring_friend": True}, "bring_friend_discount_from": discount}
        form.instance = SimpleNamespace(pk=None)
        form.fields = {}
        form.init_bring_friend()
        return str(form.fields["bring_friend"].help_text)

    def test_discount_stored_as_text(self) -> None:
        """The event config stores the discount as text: it is shown as number."""
        assert "a 10 discount" in self._help_text("10")

    def test_discount_not_configured(self) -> None:
        """Without configured discount the help text shows 0."""
        assert "a 0 discount" in self._help_text(0)
        assert "a 0 discount" in self._help_text("")
