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
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from allauth.account.views import email as allauth_email, password_set
from axes.utils import reset as axes_reset
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login
from django.contrib.auth.models import User
from django.contrib.auth.views import PasswordResetConfirmView, PasswordResetView
from django.db import IntegrityError
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.translation import gettext_lazy as _
from django_otp import user_has_device
from django_registration import signals
from django_registration.backends.one_step.views import RegistrationView

from larpmanager.models.association import AssociationTextType
from larpmanager.models.member import Member, Membership, MembershipStatus
from larpmanager.utils.auth.sso import (
    pop_password_reset_next_url,
    pop_pending_next_url,
    safe_local_url,
    stash_password_reset_next_url,
)
from larpmanager.views.base import AssocVersionMixin

if TYPE_CHECKING:
    from django.forms import Form
    from django.http import HttpRequest, HttpResponse


class MyRegistrationView(AssocVersionMixin, RegistrationView):
    """View for MyRegistration."""

    custom_text_type = AssociationTextType.ACCOUNT_SIGNUP

    def form_valid(self, form: Form) -> HttpResponse:
        """Handle valid form submission with IntegrityError protection.

        Catches IntegrityError exceptions that may occur during user creation
        (e.g., from race conditions) and re-renders the form with a user-friendly
        error message instead of returning a 500 error.

        Args:
            form: Validated registration form

        Returns:
            HttpResponse: Redirect to success URL on successful registration,
                or re-rendered form on IntegrityError

        """
        try:
            # Call parent's form_valid which will call self.register()
            return super().form_valid(form)
        except IntegrityError as e:
            # Catch database integrity errors (e.g., race condition on duplicate username)
            if "auth_user_username_key" in str(e) or "username" in str(e).lower():
                form.add_error(
                    "email",
                    _("A user with this email address already exists. Please use a different email or try logging in."),
                )
            else:
                # Re-raise if it's a different type of integrity error
                raise
            # Re-render the form with the error
            return self.form_invalid(form)

    def register(self, form: Form) -> User:
        """Register a new user and set up membership if needed.

        Creates a new user account from the provided form data, authenticates
        and logs in the user, sends registration signals, and sets up membership
        status for non-default associations.

        Args:
            form: Registration form with validated user data containing username,
                password, and other required registration fields.

        Returns:
            User: The newly created and authenticated user instance.

        Raises:
            AuthenticationError: If user authentication fails after creation.

        """
        # Create new user from validated form data
        new_user = form.save()

        # Authenticate the newly created user with provided credentials
        new_user = authenticate(
            self.request,
            **{
                User.USERNAME_FIELD: new_user.get_username(),
                "password": form.cleaned_data["password1"],
            },
        )

        # Log in the authenticated user and send registration signal
        login(self.request, new_user)
        signals.user_registered.send(sender=self.__class__, user=new_user, request=self.request)
        messages.success(self.request, _("Registration completed successfully!"))

        # Set membership status to JOINED for non-default associations
        if self.request.association["id"] > 1:
            Membership.objects.update_or_create(
                member=self.request.user.member,
                association_id=self.request.association["id"],
                defaults={"status": MembershipStatus.JOINED},
            )

        return new_user

    def get_success_url(self, user: Member | None = None) -> str:  # noqa: ARG002
        """Get URL to redirect to after successful registration.

        Falls back to the 'next' stashed at signup entry (see
        SocialLoginTargetMiddleware) when the live query/POST param is lost,
        e.g. the user reloads the signup page after a form error.
        """
        # Check for 'next' parameter in POST data first, then GET data
        next_url = self.request.POST.get("next") or self.request.GET.get("next") or pop_pending_next_url(self.request)

        # Validate the next_url for security to prevent open redirect attacks
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={self.request.get_host()}):
            return next_url

        # Fall back to success_url attribute or default home page
        return self.success_url or reverse("home")

    def get_form_kwargs(self) -> Any:
        """Get keyword arguments for form initialization."""
        form_kwargs = super().get_form_kwargs()
        form_kwargs["request"] = self.request
        return form_kwargs


class MyPasswordResetView(AssocVersionMixin, PasswordResetView):
    """View for MyPasswordReset."""

    email_template_name = "registration/password_reset_email_next.html"

    def form_valid(self, form: Form) -> HttpResponse:
        """Send the reset email, its link carrying the page to return to once the password is set."""
        next_url = safe_local_url(self.request.POST.get("next") or self.request.GET.get("next"))
        next_query = "?" + urlencode({"next": next_url}) if next_url else ""
        self.extra_email_context = {**(self.extra_email_context or {}), "next_query": next_query}
        return super().form_valid(form)


class MyPasswordResetConfirmView(AssocVersionMixin, PasswordResetConfirmView):
    """View for MyPasswordResetConfirm."""

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Remember the 'next' of the emailed link, lost when redirecting to the set-password page."""
        next_url = safe_local_url(request.GET.get("next"))
        if next_url:
            stash_password_reset_next_url(request, next_url)
        return super().dispatch(request, *args, **kwargs)

    def get_success_url(self) -> str:
        """Go to the reset complete page, carrying the page the reset started from."""
        success_url = super().get_success_url()
        next_url = pop_password_reset_next_url(self.request, settings.PASSWORD_RESET_TIMEOUT)
        if next_url:
            success_url += "?" + urlencode({"next": next_url})
        return success_url

    def form_valid(self, form: Form) -> HttpResponse:
        """Handle valid password reset form submission.

        Processes a valid password reset confirmation form by calling the parent
        implementation and clearing the axes lockout/failed-attempt record for the
        user.

        Args:
            form: Valid password reset confirmation form containing the user
                and new password information.

        Returns:
            HttpResponse: Response after processing form, typically a redirect
            to the login page or success page.

        """
        # Call parent form_valid to handle the actual password reset
        response = super().form_valid(form)

        # Clear axes lockout/failed-attempt records now that the password is known-good again
        axes_reset(username=form.user.get_username())

        return response


def set_first_password(request: HttpRequest) -> HttpResponse:
    """Set the password of a user without one, unless they have an OTP device.

    Otherwise an open session would be enough to add a login method to a protected account.
    """
    if user_has_device(request.user):
        messages.error(request, _("Remove your authenticator device before setting a password"))
        return redirect("security")
    return password_set(request)


def manage_email_addresses(request: HttpRequest) -> HttpResponse:
    """Manage the email addresses of the user, unless they have an OTP device.

    A new address could be used to log in through a social account without giving the OTP code.
    """
    if user_has_device(request.user):
        messages.error(request, _("Remove your authenticator device before changing your email addresses"))
        return redirect("security")
    return allauth_email(request)
