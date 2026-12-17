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

import ast
import json
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from django.conf import settings as conf_settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from PIL import Image, UnidentifiedImageError

from larpmanager.cache.character import clear_event_cache_all_runs, get_event_cache_all, update_event_cache_all
from larpmanager.cache.config import get_event_config, save_single_config
from larpmanager.cache.event_text import get_event_text
from larpmanager.cache.experience import get_event_exp_systems
from larpmanager.cache.question import get_character_dependencies, get_writing_field_names
from larpmanager.cache.writing import get_character_element_fields, get_writing_element_fields_batch
from larpmanager.forms.character import CharacterForm
from larpmanager.forms.member import AvatarForm
from larpmanager.forms.registration import RegistrationCharacterRelForm
from larpmanager.forms.writing import PlayerRelationshipForm
from larpmanager.mail.registration import notify_character_full_options
from larpmanager.models.event import EventTextType
from larpmanager.models.experience import AbilityExp
from larpmanager.models.form import QuestionApplicable
from larpmanager.models.miscellanea import PlayerRelationship
from larpmanager.models.registration import Registration, RegistrationCharacterRel
from larpmanager.models.writing import (
    Character,
    CharacterStatus,
    get_event_elements,
)
from larpmanager.templatetags.show_tags import get_tooltip
from larpmanager.utils.core.base import get_event_context
from larpmanager.utils.core.common import get_element, get_element_event, get_player_relationship
from larpmanager.utils.core.exceptions import SignupError
from larpmanager.utils.core.guard import experience_recalc_deferred
from larpmanager.utils.edit.autosave import (
    clear_draft,
    draft_element_key,
    init_auto_save,
    is_stale,
    pop_draft,
    save_draft_from_request,
    set_auto_save,
)
from larpmanager.utils.edit.backend import user_edit
from larpmanager.utils.io.pdf import has_pdf_customization
from larpmanager.utils.io.upload import normalize_profile_image
from larpmanager.utils.registrations.characters import (
    check_assign_character,
    check_character_maximum,
    check_character_payment_lock,
    get_character_full_options,
    get_character_new_full_options,
    get_character_new_full_options_error,
    get_character_option_ids,
    get_character_play_max,
    get_player_characters,
    get_player_signup,
)
from larpmanager.utils.registrations.status import registration_status
from larpmanager.utils.services.ability_tree import build_character_ability_tree
from larpmanager.utils.services.character import (
    _get_character_cache_id,
    check_missing_mandatory,
    get_char_check,
    get_character_relationships,
    get_character_sheet,
    get_character_sheet_factions,
    get_character_sheet_guilds,
    reset_campaign_character_status,
)
from larpmanager.utils.services.experience import (
    add_char_addit,
    build_exp_avail_by_system_from_addit,
    build_exp_context,
    calculate_character_experience_points,
    compute_exp_avail_by_system,
    get_ability_exclusive_labels,
    get_available_ability_exp,
    get_character_calls,
    get_current_ability_exp,
    get_event_calls,
    remove_char_ability,
)
from larpmanager.utils.services.writing import char_add_addit
from larpmanager.views.user.casting import casting_details, get_casting_preferences
from larpmanager.views.user.registration import init_form_submitted

logger = logging.getLogger(__name__)

CHARACTER_STALE_MESSAGE = _(
    "This character was modified in another window: your changes here have not been saved. "
    "Copy the text you want to keep, then reload the page.",
)

RELATIONSHIP_STALE_MESSAGE = _(
    "This relationship was modified in another window: your changes here have not been saved. "
    "Copy the text you want to keep, then reload the page.",
)

if TYPE_CHECKING:
    from larpmanager.forms.base import BaseModelForm


def character_view(request: HttpRequest, event_slug: str, character_uuid: str) -> HttpResponse:
    """Return character sheet for specified character in event run."""
    # Get event run context and verify status
    context = get_event_context(request, event_slug, include_status=True)

    # Validate character access permissions
    get_char_check(request, context, character_uuid)

    return _character_sheet(request, context)


def _character_sheet(request: HttpRequest, context: dict) -> HttpResponse:
    """Display character sheet with visibility and approval checks.

    This function handles the display of character sheets with proper visibility
    checks, approval validation, and contextual data preparation based on user
    permissions and character settings.

    Args:
        request: Django HTTP request object containing user session and metadata
        context: Context dictionary containing event, run, character data and permissions

    Returns:
        HttpResponse: Rendered character sheet template or redirect to gallery

    Raises:
        Redirect: When character visibility rules are violated or access is denied

    """
    # Enable screen mode for character sheet display
    context["screen"] = True

    # Check if characters are visible to regular users (non-staff)
    if "check" not in context and not context["show_character"]:
        messages.warning(request, _("Characters are not visible at the moment"))
        return redirect("event", event_slug=context["run"].get_slug())

    # Verify individual character visibility settings
    if "check" not in context and context["char"]["hide"]:
        messages.warning(request, _("Character not visible"))
        return redirect("gallery", event_slug=context["run"].get_slug())

    character_id = _get_character_cache_id(context)

    # Determine access level and load appropriate character data
    if "check" in context:
        # Load full character data for staff/admin users
        get_character_sheet(context)
        get_character_relationships(context)
        context["intro"] = get_event_text(context["event"].id, EventTextType.INTRO)
        check_missing_mandatory(context)
    else:
        context["char"].update(get_character_element_fields(context, character_id, only_visible=True))
        get_character_sheet_factions(context, only_visible=True)
        get_character_sheet_guilds(context, only_visible=True)

    # Load casting details and preferences if applicable
    casting_details(context)
    if context["casting_show_pref"] and not context["char"]["player_uuid"]:
        context["pref"] = get_casting_preferences(context["char"]["uuid"], context)

    # Set character approval configuration for template rendering
    context["approval"] = get_event_config(context["event"].id, "user_character_approval", context=context)

    context["show_full_pdf"] = has_pdf_customization(context["event"].id)

    return render(request, "larpmanager/event/character.html", context)


