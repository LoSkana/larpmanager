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

import contextlib
import json
import logging
import random
import re
import unicodedata
from datetime import date, timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from django.conf import settings as conf_settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db import transaction
from django.db.models import Avg, Count, Min, Sum
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.html import escape, strip_tags
from django.utils.text import Truncator
from django.utils.translation import gettext_lazy as _, override
from django.views.decorators.cache import cache_page
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit

from larpmanager.cache.association_text import get_association_text
from larpmanager.cache.basic import get_run_association_id
from larpmanager.cache.config import save_single_config
from larpmanager.cache.feature import get_association_features, get_event_features
from larpmanager.cache.larpmanager import (
    get_blog_content_with_images,
    get_cache_lm_collaborators,
    get_cache_lm_home,
    get_larpmanager_texts,
)
from larpmanager.forms.association import FirstAssociationForm
from larpmanager.forms.larpmanager import LarpManagerCheck, LarpManagerContact, LarpManagerTicketForm
from larpmanager.forms.miscellanea import LmSendMailForm
from larpmanager.forms.utils import RedirectForm
from larpmanager.mail.base import join_email
from larpmanager.mail.digest import send_daily_organizer_summaries
from larpmanager.mail.remind import remember_membership, remember_membership_fee, remember_pay, remember_profile
from larpmanager.mail.sns import handle_sns_payload, verify_sns_signature
from larpmanager.mail.suppression import suppress_email
from larpmanager.models.access import AssociationRole, EventRole
from larpmanager.models.association import Association, AssociationPlan, AssociationTextType
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Event, Run
from larpmanager.models.larpmanager import (
    LarpManagerBlog,
    LarpManagerChatLog,
    LarpManagerDemoHint,
    LarpManagerDemoHintDismissal,
    LarpManagerDemoType,
    LarpManagerDiscover,
    LarpManagerGuide,
    LarpManagerNewsletter,
    LarpManagerProfiler,
    LarpManagerTutorial,
    NewsletterStatus,
)
from larpmanager.models.member import Member, Membership, MembershipStatus, get_user_membership
from larpmanager.models.miscellanea import EmailSuppression, SuppressionReason
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.models.utils import my_uuid_short, safe_image_url
from larpmanager.utils.auth.admin import check_lm_admin
from larpmanager.utils.auth.permission import has_association_permission, has_event_permission
from larpmanager.utils.auth.sso import safe_local_url
from larpmanager.utils.core.base import get_context, get_event_context
from larpmanager.utils.core.client_ip import get_client_ip
from larpmanager.utils.core.common import ensure_timezone_aware, get_coming_runs
from larpmanager.utils.core.exceptions import UserPermissionError
from larpmanager.utils.core.headers import get_url
from larpmanager.utils.core.self_hosted import is_self_hosted, self_hosted_privacy, self_hosted_site
from larpmanager.utils.larpmanager.chat import (
    CHAT_MAX_QUESTION_LENGTH,
    build_chat_context,
    clean_history,
    count_chat_answer,
    get_chat_answer,
    get_chat_quota_key,
    is_chat_configured,
    is_chat_quota_reached,
)
from larpmanager.utils.larpmanager.csp import record_csp_report
from larpmanager.utils.larpmanager.event_report import (
    EVENT_REPORT_TOKEN_HEADER,
    MAX_EVENT_REPORT_SIZE,
    is_event_report_receiver,
    save_run_report,
)
from larpmanager.utils.larpmanager.tasks import (
    delete_association_task,
    delete_run_task,
    my_send_mail,
    release_suppressed_emails,
    send_mail_exec,
)
from larpmanager.utils.services.association import _reset_all_association
from larpmanager.utils.services.demo import clone_association, schedule_demo_cleanup
from larpmanager.utils.users.accessibility import accessibility_from_post, save_accessibility
from larpmanager.views.user.event import build_registration_list, get_member_registrations
from larpmanager.views.user.member import get_user_backend

if TYPE_CHECKING:
    from uuid import UUID

logger = logging.getLogger(__name__)

# Refuse oversized SNS bodies before parsing them
MAX_SNS_PAYLOAD_SIZE = 256 * 1024

# Refuse oversized CSP violation reports before parsing them
MAX_CSP_REPORT_SIZE = 16 * 1024

# Suppressed addresses shown per page in the admin listing
SUPPRESSIONS_PER_PAGE = 100

# Window in which re-submitting the same demo type reuses the demo already created
DEMO_SESSION_REUSE_SECONDS = 300

# Length of the meta description shown in search results
SEO_DESCRIPTION_LENGTH = 155

# Seconds within which a repeated submit of the organization form leads to the organization already created
JOIN_TOKEN_TIMEOUT_SECONDS = 300


def lm_home(request: HttpRequest) -> Any:
    """Display the LarpManager home page with promoters and reviews.

    Args:
        request: Django HTTP request object

    Returns:
        HttpResponse: Rendered home page template with context data

    """
    template_context = get_lm_contact(request)
    template_context["index"] = True

    if is_self_hosted():
        return self_hosted_home(template_context, request)

    if template_context["base_domain"] == "ludomanager.it":
        return ludomanager(template_context, request)

    template_context.update(get_cache_lm_home())
    # random.shuffle(template_context["promoters"]) # noqa: ERA001
    random.shuffle(template_context["reviews"])
    random.shuffle(template_context["partners"])

    return render(request, "larpmanager/landing/home.html", template_context)


def self_hosted_home(template_context: dict, request: HttpRequest) -> HttpResponse:
    """Render the main page of a self-hosted installation: the directory of its organizations."""
    associations = Association.objects.filter(demo_type__isnull=True).order_by("name")
    template_context["associations"] = [
        {"name": association.name, "url": get_url("", association), "logo": association.profile}
        for association in associations
    ]
    template_context["coming_events"] = _self_hosted_coming_events()
    return render(request, "larpmanager/landing/self_hosted_home.html", template_context)


def _self_hosted_coming_events() -> list[dict]:
    """Return the coming runs of every organization, in date order, each linking to its event page."""
    runs = (
        get_coming_runs(None)
        .filter(event__association__demo_type__isnull=True)
        .select_related("event__association__skin")
        .order_by("start", "end")
    )
    return [
        {
            "name": run.event.name,
            "tagline": run.event.tagline,
            "association": run.event.association.name,
            "dates": run.pretty_dates(),
            "image": _event_tile_image(run.event),
            "url": get_url(f"{run.get_slug()}/", run.event.association),
        }
        for run in runs
    ]


def _event_tile_image(event: Event) -> str | None:
    """Return the URL of the image shown on the tile of an event: its carousel image, otherwise its cover."""
    if event.carousel_img:
        # The thumbnail is generated on first access, a missing original falls back to the cover
        with contextlib.suppress(OSError, ValueError):
            # noinspection PyUnresolvedReferences
            return event.carousel_thumb.url
    return event.get_cover_thumb_url()


def ludomanager(template_context: Any, http_request: Any) -> Any:
    """Render the LudoManager skin version of the home page."""
    template_context["association_skin"] = "LudoManager"
    template_context["platform"] = "LudoManager"
    return render(http_request, "larpmanager/landing/skin/ludomanager.html", template_context)


def contact(request: HttpRequest) -> Any:
    """Handle contact form submissions and display contact page.

    Processes contact form data and sends emails to administrators. Submissions
    rejected by the form checks are logged and forwarded too, flagged as rejected.

    Args:
        request: Django HTTP request object

    Returns:
        HttpResponse: Rendered contact template with form or success state

    """
    context = {}
    done = False
    if request.POST:
        form = LarpManagerContact(request.POST, request=request)
        if form.is_valid():
            ct = form.cleaned_data["email"]
            logger.info("Contact submission from %s: %s", ct, form.cleaned_data["content"])
            for _name, email in conf_settings.ADMINS:
                subj = "LarpManager contact - " + ct
                body = form.cleaned_data["content"]
                my_send_mail(subj, body, email)
                done = True
        else:
            _forward_rejected_contact(request, form)
    else:
        form = LarpManagerContact(request=request)

    if not done:
        context["form"] = form

    set_seo_texts(context, "contact")
    return render(request, "larpmanager/landing/contact.html", context)


def _forward_rejected_contact(request: HttpRequest, form: LarpManagerContact) -> None:
    """Log a contact submission rejected by the form checks and forward it to the administrators."""
    sender = " ".join(str(request.POST.get("email", "")).split())[:200]
    content = str(request.POST.get("content", ""))[:3000]
    if not content.strip():
        return

    errors = {field: [str(error) for error in field_errors] for field, field_errors in form.errors.items()}
    logger.warning("Contact submission rejected from %s (%s): %s", sender, errors, content)

    errors_html = "".join(f"<li>{escape(field)}: {escape(' '.join(msgs))}</li>" for field, msgs in errors.items())
    body = f"<p>Rejected by form checks:</p><ul>{errors_html}</ul><hr />{escape(content)}"
    for _name, email in conf_settings.ADMINS:
        my_send_mail("LarpManager contact (rejected) - " + sender, body, email)


