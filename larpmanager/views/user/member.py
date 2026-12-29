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

import base64
import io
import logging
import math
import random
from datetime import date
from typing import Any
from uuid import uuid4

import qrcode
from axes.handlers.proxy import AxesProxyHandler
from axes.helpers import get_lockout_response
from django.conf import settings as conf_settings
from django.contrib import messages
from django.contrib.auth import login, user_logged_in
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password
from django.contrib.auth.models import User, update_last_login
from django.contrib.auth.signals import user_login_failed
from django.contrib.auth.views import redirect_to_login
from django.core import signing
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.validators import URLValidator
from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.module_loading import import_string
from django.utils.translation import activate, get_language, gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django_otp import login as otp_login, match_token
from django_otp.plugins.otp_totp.models import TOTPDevice
from PIL import UnidentifiedImageError

from larpmanager.accounting.member import (
    has_upcoming_registration_this_year,
    info_accounting,
    is_membership_grazing,
    is_membership_vote_open,
)
from larpmanager.cache.association_text import get_association_text
from larpmanager.cache.character import update_member_event_character_cache
from larpmanager.cache.config import get_association_config, save_single_config
from larpmanager.forms.member import (
    AvatarForm,
    LanguageForm,
    MembershipConfirmForm,
    MembershipRequestForm,
    OTPConfirmForm,
    OTPVerifyForm,
    ProfileForm,
)
from larpmanager.mail.member import send_membership_confirm
from larpmanager.models.accounting import AccountingItemMembership
from larpmanager.models.association import Association, AssociationTextType
from larpmanager.models.larpmanager import LarpManagerNewsletter, NewsletterStatus
from larpmanager.models.member import (
    Badge,
    LogOperationType,
    Member,
    Membership,
    MembershipStatus,
    NewsletterChoices,
    Vote,
    get_user_membership,
)
from larpmanager.models.miscellanea import (
    ChatMessage,
    Contact,
)
from larpmanager.models.registration import Registration, RegistrationCharacterRel
from larpmanager.models.utils import generate_id
from larpmanager.models.writing import CharacterConfig
from larpmanager.utils.auth.second_factor import (
    OTP_DATA_LOST_SESSION_KEY,
    OTP_NEXT_URL_SESSION_KEY,
    OTP_PENDING_USER_SESSION_KEY,
    OTP_RESUMED_URL_SESSION_KEY,
    end_otp_challenge,
    get_otp_pending_user,
    login_switched_account,
    restore_login_state,
)
from larpmanager.utils.auth.sso import (
    PENDING_LOGIN_TOKEN_SESSION_KEY,
    consume_session_token,
    read_session_token,
    safe_local_url,
)
from larpmanager.utils.core.base import get_context, get_optional_context
from larpmanager.utils.core.client_ip import get_client_ip
from larpmanager.utils.core.common import get_assoc_member, get_badge, get_channel, get_contact, welcome_user
from larpmanager.utils.core.exceptions import check_association_feature
from larpmanager.utils.core.installation import delegated_email_domain
from larpmanager.utils.edit.autosave import (
    clear_draft,
    draft_element_key,
    init_auto_save,
    is_stale,
    pop_draft,
    save_draft_from_request,
)
from larpmanager.utils.edit.backend import save_log
from larpmanager.utils.io.media import organization_path
from larpmanager.utils.io.pdf import get_membership_request
from larpmanager.utils.io.upload import normalize_profile_image, rotate_stored_image
from larpmanager.utils.larpmanager.versions import LATEST_AVAILABLE_VERSION, VERSIONS
from larpmanager.utils.services.easyverein.invoice import queue_profile_invoices
from larpmanager.utils.users.fiscal_code import calculate_fiscal_code
from larpmanager.utils.users.member import get_leaderboard, get_member_uuid
from larpmanager.views.user.event import build_registration_list, get_member_registrations

logger = logging.getLogger(__name__)

# Lifetime of the signed unsubscribe token published in the List-Unsubscribe header
UNSUBSCRIBE_TOKEN_MAX_AGE = 86400 * 100

PROFILE_STALE_MESSAGE = _(
    "Your profile was modified in another window: your changes here have not been saved. "
    "Copy the text you want to keep, then reload the page.",
)


def language(request: HttpRequest) -> HttpResponse:
    """Handle language selection and preference setting for users.

    This view processes language selection forms and updates user language preferences.
    For authenticated users, the language preference is saved to their member profile.
    For anonymous users, the language is stored in cookies and session.

    Args:
        request: The HTTP request object containing user data and form submission.

    Returns:
        HttpResponse: Either a rendered language selection form (GET) or a redirect
                     response after successful language change (POST).

    Note:
        Language changes are immediately activated and stored in the session.
        Authenticated users have their preference saved to the database.

    """
    # Determine current language based on user authentication status
    current_language = request.user.member.language if request.user.is_authenticated else get_language()

    # Process form submission for language change
    if request.method == "POST":
        form = LanguageForm(request.POST, current_language=current_language)
        if form.is_valid():
            language = form.cleaned_data["language"]

            # Activate the new language and store in session
            activate(language)
            request.session["django_language"] = language
            response = HttpResponseRedirect("/")

            # Save language preference for authenticated users
            if request.user.is_authenticated:
                request.user.member.language = language
                request.user.member.save()
            else:
                # Set language cookie for anonymous users
                response.set_cookie(
                    conf_settings.LANGUAGE_COOKIE_NAME,
                    language,
                    max_age=conf_settings.LANGUAGE_COOKIE_AGE,
                    path=conf_settings.LANGUAGE_COOKIE_PATH,
                    domain=conf_settings.LANGUAGE_COOKIE_DOMAIN,
                    secure=conf_settings.SESSION_COOKIE_SECURE or None,
                    httponly=False,
                    samesite=conf_settings.SESSION_COOKIE_SAMESITE,
                )
            return response
    else:
        # Display language selection form for GET requests
        form = LanguageForm(current_language=current_language)

    if request.user.is_authenticated:
        context = get_context(request)
    else:
        context = {"effective_version": request.association.get("assoc_version", LATEST_AVAILABLE_VERSION)}
    context["form"] = form
    return render(request, "larpmanager/member/language.html", context)


