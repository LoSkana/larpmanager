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

import re
import uuid
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import magic
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, redirect_to_login
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.http import HttpRequest, HttpResponse, HttpResponseServerError, JsonResponse
from django.middleware.csp import get_nonce
from django.shortcuts import redirect
from django.template import loader
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from django_otp import user_has_device

from larpmanager.cache.association_text import get_association_text
from larpmanager.cache.config import save_single_config
from larpmanager.cache.sidebar import SIDEBAR_SCOPES, set_sidebar_module_open, set_sidebar_pin
from larpmanager.cache.skin import get_host_base_domain
from larpmanager.forms.member import MyAuthForm
from larpmanager.models.access import AssociationPermission, EventPermission, PermissionModule
from larpmanager.models.association import AssociationTextType
from larpmanager.utils.auth.second_factor import MAIN_ACCOUNT_SESSION_KEY, has_passed_second_factor, start_otp_challenge
from larpmanager.utils.auth.sso import (
    LOGIN_BINDING_COOKIE,
    SESSION_TOKEN_TTL,
    issue_session_token,
    login_binding_cookie_domain,
    pop_pending_next_url,
    protect_token_response,
    safe_local_url,
)
from larpmanager.utils.core.base import get_context, mark_intro_driver_seen
from larpmanager.utils.core.common import welcome_user
from larpmanager.utils.io.media import organization_path, stored_size
from larpmanager.utils.larpmanager.versions import LATEST_AVAILABLE_VERSION
from larpmanager.utils.services.miscellanea import check_centauri
from larpmanager.views.larpmanager import lm_home
from larpmanager.views.user.event import calendar

if TYPE_CHECKING:
    from django.forms import Form


class AssocVersionMixin:
    """Injects effective_version, parent template and organization text into unauthenticated views."""

    # Organization text shown at the top of the page, if the view has one
    custom_text_type: str | None = None

    def get_context_data(self, **kwargs: Any) -> dict:
        """Inject effective_version, the parent template and the organization text for unauthenticated views."""
        context = super().get_context_data(**kwargs)
        context["effective_version"] = self.request.association.get("assoc_version", LATEST_AVAILABLE_VERSION)
        # On the main site (association id 0) there is no org chrome/topbar: render
        # these forms inside the landing layout instead of the org base template.
        association_id = self.request.association["id"]
        if association_id == 0:
            context["parent_template"] = "larpmanager/landing/form_base.html"
        else:
            context["parent_template"] = "base.html"
            if self.custom_text_type:
                context["custom_text"] = get_association_text(association_id, self.custom_text_type)
        return context


class MyLoginView(AssocVersionMixin, LoginView):
    """View for MyLogin."""

    template_name = "registration/login.html"
    authentication_form = MyAuthForm
    custom_text_type = AssociationTextType.LOGIN

    def get_success_url(self) -> str:
        """Get post-login redirect, falling back to the 'next' stashed at login entry.

        The query string 'next' can be lost if the user abandons this attempt
        (e.g. to register through a different entry point) and comes back to
        log in without it. SocialLoginTargetMiddleware stashes it as a fallback.
        """
        if self.request.GET.get("next") or self.request.POST.get("next"):
            return super().get_success_url()
        next_url = pop_pending_next_url(self.request)
        if next_url and self.get_redirect_url_valid(next_url):
            return next_url
        return super().get_success_url()

    def get_redirect_url_valid(self, next_url: str) -> bool:
        """Check that a stashed 'next' url is safe to redirect to."""
        return url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        )

    def form_valid(self, authentication_form: Form) -> HttpResponse:
        """Handle valid login form submission."""
        user = authentication_form.get_user()
        if user_has_device(user):
            return start_otp_challenge(self.request, user, self.get_success_url())
        welcome_user(self.request, user)
        return super().form_valid(authentication_form)


def home(request: HttpRequest, lang: str | None = None) -> HttpResponse:
    """Handle home page routing based on association."""
    # Check if this is the default/main association (ID 0)
    if request.association["id"] == 0:
        return lm_home(request)

    # For other associations, check Centauri handling or fallback to calendar
    context = get_context(request)
    return check_centauri(request, context) or calendar(request, context, lang)


def error_500(request: HttpRequest) -> HttpResponse:
    """Render the 500 page without context processors, keeping the CSP nonce of the request."""
    template = loader.get_template("500.html")
    return HttpResponseServerError(template.render({"csp_nonce": get_nonce(request)}))