def go_redirect(
    request: HttpRequest, slug: Any, path: Any, base_domain: Any = "larpmanager.com", hint_slug: str = ""
) -> Any:
    """Redirect user to association-specific subdomain or main domain."""
    if request.enviro in ["dev", "test"]:
        return redirect(request.build_absolute_uri("/"))

    new_path = f"https://{slug}.{base_domain}/" if slug else f"https://{base_domain}/"

    if path:
        new_path += path

    if hint_slug:
        new_path += ("&" if "?" in new_path else "?") + f"hint_slug={hint_slug}"

    return redirect(new_path)


def choose_association(request: HttpRequest, redirect_path: Any, association_slugs: Any, hint_slug: str = "") -> Any:
    """Handle association selection when multiple associations are available.

    Args:
        request: Django HTTP request object
        redirect_path: URL path to redirect to after selection
        association_slugs: List of association slugs to choose from
        hint_slug: Optional activation checklist slug to forward as URL parameter

    Returns:
        HttpResponse: Redirect to selected association or selection form

    """
    if len(association_slugs) == 0:
        return render(request, "larpmanager/landing/na_assoc.html")
    if len(association_slugs) == 1:
        return go_redirect(request, association_slugs[0], redirect_path, hint_slug=hint_slug)
    # show page to choose them
    if request.POST:
        form = RedirectForm(request.POST, slugs=association_slugs)
        if form.is_valid():
            selected_index = int(form.cleaned_data["slug"])
            if selected_index < len(association_slugs):
                return go_redirect(request, association_slugs[selected_index], redirect_path, hint_slug=hint_slug)
    else:
        form = RedirectForm(slugs=association_slugs)
    return render(
        request,
        "larpmanager/landing/redirect.html",
        {"form": form, "name": "association"},
    )


def go_redirect_run(request: HttpRequest, run: Any, path: Any, hint_slug: str = "") -> Any:
    """Redirect to a specific run's URL on its association's domain."""
    if request.enviro in ["dev", "test"]:
        return redirect(request.build_absolute_uri("/"))
    full_url = f"https://{run.event.association.slug}.{run.event.association.skin.domain}/{run.get_slug()}/{path}"
    if hint_slug:
        full_url += ("&" if "?" in full_url else "?") + f"hint_slug={hint_slug}"
    return redirect(full_url)


def choose_run(request: HttpRequest, redirect_path: Any, event_ids: Any, hint_slug: str = "") -> Any:
    """Handle run selection when multiple runs are available.

    Args:
        request: Django HTTP request object
        redirect_path: URL path to redirect to after selection
        event_ids: List of event IDs to get runs from
        hint_slug: Optional activation checklist slug to forward as URL parameter

    Returns:
        HttpResponse: Redirect to selected run or selection form

    """
    available_runs = []
    run_display_names = []

    for run in Run.objects.filter(event_id__in=event_ids, end__gte=timezone.now()).select_related("event__association"):
        available_runs.append(run)
        run_display_names.append(f"{run.search} - {run.event.association.slug}")

    if len(run_display_names) == 0:
        return render(request, "larpmanager/landing/na_event.html")
    if len(run_display_names) == 1:
        return go_redirect_run(request, available_runs[0], redirect_path, hint_slug=hint_slug)

    # show page to choose them
    if request.POST:
        form = RedirectForm(request.POST, slugs=run_display_names)
        if form.is_valid():
            selected_index = int(form.cleaned_data["slug"])
            if selected_index < len(run_display_names):
                return go_redirect_run(request, available_runs[selected_index], redirect_path, hint_slug=hint_slug)
    else:
        form = RedirectForm(slugs=run_display_names)
    return render(
        request,
        "larpmanager/landing/redirect.html",
        {"form": form, "name": "event"},
    )


@login_required
def redr(request: HttpRequest, path: Any) -> Any:
    """Handle redirects based on user roles and permissions.

    Redirects users to appropriate associations or events based on their
    assigned roles and the requested path.

    Args:
        request: Django HTTP request object (must be authenticated)
        path: URL path to redirect to

    Returns:
        HttpResponse: Redirect to appropriate association or event selection

    """
    hint_slug = request.GET.get("hint_slug", "")

    if not path.startswith("event/"):
        association_slugs = set()
        for association_role in AssociationRole.objects.filter(members=request.user.member).select_related(
            "association",
        ):
            association_slugs.add(association_role.association.slug)
        # get all events where they have association role
        return choose_association(request, path, list(association_slugs), hint_slug=hint_slug)

    path = path.replace("event/", "")
    event_ids = set()
    for event_role in EventRole.objects.filter(members=request.user.member):
        event_ids.add(event_role.event_id)

    # get all events where they have event role
    return choose_run(request, path, list(event_ids), hint_slug=hint_slug)


def _feature_activation_next(path: str | None) -> str | None:
    """Return the local URL to land on after activating a feature, or None if missing or off-site."""
    path = (path or "").strip("/")
    if not path:
        return None
    return safe_local_url(f"/{path}/")


def _render_feature_activation(request: HttpRequest, context: dict, feature: Feature) -> HttpResponse:
    """Render the confirmation page that activates the feature by posting to the current URL."""
    context.update({"feature": feature, "permission": True, "activate_url": request.path})
    return render(request, "exception/feature.html", context)


def activate_feature_association(
    request: HttpRequest,
    feature_slug: str,
    path: str | None = None,
) -> HttpResponseRedirect:
    """Activate a feature for an association.

    Activates a feature by adding it to the association's features and redirects
    to either a specified path or the feature's default view.

    Args:
        request: Django HTTP request object containing user and association context
        feature_slug: Feature slug to activate
        path: Optional URL path to redirect to after activation. If None, redirects
           to the feature's default view based on associated permissions

    Returns:
        HttpResponseRedirect to the specified path or feature's default view

    Raises:
        Http404: If feature doesn't exist or isn't marked as overall
        PermissionError: If user lacks exe_features permission for the association

    """
    context = get_context(request)
    # Retrieve the feature by slug, ensuring it exists
    feature = get_object_or_404(Feature, slug=feature_slug)

    # Validate that this is an organization-wide feature
    if not feature.overall:
        msg = "feature not overall"
        raise Http404(msg)

    # Verify user has permission to manage association features
    if not has_association_permission(request, context, "exe_features"):
        raise UserPermissionError

    # Ask for confirmation: the feature is activated only on POST
    if request.method != "POST":
        return _render_feature_activation(request, context, feature)

    # Get the association from request context and activate the feature
    association = get_object_or_404(Association, pk=context["association_id"])
    association.features.add(feature)
    association.save()

    # Display success message to user
    messages.success(request, _("Feature activated:") + feature.name)

    # Redirect to specified path or feature's default view
    next_url = _feature_activation_next(path)
    if next_url:
        return redirect(next_url)

    # Use the first associated permission's slug as the default view
    first_permission = feature.association_permissions.first()
    if first_permission:
        view_name = first_permission.slug
        return redirect(reverse(view_name))

    # If no association permissions exist, redirect to dashboard
    return redirect("dashboard")


def activate_feature_event(
    request: HttpRequest,
    event_slug: str,
    feature_slug: str,
    path: str | None = None,
) -> HttpResponseRedirect:
    """Activate a feature for a specific event.

    Enables a non-overall feature for the specified event and redirects the user
    to either a custom path or the feature's default view.

    Args:
        request: Django HTTP request object containing user and session data
        event_slug: Event slug identifier used to locate the target event
        feature_slug: Feature slug identifying which feature to activate
        path: Optional URL path to redirect to after successful activation.
           If None, redirects to the feature's default event view.

    Returns:
        HttpResponseRedirect: Redirect response to specified path or feature view

    Raises:
        Http404: If feature doesn't exist or is marked as overall (organization-wide)
        PermissionError: If user lacks orga_features permission for the event

    """
    # Retrieve the feature by slug, raise 404 if not found
    feature = get_object_or_404(Feature, slug=feature_slug)

    # Ensure this is an event-specific feature, not organization-wide
    if feature.overall:
        msg = "feature overall"
        raise Http404(msg)

    # Get event context and verify user has permission to manage features
    context = get_event_context(request, event_slug)
    if not has_event_permission(request, context, context["event"].slug, "orga_features"):
        raise UserPermissionError

    # Ask for confirmation: the feature is activated only on POST
    if request.method != "POST":
        return _render_feature_activation(request, context, feature)

    # Add the feature to the event's feature set and persist changes
    context["event"].features.add(feature)
    context["event"].save()

    # Display success message to user with feature name
    messages.success(request, _("Feature activated:") + feature.name)

    # Redirect to custom path if provided, otherwise use feature's default view
    next_url = _feature_activation_next(path)
    if next_url:
        return redirect(next_url)

    # Get the first event permission's slug as the default view name
    first_permission = feature.event_permissions.first()
    if first_permission:
        view_name = first_permission.slug
        return redirect(reverse(view_name, kwargs={"event_slug": event_slug}))

    # If no event permissions exist, redirect to event page
    return redirect("event", event_slug=event_slug)


