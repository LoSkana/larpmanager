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

"""Forms of the social logins."""

from __future__ import annotations

from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.forms import SignupForm

from larpmanager.utils.services.easyverein.login import EASYVEREIN_PROVIDER, is_signup_email_available


class SocialSignupForm(SignupForm):
    """Signup form shown when a social login cannot create the account on its own."""

    def validate_unique_email(self, value: str) -> str:
        """Refuse, for EasyVerein, the emails that cannot be used by a new account."""
        if self.sociallogin.account.provider != EASYVEREIN_PROVIDER:
            return super().validate_unique_email(value)
        if not is_signup_email_available(value):
            error_code = "email_taken"
            raise get_adapter().validation_error(error_code, self.sociallogin.provider.name)
        self.account_already_exists = False
        return value