def _save_profile(request: HttpRequest, context: dict, form: ProfileForm, member: Member) -> HttpResponseRedirect:
    """Perform profile save and checks for after-save redirects."""
    clear_draft(member, draft_element_key(context, "profile", member))

    profile = form.save()
    save_log(context, Member, profile, profile.uuid)

    # Update membership status
    membership = context["membership"]
    membership.compiled = True
    if membership.status == MembershipStatus.EMPTY:
        membership.status = MembershipStatus.JOINED
    membership.save()
    save_log(context, Membership, membership, None, operation_type=LogOperationType.UPDATE)
    queue_profile_invoices(profile, context["association_id"])

    activate(profile.language)

    message = _("Personal data updated!")

    # Check if membership workflow is needed
    if "membership" in context["features"] and membership.status in [
        MembershipStatus.EMPTY,
        MembershipStatus.JOINED,
    ]:
        message += " " + _("Last step, please upload your membership application.")
        messages.success(request, message)
        return redirect("membership")

    # Redirect to payment page if a registration has outstanding payment alert
    if "payment" in context["features"]:
        alert_registrations = Registration.objects.filter(
            member=member, alert=True, run__event__association_id=context["association_id"]
        )
        if alert_registrations:
            message = _("To confirm your registration, please pay the amount indicated.")
            messages.success(request, message)
            return redirect("accounting_registration", registration_uuid=alert_registrations.first().uuid)

    # Redirect to first registration with a pending action (e.g. create your character)
    my_regs = get_member_registrations(member, context["association_id"])
    for registration in build_registration_list(member, my_regs, context["association_id"], membership):
        for character_action in registration.run.status.get("character_actions") or []:
            if character_action.get("status_type") == "todo":
                messages.success(request, message)
                return redirect(character_action["url"])

    messages.success(request, message)
    return redirect("home")


def _profile_ajax(request: HttpRequest, context: dict, member: Member) -> JsonResponse:
    """Stash the profile form as a staging draft, without touching the real record."""
    return save_draft_from_request(request, context, "profile", member)


@login_required
def profile(request: HttpRequest) -> Any:
    """Display and manage user profile information.

    Handles profile editing, privacy settings, and personal information updates,
    including avatar management, membership status updates, and navigation
    to membership application process when required.
    """
    context = get_context(request)
    if context["association_id"] == 0:
        return HttpResponseRedirect("/")

    member = context["member"]
    members_fields = context["members_fields"]

    context["auto_save"] = 1
    init_auto_save(context, member)

    # Auto-save posts the whole form in background: answer in json, without redirect
    if request.method == "POST" and context.get("auto_save") and request.POST.get("ajax") == "1":
        return _profile_ajax(request, context, member)

    if request.method == "GET":
        context["auto_save_draft"] = pop_draft(member, draft_element_key(context, "profile", member), member.updated)

    # Handle POST request (form submission)
    if request.method == "POST":
        form = ProfileForm(request.POST, request.FILES, instance=member, context=context)
        if is_stale(context, request, member):
            messages.error(request, PROFILE_STALE_MESSAGE)
        elif form.is_valid():
            return _save_profile(request, context, form, member)

    # Handle GET request (display form)
    else:
        form = ProfileForm(instance=member, context=context)

    context.update(
        {
            "form": form,
            "member": member,
            "disable_join": True,
        },
    )

    context["custom_text"] = get_association_text(context["association_id"], AssociationTextType.PROFILE)

    # Add avatar form only if profile upload is enabled
    if "profile" in members_fields:
        context["avatar_form"] = AvatarForm()

    # Add profile URL only if profile image exists
    if member.profile_thumb:
        context["profile"] = member.profile_thumb.url

    # Add vote configuration only if voting is enabled
    if "vote" in context["features"]:
        context["vote_open"] = get_association_config(
            context["membership"].association_id, "vote_open", context=context
        )

    return render(request, "larpmanager/member/profile.html", context)


@login_required
def profile_upgrade(request: HttpRequest) -> HttpResponse:
    """Let a member opt in to the latest interface for the current association."""
    context = get_context(request)
    if context["association_id"] == 0:
        return HttpResponseRedirect("/")

    assoc_version = context.get("assoc_version", LATEST_AVAILABLE_VERSION)

    if assoc_version >= LATEST_AVAILABLE_VERSION or context.get("effective_version") >= LATEST_AVAILABLE_VERSION:
        return redirect("profile")

    if request.method == "POST":
        save_single_config(context["member"], "interface_version", str(LATEST_AVAILABLE_VERSION))
        messages.success(request, _("You are now using the latest interface version."))
        return redirect("profile")

    context["latest_version"] = LATEST_AVAILABLE_VERSION
    context["latest_version_description"] = next(
        (version["description"] for version in VERSIONS if version["number"] == LATEST_AVAILABLE_VERSION),
        "",
    )
    return render(request, "larpmanager/member/profile_upgrade.html", context)


def load_profile(request: HttpRequest, img: Any, ext: str) -> JsonResponse:  # noqa: ARG001
    """Save uploaded profile image and return thumbnail URL."""
    # Generate unique filename and save to member profile
    n_path = f"member/{request.user.member.pk}_{uuid4().hex}.{ext}"
    request.user.member.profile = n_path
    request.user.member.save()

    # Return success response with thumbnail URL
    return JsonResponse({"res": "ok", "src": request.user.member.profile_thumb.url})