@login_required
def toggle_sidebar(request: HttpRequest) -> Any:
    """Toggle the sidebar open/closed state in user session."""
    key = "is_sidebar_open"
    if key in request.session:
        request.session[key] = not request.session[key]
    else:
        request.session[key] = True
    return JsonResponse({"status": "success"})


@require_POST
def set_accessibility(request: HttpRequest) -> JsonResponse:
    """Save the accessibility preferences chosen in the accessibility panel."""
    tokens = accessibility_from_post(request.POST)
    response = JsonResponse({"classes": [f"a11y-{token}" for token in tokens]})
    save_accessibility(request, response, tokens)
    return response


@login_required
def debug_mail(request: HttpRequest) -> Any:
    """Send reminder emails to all registrations for debugging.

    Only available in development and test environments.
    Sends profile, membership, membership fee, and payment reminders.

    Args:
        request: Django HTTP request object

    Returns:
        JsonResponse: Status response

    Raises:
        Http404: If not in dev or test environment

    """
    if request.enviro not in ["dev", "test"]:
        raise Http404

    # Use iterator() to avoid loading all registrations into memory at once
    for registration in Registration.objects.all().iterator(chunk_size=1000):
        remember_profile(registration)
        remember_membership(registration)
        remember_membership_fee(registration)
        remember_pay(registration)

    return redirect("home")


@login_required
def debug_send_digests(request: HttpRequest) -> Any:
    """Send daily organizer digest summaries for debugging."""
    if request.enviro not in ["dev", "test"]:
        raise Http404

    # Send all queued digest summaries
    send_daily_organizer_summaries()

    return redirect("home")


@login_required
def debug_slug(request: HttpRequest, association_slug: Any = "") -> Any:
    """Set debug slug in session for development testing."""
    if request.enviro not in ["dev", "test"]:
        raise Http404

    request.session["debug_slug"] = association_slug
    return redirect("home")


@login_required
@ratelimit(key="ip", rate="20/m", method="POST", block=True)
@ratelimit(key="user", rate="10/m", method="POST", block=True)
def chat_ask(request: HttpRequest) -> Any:
    """AJAX endpoint for the live chat assistant.

    Answers are grounded in the documentation and in the state of the event or organization
    the user manages, and cached per question and context.

    Args:
        request: HTTP request object, expects POST with "question", and optionally "page" (the
            name of the view the user is on), "run" (the slug of the run the page belongs to)
            and "history" (JSON list of the previous user/assistant messages).

    Returns:
        JsonResponse: {"answer": "...", "sources": [{"title": "...", "url": "..."}]}

    """
    if request.method != "POST":
        return JsonResponse({"error": _("Invalid request method")}, status=405)

    if request.association.get("main_domain") != "larpmanager.com" or not is_chat_configured():
        raise Http404

    question = request.POST.get("question", "").strip()
    if not question:
        return JsonResponse({"error": _("Please write a question")}, status=400)

    if len(question) > CHAT_MAX_QUESTION_LENGTH:
        return JsonResponse({"error": _("Your question is too long")}, status=400)

    quota_key = get_chat_quota_key(request.association["id"])
    if is_chat_quota_reached(quota_key):
        return JsonResponse(
            {
                "error": _(
                    "Your organization has reached the daily limit of questions to the assistant for the free plan, "
                    "please try again tomorrow"
                )
            },
            status=429,
        )

    chat_log = LarpManagerChatLog.objects.create(member=request.user.member, question=question)

    context = get_context(request)
    chat_context = build_chat_context(
        request.POST.get("page", ""),
        run=_get_chat_run(request, context, request.POST.get("run", "")),
        association_id=context["association_id"] if context.get("association_role") else None,
        association_features=context.get("features"),
    )
    result = get_chat_answer(question, chat_context, clean_history(request.POST.get("history", "")))
    if not result.pop("unavailable", False):
        count_chat_answer(quota_key)

    chat_log.answer = result["answer"]
    chat_log.save(update_fields=["answer"])
    return JsonResponse(result)


def _get_chat_run(request: HttpRequest, context: dict, run_slug: str) -> Run | None:
    """Return the run of the given slug in the current association, if the user has a role on it."""
    event_slug, _separator, number = run_slug.partition("-")
    if not event_slug or (number and not number.isdigit()) or "event_role" not in context:
        return None
    if not has_event_permission(request, context, run_slug):
        return None
    return (
        Run.objects.filter(
            event__association_id=context["association_id"], event__slug=event_slug, number=int(number or 1)
        )
        .select_related("event")
        .first()
    )


def ticket(request: HttpRequest, reason: Any = "") -> Any:
    """Handle support ticket creation and submission.

    Displays ticket form and processes ticket submissions.
    Associates tickets with current association and user if authenticated.

    Args:
        request: Django HTTP request object
        reason: Optional reason/category for the ticket

    Returns:
        HttpResponse: Rendered ticket form or redirect after successful submission

    """
    context = get_context(request)
    context.update({"reason": reason})
    if request.POST:
        form = LarpManagerTicketForm(request.POST, request.FILES, request=request, context=context)
        if form.is_valid():
            lm_ticket = form.save(commit=False)
            lm_ticket.association_id = context["association_id"]
            if reason:
                lm_ticket.reason = reason
            if context["member"]:
                lm_ticket.member = context["member"]
            lm_ticket.save()
            messages.success(request, _("Your request has been sent, we will reply as soon as possible!"))
            return redirect("home")
    else:
        form = LarpManagerTicketForm(request=request, context=context)
    context["form"] = form
    return render(request, "larpmanager/member/ticket.html", context)


def is_suspicious_user_agent(user_agent_string: Any) -> Any:
    """Check if a user agent string appears to be from a bot."""
    known_bot_identifiers = ["bot", "crawler", "spider", "http", "archive", "wget", "curl"]
    return any(bot_identifier in user_agent_string.lower() for bot_identifier in known_bot_identifiers)


@ratelimit(key="ip", rate="5/m", block=True)
def discord(request: HttpRequest) -> Any:
    """Handle Discord invite page with bot protection.

    Rate-limited endpoint that blocks bots and provides
    a form-protected redirect to Discord server.

    Args:
        request: Django HTTP request object

    Returns:
        HttpResponse: Rendered Discord form or redirect to Discord server
        HttpResponseForbidden: If bot detected

    """
    user_agent = request.META.get("HTTP_USER_AGENT", "")
    if is_suspicious_user_agent(user_agent):
        return HttpResponseForbidden("Bots not allowed.")

    if request.POST:
        form = LarpManagerCheck(request.POST, request=request)
        if form.is_valid():
            return redirect("https://discord.gg/C4KuyQbuft")
    else:
        form = LarpManagerCheck(request=request)
    context = {"form": form}
    return render(request, "larpmanager/landing/discord.html", context)


def _demo_rate_limited(request: HttpRequest) -> bool:
    """Check (and increment) the per-IP demo creation quotas.

    Counted only for requests that actually reach demo creation.
    """
    burst = is_ratelimited(request=request, group="demo_clone_burst", key="ip", rate="5/m", increment=True)
    daily = is_ratelimited(request=request, group="demo_clone", key="ip", rate="10/d", increment=True)
    return burst or daily


def _recent_session_demo(request: HttpRequest) -> tuple[str, str] | None:
    """Return (slug, path) of the demo this session just created, if still valid.

    Used to make repeated submits of the same demo type idempotent: a double
    click, or a back button re-post, lands on the demo already created instead
    of building a second one.
    """
    recent = request.session.get("demo_recent")
    if not recent or recent.get("uuid") != request.POST.get("demo_uuid"):
        return None

    created = parse_datetime(recent.get("created", "") or "")
    if not created or (timezone.now() - ensure_timezone_aware(created)).total_seconds() > DEMO_SESSION_REUSE_SECONDS:
        return None

    if not Association.objects.filter(slug=recent["slug"]).exists():
        return None

    return recent["slug"], recent["path"]