def after_login(request: HttpRequest, subdomain: str, path: str = "") -> HttpResponse:
    """Handle post-login redirect based on subdomain.

    Creates a temporary session token and redirects the authenticated user to the
    specified subdomain with the token for secure cross-subdomain authentication.

    Args:
        request: HTTP request object containing user authentication data
        subdomain: Target subdomain to redirect to (e.g., 'app', 'admin')
        path: Optional path to append to the redirect URL. Defaults to empty string.
            Overridden by a same-site 'next' query parameter, if present.

    Returns:
        HttpResponse: Redirect response to the target subdomain URL with session token,
                     or redirect to login page if user is not authenticated

    Note:
        The session token is single use and expires after SESSION_TOKEN_TTL seconds;
        it logs in directly only the browser holding its binding cookie.

    """
    # Check if user is authenticated, redirect to login if not
    user = request.user
    if not user.is_authenticated:
        return redirect_to_login(request.get_full_path(), reverse("login"))

    target = safe_local_url(request.GET.get("next")) or f"/{path}"

    # In dev/test there is a single host serving every association: switch
    # association via session instead of building a (non-resolvable) subdomain URL
    if getattr(request, "enviro", None) in ("dev", "test"):
        request.session["debug_slug"] = subdomain
        return redirect(target)

    # Single use token, bound to this browser by a cookie shared with the subdomains
    token, binding = issue_session_token(
        user.id,
        second_factor=has_passed_second_factor(request),
        main_account=request.session.get(MAIN_ACCOUNT_SESSION_KEY),
    )

    # Build redirect URL with subdomain and token, keeping any query of the target
    base_domain = get_base_domain(request)
    parts = urlsplit(target)
    query = f"{parts.query}&token={token}" if parts.query else f"token={token}"
    target = urlunsplit(("", "", parts.path, query, parts.fragment))
    response = redirect(f"{request.scheme}://{subdomain}.{base_domain}{target}")
    response.set_cookie(
        LOGIN_BINDING_COOKIE,
        binding,
        max_age=SESSION_TOKEN_TTL,
        domain=login_binding_cookie_domain(request),
        secure=request.is_secure(),
        httponly=True,
        samesite="Lax",
    )
    return protect_token_response(response)


def get_base_domain(request: HttpRequest) -> str:
    """Extract the base domain from the request host (the skin domain it belongs to, or domain.tld)."""
    return get_host_base_domain(request.get_host())


def _validate_upload_file(file: Any, file_ext: str) -> str | None:
    """Validate uploaded file size, extension, and MIME type.

    Args:
        file: Uploaded file object
        file_ext: File extension (lowercase with dot)

    Returns:
        Error message if validation fails, None if successful

    """
    # Validate file size
    if file.size > settings.MAX_UPLOAD_SIZE:
        max_size_mb = settings.MAX_UPLOAD_SIZE / (1024 * 1024)
        return f"File size exceeds maximum allowed size of {max_size_mb}MB"

    # Validate file extension
    if not file_ext or file_ext not in settings.ALLOWED_UPLOAD_EXTENSIONS:
        allowed = ", ".join(sorted(settings.ALLOWED_UPLOAD_EXTENSIONS))
        return f"File type not allowed. Allowed types: {allowed}"

    # Validate MIME type by reading file content
    file.seek(0)
    mime = magic.Magic(mime=True)
    detected_mime = mime.from_buffer(file.read(2048))
    file.seek(0)

    if detected_mime not in settings.ALLOWED_MIME_TYPES:
        return f"File content type '{detected_mime}' not allowed. File may be corrupted or disguised."

    return None


@login_required
@require_POST
def upload_media(request: HttpRequest) -> JsonResponse:
    """Handle media file uploads for TinyMCE editor.

    Security measures:
    - Requires authentication and POST method
    - CSRF protection enabled (credentials sent with requests)
    - Rate limiting per user (configurable uploads per time window)
    - Validates file extension against whitelist
    - Validates MIME type against whitelist (prevents file disguising)
    - Enforces per-file size limit
    - Enforces total storage limit per user
    - Generates unique filenames to prevent overwriting
    - Stores files in user-specific subdirectories

    Note: Superusers bypass rate limiting and total storage limits for administrative tasks.

    Args:
        request: HTTP request containing file upload data

    Returns:
        JSON response with file location or error message
        - 200: Success with {"location": "file_url"}
        - 400: Invalid request, file too large, or invalid file type
        - 429: Rate limit exceeded

    """
    if not request.FILES.get("file"):
        return JsonResponse({"error": "No file provided"}, status=400)

    user_id = request.user.id
    is_superuser = request.user.is_superuser

    # Check rate limiting (skip for superusers)
    if not is_superuser:
        cache_key = f"upload_rate:{user_id}"
        upload_count = cache.get(cache_key, 0)

        if upload_count >= settings.UPLOAD_RATE_LIMIT:
            return JsonResponse(
                {
                    "error": f"Rate limit exceeded. Maximum {settings.UPLOAD_RATE_LIMIT} uploads per {settings.UPLOAD_RATE_WINDOW} seconds."
                },
                status=429,
            )

        # Increment rate limit counter
        cache.set(cache_key, upload_count + 1, timeout=settings.UPLOAD_RATE_WINDOW)

    file = request.FILES["file"]

    # Check total storage limit for user (skip for superusers)
    if not is_superuser:
        user_dir = tinymce_upload_dir(request.association, user_id)
        if stored_size(user_dir) + file.size > settings.UPLOAD_MAX_STORAGE_PER_USER:
            max_storage_mb = settings.UPLOAD_MAX_STORAGE_PER_USER / (1024 * 1024)
            return JsonResponse(
                {"error": f"Storage limit exceeded. Maximum {max_storage_mb}MB total storage per user."},
                status=400,
            )

    # Extract file extension
    file_ext = file.name[file.name.rfind(".") :].lower() if "." in file.name else ""

    # Validate file (size, extension, MIME type)
    error = _validate_upload_file(file, file_ext)
    if error:
        return JsonResponse({"error": error}, status=400)

    # Generate timestamp and unique filename
    timestamp = timezone.now().strftime("%Y%m%d%H%M%S")
    filename = f"{timestamp}_{uuid.uuid4().hex}{file_ext}"

    # Save file to association and user-specific directory
    path = default_storage.save(f"{tinymce_upload_dir(request.association, user_id)}/{filename}", file)

    return JsonResponse({"location": default_storage.url(path)})