@login_required
def profile_upload(request: HttpRequest) -> JsonResponse:
    """Handle profile image upload for authenticated users.

    This function processes POST requests containing profile image uploads,
    validates the uploaded file, saves it to storage with a unique filename,
    and updates the user's member profile.

    Args:
        request (HttpRequest): HTTP request object containing POST data and
            uploaded image file in the 'image' field.

    Returns:
        JsonResponse: JSON response containing:
            - "res": "ok" on success, "ko" on failure
            - "src": URL of the uploaded image thumbnail on success

    Note:
        Requires authenticated user with associated member object.
        Only accepts POST requests with valid image files.

    """
    # Only accept POST requests
    if request.method != "POST":
        return JsonResponse({"res": "ko"})

    # Validate uploaded image using form
    form = AvatarForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({"res": "ko"})

    img = form.cleaned_data["image"]
    if not img:
        return JsonResponse({"res": "ko"})

    try:
        img_data = normalize_profile_image(img.read())
    except (OSError, UnidentifiedImageError, ValueError):
        logger.exception("Failed to normalize profile image for member %s", request.user.member.pk)
        return JsonResponse(
            {
                "res": "ko",
                "error": str(_("The image file appears to be corrupted or invalid. Please try a different photo.")),
            },
        )

    n_path = organization_path(f"member/{request.user.member.pk}_{uuid4().hex}.jpg")

    path = default_storage.save(n_path, ContentFile(img_data))
    request.user.member.profile = path
    request.user.member.save()
    update_member_event_character_cache(request.user.member)
    return JsonResponse(
        {
            "res": "ok",
            "src": request.user.member.profile_thumb.url,
            "base_updated": f"{request.user.member.updated.timestamp():.6f}",
        },
    )


@login_required
def profile_rotate(request: HttpRequest, rotation_angle: int) -> JsonResponse:
    """Rotate user's profile image 90 degrees clockwise or counterclockwise.

    Args:
        request: Django HTTP request object containing authenticated user
        rotation_angle: Rotation direction indicator (1 for clockwise, any other value for counterclockwise)

    Returns:
        JsonResponse: Contains status ('ok'/'ko') and optionally the new thumbnail URL
            - Success: {"res": "ok", "src": "<thumbnail_url>"}
            - Failure: {"res": "ko"}

    Raises:
        IOError: If image file cannot be opened or saved
        AttributeError: If user has no associated member or profile

    """
    # Get the current profile image path
    path = str(request.user.member.profile)
    if not path:
        return JsonResponse({"res": "ko"})

    # Rotate the stored image and point the profile to the rotated copy
    try:
        request.user.member.profile = rotate_stored_image(path, rotation_angle, request.user.member.pk)
    except (OSError, UnidentifiedImageError):
        logger.exception("Failed to rotate profile image")
        return JsonResponse({"res": "ko"})
    request.user.member.save()
    update_member_event_character_cache(request.user.member)

    # Return success response with thumbnail URL
    return JsonResponse(
        {
            "res": "ok",
            "src": request.user.member.profile_thumb.url,
            "base_updated": f"{request.user.member.updated.timestamp():.6f}",
        },
    )


@login_required
def profile_privacy(request: HttpRequest) -> HttpResponse:
    """Display user's privacy profile page with membership information.

    Shows the user's privacy settings and their active memberships,
    excluding empty and revoked memberships.

    Args:
        request: The HTTP request object containing user information.

    Returns:
        HttpResponse: Rendered privacy template with user context and memberships.

    """
    # Get default user context for the request
    context = get_context(request)

    # Add member-specific data to context
    context.update(
        {
            "member": request.user.member,
            # Get active memberships, excluding empty and revoked ones
            "joined": request.user.member.memberships.exclude(status=MembershipStatus.EMPTY).exclude(
                status=MembershipStatus.REWOKED,
            ),
        },
    )

    # Render and return the privacy template with context
    return render(request, "larpmanager/member/privacy.html", context)


@login_required
def profile_privacy_rewoke(request: HttpRequest, slug: str) -> HttpResponse:
    """Revoke data sharing permission for a user's membership in an association.

    Sets the membership status to EMPTY, effectively removing data sharing consent
    for the user's membership in the specified association.

    Args:
        request: The HTTP request object containing user information
        slug: The URL slug identifier for the association

    Returns:
        HttpResponse: Redirect to the profile_privacy page

    Raises:
        Http404: When association or membership is not found, or other errors occur

    """
    # Initialize context with default user data
    context = get_context(request)
    context.update({"member": request.user.member})

    try:
        # Retrieve the association by slug
        association = Association.objects.get(slug=slug)

        # Get the user's membership for this association
        membership = Membership.objects.get(association=association, member=request.user.member)

        # Revoke data sharing by setting status to EMPTY
        membership.status = MembershipStatus.EMPTY
        membership.save()

        # Notify user of successful operation
        messages.success(request, _("Data share removed successfully!"))
    except Exception as err:
        # Handle any errors by raising 404
        msg = "error in performing request"
        raise Http404(msg) from err

    # Redirect back to privacy settings page
    return redirect("privacy")


@login_required
def membership(request: HttpRequest) -> HttpResponse:
    """User interface for managing their own membership status.

    Handles membership applications, renewals, and membership-related
    form submissions for individual users.

    Args:
        request: The HTTP request object containing user and POST data.

    Returns:
        HttpResponse: Rendered membership template or redirect response.

    Raises:
        Http404: If membership status is invalid for the requested operation.

    """
    # Initialize context with default user context
    context = get_context(request)

    # Get user's membership record for current association
    el = get_user_membership(request.user.member, context["association_id"])

    # Redirect to profile if membership compilation is incomplete
    if not el.compiled:
        return redirect("profile")

    if request.method == "POST":
        # Validate membership status allows form submission
        if el.status not in [MembershipStatus.EMPTY, MembershipStatus.JOINED, MembershipStatus.UPLOADED]:
            msg = "wrong membership"
            raise Http404(msg)

        # Second pass - confirmation after file upload
        if el.status == MembershipStatus.UPLOADED:
            form = MembershipConfirmForm(request.POST, request.FILES)
            if form.is_valid():
                # Mark membership as submitted and send confirmation
                el.status = MembershipStatus.SUBMITTED
                el.save()
                save_log(context, Membership, el, None, operation_type=LogOperationType.UPDATE)
                send_membership_confirm(request, el)

                # Show success message and redirect to home
                mes = _("Your membership application was successfully submitted!")
                messages.success(request, mes)
                return redirect("home")

        # First pass - initial file upload
        else:
            form = MembershipRequestForm(request.POST, request.FILES, instance=el)
            if form.is_valid():
                # Save form data and update status to uploaded
                form.save()
                save_log(context, Membership, el, None, operation_type=LogOperationType.UPDATE)
                el.status = MembershipStatus.UPLOADED
                el.save()

                # Prepare confirmation form and file paths for template
                form = MembershipConfirmForm()
                context["doc_path"] = el.get_document_filepath().lower()
                context["req_path"] = el.get_request_filepath().lower()

    else:
        # Reset status if returning from uploaded state
        if el.status == MembershipStatus.UPLOADED:
            el.status = MembershipStatus.JOINED
            el.save()

        # Initialize form with current membership data
        form = MembershipRequestForm(instance=el)

    # Add core membership data to context
    context.update({"form": form})

    # Add fiscal code calculation if feature is enabled
    if "fiscal_code_check" in context["features"]:
        context.update(calculate_fiscal_code(context["member"]))

    # Check if membership fee has been paid for current year
    context["year"] = timezone.localdate().year
    context["fee_payed"] = AccountingItemMembership.objects.filter(
        association_id=context["association_id"],
        year=context["year"],
        member_id=context["member"].id,
    ).exists()

    # Add statute text and standalone fee payment availability for accepted memberships
    if el.status == MembershipStatus.ACCEPTED:
        context["statute"] = get_association_text(context["association_id"], AssociationTextType.STATUTE)
        context["fee_registered"] = has_upcoming_registration_this_year(context["member"], context["association_id"])
        context["vote_open"] = is_membership_vote_open(context["association_id"], context)
        context["fee_payable"] = not context["fee_payed"] and (
            context["fee_registered"]
            or context["vote_open"]
            or is_membership_grazing(context["association_id"], context)
        )

    # Disable join functionality for this view
    context["disable_join"] = True

    return render(request, "larpmanager/member/membership.html", context)