def _launch_demo(request: HttpRequest) -> Any:
    """Handle a demo launch post: reuse the session demo, or build a new one.

    Args:
        request: Django HTTP request object carrying the demo type uuid.

    Returns:
        HttpResponse: Redirect to the demo dashboard, or back to the funnel
            when the per-IP quota is exhausted.

    """
    user_agent = request.META.get("HTTP_USER_AGENT", "")
    if is_suspicious_user_agent(user_agent):
        return HttpResponseForbidden("Bots not allowed.")

    # A demo just created in this session is reused, instead of building another one
    recent_demo = _recent_session_demo(request)
    if recent_demo:
        return redirect("after_login", subdomain=recent_demo[0], path=recent_demo[1])

    if _demo_rate_limited(request):
        messages.error(request, _("Too many demos created, please wait a little before trying again"))
        return redirect("get_started")

    demo_type = get_object_or_404(LarpManagerDemoType, uuid=request.POST["demo_uuid"], active=True)
    return _create_demo(request, demo_type)


def get_started(request: HttpRequest) -> Any:
    """Show the entry funnel: start a pre-populated demo, or a link to create a real association.

    The primary call to action is launching a demo instance cloned from a
    demo type's template association; creating an empty real association is
    offered as a secondary path, handled by the dedicated `get_started_real` view.

    Args:
        request: Django HTTP request object

    Returns:
        HttpResponse: Rendered get started page

    """
    context = get_lm_contact(request)
    if "red" in context:
        return redirect(context["red"])

    # Primary path: launch a demo instance of the chosen type
    if request.method == "POST" and request.POST.get("demo_uuid"):
        return _launch_demo(request)

    demo_types = LarpManagerDemoType.objects.filter(active=True).order_by("order")
    if not demo_types.exists():
        # Nothing to demo: skip straight to creating a real association
        return redirect("get_started_real")

    if request.user.is_authenticated:
        # Retrive personal registration, managed events / orgas (if the user is looking for that)
        get_personal_area(context)

    context["demo_types"] = demo_types
    set_seo_texts(context, "join")
    return render(request, "larpmanager/landing/get_started.html", context)


@login_required
def get_started_real(request: HttpRequest) -> Any:
    """Show the form to create a new (empty) real association.

    Split out of `get_started` so login can be enforced with the standard
    `login_required` redirect, which round-trips the user straight back to
    this page (no anchor/scroll workaround needed).

    Args:
        request: Django HTTP request object

    Returns:
        HttpResponse: Rendered form page, or redirect after creation

    """
    context = get_lm_contact(request)
    if "red" in context:
        return redirect(context["red"])

    joined_association, is_new = _join_form(context, request)
    if joined_association:
        if is_new:
            # send message
            messages.success(request, _("Welcome to %(organization)s!") % {"organization": request.association["name"]})
            # send email
            if request.association["skin_id"] == 1:
                join_email(joined_association)
        else:
            messages.warning(
                request,
                _("%(organization)s was already created with this form: open the form again to create another one")
                % {"organization": joined_association.name},
            )
        # redirect
        return redirect("after_login", subdomain=joined_association.slug, path="manage")

    set_seo_texts(context, "join")
    return render(request, "larpmanager/landing/get_started_real.html", context)


def _join_token_key(member: Member, token: UUID) -> str:
    """Return the cache key linking a rendering of the join form to its organization."""
    return f"join_token_{member.id}_{token}"


def _resubmitted_association(member: Member, token: UUID | None) -> Association | None:
    """Return the organization already created by this rendering of the join form, if any."""
    association_id = cache.get(_join_token_key(member, token)) if token else None
    return Association.objects.filter(pk=association_id).first() if association_id else None


def _join_form(context: dict, request: HttpRequest) -> tuple[Association | None, bool]:
    """Process association creation form for new users.

    Handles form validation, association creation, user role assignment,
    and admin notifications for new organizations.

    Args:
        context: Context dictionary to update with form data.
        request: Django HTTP request object containing POST data and user info.

    Returns:
        The association, or None if GET request or form validation fails, and whether
        it was created now rather than by a previous submit of the same form.

    Note:
        Updates context dictionary with form instance for template rendering.
        Sends email notifications to all configured admins upon successful creation.

    """
    if request.method == "POST":
        # Initialize and validate the association creation form
        form = FirstAssociationForm(request.POST, request.FILES)
        member = context["member"]
        new_association: Association | None = None
        # Validated before locking the member, as it processes the uploaded files
        is_valid = form.is_valid()
        join_token = form.cleaned_data.get("join_token")

        with transaction.atomic():
            # Repeated submits of a member run one at a time, so that the later ones find the first result
            Member.objects.select_for_update().get(pk=member.pk)
            existing_association = _resubmitted_association(member, join_token)
            if existing_association:
                return existing_association, False

            if is_valid:
                # Create association with inherited skin from request context
                form.instance.skin_id = request.association["skin_id"]
                form.instance.lite_mode = True
                new_association = form.save_unique_slug()

            if new_association:
                save_single_config(new_association, "intro_driver", "welcome")

                # Create admin role for the new association and assign creator
                (admin_role, _created) = AssociationRole.objects.get_or_create(
                    association=new_association,
                    number=1,
                    name="Admin",
                )
                admin_role.members.add(member)
                admin_role.save()

                # Update membership status to joined for the creator
                membership = get_user_membership(member, new_association.id)
                membership.status = MembershipStatus.JOINED
                membership.save()

                if join_token:
                    cache.set(_join_token_key(member, join_token), new_association.id, JOIN_TOKEN_TIMEOUT_SECONDS)

        if new_association:
            # Send notification emails to all configured administrators
            for _admin_name, admin_email in conf_settings.ADMINS:
                subject = _("New organization created")
                body = _("Name: %(name)s, slug: %(slug)s, creator: %(user)s %(email)s") % {
                    "name": new_association.name,
                    "slug": new_association.slug,
                    "user": member,
                    "email": member.email,
                }
                my_send_mail(subject, body, admin_email)

            return new_association, True
    else:
        # Initialize empty form for GET requests
        form = FirstAssociationForm()

    # Add form to context for template rendering
    context["form"] = form
    return None, False


def discover(request: HttpRequest) -> Any:
    """Display discovery page with featured content."""
    context = get_lm_contact(request)
    context["index"] = True
    context["discover"] = LarpManagerDiscover.objects.order_by("order")
    set_seo_texts(context, "discover")
    return render(request, "larpmanager/landing/discover.html", context)


@override("en")
def tutorials(request: HttpRequest, slug: str | None = None) -> HttpResponse:
    """Display tutorial pages with navigation.

    Shows individual tutorials with previous/next navigation.
    Always rendered in English locale.

    Args:
        request: Django HTTP request object.
        slug: Optional tutorial slug, defaults to first tutorial if None.

    Returns:
        HttpResponse: Rendered tutorial page with navigation context.

    Raises:
        Http404: If tutorial with specified slug doesn't exist.

    """
    # Initialize base context with contact information
    context = get_lm_contact(request)
    context["index"] = True

    try:
        # Get tutorial by slug or fetch first tutorial by order
        if slug:
            tutorial = LarpManagerTutorial.objects.get(slug=slug)
        else:
            tutorial = LarpManagerTutorial.objects.order_by("order").first()
            context["intro"] = True
    except ObjectDoesNotExist as err:
        msg = "tutorial not found"
        raise Http404(msg) from err

    if tutorial:
        # Set current tutorial order for navigation
        order = tutorial.order
        context["seq"] = order

        # Get all tutorials ordered by sequence for navigation
        que = LarpManagerTutorial.objects.order_by("order")
        context["list"] = que.values_list("name", "order", "slug")

        # Initialize navigation links
        context["next"] = None
        context["prev"] = None

        # Find previous and next tutorials based on order
        for el in context["list"]:
            if el[1] < order:
                context["prev"] = el
            if el[1] > order and not context["next"]:
                context["next"] = el

    if context.get("intro") or not tutorial:
        set_seo_texts(context, "tutorials")
    else:
        set_seo(context, f"{tutorial.name} - LarpManager tutorial", tutorial.descr)

    # Check if page should be displayed in iframe
    context["iframe"] = request.GET.get("in_iframe") == "1"
    context["opened"] = tutorial

    return render(request, "larpmanager/landing/tutorials.html", context)