def character_external(request: HttpRequest, event_slug: str, code: str) -> HttpResponse:
    """Display character sheet via external access token.

    This function provides external access to character sheets when enabled for an event.
    It validates the access token and returns the character sheet view.

    Args:
        request: Django HTTP request object containing user session and metadata
        event_slug: Event slug identifier used to locate the specific event
        code: External access token for character authentication

    Returns:
        HttpResponse: Character sheet view rendered for the authenticated character

    Raises:
        Http404: If external access is disabled for the event or if the provided
                access token is invalid or doesn't match any character

    """
    # Get event and run context from the provided slug
    context = get_event_context(request, event_slug)

    # Check if external access feature is enabled for this event
    if not get_event_config(context["event"].id, "writing_external_access", context=context):
        msg = "external access not active"
        raise Http404(msg)

    # Attempt to retrieve character using the provided access token
    try:
        char = get_event_elements(context["event"].id, Character, context=context).get(access_token=code)
    except ObjectDoesNotExist as err:
        msg = "invalid code"
        raise Http404(msg) from err

    # Load all cached event data including characters
    get_event_cache_all(context)

    # Verify character exists in the cached character list
    if char.number not in context["chars"]:
        messages.warning(request, _("Character not found"))
        return redirect("/")

    # Populate context with character data for template rendering
    context["char"] = context["chars"][char.number]
    context["character"] = char
    context["check"] = 1

    return _character_sheet(request, context)


def character_your_link(context: dict, character: Any, path: str | None = None) -> str:
    """Generate a URL link for a character page.

    Args:
        context: Context dictionary containing run information
        character: Character object with uuid attribute
        path: Optional path parameter to append to URL

    Returns:
        Complete URL string for the character page

    """
    # Build base URL using character uuid and run slug
    url = reverse(
        "character",
        kwargs={
            "event_slug": context["run"].get_slug(),
            "character_uuid": character.uuid,
        },
    )

    # Append optional path parameter if provided
    if path:
        url += path
    return url


@login_required
def character_your(request: HttpRequest, event_slug: str, path: str | None = None) -> HttpResponse:
    """Display user's character information.

    Shows the character information page for the authenticated user. If the user has
    only one character, redirects directly to that character's page. If multiple
    characters exist, displays a selection list.

    Args:
        request: HTTP request object containing user authentication and session data
        event_slug: Event slug identifier for the specific event
        path: Optional character parameter for additional filtering or display options

    Returns:
        HttpResponse: Rendered character template, character selection list, or
                     redirect response if no characters are found

    Raises:
        Redirect: To home page if user has no assigned characters for the event

    """
    # Get event and run context with signup and status validation
    context = get_event_context(request, event_slug, signup=True, include_status=True)
    check_character_payment_lock(context)

    registration = context.get("registration")
    if not registration:
        messages.error(
            request,
            _(
                "No registration found for this event, please ensure that you have accessed the platform using the correct account"
            ),
        )
        return redirect("home")

    # Retrieve all registration character relationships for this run
    rcrs = list(registration.rcrs.select_related("character").all())

    # Handle case where user has no characters assigned to this event
    if not rcrs:
        messages.error(
            request,
            _(
                "No character found for this event, please ensure that you have accessed the platform using the correct account"
            ),
        )
        return redirect("home")

    # If user has exactly one character, redirect directly to character page
    if len(rcrs) == 1:
        char = rcrs[0].character
        url = character_your_link(context, char, path)
        return HttpResponseRedirect(url)

    # Build character selection list for multiple characters
    # Create URLs and display names for each character option
    context["urls"] = []
    for el in rcrs:
        url = character_your_link(context, el.character, path)
        # Use custom name if available, otherwise use character's default name
        char = el.character.name
        if el.custom_name:
            char = el.custom_name
        context["urls"].append((char, url))

    # Render character selection template with context data
    return render(request, "larpmanager/event/character/your.html", context)


def character_form(
    request: HttpRequest,
    context: dict,
    event_slug: str,
    instance: Character | RegistrationCharacterRel | None,
    form_class: type[BaseModelForm],
) -> HttpResponse:
    """Handle character creation and editing form processing.

    Manages character form submission, validation, saving, and assignment
    with transaction safety and proper message handling.

    Args:
        request: The HTTP request object containing form data
        context: Template context dictionary with event and user data
        event_slug: Event slug identifier
        instance: Existing character or registration relation to edit, None for new
        form_class: Django form class to use for character processing

    Returns:
        HttpResponse: Rendered form page or redirect to character detail

    Note:
        Uses atomic transactions to ensure data consistency during save operations.
        Handles both character creation and editing workflows.

    """
    # Initialize form dependencies and set element type for template context
    get_options_dependencies(context)
    context["elementTyp"] = Character
    context["request"] = request

    context["user_character_text"] = get_event_text(context["event"].id, EventTextType.USER_CHARACTER)

    init_auto_save(context, instance)

    # Auto-save posts the whole form in background: answer in json, without redirect
    if request.method == "POST" and context.get("auto_save") and request.POST.get("ajax") == "1":
        return _character_form_ajax(request, context, instance)

    if request.method == "GET" and context.get("auto_save"):
        context["auto_save_draft"] = pop_draft(
            context["member"],
            draft_element_key(context, "character", instance, request),
            instance.updated if instance else None,
        )

    # Refuse to save over changes done meanwhile from another window
    stale = request.method == "POST" and is_stale(context, request, instance)
    if stale:
        messages.error(request, CHARACTER_STALE_MESSAGE)
        # Keep the submitted data on screen, so the player can copy it before reloading
        form = form_class(request.POST, request.FILES, instance=instance, context=context)
    elif request.method == "POST":
        # Process form submission with uploaded files
        form = form_class(request.POST, request.FILES, instance=instance, context=context)
        if form.is_valid():
            # Set appropriate success message based on operation type
            success_message = _("Information saved!") if instance else _("New character created!")

            draft_key = draft_element_key(context, "character", instance, request)
            character, success_message = _save_character(context, form, success_message)
            # Not saved when the newly chosen options have no spots left: show the form again
            if character is not None:
                clear_draft(context["member"], draft_key)

                # Display success message to user
                if success_message:
                    messages.success(request, success_message)

                # Determine character number for redirect
                character_uuid = None
                if isinstance(character, Character):
                    character_uuid = character.uuid
                elif isinstance(character, RegistrationCharacterRel):
                    character_uuid = character.character.uuid
                # Redirect to character detail page
                return redirect("character", event_slug=event_slug, character_uuid=character_uuid)
    else:
        # Initialize empty form for GET requests
        form = form_class(instance=instance, context=context)

    # Add form to template context and initialize form state
    context["form"] = form
    init_form_submitted(context, form, request)

    # Configure form display options from event settings
    context["hide_unavailable"] = get_event_config(
        context["event"].id,
        "character_form_hide_unavailable",
        context=context,
    )

    # Render topbar status; skipped on POST success, which redirects instead
    context["run_status"] = registration_status(context, context["run"], context["member"])

    return render(request, "larpmanager/event/character/edit.html", context)