@login_required
def membership_request(request: HttpRequest) -> HttpResponse:
    """Handle membership request display for the current user."""
    context = get_context(request)
    return get_membership_request(context, context["member"])


@login_required
def membership_request_test(request: HttpRequest) -> HttpResponse:
    """Render membership request test PDF template."""
    context = get_context(request)
    return render(request, "pdf/membership/request.html", context)


def _get_public_larp_history(member: Member, association_id: int) -> list[Registration]:
    """Return member's active registrations in the association, each with its characters (uuid -> name)."""
    registrations = list(
        Registration.objects.filter(
            cancellation_date__isnull=True,
            member=member,
            run__event__association_id=association_id,
        )
        .order_by("-run__end")
        .select_related("run", "run__event")
        .prefetch_related(Prefetch("rcrs", queryset=RegistrationCharacterRel.objects.select_related("character")))
    )
    for registration in registrations:
        # Use custom name if available, otherwise use character name
        registration.chars = {
            rcr.character.uuid: rcr.custom_name or rcr.character.name
            for rcr in registration.rcrs.all()
            if rcr.character
        }
    return registrations


@login_required
def public(request: HttpRequest, slug: str) -> HttpResponse:
    """Display public member profile information.

    Shows publicly visible member data while respecting privacy settings,
    including badges, registration history, and character information
    based on association configuration and feature availability.

    Args:
        request: HTTP request object containing user and association context
        slug: Member UUID slug to display profile for

    Returns:
        HttpResponse: Rendered public member profile page

    Raises:
        Http404: If member not found or has no membership in the current association

    """
    # Initialize context with user data and fetch member information
    context = get_context(request)
    context["member_public"] = get_member_uuid(slug)

    # Verify member has membership in current association
    if not Membership.objects.filter(
        member=context["member_public"],
        association_id=context["association_id"],
    ).exists():
        msg = "no membership"
        raise Http404(msg)

    # Add badges if badge feature is enabled for association
    if "badge" in context["features"]:
        context["badges"] = [
            badge.show()
            for badge in context["member_public"]
            .badges.filter(association_id=context["association_id"])
            .order_by("number")
        ]

    # Add LARP history if enabled in association configuration
    if get_association_config(context["association_id"], "player_larp_history"):
        context["regs"] = _get_public_larp_history(context["member_public"], context["association_id"])

    # Validate and mark social contact as URL if valid
    validate = URLValidator()
    if context["member_public"].social_contact:
        try:
            validate(context["member_public"].social_contact)
            context["member_public"].contact_url = True
        except ValidationError as e:
            logger.debug("Social contact validation failed for member=%s: %s", slug, e)

    return render(request, "larpmanager/member/public.html", context)


@login_required
def chats(request: HttpRequest) -> HttpResponse:
    """Render chat list page for the current user."""
    # Check if user has access to chat feature
    context = get_context(request)
    check_association_feature(request, context, "chat")

    # Add user's contacts ordered by last message timestamp
    context.update(
        {
            "list": Contact.objects.filter(me=request.user.member, association_id=context["association_id"]).order_by(
                "-last_message",
            ),
        },
    )

    return render(request, "larpmanager/member/chats.html", context)


@login_required
def chat(request: HttpRequest, slug: str) -> Any:
    """Handle chat functionality between members.

    Manages message exchange, conversation history, and chat permissions
    within the association context for member-to-member communication.
    """
    context = get_context(request)
    check_association_feature(request, context, "chat")

    # Get other user, only among the members of the association
    context["member_public"] = get_assoc_member(slug, context["association_id"])
    member_id = context["member_public"].id

    my_member_id = context["member"].id
    if member_id == my_member_id:
        messages.success(request, _("You can't send messages to yourself!"))
        return redirect("home")

    channel = get_channel(member_id, my_member_id)
    if request.method == "POST":
        tx = request.POST.get("text", "")
        if len(tx) > 0:
            ChatMessage(
                sender_id=my_member_id,
                receiver_id=member_id,
                channel=channel,
                message=tx,
                association_id=context["association_id"],
            ).save()
            your_contact = get_contact(member_id, my_member_id, context["association_id"])
            if not your_contact:
                your_contact = Contact(
                    me_id=member_id,
                    you_id=my_member_id,
                    channel=get_channel(my_member_id, member_id),
                    association_id=context["association_id"],
                )
            your_contact.num_unread += 1
            your_contact.last_message = timezone.now()
            your_contact.save()
            mine_contact = get_contact(my_member_id, member_id, context["association_id"])
            if not mine_contact:
                mine_contact = Contact(
                    me_id=my_member_id,
                    you_id=member_id,
                    channel=get_channel(my_member_id, member_id),
                    association_id=context["association_id"],
                )
            mine_contact.last_message = timezone.now()
            mine_contact.save()
            messages.success(request, _("Message sent!"))
            return redirect(request.path_info)

    mine_contact = get_contact(my_member_id, member_id, context["association_id"])
    if mine_contact:
        mine_contact.num_unread = 0
        mine_contact.save()
    context["list"] = ChatMessage.objects.filter(channel=channel, association_id=context["association_id"]).order_by(
        "-created",
    )
    return render(request, "larpmanager/member/chat.html", context)