def guides(request: HttpRequest) -> Any:
    """Display published guides for LarpManager users, by group in order of first appearance."""
    context = get_lm_contact(request)
    groups = {}
    for guide_item in LarpManagerGuide.objects.filter(published=True).order_by("number"):
        groups.setdefault(guide_item.group or "", []).append(guide_item)
    context["groups"] = groups
    context["index"] = True
    context["iframe"] = request.GET.get("in_iframe") == "1"
    set_seo_texts(context, "guides")
    return render(request, "larpmanager/landing/guides.html", context)


def concepts(request: HttpRequest) -> Any:
    """Display the primer on the key concepts of the platform, on the main site and on any organization site."""
    context = get_context(request, check_main_site=request.association["id"] == 0)
    context["lm"] = 1
    context["iframe"] = request.GET.get("in_iframe") == "1"
    if request.association["id"] == 0:
        context["index"] = True
        set_seo_texts(context, "concepts")
    else:
        context["seo_title"] = _("Key concepts")
    return render(request, "larpmanager/landing/concepts.html", context)


def guide(request: HttpRequest, slug: Any) -> Any:
    """Display a specific guide article by slug.

    Args:
        request: Django HTTP request object
        slug: URL slug of the guide to display

    Returns:
        HttpResponse: Rendered guide template with article content

    Raises:
        Http404: If guide with given slug is not found or not published

    """
    context = get_lm_contact(request)
    context["index"] = True

    try:
        context["guide"] = LarpManagerGuide.objects.get(slug=slug, published=True)
    except ObjectDoesNotExist as err:
        msg = "guide not found"
        raise Http404(msg) from err

    guide_item = context["guide"]
    if guide_item.photo:
        thumb_url = safe_image_url(guide_item.thumb)
        if thumb_url:
            context["og_image"] = request.build_absolute_uri(thumb_url)
    set_seo(context, f"{guide_item.title} - LarpManager guide", guide_item.description)
    context["iframe"] = request.GET.get("in_iframe") == "1"

    return render(request, "larpmanager/landing/guide.html", context)


def blog(request: HttpRequest, slug: Any) -> Any:
    """Display a specific blog article by slug with split content and random images.

    Args:
        request: Django HTTP request object
        slug: URL slug of the blog to display

    Returns:
        HttpResponse: Rendered blog template with article content and images

    Raises:
        Http404: If blog with given slug is not found or not published

    """
    context = get_lm_contact(request)
    context["index"] = True

    # Superusers can preview posts scheduled for a future date
    blog_posts = LarpManagerBlog.objects.filter(published=True)
    if not request.user.is_superuser:
        blog_posts = LarpManagerBlog.visible()

    try:
        blog_post = blog_posts.get(slug=slug)
    except ObjectDoesNotExist as err:
        msg = "blog not found"
        raise Http404(msg) from err

    context["blog"] = blog_post
    context["sections"] = get_blog_content_with_images(blog_post.id, blog_post.text)

    set_seo(context, f"{blog_post.title} - LarpManager", blog_post.description)

    return render(request, "larpmanager/landing/blog.html", context)


def blogs(request: HttpRequest) -> Any:
    """Display the list of published blog posts, newest first."""
    context = get_lm_contact(request)
    context["index"] = True
    context["blog_posts"] = LarpManagerBlog.visible().order_by("-publication_date", "-id")
    set_seo_texts(context, "blog")
    return render(request, "larpmanager/landing/blog_list.html", context)


def privacy(request: HttpRequest) -> Any:
    """Display privacy policy page."""
    context = get_lm_contact(request)
    context.update({"text": get_association_text(context["association_id"], AssociationTextType.PRIVACY)})
    set_seo_texts(context, "privacy")
    # Self-hosted installations show their own policy, as controller of the data
    self_hosted_policy = self_hosted_privacy()
    if self_hosted_policy is not None and not context["text"]:
        site = self_hosted_site() or {}
        if site.get("privacy_url"):
            return redirect(site["privacy_url"])
        context["privacy"] = self_hosted_policy
        return render(request, "larpmanager/landing/privacy_self_hosted.html", context)
    return render(request, "larpmanager/landing/privacy.html", context)


def usage(request: HttpRequest) -> Any:
    """Display usage/terms page."""
    context = get_lm_contact(request)
    context["index"] = True
    set_seo_texts(context, "usage")
    return render(request, "larpmanager/landing/usage.html", context)


def about_us(request: HttpRequest) -> Any:
    """Display about us page."""
    context = get_lm_contact(request)
    context["index"] = True
    set_seo_texts(context, "team")
    context["collaborators"] = get_cache_lm_collaborators()
    return render(request, "larpmanager/landing/about_us.html", context)


def get_lm_contact(request: HttpRequest) -> Any:
    """Get base context for LarpManager contact pages."""
    context = get_context(request, check_main_site=True)
    context.update({"lm": 1, "contact_form": LarpManagerContact(request=request), "platform": "LarpManager"})
    set_seo_texts(context, "")
    return context


def set_seo_texts(context: dict, prefix: str) -> None:
    """Set page title and meta description from the LarpManager texts named with the given prefix."""
    if "texts" not in context:
        context["texts"] = get_larpmanager_texts()
    texts = context["texts"]
    key_prefix = f"{prefix}_" if prefix else ""
    context["seo_title"] = texts.get(f"{key_prefix}page_title", "")
    context["seo_description"] = texts.get(f"{key_prefix}meta_description", "")


def set_seo(context: dict, title: str, description: str) -> None:
    """Set page title and meta description of an article page, trimmed to the length shown by search engines."""
    context["seo_title"] = title
    context["seo_description"] = Truncator(strip_tags(description or "").strip()).chars(SEO_DESCRIPTION_LENGTH)
    context["og_type"] = "article"


def get_personal_area(context: dict) -> None:
    """Retrieves infos for the user's personal registrations, managed orgs, and managed events."""
    member = context.get("member")
    if not member:
        return

    # Fetch all memberships in one query, keyed by association_id
    memberships = {m.association_id: m for m in Membership.objects.filter(member=member)}

    # Group registrations by association and build status-annotated list per group
    all_regs = get_member_registrations(member).order_by("-run__start")
    regs_by_assoc: dict = {}
    for reg in all_regs:
        regs_by_assoc.setdefault(get_run_association_id(reg.run_id, context=context), []).append(reg)

    registration_list = []
    for association_id, regs in regs_by_assoc.items():
        membership = memberships.get(association_id)
        if membership is None:
            membership, _ = Membership.objects.get_or_create(member=member, association_id=association_id)
        registration_list.extend(build_registration_list(member, regs, association_id, membership))

    registration_list.sort(key=lambda r: r.run.start, reverse=True)
    context["registration_list"] = registration_list

    # Retrieve association roles
    assoc_roles = list(
        AssociationRole.objects.filter(members=member).select_related("association").order_by("association__name")
    )
    context["assoc_roles"] = assoc_roles

    # Retrieve event roles
    event_roles = list(
        EventRole.objects.filter(members=member).select_related("event__association").order_by("event__name")
    )
    event_ids = [role.event_id for role in event_roles]
    event_roles = []
    for run in (
        Run.objects.filter(event_id__in=event_ids)
        .exclude(development__in=[DevelopStatus.DONE, DevelopStatus.CANC])
        .select_related("event__association")
        .order_by("-start")
    ):
        event_roles.append(run)

    context["event_roles"] = event_roles


@login_required
def lm_list(request: HttpRequest) -> Any:
    """Display list of associations for admin users."""
    context = check_lm_admin(request)

    context["list"] = Association.objects.annotate(total_registrations=Count("events__runs__registrations")).order_by(
        "-total_registrations",
    )

    return render(request, "larpmanager/larpmanager/list.html", context)


# Common gTLDs seen in real addresses (any 2-letter label is accepted below as a
# ccTLD, this list only covers non-2-letter TLDs)
NEWSLETTER_KNOWN_GTLDS = {
    "com",
    "net",
    "org",
    "info",
    "biz",
    "edu",
    "gov",
    "mil",
    "int",
    "coop",
    "name",
    "pro",
    "mobi",
    "aero",
    "museum",
    "jobs",
    "travel",
    "asia",
    "app",
    "dev",
    "io",
    "me",
    "tv",
    "eu",
    "xyz",
    "online",
    "site",
    "club",
    "shop",
    "store",
    "tech",
    "email",
    "cloud",
    "live",
    "studio",
    "agency",
    "events",
    "games",
    "group",
    "guide",
    "guru",
    "house",
    "media",
    "news",
    "social",
    "software",
    "solutions",
    "systems",
    "team",
    "tools",
    "world",
    "zone",
}

# Decimal-dot obfuscated local part, e.g. "105.110.102...@nospam.com" (anti-scraper encoding)
NEWSLETTER_DECIMAL_OBFUSCATION_RE = re.compile(r"^(\d{1,3}\.){4,}\d{1,3}$")