def _character_form_ajax(
    request: HttpRequest,
    context: dict,
    instance: Character | RegistrationCharacterRel | None,
) -> JsonResponse:
    """Stash the character form as a staging draft, without touching the real record."""
    # Wait for the player to give the character a name before drafting a not-yet-created one
    if instance is None and not request.POST.get("name", "").strip():
        return JsonResponse({"res": "ok"})

    return save_draft_from_request(request, context, "character", instance)


def _save_character(
    context: dict,
    form: CharacterForm,
    success_message: str,
) -> str:
    """Saves a character with retry behaviour, returning None if its new options have no spots left."""
    # Retry logic to handle race conditions in character number assignment
    max_retries = 3
    character = form.instance
    is_new = not character.pk
    # Options chosen before the save, which keep their spot even if now over the limit
    previous_option_ids = (
        get_character_option_ids(character.pk) if isinstance(character, Character) and character.pk else set()
    )
    for retry_attempt in range(max_retries):
        try:
            # Save character data within atomic transaction
            with transaction.atomic():
                # Assign player if not already set
                if isinstance(character, Character) and not character.player:
                    character.player = context["member"]

                character = form.save()

                # Refuse newly chosen options taken meanwhile by other characters of the run
                full_options = (
                    get_character_new_full_options(context["run"].id, character.id, previous_option_ids)
                    if isinstance(character, Character)
                    else []
                )
                if full_options:
                    transaction.set_rollback(True)
                else:
                    blocked = check_assign_character(context)
                    registration = get_player_signup(context) if blocked else None
                    for blocked_character, blocked_options in blocked:
                        notify_character_full_options(
                            registration, blocked_character, blocked_options, context.get("request")
                        )

            if full_options:
                # Drop the cached data and the primary key of the discarded save
                clear_event_cache_all_runs(character.event_id)
                if is_new:
                    character.pk = None
                    character.number = None
                    character._state.adding = True  # noqa: SLF001
                form.add_error(None, get_character_new_full_options_error(full_options))
                return None, None
            # Success - break out of retry loop
            break
        except IntegrityError as e:
            # Check if this is a duplicate number error
            if "unique_character_without_optional" in str(e) and retry_attempt < max_retries - 1:
                # Reset the number field to trigger re-assignment on next attempt
                if hasattr(character, "number"):
                    character.number = None
                # Small delay before retry to avoid immediate collision
                time.sleep(0.1 * (retry_attempt + 1))  # Exponential backoff
                continue
            # If it's a different error or we've exhausted retries, re-raise
            raise

    return character, success_message


def propose_character_for_approval(character: Character) -> None:
    """Move a character from CREATION/REVIEW to PROPOSED.

    Re-reads and locks the row before transitioning, so a character already moved on to
    PROPOSED (or beyond) by a concurrent request is left untouched.
    """
    with transaction.atomic():
        locked_character = Character.objects.select_for_update().get(pk=character.pk)
        if locked_character.status in [CharacterStatus.CREATION, CharacterStatus.REVIEW]:
            locked_character.status = CharacterStatus.PROPOSED
            locked_character.save()


@login_required
def character_confirm(request: HttpRequest, event_slug: str, character_uuid: str) -> HttpResponse:
    """Let the player confirm their character is ready, proposing it to the staff for approval.

    Args:
        request: HTTP request object
        event_slug: Event slug
        character_uuid: Character UUID

    Returns:
        HttpResponse: Confirmation page on GET, redirect to character page on POST

    """
    context = get_event_context(request, event_slug, signup=True)
    get_char_check(request, context, character_uuid, deny_public=True)

    if not get_event_config(context["event"].id, "user_character_approval", context=context):
        raise Http404

    character = Character.objects.get(pk=_get_character_cache_id(context))
    if character.status not in [CharacterStatus.CREATION, CharacterStatus.REVIEW]:
        messages.warning(request, _("This character cannot be proposed at the moment"))
        return redirect("character", event_slug=event_slug, character_uuid=character_uuid)

    if request.method == "POST":
        propose_character_for_approval(character)
        messages.success(
            request,
            _(
                "The character has been proposed to the staff, who will examine it and approve it "
                "or request changes if necessary.",
            ),
        )
        return redirect("character", event_slug=event_slug, character_uuid=character_uuid)

    context["character"] = character
    return render(request, "larpmanager/event/character/confirm.html", context)


@login_required
def character_customize(request: HttpRequest, event_slug: str, character_uuid: str) -> Any:
    """Handle character customization form with profile and custom fields.

    Args:
        request: HTTP request object
        event_slug: Event slug
        character_uuid: Character uuid

    Returns:
        HttpResponse: Character customization form

    Raises:
        Http404: If character doesn't belong to user

    """
    context = get_event_context(request, event_slug, signup=True, include_status=True)

    get_char_check(request, context, character_uuid, deny_public=True)

    try:
        rgr = RegistrationCharacterRel.objects.select_related("character", "registration", "registration__member").get(
            registration=context["registration"],
            character__uuid=context["char"]["uuid"],
        )
        if rgr.custom_profile:
            context["custom_profile"] = rgr.profile_thumb.url

        if get_event_config(context["event"].id, "custom_character_profile", context=context):
            context["avatar_form"] = AvatarForm()

        set_auto_save(context)
        return character_form(request, context, event_slug, rgr, RegistrationCharacterRelForm)
    except ObjectDoesNotExist as err:
        msg = "not your char!"
        raise Http404(msg) from err


@login_required
def character_profile_upload(request: HttpRequest, event_slug: str, character_uuid: str) -> JsonResponse:
    """Handle character profile image upload via AJAX.

    Processes an uploaded character profile image for a specific character in an event,
    validates the upload, and saves it to storage with a unique filename.

    Args:
        request: HTTP request object containing the uploaded file in POST data
        event_slug: Event slug identifier for the target event
        character_uuid: Character uuid

    Returns:
        JsonResponse containing:
            - "res": "ok" on success, "ko" on failure
            - "src": thumbnail URL of uploaded image (on success only)

    Raises:
        ObjectDoesNotExist: When character registration relationship is not found

    """
    # Validate request method is POST
    if request.method != "POST":
        return JsonResponse({"res": "ko"})

    # Validate uploaded file using form
    form = AvatarForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({"res": "ko"})

    # Get event context and validate user permissions
    context = get_event_context(request, event_slug, signup=True)
    get_char_check(request, context, character_uuid, deny_public=True)

    # Retrieve character registration relationship
    try:
        rgr = RegistrationCharacterRel.objects.select_related("character", "registration", "registration__member").get(
            registration=context["registration"],
            character__uuid=context["char"]["uuid"],
        )
    except ObjectDoesNotExist:
        return JsonResponse({"res": "ko"})

    img = form.cleaned_data["image"]
    if not img:
        return JsonResponse({"res": "ko"})

    try:
        img_data = normalize_profile_image(img.read())
    except (OSError, UnidentifiedImageError, ValueError):
        logger.exception("Failed to normalize character profile image")
        return JsonResponse({"res": "ko"})

    n_path = f"registration/{rgr.pk}_{uuid4().hex}.jpg"
    path = default_storage.save(n_path, ContentFile(img_data))

    with transaction.atomic():
        rgr.custom_profile = path
        rgr.save()
    update_event_cache_all(context["run"], rgr)

    return JsonResponse({"res": "ok", "src": rgr.profile_thumb.url, "base_updated": f"{rgr.updated.timestamp():.6f}"})