@login_required
def badges(request: HttpRequest) -> HttpResponse:
    """Display list of badges for the current association."""
    # Verify user has permission to view badges feature
    context = get_context(request)
    check_association_feature(request, context, "badge")
    context.update({"badges": []})

    # Fetch and add badges to context, ordered by number
    for badge in Badge.objects.filter(association_id=context["association_id"]).order_by("number"):
        context["badges"].append(badge.show())

    # Set page identifier and render template
    context["page"] = "badges"
    return render(request, "larpmanager/general/badges.html", context)


@login_required
def badge(request: HttpRequest, badge_uuid: str) -> HttpResponse:
    """Display a badge with shuffled member list."""
    context = get_context(request)
    check_association_feature(request, context, "badge")
    badge = get_badge(context, badge_uuid)

    # Initialize context with badge data
    context.update({"badge": badge.show(), "list": []})

    # Collect all badge members
    for el in badge.members.all():
        context["list"].append(el)

    # Shuffle members using deterministic daily seed
    v = timezone.localdate() - date(1970, 1, 1)
    random.Random(v.days).shuffle(context["list"])  # noqa: S311

    return render(request, "larpmanager/general/badge.html", context)


@login_required
def leaderboard(request: HttpRequest, page: int = 1) -> HttpResponse:
    """Display paginated leaderboard of members with badge scores.

    This view renders a paginated leaderboard showing members ranked by their
    badge scores. Requires the 'badge' feature to be enabled for the association.

    Args:
        request: Django HTTP request object containing user and association data
        page: Page number for pagination, defaults to 1. Will be clamped to valid range.

    Returns:
        HttpResponse: Rendered leaderboard page with member rankings and pagination

    Raises:
        PermissionDenied: If the 'badge' feature is not enabled for the association

    """
    # Check if badge feature is enabled for the association
    context = get_context(request)
    check_association_feature(request, context, "badge")

    # Get sorted list of members with their badge scores
    member_list = get_leaderboard(context["association_id"])

    # Configure pagination settings
    num_el = 25
    num_pages = math.ceil(len(member_list) / num_el)

    # Normalize page number to valid range
    if page < 0:
        page = 1
    page = min(page, num_pages)

    # Build context with pagination data
    context.update(
        {
            "pages": member_list[(page - 1) * num_el : page * num_el],
            "num_pages": num_pages,
            "number": page,
            "previous_page_number": page - 1,
            "next_page_number": page + 1,
        },
    )

    # Set page identifier for template
    context["page"] = "leaderboard"
    return render(request, "larpmanager/general/leaderboard.html", context)


def _unsubscribe_org(request: HttpRequest, email: str, association: Association) -> dict:
    member = None
    mb = None
    try:
        member = Member.objects.get(email=email)
        mb = get_user_membership(member, association.id)
        mb.newsletter = NewsletterChoices.NO
        mb.save()
    except Member.DoesNotExist:
        pass
    has_regs = Registration.objects.filter(
        member__email=email,
        run__event__association=association,
        cancellation_date__isnull=True,
        deleted__isnull=True,
    ).exists()
    if member and mb:
        save_log(
            {"member": member, "association_id": association.id},
            Membership,
            mb,
            mb.id,
            info=f"unsubscribe ip:{get_client_ip(request)}",
        )
    return {"done": True, "is_org": True, "has_registrations": has_regs}


def _unsubscribe_global(request: HttpRequest, email: str) -> dict:
    newsletter, _ = LarpManagerNewsletter.objects.get_or_create(email=email)
    newsletter.status = NewsletterStatus.UNSUBSCRIBED
    newsletter.save()
    try:
        member = Member.objects.get(email=email)
        save_log(
            {"member": member, "association_id": None},
            LarpManagerNewsletter,
            newsletter,
            newsletter.id,
            info=f"unsubscribe ip:{get_client_ip(request)}",
        )
    except Member.DoesNotExist:
        pass
    return {"done": True, "is_org": False}


def _unsubscribe_token(token: str) -> tuple[str, Association | None] | None:
    """Resolve a signed unsubscribe token into an email and its association, or None."""
    try:
        token = bytes.fromhex(token).decode()
        # Mailbox providers require the List-Unsubscribe url to keep working on old messages
        data = signing.loads(token, salt="unsubscribe", max_age=UNSUBSCRIBE_TOKEN_MAX_AGE)
    except (ValueError, signing.BadSignature):
        return None

    email = data.get("email", "")
    association_slug = data.get("association_slug")
    if not association_slug:
        return email, None

    try:
        return email, Association.objects.get(slug=association_slug)
    except Association.DoesNotExist:
        return None


@csrf_exempt
@require_POST
def unsubscribe_one_click(request: HttpRequest, token: str = "") -> HttpResponse:
    """Handle the RFC 8058 one-click post sent by mail clients.

    This endpoint exists only for the List-Unsubscribe-Post header, which
    carries no CSRF token, so it is kept apart from the confirmation form:
    the ordinary unsubscribe page keeps its CSRF protection.
    """
    # The signed token is the real authorisation: clients that post an empty or a
    # differently cased body still get unsubscribed, since a refusal would be reported
    # to the mailbox provider as a failed unsubscribe and hurt the sender reputation
    body_value = request.POST.get("List-Unsubscribe", "")
    if body_value and body_value.strip().lower() != "one-click":
        return HttpResponseBadRequest()

    resolved = _unsubscribe_token(token)
    if not resolved:
        return render(request, "larpmanager/general/unsubscribe.html", {"error": True})

    email, association = resolved
    ctx = _unsubscribe_org(request, email, association) if association else _unsubscribe_global(request, email)
    return render(request, "larpmanager/general/unsubscribe.html", ctx)