NEWSLETTER_JUNK_DOMAINS = {"nospam.com", "example.com", "domain.com", "email.com", "test.com"}

NEWSLETTER_ROLE_LOCALPARTS = {
    "abuse",
    "postmaster",
    "mailer-daemon",
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "webmaster",
    "hostmaster",
}

# Disposable/throwaway mail providers: real inbox, but not worth keeping on a newsletter list
NEWSLETTER_DISPOSABLE_DOMAINS = {
    "mailinator.com",
    "guerrillamail.com",
    "guerrillamail.info",
    "10minutemail.com",
    "yopmail.com",
    "tempmail.com",
    "temp-mail.org",
    "throwawaymail.com",
    "trashmail.com",
    "getnada.com",
    "sharklasers.com",
    "dispostable.com",
    "fakeinbox.com",
    "maildrop.cc",
}

NEWSLETTER_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}$")

NEWSLETTER_CCTLD_LENGTH = 2
NEWSLETTER_MAX_LOCAL_LENGTH = 64
NEWSLETTER_MAX_DOMAIN_LENGTH = 253
NEWSLETTER_MAX_ADDRESS_LENGTH = 254


def _is_plausible_tld(domain: str) -> bool:
    """Check the domain's trailing label looks like a real TLD, not a scraped URL glued on."""
    tld = domain.rsplit(".", 1)[-1]
    return tld.isalpha() and (len(tld) == NEWSLETTER_CCTLD_LENGTH or tld in NEWSLETTER_KNOWN_GTLDS)


def clean_newsletter_email(raw_email: str) -> str | None:
    """Recover a plausible real email from a raw scraped/pasted token, or None if unsalvageable.

    Filters out common scraper junk: image filenames, decimal-obfuscated addresses,
    URL-encoded prefixes, domains with a scraped URL path/query glued on, malformed
    dot placement, oversized addresses, role/system mailboxes and disposable providers.
    """
    token = re.sub(r"%[0-9A-Fa-f]{2}", "", raw_email)
    token = "".join(ch for ch in token if unicodedata.category(ch)[0] != "C")
    token = token.strip().strip(",;").lower()

    if not token or token.count("@") != 1:
        return None

    local, _, domain = token.partition("@")

    is_valid = (
        not any(c in token for c in "()[]{}<> \t")
        and len(local) <= NEWSLETTER_MAX_LOCAL_LENGTH
        and len(domain) <= NEWSLETTER_MAX_DOMAIN_LENGTH
        and len(token) <= NEWSLETTER_MAX_ADDRESS_LENGTH
        and not local.startswith(".")
        and not local.endswith(".")
        and ".." not in local
        and not NEWSLETTER_DECIMAL_OBFUSCATION_RE.match(local)
        and domain not in NEWSLETTER_JUNK_DOMAINS
        and domain not in NEWSLETTER_DISPOSABLE_DOMAINS
        and not any(kw in domain for kw in ("demo", "test"))
        and NEWSLETTER_EMAIL_RE.match(token)
        and _is_plausible_tld(domain)
        and local not in NEWSLETTER_ROLE_LOCALPARTS
    )

    return token if is_valid else None


@login_required
def lm_newsletter(request: HttpRequest) -> Any:
    """Manage LarpManager newsletter recipients."""
    context = check_lm_admin(request)

    if request.method == "POST":
        emails_text = request.POST.get("emails", "")
        status_value = request.POST.get("status_new", NewsletterStatus.NON_ACTIVE)
        if status_value not in NewsletterStatus.values:
            status_value = NewsletterStatus.NON_ACTIVE
        force_status = "force_status" in request.POST
        results = {"new": [], "updated": [], "ignored": [], "invalid": []}
        for orig_email in re.split(r"[\s,;|]+", emails_text):
            email = clean_newsletter_email(orig_email)
            if not email:
                if orig_email.strip():
                    results["invalid"].append(orig_email.strip())
                continue
            obj, created = LarpManagerNewsletter.objects.get_or_create(
                email=email,
                defaults={"status": status_value},
            )
            if created:
                results["new"].append(email)
            elif force_status and obj.status != status_value:
                obj.status = status_value
                obj.save(update_fields=["status"])
                results["updated"].append(email)
            else:
                results["ignored"].append(email)
        context["results"] = results
        return render(request, "larpmanager/larpmanager/newsletter_result.html", context)

    show_active = request.GET.get("active", "1") == "1"
    show_non_active = request.GET.get("non_active", "0") == "1"

    statuses = []
    if show_active:
        statuses.append(NewsletterStatus.ACTIVE)
    if show_non_active:
        statuses.append(NewsletterStatus.NON_ACTIVE)

    newsletter_list = (
        list(LarpManagerNewsletter.objects.filter(status__in=statuses).order_by("created")) if statuses else []
    )
    context["newsletter_list"] = [entry for entry in newsletter_list if clean_newsletter_email(entry.email)]
    context["show_active"] = show_active
    context["show_non_active"] = show_non_active
    context["newsletter_statuses"] = NewsletterStatus.choices

    return render(request, "larpmanager/larpmanager/newsletter.html", context)


@csrf_exempt
@require_POST
def ses_notification(request: HttpRequest) -> HttpResponse:
    """Handle an SNS notification carrying SES bounce and complaint events.

    The payload signature is verified before any processing: unsigned or
    forged notifications are discarded, since they would otherwise let anyone
    poison the suppression list.
    """
    if len(request.body) > MAX_SNS_PAYLOAD_SIZE:
        return JsonResponse({"res": "too large"}, status=413)

    try:
        payload = json.loads(request.body.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"res": "invalid"}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({"res": "invalid"}, status=400)

    if not verify_sns_signature(payload):
        return JsonResponse({"res": "forbidden"}, status=403)

    handle_sns_payload(payload)
    return JsonResponse({"res": "ok"})


@csrf_exempt
@require_POST
@ratelimit(key="ip", rate="60/m", block=True)
def csp_report(request: HttpRequest) -> HttpResponse:
    """Collect a Content-Security-Policy violation report sent by the browser."""
    if len(request.body) > MAX_CSP_REPORT_SIZE:
        return HttpResponse(status=413)

    try:
        payload = json.loads(request.body.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return HttpResponse(status=400)

    record_csp_report(payload, request.headers.get("user-agent", ""))
    return HttpResponse(status=204)


@csrf_exempt
@require_POST
@ratelimit(key="ip", rate="120/m", block=True)
def event_report(request: HttpRequest) -> HttpResponse:
    """Receive the summary of a run sent by another installation, and store it."""
    if not is_event_report_receiver():
        return HttpResponse(status=404)

    if len(request.body) > MAX_EVENT_REPORT_SIZE:
        return JsonResponse({"res": "too large"}, status=413)

    try:
        payload = json.loads(request.body.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"res": "invalid"}, status=400)

    token = request.headers.get(EVENT_REPORT_TOKEN_HEADER, "")
    status = save_run_report(payload, token, get_client_ip(request))
    if status != HTTPStatus.OK:
        return JsonResponse({"res": status.phrase.lower()}, status=status)
    return JsonResponse({"res": "ok"})


@login_required
def lm_suppressions(request: HttpRequest) -> Any:
    """Show suppressed email addresses, allowing manual add and removal."""
    context = check_lm_admin(request)

    if request.method == "POST":
        emails = re.split(r"[\s,;|]+", request.POST.get("emails", ""))
        release = "release" in request.POST
        cleaned = [email.strip().lower() for email in emails if email.strip() and "@" in email]
        if release:
            # Each release hits SES, so a bulk one is handed over to a background task
            release_suppressed_emails(cleaned)
        else:
            for email in cleaned:
                suppress_email(email, SuppressionReason.MANUAL)
        messages.success(request, f"{len(cleaned)} emails updated")
        return redirect(request.path_info)

    show_inactive = request.GET.get("inactive", "0") == "1"
    query = EmailSuppression.objects.all()
    if not show_inactive:
        query = query.filter(active=True)

    # The table grows one row per bouncing address and is never pruned, so the listing
    # is paginated instead of rendering the whole suppression history in one response
    paginator = Paginator(query.order_by("-last_event"), SUPPRESSIONS_PER_PAGE)
    try:
        page = paginator.page(request.GET.get("page"))
    except PageNotAnInteger:
        page = paginator.page(1)
    except EmptyPage:
        page = paginator.page(paginator.num_pages)

    context["suppression_list"] = page
    context["page"] = page
    context["show_inactive"] = show_inactive
    return render(request, "larpmanager/larpmanager/suppressions.html", context)