@login_required
def character_profile_rotate(
    request: HttpRequest, event_slug: str, character_uuid: str, rotation_angle: int
) -> JsonResponse:
    """Rotate character profile image by specified degrees.

    Args:
        request (HttpRequest): HTTP request object containing user session
        event_slug (str): Event slug identifier
        character_uuid (str): Character uuid
        rotation_angle (int): Rotation direction (1 for clockwise, else counter-clockwise)

    Returns:
        JsonResponse: Dictionary with 'res' status ('ok'/'ko') and 'src' URL if successful

    Raises:
        ObjectDoesNotExist: When character registration relationship not found

    """
    # Get event context and validate character access permissions
    context = get_event_context(request, event_slug, signup=True, include_status=True)
    get_char_check(request, context, character_uuid, deny_public=True)

    # Retrieve character registration relationship with related objects
    try:
        rgr = RegistrationCharacterRel.objects.select_related("character", "registration", "registration__member").get(
            registration=context["registration"],
            character__uuid=context["char"]["uuid"],
        )
    except ObjectDoesNotExist:
        return JsonResponse({"res": "ko"})

    # Validate that character has a custom profile image
    path = str(rgr.custom_profile)
    if not path:
        return JsonResponse({"res": "ko"})

    # Open and rotate the image based on direction parameter
    path = str(Path(conf_settings.MEDIA_ROOT) / path)
    try:
        with Image.open(path) as im:
            out = im.rotate(90) if rotation_angle == 1 else im.rotate(-90)

            # Generate unique filename and save rotated image
            ext = path.split(".")[-1]
            n_path = f"{Path(path).parent}/{rgr.pk}_{uuid4().hex}.{ext}"
            out.save(n_path)

        # Update database with new image path atomically
        with transaction.atomic():
            rgr.custom_profile = n_path
            rgr.save()
        update_event_cache_all(context["run"], rgr)

        return JsonResponse(
            {"res": "ok", "src": rgr.profile_thumb.url, "base_updated": f"{rgr.updated.timestamp():.6f}"}
        )
    except (OSError, UnidentifiedImageError):
        logger.exception("Failed to rotate character profile image")
        return JsonResponse({"res": "ko"})


def check_registered(context: dict) -> None:
    """Raise SignupError if the user has no registration, staff included."""
    if not context.get("registration"):
        raise SignupError(context["run"].get_slug())


@login_required
def character_list(request: HttpRequest, event_slug: str) -> Any:
    """Display list of player's characters for an event with customization fields.

    Args:
        request: HTTP request object
        event_slug: Event slug

    Returns:
        HttpResponse: Rendered character list template

    """
    context = get_event_context(request, event_slug, include_status=True, signup=True, feature_slug="user_character")
    check_registered(context)
    check_character_payment_lock(context)

    context["writing_field_names"] = get_writing_field_names(context["event"].id, QuestionApplicable.CHARACTER)

    context["list"] = get_player_characters(context["member"], context["event"].id)
    # add character configs
    char_add_addit(context)
    context["list"] = list(context["list"])

    if "experience" in context.get("features", {}):
        context["exp_systems"] = [
            {
                "name": sys.name,
                "tot_key": f"exp_tot_{sys.uuid}",
                "used_key": f"exp_used_{sys.uuid}",
                "avail_key": f"exp_avail_{sys.uuid}",
            }
            for sys in get_event_exp_systems(context["event"].id)
            if not sys.hidden
        ]

    # Get character fields info
    char_ids = [el.id for el in context["list"]]
    fields_batch = get_writing_element_fields_batch(
        context, "character", QuestionApplicable.CHARACTER, char_ids, only_visible=True
    )
    for el in context["list"]:
        res = fields_batch.get(el.id, {"questions": {}, "options": {}, "fields": {}})
        el.fields = res["fields"]
        context.update(res)

    check, _max_chars = check_character_maximum(context["event"].id, context["member"])
    context["char_maximum"] = check
    context["approval"] = get_event_config(context["event"].id, "user_character_approval", context=context)

    _character_list_assigned(context)
    _character_list_last_run(context, char_ids)
    _character_list_sort(context)

    return render(request, "larpmanager/event/character/list.html", context)


def _character_list_assigned(context: dict) -> None:
    """Flag which of the player's characters are assigned to the current registration."""
    assigned_ids = set(
        RegistrationCharacterRel.objects.filter(registration_id=context["registration"].id).values_list(
            "character_id", flat=True
        )
    )
    context["assigned"] = len(assigned_ids)

    # Free slots allow a plain selection; a single full slot allows swapping the played character
    play_max = get_character_play_max(context["event"].id, context)
    context["can_select"] = len(assigned_ids) < play_max
    own_ids = {el.id for el in context["list"]}
    context["can_switch"] = (
        not context["can_select"] and play_max == 1 and bool(assigned_ids) and assigned_ids <= own_ids
    )

    for el in context["list"]:
        el.assigned_here = el.id in assigned_ids


def _character_list_last_run(context: dict, char_ids: list[int]) -> None:
    """Attach to each character the most recent past run where the player played it."""
    relations = (
        RegistrationCharacterRel.objects.filter(
            character_id__in=char_ids,
            registration__member_id=context["member"].id,
            registration__cancellation_date__isnull=True,
            registration__run__end__lt=timezone.localdate(),
        )
        .select_related("registration__run", "registration__run__event")
        .order_by("character_id", "-registration__run__end")
    )

    last_runs: dict[int, Any] = {}
    for rel in relations:
        last_runs.setdefault(rel.character_id, rel.registration.run)

    for el in context["list"]:
        el.last_run = last_runs.get(el.id)