def unsubscribe(request: HttpRequest, token: str = "") -> HttpResponse:
    """Unsubscribe user from newsletter communications via signed token link."""
    if not token:
        return redirect("home")

    resolved = _unsubscribe_token(token)
    if not resolved:
        return render(request, "larpmanager/general/unsubscribe.html", {**get_optional_context(request), "error": True})

    email, association = resolved

    if request.method == "POST" and request.POST.get("confirm"):
        ctx = _unsubscribe_org(request, email, association) if association else _unsubscribe_global(request, email)
        return render(request, "larpmanager/general/unsubscribe.html", {**get_optional_context(request), **ctx})

    has_regs = (
        Registration.objects.filter(
            member__email=email,
            run__event__association=association,
            cancellation_date__isnull=True,
            deleted__isnull=True,
        ).exists()
        if association
        else False
    )
    ctx = {"email": email, "is_org": bool(association), "has_registrations": has_regs}
    return render(request, "larpmanager/general/unsubscribe.html", {**get_optional_context(request), **ctx})


def _get_vote_candidates(context: dict) -> list[Member]:
    """Return the candidates configured by the association, ignoring the ids that are not valid."""
    config = get_association_config(context["association_id"], "vote_candidates", context=context)
    candidate_ids = [int(el) for el in config.split(",") if el.strip().isdecimal()]
    return list(Member.objects.filter(pk__in=candidate_ids))


def _save_votes(request: HttpRequest, context: dict) -> None:
    """Register the votes submitted by the member, if their number is within the configured limits."""
    chosen = [candidate for candidate in context["candidates"] if request.POST.get(f"vote_{candidate.uuid}")]
    if not context["vote_min"] <= len(chosen) <= context["vote_max"]:
        limits = ((_("Minimum number of votes:"), "vote_min"), (_("Maximum number of votes:"), "vote_max"))
        messages.error(request, " ".join(f"{label} {context[key]}." for label, key in limits))
        return

    try:
        with transaction.atomic():
            for number, candidate in enumerate(chosen, start=1):
                Vote.objects.create(
                    member=context["member"],
                    association_id=context["association_id"],
                    year=context["year"],
                    number=number,
                    candidate=candidate,
                )
    except IntegrityError:
        # The votes of a concurrent submission are already registered
        logger.warning("Votes already registered for member %s", context["member"].id)


@login_required
def vote(request: HttpRequest) -> HttpResponse:
    """Handle voting functionality for association members.

    Manages voting processes, ballot submissions, and vote counting
    for association governance and decision-making.

    Args:
        request: The HTTP request object containing user and session data.

    Returns:
        HttpResponse: Rendered voting page or redirect response.

    Raises:
        PermissionDenied: If user doesn't have voting feature access.
        ValidationError: If voting configuration is invalid.

    """
    # Verify user has access to voting feature
    context = get_context(request)
    check_association_feature(request, context, "vote")

    # Set current year for membership and voting validation
    context["year"] = timezone.localdate().year

    # Check if membership payment is required and completed
    if "membership" in context["features"]:
        if context["membership"].status != MembershipStatus.ACCEPTED:
            messages.error(request, _("You must be an approved member to vote."))
            return redirect("membership")
        que = AccountingItemMembership.objects.filter(association_id=context["association_id"], year=context["year"])
        if not que.filter(member_id=context["member"].id).exists():
            messages.error(request, _("You must complete payment of membership dues in order to vote!"))
            return redirect("accounting_membership")

    # Check if user has already voted this year
    que = Vote.objects.filter(member=context["member"], association_id=context["association_id"], year=context["year"])
    if que.exists():
        context["done"] = True
        return render(request, "larpmanager/member/vote.html", context)

    # Retrieve voting configuration from association settings
    association_id = context["association_id"]

    context["vote_open"] = get_association_config(association_id, "vote_open", context=context)
    context["vote_min"] = int(get_association_config(association_id, "vote_min", context=context) or 1)
    context["vote_max"] = int(get_association_config(association_id, "vote_max", context=context) or 1)
    context["candidates"] = _get_vote_candidates(context)

    # Process vote submission if POST request
    if request.method == "POST" and context["vote_open"]:
        _save_votes(request, context)
        return redirect(request.path_info)

    # Randomize candidate order to prevent position bias
    random.shuffle(context["candidates"])

    return render(request, "larpmanager/member/vote.html", context)


# ## DELEGATED ###


@login_required
def delegated(request: HttpRequest) -> HttpResponse:
    """Manage delegated member accounts for parent-child member relationships.

    Allows parent members to create and switch between delegated child accounts,
    useful for managing family memberships or multiple personas. Supports
    bidirectional switching between parent and delegated accounts with
    proper authentication handling.

    Args:
        request: HTTP request object with authenticated user

    Returns:
        HttpResponse: Rendered delegated accounts page or redirect after login switch

    Side effects:
        - May create new delegated user accounts
        - Logs user in as different member (parent or child)
        - Disconnects last login update signal temporarily

    """
    # Ensure delegated members feature is enabled
    context = get_context(request)
    check_association_feature(request, context, "delegated_members")

    # Handle delegated user trying to return to parent account
    if request.user.member.parent:
        if request.method == "POST":
            message = _("You are now logged in with your main account:") + " " + str(request.user.member.parent)
            return _switch_account(request, request.user.member.parent.user, message)
        # Show option to return to parent account
        return render(request, "larpmanager/member/delegated.html", context)

    # Retrieve all delegated child accounts for this parent
    context["list"] = Member.objects.filter(parent=request.user.member)
    del_dict = {el.uuid: el for el in context["list"]}

    # Process POST requests for account switching or creation
    if request.method == "POST":
        account_login = request.POST.get("account")
        # Handle switching to an existing delegated account
        if account_login:
            account_login = str(account_login)
            if account_login not in del_dict:
                msg = f"delegated account not found: {account_login}"
                raise Http404(msg)
            delegated = del_dict[account_login]
            message = _("You are now logged in with the delegate account:") + " " + str(delegated)
            return _switch_account(request, delegated.user, message)

        # Handle creating a new delegated account
        form = ProfileForm(request.POST, context=context)
        if form.is_valid():
            data = form.cleaned_data
            # Generate unique username and email for delegated account
            username = f"{data['name']}_{data['surname']}".lower()
            email = f"{username}@{delegated_email_domain()}"
            password = generate_id(32)
            user = User.objects.create_user(username=username, email=email, password=password)

            # Copy profile data to delegated member
            for field in data:
                setattr(user.member, field, data[field])
            # Link delegated member to parent
            user.member.parent = request.user.member
            user.member.save()

            # Mark membership as compiled for new delegated account
            mb = get_user_membership(user.member, context["association_id"])
            mb.compiled = True
            mb.save()

            messages.success(request, _("New delegate user added!"))
            return redirect("delegated")
    else:
        # Display form for creating new delegated account
        form = ProfileForm(context=context)

    context["form"] = form

    # Add accounting information for each delegated account
    for el in context["list"]:
        del_ctx = {
            "member": el,
            "association_id": context["association_id"],
            "features": context["features"],
        }
        info_accounting(del_ctx)
        el.context = del_ctx
    return render(request, "larpmanager/member/delegated.html", context)