@login_required
def lm_payments(request: HttpRequest) -> HttpResponse:
    """Display payment management page for admin users.

    Shows unpaid runs with minimum registration requirements and calculates
    payment totals by year for administrative oversight.

    Args:
        request: Django HTTP request object. Must be from authenticated admin user.

    Returns:
        HttpResponse: Rendered payments management page with unpaid runs list,
                     total unpaid amount, and yearly payment totals.

    Raises:
        PermissionDenied: If user lacks admin permissions (handled by check_lm_admin).

    """
    # Verify admin permissions and get base context
    context = check_lm_admin(request)
    min_registrations = 5

    # Get all unpaid runs ordered by start date
    que = Run.objects.filter(paid__isnull=True).exclude(plan=AssociationPlan.FREE).order_by("start")

    # Initialize lists and totals for unpaid runs
    context["list"] = []
    context["total"] = 0

    # Process each unpaid run
    for el in que:
        # Skip runs without a plan
        if not el.plan:
            continue

        # Calculate payment details for this run
        get_run_lm_payment(el)

        # Skip runs with insufficient registrations
        if el.active_registrations < min_registrations:
            continue

        # Add qualifying run to list and update total
        context["list"].append(el)
        context["total"] += el.total

    # Get the oldest run date to determine year range
    que = Run.objects.aggregate(oldest_date=Min("start"))
    context["totals"] = {}

    # Calculate yearly payment totals from current year to oldest
    for year in list(range(timezone.localdate().year, que["oldest_date"].year - 1, -1)):
        start_of_year = date(year, 1, 1)
        end_of_year = date(year, 12, 31)

        # Sum all paid amounts for runs in this year
        total_paid = Run.objects.filter(start__range=(start_of_year, end_of_year)).aggregate(total=Sum("paid"))["total"]
        context["totals"][year] = total_paid

    return render(request, "larpmanager/larpmanager/payments.html", context)


def get_run_lm_payment(run: Any) -> None:
    """Calculate payment details for a run.

    Calculates features count, active registrations, and total payment
    based on association plan.

    Args:
        run: Run object to calculate payment for

    Side effects:
        Modifies run object with features, active_registrations, and total attributes

    """
    run.features = len(get_association_features(get_run_association_id(run.id))) + len(get_event_features(run.event_id))
    run.active_registrations = (
        Registration.objects.filter(run__id=run.id, cancellation_date__isnull=True)
        .exclude(ticket__tier__in=[TicketTier.STAFF, TicketTier.WAITING, TicketTier.NPC])
        .count()
    )
    if run.plan == AssociationPlan.FREE:
        run.total = 0
    elif run.plan == AssociationPlan.SUPPORT:
        run.total = run.active_registrations


@login_required
def lm_payments_confirm(request: HttpRequest, run_uuid: str) -> Any:
    """Confirm payment for a specific run."""
    check_lm_admin(request)
    run = Run.objects.get(uuid=run_uuid)
    get_run_lm_payment(run)
    run.paid = run.total
    run.save()
    return redirect("lm_payments")


@login_required
def lm_send(request: HttpRequest) -> Any:
    """Send bulk email to users.

    Provides form for sending emails to multiple recipients.
    Requires admin permissions.

    Args:
        request: Django HTTP request object (must be authenticated admin)

    Returns:
        HttpResponse: Rendered email form or redirect after sending

    """
    context = check_lm_admin(request)
    if request.method == "POST":
        form = LmSendMailForm(request.POST)
        if form.is_valid():
            players = request.POST["players"]
            subj = request.POST["subject"]
            body = request.POST["body"]
            interval = int(request.POST.get("interval", 1))
            send_mail_exec(players, subj, body, interval=interval, skip_limit=True)
            messages.success(request, _("Mail added to queue!"))
            return redirect(request.path_info)
    else:
        form = LmSendMailForm()
    context["form"] = form
    return render(request, "larpmanager/exe/users/send_mail.html", context)


@login_required
def lm_profile(request: HttpRequest) -> HttpResponse:
    """Display performance profiling data aggregated by domain and view function.

    Shows view function performance metrics computed from individual executions.
    Calculates average duration and total calls for each domain/view combination.
    Requires admin permissions.

    Args:
        request: Django HTTP request object (must be authenticated admin)

    Returns:
        HttpResponse: Rendered profiling data page with performance metrics

    Note:
        Only shows data from the last 168 hours (7 days) and limits results to top 50
        entries by total duration.

    """
    # Check admin permissions and get base context
    context = check_lm_admin(request)

    # Set time threshold to 7 days ago (168 hours)
    st = timezone.now() - timedelta(hours=168)

    # Aggregate data from individual executions by domain and view_func_name
    # Calculate average duration and total calls directly from execution records
    context["res"] = (
        LarpManagerProfiler.objects.filter(created__gte=st)
        .values("domain", "view_func_name")
        .annotate(
            # Count total number of executions for each domain/view combination
            total_calls=Count("id"),
            # Calculate average execution duration across all calls
            avg_duration=Avg("duration"),
            # Sum total time spent in this view across all executions
            total_duration=Sum("duration"),
        )
        # Order by total duration descending to show most time-consuming views first
        .order_by("-total_duration")[:50]
    )

    # Render the profiling template with aggregated performance data
    return render(request, "larpmanager/larpmanager/profile.html", context)


@login_required
def lm_reset(request: HttpRequest) -> HttpResponse:
    """Reset cache for all associations and events."""
    check_lm_admin(request)

    for association in Association.objects.all():
        _reset_all_association(association.id, association.slug)

    messages.success(request, "Global cache reset")
    return HttpResponseRedirect("/")


@login_required
def lm_clean(request: HttpRequest, association_slug: str) -> HttpResponse:
    """Show association deletion confirmation page and process deletion."""
    context = check_lm_admin(request)
    association = get_object_or_404(Association, slug=association_slug)

    executives = []
    try:
        exe_role = AssociationRole.objects.get(association=association, number=1)
        executives = list(exe_role.members.values("id", "user__first_name", "user__last_name", "user__email"))
    except ObjectDoesNotExist:
        pass

    events = list(Event.objects.filter(association=association).values("name", "slug", "created"))
    registration_count = Registration.objects.filter(run__event__association=association).count()

    if request.method == "POST":
        delete_association_task(association_slug)
        return redirect("lm_clean_wait", association_slug=association_slug)

    context["assoc"] = association
    context["executives"] = executives
    context["events"] = events
    context["registration_count"] = registration_count
    return render(request, "larpmanager/larpmanager/delete_association.html", context)


@login_required
def lm_events_delete(request: HttpRequest, run_uuid: str) -> HttpResponse:
    """Show run deletion confirmation page and process deletion."""
    check_lm_admin(request)
    run = get_object_or_404(Run, uuid=run_uuid)
    registration_count = Registration.objects.filter(run__event_id=run.event_id).count()

    if request.method == "POST":
        delete_run_task(str(run.uuid), whole_event=True)
        return redirect("lm_events_delete_wait", run_uuid=run_uuid)

    context = get_context(request, check_main_site=True)
    context["run"] = run
    context["registration_count"] = registration_count
    return render(request, "larpmanager/larpmanager/delete_event.html", context)


@login_required
def lm_events_delete_wait(request: HttpRequest, run_uuid: str) -> HttpResponse:
    """Poll until the run is gone, then confirm deletion."""
    check_lm_admin(request)
    deleted = not Run.objects.filter(uuid=run_uuid).exists()
    context = get_context(request, check_main_site=True)
    context["deleted"] = deleted
    context["label"] = f"Run {run_uuid}"
    context["cancel_url"] = reverse("lm_list")
    return render(request, "larpmanager/larpmanager/delete_wait.html", context)


@login_required
def lm_clean_wait(request: HttpRequest, association_slug: str) -> HttpResponse:
    """Poll until the association is gone, then confirm deletion."""
    check_lm_admin(request)
    deleted = not Association.objects.filter(slug=association_slug).exists()
    context = get_context(request, check_main_site=True)
    context["deleted"] = deleted
    context["label"] = f"Association {association_slug}"
    context["cancel_url"] = reverse("lm_list")
    return render(request, "larpmanager/larpmanager/delete_wait.html", context)