def _character_list_sort(context: dict) -> None:
    """Sort characters: active first, then most recently played, then most recently updated."""

    def sort_key(el: Character) -> tuple:
        inactive = el.addit.get("inactive") == "True"
        played = -el.last_run.end.toordinal() if el.last_run and el.last_run.end else 0
        return (inactive, played, -el.updated.timestamp())

    context["list"].sort(key=sort_key)


@login_required
def character_list_json(request: HttpRequest, event_slug: str) -> JsonResponse:
    """Return JSON list of player's characters for an event."""
    context = get_event_context(request, event_slug, signup=True, feature_slug="user_character")
    check_character_payment_lock(context)

    context["list"] = get_player_characters(context["member"], context["event"].id)

    # Get character fields info
    return_list = [{"uuid": el.uuid, "name": el.name} for el in context["list"]]

    return JsonResponse(return_list, safe=False)


@login_required
def character_create(request: HttpRequest, event_slug: str) -> Any:
    """Handle character creation with maximum character validation."""
    context = get_event_context(request, event_slug, signup=True, feature_slug="user_character")
    check_character_payment_lock(context)

    check, _max_chars = check_character_maximum(context["event"].id, context["member"])
    if check:
        if request.POST.get("ajax") == "1":
            return JsonResponse({"res": "ko"})
        messages.success(request, _("You have reached the maximum number of characters that can be created"))
        return redirect("character_list", event_slug=event_slug)

    context["class_name"] = "character"
    set_auto_save(context)
    return character_form(request, context, event_slug, None, CharacterForm)


@login_required
def character_edit(request: HttpRequest, event_slug: str, character_uuid: str) -> HttpResponse:
    """Handle user character editing form."""
    context = get_event_context(request, event_slug, signup=True)
    get_char_check(request, context, character_uuid, deny_public=True)
    set_auto_save(context)
    return character_form(request, context, event_slug, context["character"], CharacterForm)


def get_options_dependencies(context: dict) -> None:
    """Populate context with writing requirements for character creation.

    Analyzes writing questions and options for the current event to build the
    dependency mappings that determine which options can be selected, and which
    questions are shown, based on the options already chosen.

    Args:
        context: Context dictionary containing event, features, and other data.
             Will be modified to include 'dependencies' key with the "options" and
             "questions" mappings.

    """
    context["dependencies"] = get_character_dependencies(context["event"].id, context["features"])


def _get_character_assign_error(context: dict) -> str | None:
    """Return the reason the character cannot be assigned to the player, or None if it can.

    Args:
        context: Context dictionary containing the character and the member

    Returns:
        str | None: Error message, or None when the character is assignable

    """
    if not context["character"].is_active:
        return _("This character is inactive and cannot be assigned to players")

    # Refuse characters created by another player
    if context["character"].player_id and context["character"].player_id != context["member"].id:
        return _("This character belongs to another player")

    return None


@login_required
@require_POST
def character_assign(request: HttpRequest, event_slug: str, character_uuid: str) -> HttpResponse:
    """Assign character to user's registration, replacing the played one when only one is allowed.

    Args:
        request: HTTP request object
        event_slug: Event slug
        character_uuid: Character UUID

    Returns:
        HttpResponse: Redirect to character list

    """
    context = get_event_context(request, event_slug, signup=True)
    check_registered(context)
    get_char_check(request, context, character_uuid, deny_public=True)

    blocking_error = _get_character_assign_error(context)
    if blocking_error:
        messages.error(request, blocking_error)
        return redirect("character_list", event_slug=event_slug)

    registration_id = context["registration"].id
    play_max = get_character_play_max(context["event"].id, context)
    character_id = _get_character_cache_id(context)

    with transaction.atomic():
        # Lock the registration, so concurrent requests cannot exceed the number of playable characters
        Registration.objects.select_for_update().filter(pk=registration_id).first()
        assigned = list(
            RegistrationCharacterRel.objects.filter(registration_id=registration_id).select_related("character")
        )

        # Refuse characters already played by someone else in this run
        if (
            RegistrationCharacterRel.objects.filter(
                character_id=character_id,
                registration__run_id=context["run"].id,
                registration__cancellation_date__isnull=True,
            )
            .exclude(registration_id=registration_id)
            .exists()
        ):
            messages.error(request, _("This character is already played by another participant"))
            return redirect("character_list", event_slug=event_slug)

        # Nothing to do if the character is already played
        if any(rel.character_id == character_id for rel in assigned):
            messages.warning(request, _("You already play this character"))
            return redirect("character_list", event_slug=event_slug)

        # All slots taken: allow replacing the played character, if it belongs to the player
        replace = len(assigned) >= play_max
        if _is_assign_refused(request, context, character_id, assigned, play_max, replace=replace):
            return redirect("character_list", event_slug=event_slug)

        if replace:
            _replace_character(assigned[0], character_id)
            messages.success(request, _("Changed character!"))
            return redirect("character_list", event_slug=event_slug)

        RegistrationCharacterRel.objects.create(registration_id=registration_id, character_id=character_id)

    messages.success(request, _("Assigned character!"))

    return redirect("character_list", event_slug=event_slug)


def _is_assign_refused(
    request: HttpRequest,
    context: dict,
    character_id: int,
    assigned: list,
    play_max: int,
    *,
    replace: bool,
) -> bool:
    """Check slots and option spots for the assignment, notifying the player when it is refused."""
    if replace and not _can_replace_character(context, play_max, assigned):
        messages.warning(request, _("You already play the maximum number of characters"))
        return True

    # Refuse characters whose limited options have no spots left in this run
    replaced_ids = [assigned[0].character_id] if replace else []
    full_options = get_character_full_options(context["run"].id, character_id, replaced_ids, lock=True)
    if full_options:
        notify_character_full_options(
            context["registration"], Character.objects.get(pk=character_id), full_options, request
        )
        return True

    return False


def _replace_character(rel: RegistrationCharacterRel, character_id: int) -> None:
    """Point the relation to another character, dropping the data customized for the previous one.

    The relation is updated in place instead of being recreated, so the registration is never
    left without a character (which would trigger the campaign auto-assignment again).
    Approved campaign characters are sent back to revision, as on a new assignment.
    """
    rel.character_id = character_id
    for custom_field in ["custom_name", "custom_pronoun", "custom_song", "custom_public", "custom_private"]:
        setattr(rel, custom_field, None)
    rel.custom_profile = None
    rel.save()

    if reset_campaign_character_status(rel):
        rel.character.save()


def _can_replace_character(context: dict, play_max: int, assigned: list) -> bool:
    """Check the played character can be swapped for another one created by the same player."""
    if play_max != 1 or "user_character" not in context["features"]:
        return False

    # Refuse if the played character was not created by the player
    return all(rel.character.player_id == context["member"].id for rel in assigned)