def tinymce_upload_dir(association: dict, user_id: int) -> str:
    """Return the storage directory of the editor uploads of a user in an organization."""
    return organization_path(
        f"tinymce_uploads/{association['id']}/{user_id}", association_slug=association.get("slug") or ""
    )


# Member-config keys are UI flags (slug-shaped); constrain to a safe charset/length
_MEMBER_CONFIG_NAME_RE = re.compile(r"[a-z0-9_-]{1,60}")
_MEMBER_CONFIG_VALUE_MAX = 200


@require_POST
@login_required
def set_member_config(request: HttpRequest) -> JsonResponse:
    """Update member configuration settings via AJAX.

    This function handles AJAX requests to update member-specific configuration
    settings. It validates the request, processes boolean values, and saves the
    configuration using the save_single_config utility.

    Args:
        request (HttpRequest): HTTP request containing 'name' and 'value' parameters
            in POST data. Expected to have authenticated user.

    Returns:
        JsonResponse: JSON response with 'res' status and optional 'msg' field.
            Returns 'ko' status with error message on validation failure or
            processing error.

    Note:
        - Requires authenticated user
        - Converts string 'true'/'false' to boolean values
        - All parameter values are converted to lowercase for consistency

    """
    # Extract and validate configuration name parameter
    config_name = request.POST.get("name", "").lower()
    if not config_name or not _MEMBER_CONFIG_NAME_RE.fullmatch(config_name):
        return JsonResponse({"res": "ko", "msg": "invalid name"})

    # Extract and validate configuration value parameter
    value = request.POST.get("value", "").lower()
    if not value or len(value) > _MEMBER_CONFIG_VALUE_MAX:
        return JsonResponse({"res": "ko", "msg": "invalid value"})

    # Convert string boolean values to actual boolean types
    if value == "true":
        value = True
    elif value == "false":
        value = False

    # Save the configuration and return success response
    save_single_config(request.user.member, config_name, value)
    return JsonResponse({"res": "ok"})


@require_POST
@login_required
def sidebar_pin(request: HttpRequest) -> JsonResponse:
    """Pin (``pin=1``) or unpin (``pin=0``) a manage page in the sidebar of the member."""
    scope = request.POST.get("scope", "")
    slug = request.POST.get("slug", "")
    association_id = request.association["id"]
    if scope not in SIDEBAR_SCOPES or not association_id:
        return JsonResponse({"res": "ko", "msg": "invalid scope"})

    permission_model = EventPermission if scope == "event" else AssociationPermission
    if not permission_model.objects.filter(slug=slug).exists():
        return JsonResponse({"res": "ko", "msg": "invalid slug"})

    if not set_sidebar_pin(request.user.member, association_id, scope, slug, pinned=request.POST.get("pin") == "1"):
        return JsonResponse({"res": "ko", "msg": _("You have reached the maximum number of pinned pages")})
    return JsonResponse({"res": "ok"})


@require_POST
@login_required
def intro_driver_seen(request: HttpRequest) -> JsonResponse:
    """Record that the dashboard tour was shown to a member with a management role."""
    context = get_context(request)
    if not context.get("association_role") and not context.get("event_role"):
        return JsonResponse({"res": "ko", "msg": "not allowed"}, status=403)

    mark_intro_driver_seen(context["member"], context["association_id"], request.POST.get("tour", ""))
    return JsonResponse({"res": "ok"})


@require_POST
@login_required
def sidebar_module(request: HttpRequest) -> JsonResponse:
    """Store a sidebar module as open (``open=1``) or closed (``open=0``) for the member."""
    scope = request.POST.get("scope", "")
    module_slug = request.POST.get("module", "")
    association_id = request.association["id"]
    if scope not in SIDEBAR_SCOPES or not association_id:
        return JsonResponse({"res": "ko", "msg": "invalid scope"})

    if not PermissionModule.objects.filter(slug=module_slug).exists():
        return JsonResponse({"res": "ko", "msg": "invalid module"})

    set_sidebar_module_open(
        request.user.member, association_id, scope, module_slug, is_open=request.POST.get("open") == "1"
    )
    return JsonResponse({"res": "ok"})