def get_user_backend() -> str:
    """Return the authentication backend path for allauth."""
    return "allauth.account.auth_backends.AuthenticationBackend"


def _switch_backend() -> str:
    """Return the first configured backend able to load any user by id, used to switch accounts."""
    for backend_path in conf_settings.AUTHENTICATION_BACKENDS:
        if issubclass(import_string(backend_path), ModelBackend):
            return backend_path
    msg = "No ModelBackend subclass in AUTHENTICATION_BACKENDS"
    raise ImproperlyConfigured(msg)


def _switch_account(request: HttpRequest, target_user: User, success_message: str) -> HttpResponse:
    """Switch to a different user account (parent or delegated).

    Args:
        request: HTTP request from current user
        target_user: User object to switch to
        success_message: Message to display after successful switch

    Returns:
        Redirect to home page after switching accounts
    """
    # Disable last login update to avoid tracking when switching accounts
    user_logged_in.disconnect(update_last_login, dispatch_uid="update_last_login")
    try:
        # Log in as the target user with a configured model backend, since delegated users
        # have no EmailAddress records and a backend missing from the settings ends the session
        if not login_switched_account(request, target_user, _switch_backend()):
            messages.error(request, _("The password of your main account changed, please log in again"))
            return redirect("login")
        # Explicitly save the session to ensure login persists
        request.session.save()
    finally:
        # Re-enable last login update signal
        user_logged_in.connect(update_last_login, dispatch_uid="update_last_login")

    messages.success(request, success_message)
    return redirect("home")


@login_required
def registrations(request: HttpRequest) -> HttpResponse:
    """Display user's registrations with status information.

    Retrieves and displays all registrations for the current user within their
    association, including status information and related data for optimization.

    Args:
        request (HttpRequest): The HTTP request object containing user and
            association information.

    Returns:
        HttpResponse: Rendered template displaying the user's registrations
            with status and related information.

    """
    context = get_context(request)
    my_regs = get_member_registrations(context["member"], context["association_id"])
    context["registration_list"] = build_registration_list(
        context["member"], my_regs, context["association_id"], context["membership"]
    )
    return render(request, "larpmanager/member/registrations.html", context)


@login_required
def characters(request: HttpRequest) -> HttpResponse:
    """Display user's characters grouped by campaign with status and last event.

    Retrieves and displays all characters assigned to the current user within their
    association, grouped by campaign (event or parent event). Shows character status
    (active/inactive) and links to the last event where the character was played.

    Args:
        request (HttpRequest): The HTTP request object containing user and
            association information.

    Returns:
        HttpResponse: Rendered template displaying the user's characters
            grouped by campaign.

    """
    context = get_context(request)

    # Get all assignments of characters to the user
    my_character_rels = (
        RegistrationCharacterRel.objects.filter(
            registration__member=context["member"],
            registration__run__event__association_id=context["association_id"],
            registration__cancellation_date__isnull=True,
        )
        .select_related("character", "registration__run")
        .order_by("-registration__run__end")
    )

    # Batch load character configs
    _configs_character_rels(my_character_rels)

    context["oneshots"] = [rel for rel in my_character_rels if not rel.character.player]

    campaigns = {}
    for rel in my_character_rels:
        if not rel.character.player:
            continue

        # Determine campaign: use parent if exists, otherwise the event itself
        character = rel.character
        event = character.event
        campaign = event.parent if event.parent_id else event
        if campaign.id not in campaigns:
            campaigns[campaign.id] = {
                "campaign": campaign,
                "characters": {},
                "event": event,
            }

        if character.id in campaigns[campaign.id]["characters"]:
            continue

        campaigns[campaign.id]["characters"][character.id] = rel

    context["campaigns"] = campaigns

    return render(request, "larpmanager/member/characters.html", context)


def _configs_character_rels(character_rels: list[RegistrationCharacterRel]) -> None:
    """Batch load character configs."""
    # Collect all character IDs
    char_ids = {rel.character.id for rel in character_rels}

    if not char_ids:
        return

    # Batch query for CharacterConfig
    configs_mapping = {}
    configs_query = CharacterConfig.objects.filter(character_id__in=char_ids).values_list(
        "character_id", "name", "value"
    )
    for character_id, name, value in configs_query:
        if character_id not in configs_mapping:
            configs_mapping[character_id] = {}
        configs_mapping[character_id][name] = value

    for rel in character_rels:
        rel.character.configs_dict = configs_mapping.get(rel.character_id, {})


def _knows_password(user: User) -> bool:
    """Check if the user has a password they know: social logins have none, delegated accounts a random one."""
    return user.has_usable_password() and not user.member.parent_id


def _is_password_right(user: User, password: str) -> bool:
    """Check the password without renewing its hash, as User.check_password does: it would end the session."""
    return check_password(password, user.password)


def _confirm_identity(user: User, password: str, token: str) -> bool:
    """Check an OTP code of the user, along with their password if they know it."""
    if _knows_password(user) and not _is_password_right(user, password):
        return False
    return match_token(user, token) is not None