@login_required
def character_abilities(request: HttpRequest, event_slug: str, character_uuid: str) -> HttpResponse:
    """Display character abilities with available and current abilities organized by type.

    This view handles both GET requests (displaying abilities) and POST requests
    (saving ability changes). It organizes abilities by type and provides undo
    functionality for ability modifications.

    Args:
        request: The HTTP request object containing user data and method info
        event_slug: Event identifier string for the current event
        character_uuid: The character uuid to display abilities for

    Returns:
        HttpResponse: Rendered template with character abilities data, or redirect
                     after successful POST operation

    Raises:
        Http404: If character or event is not found (via check_char_abilities)
        PermissionDenied: If user lacks permission to view character abilities

    """
    # Initialize context with character and permission checks
    context = check_char_abilities(request, event_slug, character_uuid)
    char = context["character"]

    context["exp_name"] = get_event_config(context["event"].id, "exp_name", context=context)
    context["exp_tree"] = get_event_config(context["event"].parent_id or context["event"].id, "exp_tree")

    # Ensure char.addit is populated with per-system exp data
    add_char_addit(char)

    # Build per-system experience data for display
    context["exp_systems_data"] = [
        {
            "name": sys.name,
            "uuid": str(sys.uuid),
            "tot": char.addit.get(f"exp_tot_{sys.uuid}", 0),
            "used": char.addit.get(f"exp_used_{sys.uuid}", 0),
            "avail": char.addit.get(f"exp_avail_{sys.uuid}", 0),
        }
        for sys in get_event_exp_systems(context["event"].id)
        if not sys.hidden
    ]

    # Build per-system experience data used both for display and for the POST save check
    exp_avail_by_system = build_exp_avail_by_system_from_addit(char)
    exp_context = build_exp_context(char)
    context["exp_context"] = exp_context

    # Handle POST request for saving ability changes (skip building the display dict below,
    # it's not needed since the save re-queries availability under lock and we redirect after)
    if request.method == "POST":
        _save_character_abilities(context, request)
        # Redirect to prevent duplicate submissions
        return redirect(request.path_info)

    # Build available abilities dictionary organized by ability type
    multiple_systems = len(context["exp_systems_data"]) > 1
    exclusive_labels = get_ability_exclusive_labels(context["event"].id, exp_context[0])
    context["available"] = {}
    available_abilities = sorted(
        get_available_ability_exp(char, exp_avail_by_system, exp_context),
        key=lambda ab: (ab.cost, ab.system.order, ab.system.name, ab.name.lower()),
    )
    for rank, ability in enumerate(available_abilities):
        if ability.typ is None:
            continue
        # Create type entry if it doesn't exist
        if ability.typ.uuid not in context["available"]:
            context["available"][ability.typ.uuid] = {"name": ability.typ.name, "order": ability.typ.order, "list": {}}
        context["available"][ability.typ.uuid]["list"][str(ability.uuid)] = {
            "rank": rank,
            "name": ability.name,
            "cost": ability.cost,
            "descr": ability.get_description or "",
            "prereqs": [p.name for p in ability.prerequisites.all()],
            "system": ability.system.name if multiple_systems else "",
            "creation_only": ability.creation_only,
            "exclusives": exclusive_labels.get(ability.id, []),
        }

    # Build current character abilities organized by type name
    current_abilities = list(get_current_ability_exp(char, exp_context))
    context["sheet_calls"] = get_character_calls(context["event"].id, current_abilities)
    context["exp_calls"] = get_event_calls(context["event"].id)
    context["sheet_abilities"] = {}
    for el in current_abilities:
        if el.typ is None:
            continue
        # Create type list if it doesn't exist
        if el.typ.name not in context["sheet_abilities"]:
            context["sheet_abilities"][el.typ.name] = []
        # Add ability to the type's list
        context["sheet_abilities"][el.typ.name].append(el)

    # Create ordered list of available types for template rendering
    type_available_dict = {
        str(typ_id): data["name"]
        for typ_id, data in sorted(context["available"].items(), key=lambda x: (x[1]["order"], x[1]["name"]))
    }
    context["type_available"] = json.dumps(type_available_dict)
    context["has_available"] = bool(context["available"])
    # Serialize available with string keys for safe JS embedding
    context["available"] = json.dumps({str(k): v for k, v in context["available"].items()})

    # Tree of all the abilities, with owned, available, reachable and locked ones
    if context["exp_tree"]:
        context["multiple_systems"] = multiple_systems
        context["ability_tree"] = build_character_ability_tree(char, exp_context, exp_avail_by_system)

    # Add undo functionality for recent ability changes
    context["undo_abilities"] = get_undo_abilities(context, context["character"])

    # Render the abilities template with all context data
    return render(request, "larpmanager/event/character/abilities.html", context)


@login_required
def character_abilities_json(request: HttpRequest, event_slug: str, character_uuid: str) -> JsonResponse:
    """Return JSON object of a character's abilities, organized by type.

    Args:
        request: The HTTP request object
        event_slug: Event identifier string for the current event
        character_uuid: The character uuid to display abilities for

    Returns:
        JsonResponse: JSON Object with basic character info, plus an object with each owned ability type uuid as keys and, as the value, the ability type's name and an object with ability uuid's as keys and the ability's name as values

    Raises:
        Http404: If character or event is not found (via check_char_abilities)
        PermissionDenied: If user lacks permission to view character abilities

    """
    # Initialize context with character and permission checks
    context = check_char_abilities(request, event_slug, character_uuid)

    # Build current character abilities organized by type uuid
    context["sheet_abilities"] = {}
    for el in get_current_ability_exp(context["character"]):
        # Create type list if it doesn't exist
        if el.typ.uuid not in context["sheet_abilities"]:
            context["sheet_abilities"][el.typ.uuid] = {"type_name": el.typ.name, "type_abilities": []}
        # Add ability to the type's list
        context["sheet_abilities"][el.typ.uuid]["type_abilities"].append({el.uuid: el.name})

    # Return the abilities object with collected context data
    return JsonResponse(
        {"uuid": context["char"]["uuid"], "name": context["char"]["name"], "abilities": context["sheet_abilities"]}
    )