@ratelimit(key="ip", rate="5/m", block=True)
def donate(request: HttpRequest) -> Any:
    """Handle donation page with bot protection.

    Rate-limited endpoint that blocks bots and provides
    a form-protected redirect to PayPal donation page.

    Args:
        request: Django HTTP request object

    Returns:
        HttpResponse: Rendered donation form or redirect to PayPal
        HttpResponseForbidden: If bot detected

    """
    context = get_context(request, check_main_site=True)
    if context["association_id"] != 0:
        return redirect("accounting_donate")

    user_agent = request.META.get("HTTP_USER_AGENT", "")
    if is_suspicious_user_agent(user_agent):
        return HttpResponseForbidden("Bots not allowed.")

    if request.POST:
        form = LarpManagerCheck(request.POST, request=request)
        if form.is_valid():
            return redirect("https://www.paypal.com/paypalme/mscanagatta")
    else:
        form = LarpManagerCheck(request=request)

    context["form"] = form
    return render(request, "larpmanager/landing/donate.html", context)


def debug_user(request: HttpRequest, member_id: Any) -> HttpResponse:
    """Login as a specific user for debugging purposes."""
    check_lm_admin(request)
    member = Member.objects.get(pk=member_id)
    login(request, member.user, backend=get_user_backend())
    return redirect("/")


@login_required
def demo_hint_dismiss(request: HttpRequest) -> HttpResponse:
    """Close a demo hint panel, optionally disabling its auto-open permanently.

    POST parameters:
        hint: uuid of the LarpManagerDemoHint being closed
        permanent: "true" to persist the dismissal, anything else removes it

    The hint itself stays reachable through its toggle button; dismissals
    only control whether the panel opens automatically on page load.
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    hint = get_object_or_404(LarpManagerDemoHint, uuid=request.POST.get("hint"))
    permanent = request.POST.get("permanent") == "true"

    if permanent:
        LarpManagerDemoHintDismissal.objects.get_or_create(member=request.user.member, hint=hint)
    else:
        LarpManagerDemoHintDismissal.objects.filter(member=request.user.member, hint=hint).delete()

    return JsonResponse({"status": "ok"})


def _create_demo(request: HttpRequest, demo_type: LarpManagerDemoType | None = None) -> HttpResponseRedirect:
    """Create a demo organization with test user.

    Creates a new demo association with a test admin user and logs the user
    in automatically. When a demo type is given, the association is cloned
    from the type's template association (events, registrations, characters);
    otherwise an empty lite-mode organization is created.

    Args:
        request: Django HTTP request object containing user session data
            and association context information.
        demo_type: Optional LarpManagerDemoType to clone the instance from.

    Returns:
        HttpResponseRedirect: Redirect response to the demo organization's
            management dashboard where the newly created admin user can
            begin using the system.

    Note:
        The created demo organization inherits the skin configuration from
        the current request's association context.

    """
    # Generate unique primary key for new association
    new_uuid = my_uuid_short()

    if demo_type:
        # Clone the full data graph of the demo type's template association
        demo_association = clone_association(demo_type, f"test-{new_uuid}", request.association["skin_id"])
        schedule_demo_cleanup(demo_association)
        _reset_all_association(demo_association.id, demo_association.slug)
        request.session["demo_guided"] = True
    else:
        # Create empty demo association with unique slug and inherited skin
        demo_association = Association.objects.create(
            slug=f"test-{new_uuid}",
            name="Demo Organization",
            skin_id=request.association["skin_id"],
            lite_mode=True,
        )

    # Create test admin user with demo credentials
    (demo_user, _created) = User.objects.get_or_create(
        email=f"test-{new_uuid}@demo.it",
        username=f"test-{new_uuid}",
    )
    demo_user.password = conf_settings.DEMO_PASSWORD
    demo_user.save()

    # Configure member profile with demo information
    demo_member = demo_user.member
    demo_member.name = "Demo"
    demo_member.surname = "Admin"
    demo_member.save()

    # Welcome message (skip for cloned demos, which already have their own content)
    if not demo_type:
        save_single_config(demo_association, "intro_driver", "welcome")

    first_event = None
    if demo_type and not demo_type.is_campaign:
        # Cloned instance already has events: place the demo user as organizer of the first one
        first_event = Event.objects.filter(association=demo_association).order_by("pk").first()
        (organizer_role, _created) = EventRole.objects.get_or_create(event=first_event, number=1)
        if not organizer_role.name:
            organizer_role.name = "Organizer"
        organizer_role.members.add(demo_member)
        organizer_role.save()
    else:
        # Empty demo association, or a campaign demo type (multiple events under one
        # campaign): assign the assoc-wide exe/admin role instead of a single event
        (admin_role, _created) = AssociationRole.objects.get_or_create(
            association=demo_association, number=1, name="Admin"
        )
        admin_role.members.add(demo_member)
        admin_role.save()

    # Set membership status to active/joined, profile already completed
    membership_element = get_user_membership(demo_member, demo_association.id)
    membership_element.status = MembershipStatus.JOINED
    membership_element.compiled = True
    membership_element.save()

    # Authenticate and log in the demo user
    login(request, demo_user, backend=get_user_backend())

    # Non-campaign demo types land the user directly on their event's dashboard;
    # empty demos and campaign demo types (multiple events) land on the assoc dashboard
    redirect_path = f"{first_event.slug}/manage" if first_event else "manage"

    # Remember the demo just built, so an immediate re-post reuses it
    if demo_type:
        request.session["demo_recent"] = {
            "uuid": str(demo_type.uuid),
            "slug": demo_association.slug,
            "path": redirect_path,
            "created": timezone.now().isoformat(),
        }

    return redirect("after_login", subdomain=demo_association.slug, path=redirect_path)


LLMS_BASE_URL = "https://larpmanager.com/"
_MD_MEDIA_TAGS = frozenset({"img", "video", "audio", "iframe", "source", "picture", "figure", "figcaption"})
_MD_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_MD_BLOCK_TAGS = frozenset({"div", "section", "article", "ul", "ol"})
_MD_INLINE_WRAP = {"strong": "**", "b": "**", "em": "*", "i": "*", "li": "- "}
_MD_SIMPLE = {"p": ("\n", "\n"), "br": ("\n", ""), "li": ("- ", "\n")}


def _md_node(node: Any) -> str:
    """Recursively convert a BeautifulSoup node to markdown text."""
    if isinstance(node, str):
        return node
    tag = node.name
    if tag in _MD_MEDIA_TAGS:
        return ""
    inner = "".join(_md_node(c) for c in node.children)
    return _md_tag(tag, inner, node)


def _md_tag(tag: str, inner: str, node: Any) -> str:
    """Map a single HTML tag to its markdown representation."""
    if tag in _MD_HEADING_TAGS:
        return f"\n{'#' * int(tag[1])} {inner.strip()}\n"
    if tag in _MD_BLOCK_TAGS:
        return f"\n{inner.strip()}\n"
    if tag in _MD_INLINE_WRAP:
        marker = _MD_INLINE_WRAP[tag]
        return f"{marker}{inner.strip()}"
    if tag == "a":
        href = node.get("href", "")
        return f"[{inner}]({urljoin(LLMS_BASE_URL, href)})" if href else inner
    if tag == "p":
        return f"\n{inner.strip()}\n"
    return inner


def _html_to_markdown(html: str) -> str:
    """Convert HTML content to plain markdown text, stripping media elements."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    text = "".join(_md_node(child) for child in soup.children)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _llms_response(content: str) -> HttpResponse:
    """Return a plain text file for AI agents, kept out of search engine results."""
    response = HttpResponse(content, content_type="text/plain; charset=utf-8")
    response["X-Robots-Tag"] = "noindex"
    return response


def llms(_request: HttpRequest) -> HttpResponse:
    """Serve llms.txt with the summary of the platform."""
    return _llms_response(render_to_string("llms.txt"))


@cache_page(60 * 60)
def llms_full(_request: HttpRequest) -> HttpResponse:
    """Serve llms-full.txt with complete guides and tutorials in markdown."""
    lines = [render_to_string("llms.txt")]

    tutorials = LarpManagerTutorial.objects.order_by("order")
    if tutorials.exists():
        lines.append("\n\n---\n\n## Tutorials\n")
        for t in tutorials:
            lines.append(f"\n### {t.name}\n")
            lines.append(_html_to_markdown(t.descr or ""))

    guides = LarpManagerGuide.objects.filter(published=True).order_by("number")
    if guides.exists():
        lines.append("\n\n---\n\n## Guides\n")
        for g in guides:
            lines.append(f"\n### {g.title}\n")
            if g.description:
                lines.append(f"*{g.description}*\n")
            lines.append(_html_to_markdown(g.text or ""))

    demo_types = LarpManagerDemoType.objects.filter(active=True).order_by("order")
    if demo_types.exists():
        lines.append("\n\n---\n\n## Interactive Demos\n")
        for d in demo_types:
            lines.append(f"\n### {d.name}\n")
            if d.descr:
                lines.append(f"{d.descr}\n")

    return _llms_response("".join(lines))
