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

from http import HTTPStatus
from typing import TYPE_CHECKING

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from larpmanager.middleware.base import is_ajax
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Run
from larpmanager.utils.auth.permission import has_association_permission, has_event_permission
from larpmanager.utils.core.base import get_context, get_optional_context
from larpmanager.utils.core.exceptions import (
    FeatureError,
    HiddenError,
    MainPageError,
    MembershipError,
    NotFoundError,
    PaymentProofError,
    PendingApprovalError,
    RedirectError,
    ReturnNowError,
    RewokedMembershipError,
    SignupError,
    UnknowRunError,
    UserPermissionError,
    WaitingError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

# Character endpoints answering with JSON, that cannot follow a redirect
_JSON_URL_NAMES = {
    "character_list_json",
    "character_abilities_json",
    "character_inventory_json",
    "character_profile_upload",
    "character_profile_rotate",
}


class ExceptionHandlingMiddleware:
    """Handle permission / missing feature instead of raising a 404."""

    def __init__(self, get_response: Callable) -> None:
        """Initialize middleware with Django's get_response callable."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Process request through middleware chain."""
        return self.get_response(request)

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        """Process Django middleware exceptions and route to appropriate handlers.

        Args:
            request: The HTTP request object that triggered the exception
            exception: The exception instance that was raised

        Returns:
            HttpResponse object for handled exceptions, None for unhandled exceptions

        Note:
            This method handles application-specific exceptions by routing them to
            appropriate error pages or redirect responses. Unhandled exceptions
            return None to allow Django's default exception handling.

        """
        # Define exception type to handler mappings for clean separation of concerns
        handlers = [
            # Permission-related errors - show appropriate error pages
            (UserPermissionError, lambda _ex: self._render_error(request, "exception/permission.html")),
            (
                NotFoundError,
                lambda _ex: self._render_error(request, "exception/notfound.html", status=HTTPStatus.NOT_FOUND),
            ),
            (
                MembershipError,
                lambda ex: self._render_error(request, "exception/membership.html", {"assocs": ex.assocs}),
            ),
            # Run-related errors - show available runs for the current association
            (
                UnknowRunError,
                lambda _ex: self._render_error(
                    request,
                    "exception/runs.html",
                    {
                        "runs": Run.objects.filter(development=DevelopStatus.SHOW)
                        .exclude(event__visible=False)
                        .select_related("event")
                        .filter(event__association_id=request.association["id"])
                        .order_by("-end"),
                    },
                    status=HTTPStatus.NOT_FOUND,
                ),
            ),
            # Feature and access control errors - delegate to specialized handlers
            (FeatureError, lambda ex: self._handle_feature_error(request, ex)),
            # Registration and signup flow errors - redirect with informative messages
            (
                SignupError,
                lambda ex: self._redirect_with_message(
                    request,
                    _("To access this feature, you must first register!"),
                    "register",
                    [ex.slug],
                ),
            ),
            (
                WaitingError,
                lambda ex: self._redirect_with_message(
                    request,
                    _("This feature is available for non-waiting tickets!"),
                    "register",
                    [ex.slug],
                ),
            ),
            (
                PendingApprovalError,
                lambda ex: self._redirect_with_message(
                    request,
                    _("Your signup request is awaiting organizer approval!"),
                    "register",
                    [ex.slug],
                ),
            ),
            (PaymentProofError, lambda ex: self._handle_payment_proof_error(request, ex)),
            # Content visibility and access errors
            (
                HiddenError,
                lambda ex: self._redirect_with_message(
                    request,
                    _("%(name)s not visible at this time") % {"name": ex.name},
                    "gallery",
                    [ex.slug],
                ),
            ),
            # Flow control exceptions - handle redirects and early returns
            (RedirectError, lambda ex: self._handle_redirect(request, ex)),
            (ReturnNowError, lambda ex: ex.value),
            # Domain and membership management errors
            (
                MainPageError,
                lambda ex: redirect(f"https://{ex.base_domain}/{ex.path or request.path}"),
            ),
            (
                RewokedMembershipError,
                lambda _ex: self._redirect_with_message(request, _("You're not allowed to sign up!"), "home", []),
            ),
        ]

        # Iterate through handlers and process the first matching exception type
        for exc_type, handler in handlers:
            if isinstance(exception, exc_type):
                return handler(exception)

        # Return None for unhandled exceptions to use Django's default handling
        return None

    @staticmethod
    def _render_error(
        request: HttpRequest, template: str, extra: dict | None = None, status: int = HTTPStatus.OK
    ) -> HttpResponse:
        """Render an error page with the base context, so the layout matches the interface version."""
        context = get_optional_context(request)
        context.update(extra or {})
        return render(request, template, context, status=status)

    @staticmethod
    def _handle_redirect(request: HttpRequest, exception: RedirectError) -> HttpResponse:
        """Redirect to the target view, breaking out of an iframe modal when in frame mode."""
        target = reverse(exception.view, args=exception.args, kwargs=exception.kwargs)
        is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"
        if is_frame:
            # If inside an iframe modal, get out
            return render(request, "elements/dashboard/frame_redirect.html", {"redirect_url": target})
        return HttpResponseRedirect(target)

    @staticmethod
    def _redirect_with_message(
        request: HttpRequest,
        message_text: str,
        view_name: str,
        view_args: list,
        message_level: str = "success",
    ) -> HttpResponseRedirect:
        """Add a message to the request and redirect to a named view."""
        getattr(messages, message_level)(request, message_text)
        return redirect(reverse(view_name, args=view_args))

    @staticmethod
    def _handle_payment_proof_error(request: HttpRequest, exception: PaymentProofError) -> HttpResponse:
        """Deny JSON requests, otherwise redirect the player to the registration payment."""
        message_text = _("Complete your payment to finalize your registration and access your character!")
        url_name = getattr(request.resolver_match, "url_name", "") or ""
        if is_ajax(request) or url_name in _JSON_URL_NAMES:
            return JsonResponse({"res": "ko", "error": str(message_text)}, status=403)
        return ExceptionHandlingMiddleware._redirect_with_message(
            request,
            message_text,
            "accounting_registration",
            [exception.registration_uuid],
            message_level="warning",
        )

    @staticmethod
    def _handle_feature_error(request: HttpRequest, exception: FeatureError) -> HttpResponse:
        """Handle feature access errors by rendering appropriate error page.

        This function processes FeatureError exceptions by determining the appropriate
        error response based on association settings and feature permissions.

        Args:
            request: The HTTP request object containing user and association context
            exception: FeatureError exception containing feature slug and run ID information

        Returns:
            HttpResponse: Rendered feature error template with context data

        Raises:
            Http404: If association skin is managed, or if feature/run objects are not found

        """
        # Check if association skin is managed - if so, deny access completely
        context = get_context(request)
        if context["skin_managed"]:
            msg = "not allowed"
            raise Http404(msg)

        # Retrieve the feature object or raise 404 if not found
        try:
            feature = Feature.objects.get(slug=exception.feature)
        except ObjectDoesNotExist as error:
            msg = "Feature not found"
            raise Http404(msg) from error

        # Build base context with exception and feature data
        context.update({"exe": exception, "feature": feature})

        # Handle permission checking based on feature scope
        if feature.overall:
            # For organization-wide features, check association permissions
            context["permission"] = has_association_permission(request, context, "exe_features")
            context["activate_url"] = reverse(
                "activate_feature_assoc", args=[exception.feature, exception.path.strip("/")]
            )
        else:
            # For event-specific features, retrieve run and check event permissions
            try:
                run = Run.objects.get(pk=exception.run)
            except ObjectDoesNotExist as error:
                msg = "Run not found"
                raise Http404(msg) from error

            # Add run context and check event-level permissions
            context["run"] = run
            context["permission"] = has_event_permission(request, context, run.event.slug, "orga_features")
            context["activate_url"] = reverse(
                "activate_feature_event", args=[run.get_slug(), exception.feature, exception.path.strip("/")]
            )

        # Render the feature error template with assembled context
        return render(request, "exception/feature.html", context)