def check_char_abilities(request: HttpRequest, event_slug: str, character_uuid: str) -> dict:
    """Check if user can select abilities for a character in an event.

    Args:
        request: The HTTP request object
        event_slug: Event slug identifier
        character_uuid: Character uuid

    Returns:
        Context dictionary containing event and run information

    Raises:
        Http404: If user is not allowed to select abilities for this event

    """
    # Get event context with signup and status validation
    context = get_event_context(request, event_slug, signup=True, include_status=True)

    # Determine the parent event ID for configuration lookup
    event_id = context["event"].parent_id or context["event"].id

    # Check if user ability selection is enabled for this event
    if not get_event_config(event_id, "exp_user"):
        messages.warning(
            request, _("Acquisition of abilities by players is not enabled for this event: contact the organizers")
        )
        return redirect("event", event_slug=context["run"].get_slug())

    # Validate character access permissions
    get_char_check(request, context, character_uuid, deny_public=True)

    return context


@login_required
def character_inventory_json(request: HttpRequest, event_slug: str, character_uuid: str) -> JsonResponse:
    """Return JSON object of a character's inventory pool balances, broken down by inventory, then by pool type.

    Args:
        request: The HTTP request object
        event_slug: Event identifier string for the current event
        character_uuid: The character uuid to display inventory balances for

    Returns:
        JsonResponse: JSON Object with basic character info, plus an object with each inventory uuid as keys, and then an object with that inventory's name, and another property listing all of the pools. That object has each pool type's uuid as keys and, as the value, an object with the pool type's name and the integer representing the balance of that pool for that specific inventory, which defaults to zero (0)

    Raises:
        Http404: If character or event is not found (via get_char_check)
        PermissionDenied: If user lacks permission to view character inventory

    """
    # Initialize context with character and permission checks
    context = get_event_context(request, event_slug, signup=True, include_status=True)

    # Check if user inventory is enabled for this event
    if "inventory" not in context["features"]:
        messages.warning(request, _("Character inventory is not enabled for this event: contact the organizers"))
        return redirect("event", event_slug=context["run"].get_slug())

    # Validate character access permissions
    get_char_check(request, context, character_uuid, deny_public=True)

    # Get character data
    context["character"] = get_event_elements(context["event"].id, Character, context=context).get(uuid=character_uuid)

    inventories = {}
    for inv in context["character"].inventory.all():
        if inv.uuid not in inventories:
            inventories[inv.uuid] = {"name": inv.name, "pools": {}}
        pools = inv.get_pool_balances()
        for pool in pools:
            if pool["type"].uuid not in inventories[inv.uuid]["pools"]:
                inventories[inv.uuid]["pools"][pool["type"].uuid] = {"name": pool["type"].name, "amount": 0}
            inventories[inv.uuid]["pools"][pool["type"].uuid]["amount"] += pool["balance"].amount

    return JsonResponse(
        {"uuid": context["character"].uuid, "name": context["character"].name, "inventories": inventories}
    )


@login_required
def character_abilities_del(request: HttpRequest, event_slug: str, character_uuid: str, ability_uuid: str) -> Any:
    """Remove ability from character, if the ability was added recently enough."""
    context = check_char_abilities(request, event_slug, character_uuid)

    get_element(context, ability_uuid, "ability", AbilityExp)

    undo_abilities = get_undo_abilities(context, context["character"])
    if context["ability"].uuid not in undo_abilities:
        msg = "ability out of undo window"
        raise Http404(msg)

    redirect_url = reverse(
        "character_abilities",
        kwargs={"event_slug": context["run"].get_slug(), "character_uuid": context["character"].uuid},
    )

    with transaction.atomic():
        char = Character.objects.select_for_update().get(pk=context["character"].pk)
        exp_avail_before = compute_exp_avail_by_system(char)
        with experience_recalc_deferred():
            remove_char_ability(char, context["ability"].id)
            exp_avail_after = compute_exp_avail_by_system(char)
            # Refuse removals (e.g. of negative-cost abilities) that would leave EXP already spent uncovered
            if any(
                avail < 0 and avail < exp_avail_before.get(system_id, 0) for system_id, avail in exp_avail_after.items()
            ):
                transaction.set_rollback(True)
                messages.error(
                    request,
                    _("This ability cannot be removed: the experience points it grants have already been spent"),
                )
                return redirect(redirect_url)
        calculate_character_experience_points(char)

    messages.success(request, _("Ability removed!"))
    return redirect(redirect_url)


def _save_character_abilities(context: dict, request: HttpRequest) -> None:
    """Process character ability selection and save to character.

    Args:
        context: Context dictionary with character and exp_context
        request: HTTP request object with POST data

    """
    selected_type = request.POST.get("ability_type")
    if not selected_type:
        messages.error(request, _("Ability type missing"))
        return

    selected_uuid = request.POST.get("ability_select")
    if not selected_uuid:
        messages.error(request, _("Ability missing"))
        return

    ability = get_element_event(context, selected_uuid, AbilityExp)
    if ability.typ is None or str(ability.typ.uuid) != selected_type:
        messages.error(request, _("Invalid selection"))
        return

    with transaction.atomic():
        # Lock the character and recompute affordability under the lock
        char = Character.objects.select_for_update().get(pk=context["character"].pk)
        add_char_addit(char)
        exp_avail = build_exp_avail_by_system_from_addit(char)
        available_uuids = {
            str(available.uuid)
            for available in get_available_ability_exp(
                char, exp_avail, exp_context=context["exp_context"], refresh_abilities=True
            )
        }
        if str(ability.uuid) not in available_uuids:
            messages.error(request, _("Ability no longer available"))
            return
        with experience_recalc_deferred():
            char.exp_ability_list.add(ability)
        calculate_character_experience_points(char)
        context["character"] = char

    messages.success(request, _("Ability acquired!"))

    get_undo_abilities(context, context["character"], ability)


def get_undo_abilities(context: dict, char: Any, new_ability: Any = None) -> Any:
    """Get list of recently acquired abilities that can be undone.

    Args:
        context: Context dictionary containing event data
        char: Character object
        new_ability: AbilityExp object of newly acquired ability to track (optional)

    Returns:
        list: List of ability UUID objects that can be undone

    """
    undo_window_hours = int(get_event_config(context["event"].id, "exp_undo", context=context))
    config_key = f"added_px_{char.uuid}"
    stored_config_value = char.get_config(config_key)
    ability_timestamp_map = ast.literal_eval(stored_config_value)
    current_timestamp = int(time.time())
    # clean from abilities out of the undo time windows
    for ability_uuid_key in list(ability_timestamp_map.keys()):
        if ability_timestamp_map[ability_uuid_key] < current_timestamp - undo_window_hours * 3600:
            del ability_timestamp_map[ability_uuid_key]
    # add newly acquired ability and save it
    if undo_window_hours and new_ability:
        ability_timestamp_map[str(new_ability.uuid)] = current_timestamp
        save_single_config(char, config_key, json.dumps(ability_timestamp_map))

    # return list of ability UUIDs
    return ability_timestamp_map.keys()