def _enroll_device(request: HttpRequest, form: OTPConfirmForm, pending: TOTPDevice) -> bool:
    """Confirm the pending device if the password, when asked, and the code are right."""
    if not form.is_valid():
        return False
    if "password" in form.fields and not _is_password_right(request.user, form.cleaned_data["password"]):
        user_login_failed.send(sender=__name__, credentials={"username": request.user.username}, request=request)
        form.add_error("password", _("Wrong password"))
        return False
    if not pending.verify_token(form.cleaned_data["token"]):
        messages.error(request, _("Invalid code, please try again"))
        return False
    pending.confirmed = True
    pending.save()
    otp_login(request, pending)
    return True


@login_required
def security(request: HttpRequest) -> HttpResponse:
    """Manage TOTP device setup and deletion for the current user."""
    context = get_context(request)

    confirmed_devices = list(TOTPDevice.objects.filter(user=request.user, confirmed=True))
    ask_password = _knows_password(request.user)

    if request.method == "POST":
        action = request.POST.get("action")
        credentials = {"username": request.user.username}
        if not AxesProxyHandler.is_allowed(request, credentials):
            return get_lockout_response(request, credentials=credentials)

        if action == "delete":
            if not _confirm_identity(request.user, request.POST.get("password", ""), request.POST.get("token", "")):
                user_login_failed.send(sender=__name__, credentials=credentials, request=request)
                messages.error(request, _("Wrong password or code, the device was not removed"))
                return redirect("security")
            device_id = request.POST.get("device_id")
            TOTPDevice.objects.filter(pk=device_id, user=request.user).delete()
            messages.success(request, _("Authenticator device removed"))
            return redirect("security")

        if action == "confirm":
            pending = TOTPDevice.objects.filter(user=request.user, confirmed=False).first()
            if pending is None:
                return redirect("security")
            form = OTPConfirmForm(request.POST, ask_password=ask_password)
            if _enroll_device(request, form, pending):
                messages.success(request, _("Authenticator app configured successfully"))
                return redirect("security")
            context["confirm_form"] = form
        else:
            context["confirm_form"] = OTPConfirmForm(ask_password=ask_password)
    else:
        TOTPDevice.objects.filter(user=request.user, confirmed=False).delete()
        context["confirm_form"] = OTPConfirmForm(ask_password=ask_password)

    if not confirmed_devices:
        pending = TOTPDevice.objects.get_or_create(user=request.user, name="default", confirmed=False)[0]
        img = qrcode.make(pending.config_url)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        qr_data = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        context["pending_device"] = pending
        context["qr_code_data"] = qr_data

    context["devices"] = confirmed_devices
    context["ask_password"] = ask_password
    return render(request, "larpmanager/member/security.html", context)


def otp_verify(request: HttpRequest) -> HttpResponse:
    """Second-step OTP verification after credential login."""
    if not request.session.get(OTP_PENDING_USER_SESSION_KEY):
        return redirect("login")

    user = get_otp_pending_user(request)
    if user is None:
        next_url = safe_local_url(end_otp_challenge(request)[0])
        messages.error(request, _("Your login has expired, please log in again"))
        return redirect_to_login(next_url, reverse("login")) if next_url else redirect("login")

    credentials = {"username": user.username}
    if not AxesProxyHandler.is_allowed(request, credentials):
        end_otp_challenge(request)
        return get_lockout_response(request, credentials=credentials)

    if request.method == "POST":
        form = OTPVerifyForm(request.POST)
        if form.is_valid():
            token = form.cleaned_data["token"]
            device = match_token(user, token)
            if device is not None:
                user.backend = get_user_backend()
                login(request, user)
                otp_login(request, device)
                next_url, data_lost = end_otp_challenge(request)
                if data_lost:
                    request.session[OTP_RESUMED_URL_SESSION_KEY] = next_url
                welcome_user(request, user)
                return redirect(next_url or conf_settings.LOGIN_REDIRECT_URL)
            user_login_failed.send(sender=__name__, credentials=credentials, request=request)
            form.add_error("token", _("Invalid code, please try again"))
    else:
        form = OTPVerifyForm()

    context = get_optional_context(request)
    context["form"] = form
    next_url = safe_local_url(request.session.get(OTP_NEXT_URL_SESSION_KEY))
    context["next_url"] = next_url if next_url != "/" else None
    context["data_lost"] = request.session.get(OTP_DATA_LOST_SESSION_KEY)
    return render(request, "registration/otp_verify.html", context)


def login_token_confirm(request: HttpRequest) -> HttpResponse:
    """Ask an anonymous visitor to confirm the account of a cross-subdomain login token.

    TokenAuthMiddleware stashes in the session a token not bound to this browser;
    it is consumed only on an explicit (CSRF protected) confirmation, so a link
    carrying someone else's token cannot log the visitor into that account unnoticed.
    """
    pending = request.session.get(PENDING_LOGIN_TOKEN_SESSION_KEY)
    try:
        token, next_url = pending
    except (TypeError, ValueError):
        request.session.pop(PENDING_LOGIN_TOKEN_SESSION_KEY, None)
        return redirect("/")
    next_url = safe_local_url(next_url) or "/"

    # Already logged in, or token expired / used / pointing to a missing user: drop it
    stored = read_session_token(token)
    user = User.objects.filter(pk=stored[0]).first() if stored else None
    if request.user.is_authenticated or user is None:
        request.session.pop(PENDING_LOGIN_TOKEN_SESSION_KEY, None)
        return redirect(next_url)

    if request.method == "POST":
        request.session.pop(PENDING_LOGIN_TOKEN_SESSION_KEY, None)
        consumed = consume_session_token(token)
        if "cancel" in request.POST:
            return redirect_to_login(next_url, reverse("login"))
        # Another request already used the token: only the one that consumed it logs in
        if not consumed:
            return redirect(next_url)
        welcome_user(request, user)
        login(request, user, backend=get_user_backend())
        restore_login_state(request, user, second_factor=stored[2], main_account=stored[3])
        return redirect(next_url)

    context = get_optional_context(request)
    context["token_user"] = user
    context["token_member"] = getattr(user, "member", None)
    return render(request, "registration/login_token_confirm.html", context)