@login_required
def character_relationships(request: HttpRequest, event_slug: str, character_uuid: str) -> HttpResponse:
    """Display character relationships with other characters in the event.

    This function retrieves and displays all relationships that a character has
    with other characters in the same event run. It handles missing characters
    gracefully and calculates font sizes based on relationship text length.

    Args:
        request: HTTP request object containing user session and data
        event_slug: Event slug identifier for URL routing
        character_uuid: Character uuid to display relationships for

    Returns:
        HttpResponse: Rendered template showing character relationships with
                     relationship text and dynamically sized fonts

    Raises:
        Http404: If event, run, or character access is denied
        PermissionDenied: If user lacks permission to view character

    """
    # Get event context and validate user access to event and character
    context = get_event_context(request, event_slug, include_status=True, signup=True)
    get_char_check(request, context, character_uuid, deny_public=True)

    # Load all cached event data for performance
    get_event_cache_all(context)

    # Initialize relationships list in context
    context["rel"] = []

    # Query player relationships for the current character's player in this run
    que = PlayerRelationship.objects.select_related("target", "registration", "registration__member").filter(
        registration__member__uuid=context["char"]["player_uuid"],
        registration__run=context["run"],
    )

    # Process each relationship and build display data
    for tg_num, text in que.values_list("target__number", "text"):
        # Try to get character data from cache first for performance
        if tg_num in context.get("chars", {}):
            show = context["chars"][tg_num]
        else:
            # Fallback to database query if not in cache
            try:
                ch = (
                    get_event_elements(context["event"].id, Character, context=context)
                    .select_related("event", "player")
                    .get(number=tg_num)
                )
                show = ch.show(context["run"])
            except ObjectDoesNotExist:
                # Skip relationships to non-existent characters
                continue

        # Add relationship text and calculate dynamic font size
        show["text"] = text
        context["rel"].append(show)

    return render(request, "larpmanager/event/character/relationships.html", context)


def _character_relationship(
    request: HttpRequest, event_slug: str, character_uuid: str, other_character_uuid: str | None = None
) -> HttpResponse:
    """Handle creation / editing of character relationship."""
    context = get_event_context(request, event_slug, include_status=True, signup=True)
    get_char_check(request, context, character_uuid, deny_public=True)

    context["relationship"] = None
    if other_character_uuid:
        get_player_relationship(context, other_character_uuid)

    set_auto_save(context)
    init_auto_save(context, context["relationship"])
    # a not-yet-created relationship is auto-saved only once a target character is chosen
    context["auto_save_required_field"] = "id_target"

    # Auto-save posts the whole form in background: answer in json, without redirect
    if request.method == "POST" and context.get("auto_save") and request.POST.get("ajax") == "1":
        return _character_relationship_ajax(request, context)

    if request.method == "GET" and context.get("auto_save"):
        relationship = context["relationship"]
        context["auto_save_draft"] = pop_draft(
            context["member"],
            draft_element_key(context, "relationship", relationship, request),
            relationship.updated if relationship else None,
        )

    # Refuse to save over changes done meanwhile from another window
    if request.method == "POST" and is_stale(context, request, context["relationship"]):
        messages.error(request, RELATIONSHIP_STALE_MESSAGE)
        # Keep the submitted data on screen, so the player can copy it before reloading
        context["form"] = PlayerRelationshipForm(
            request.POST, request.FILES, instance=context["relationship"], context=context
        )
        context["num"] = other_character_uuid
        return render(request, "larpmanager/member/edit.html", context)

    relationship_key = draft_element_key(context, "relationship", context["relationship"], request)
    if user_edit(request, context, PlayerRelationshipForm, "relationship", other_character_uuid):
        clear_draft(context["member"], relationship_key)
        return redirect(
            "character_relationships", event_slug=context["run"].get_slug(), character_uuid=context["char"]["uuid"]
        )
    return render(request, "larpmanager/member/edit.html", context)


def _character_relationship_ajax(request: HttpRequest, context: dict) -> JsonResponse:
    """Stash the relationship form as a staging draft, without touching the real record."""
    relationship = context["relationship"]

    # Wait for the player to choose a target character before drafting a not-yet-created relationship
    if relationship is None and not request.POST.get("target", "").strip():
        return JsonResponse({"res": "ok"})

    return save_draft_from_request(request, context, "relationship", relationship)


@login_required
def character_relationships_new(request: HttpRequest, event_slug: str, character_uuid: str) -> HttpResponse:
    """Handle creation of character relationship with another character."""
    return _character_relationship(request, event_slug, character_uuid)


@login_required
def character_relationships_edit(
    request: HttpRequest, event_slug: str, character_uuid: str, other_character_uuid: str
) -> HttpResponse:
    """Handle editing of character relationship with another character."""
    return _character_relationship(request, event_slug, character_uuid, other_character_uuid)


@require_POST
def show_char(request: HttpRequest, event_slug: str) -> JsonResponse:
    """Show character information in a tooltip format.

    Retrieves character data based on a search parameter and returns
    a JSON response containing formatted character tooltip HTML.

    Args:
        request: The HTTP request object containing POST data
        event_slug: String identifier for the event/run context

    Returns:
        JsonResponse containing character tooltip HTML content

    Raises:
        Http404: If search parameter is malformed, invalid, or character not found

    """
    # Get event context and populate character cache
    context = get_event_context(request, event_slug)
    get_event_cache_all(context)

    # Extract and validate search parameter from POST data
    search_text = request.POST.get("text", "").strip()
    if not search_text.startswith(("#", "@", "^")):
        msg = f"malformed request {search_text}"
        raise Http404(msg)

    # Parse numeric character ID from search string
    try:
        character_id = int(search_text[1:])
    except ValueError as err:
        msg = f"not valid search {search_text}"
        raise Http404(msg) from err
    if not character_id:
        msg = f"not valid search {character_id}"
        raise Http404(msg)

    # Verify character exists in context
    if character_id not in context["chars"]:
        msg = f"not present char number {character_id}"
        raise Http404(msg)

    # Generate tooltip content and return JSON response
    character = context["chars"][character_id]

    # Respect character visibility: hidden characters get no tooltip for non-staff users
    if "check" not in context and character.get("hide"):
        msg = f"not visible char number {character_id}"
        raise Http404(msg)
    tooltip_content = get_tooltip(context, character)
    return JsonResponse({"content": f"<div class='show_char'>{tooltip_content}</div>"})
