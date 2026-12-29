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

import json
import logging
import math
import time
from random import shuffle
from typing import TYPE_CHECKING, Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.postgres.aggregates import ArrayAgg
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.html import escape
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from slugify import slugify

from larpmanager.accounting.base import is_registration_provisional
from larpmanager.accounting.discount import AUTOMATIC_DISCOUNT_TYPES
from larpmanager.accounting.recompute import recompute_registration
from larpmanager.accounting.registration import (
    cancel_reg,
    cancel_run,
    get_accounting_refund,
    get_cancel_run_summary,
    get_registration_payments,
)
from larpmanager.cache.character import get_event_cache_all
from larpmanager.cache.config import get_association_config, get_event_config
from larpmanager.cache.question import get_cached_registration_questions
from larpmanager.cache.registration_lookup import get_active_registrations, get_registration_tickets
from larpmanager.cache.text_fields import get_cache_registration_field
from larpmanager.forms.registration import (
    OrgaRegistrationForm,
    RegistrationCharacterRelForm,
    SignupRequestAssignForm,
)
from larpmanager.mail.registration import (
    send_registration_request_accepted_email,
    send_registration_request_assigned_email,
)
from larpmanager.models.accounting import (
    AccountingItemDiscount,
    AccountingItemOther,
    AccountingItemPayment,
    OtherChoices,
    PaymentChoices,
)
from larpmanager.models.event import DevelopStatus
from larpmanager.models.form import (
    BaseQuestionType,
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
    RegistrationQuestionApplicable,
)
from larpmanager.models.member import LogOperationType, Member, Membership, get_user_membership
from larpmanager.models.registration import (
    Registration,
    RegistrationCharacterRel,
    RegistrationTicket,
    TicketTier,
)
from larpmanager.models.writing import Character, get_event_class_parent
from larpmanager.templatetags.show_tags import sanitize_html
from larpmanager.utils.auth.permission import has_event_permission
from larpmanager.utils.core.checks import check_event_context
from larpmanager.utils.core.common import get_discount, get_element_event, get_object_uuid, get_time_diff, html_clean
from larpmanager.utils.edit.backend import save_log
from larpmanager.utils.io.download import _orga_registrations_acc, download
from larpmanager.utils.registrations.context import _get_registration_fields, get_pre_registration, get_registration
from larpmanager.utils.registrations.features import _save_questbuilder, lottery_info
from larpmanager.utils.registrations.questions import (
    can_access_registration_question,
    get_accessible_registration_questions,
)
from larpmanager.utils.registrations.shared_requests import (
    assign_request,
    get_assignable_runs,
    get_pointing_event_names,
    get_requests_owner_run,
)
from larpmanager.utils.security.confirm import confirm_post
from larpmanager.utils.services.answers import (
    AnswerKind,
    get_answer_kind,
    load_registration_answers,
    strip_paragraph_tags,
)
from larpmanager.utils.services.bulk import handle_bulk_registrations
from larpmanager.utils.services.easyverein.discount import EASYVEREIN_DISCOUNT_TYPES, apply_easyverein_discounts
from larpmanager.utils.services.easyverein.invoice import get_easyverein_booked
from larpmanager.utils.services.event import reload_registrations
from larpmanager.utils.users.member_flags import get_member_flags_html, member_flags_active
from larpmanager.utils.users.shared_fields import hide_unshared_fields
from larpmanager.views.orga.member import member_field_correct

if TYPE_CHECKING:
    from datetime import date
    from decimal import Decimal

    from larpmanager.models.event import Run

logger = logging.getLogger(__name__)

# Discounts applied by the system, that organizers neither add nor remove by hand
NOT_MANUAL_DISCOUNT_TYPES = (*AUTOMATIC_DISCOUNT_TYPES, *EASYVEREIN_DISCOUNT_TYPES)


def check_time(times: Any, step: Any, start: Any = None) -> Any:
    """Record timing information for performance monitoring."""
    if step not in times:
        times[step] = []
    now = time.time()
    times[step].append(now - start)
    return now


def _collect_trait_label(trait_number: int, context: dict) -> tuple[str, str] | None:
    """Return (quest_type_uuid, label) for a trait number, or None if unresolvable."""
    trait = context.get("traits", {}).get(trait_number)
    if not trait:
        return None
    quest = context.get("quests", {}).get(trait.get("quest"))
    if not quest:
        return None
    quest_type = context.get("quest_types", {}).get(quest.get("typ"))
    if not quest_type:
        return None
    quest_type_uuid = quest_type.get("uuid")
    if not quest_type_uuid:
        return None
    return quest_type_uuid, f"{quest.get('name')} - {trait.get('name')}"


def _orga_registrations_traits(registration: Any, context: dict) -> None:
    """Process and organize character traits for registration display.

    Args:
        registration: Registration instance to process
        context: Context dictionary with traits and quest data

    """
    if "questbuilder" not in context["features"]:
        return

    registration.traits = {}
    if not hasattr(registration, "chars"):
        return

    for character in registration.chars:
        for trait_number in character.get("traits", []):
            result = _collect_trait_label(trait_number, context)
            if result:
                qt_uuid, label = result
                registration.traits.setdefault(qt_uuid, []).append(label)

    for quest_type_uuid in registration.traits:
        registration.traits[quest_type_uuid] = " | ".join(registration.traits[quest_type_uuid])


_TICKET_TIER_TYPES = {
    TicketTier.FILLER: ("2", _("Reserve")),
    TicketTier.WAITING: ("3", _("Waiting")),
    TicketTier.LOTTERY: ("4", _("Lottery")),
    TicketTier.NPC: ("5", _("NPC")),
    TicketTier.COLLABORATOR: ("6", _("Collaborator")),
    TicketTier.STAFF: ("7", _("Staff")),
    TicketTier.SELLER: ("8", _("Seller")),
    TicketTier.AUDIENCE: ("9", _("Audience")),
}

_DEFAULT_TICKET_TYPE = ("1", _("Participant"))


def _orga_registrations_tickets(registration: Any, context: dict) -> None:
    """Process registration ticket information and categorize by type.

    Analyzes a registration's ticket information and categorizes it based on ticket tier.
    Updates the context dictionary with registration counts and lists organized by type.
    Handles cases where tickets are missing or invalid, and respects grouping preferences.

    Args:
        registration: Registration instance to process, must have ticket_id and member attributes
        context: Context dictionary containing:
            - reg_tickets: Dictionary mapping ticket IDs to ticket objects
            - event: Event instance for provisional registration checks
            - features: Feature flags for registration validation
            - no_grouping: Boolean flag to disable ticket type grouping
            - reg_all: Dictionary to store categorized registration data
            - list_tickets: Dictionary for ticket name tracking

    Returns:
        None: Modifies context dictionary in-place

    """
    # Define default ticket type for participants
    default_ticket_type = _DEFAULT_TICKET_TYPE

    # Map ticket tiers to their display types and sort order
    ticket_types = _TICKET_TIER_TYPES

    # Start with default type, will be overridden if specific ticket found
    registration_type = default_ticket_type

    # Handle missing or invalid ticket references
    if not registration.ticket_id or registration.ticket_id not in context["reg_tickets"]:
        regs_list_add(context, "list_tickets", "e", registration.member)
    else:
        # Process valid ticket and determine registration type
        ticket = context["reg_tickets"][registration.ticket_id]
        regs_list_add(context, "list_tickets", ticket.get("name"), registration.member)
        registration.ticket_show = ticket.get("name")

        # Check for provisional status first, then map ticket tier to type
        if is_registration_provisional(
            registration, event_id=context["event"].id, features=context["features"], context=context
        ):
            registration_type = ("0", _("Provisional"))
        elif ticket.get("tier") in ticket_types:
            registration_type = ticket_types[ticket.get("tier")]

    # Ensure both default and current type categories exist in context
    for type_key in [default_ticket_type, registration_type]:
        if type_key[0] not in context["reg_all"]:
            context["reg_all"][type_key[0]] = {"count": 0, "type": type_key[1], "list": []}

    # Increment count for the determined registration type
    context["reg_all"][registration_type[0]]["count"] += 1

    # Override grouping if disabled - all registrations go to default type
    if context["no_grouping"]:
        registration_type = default_ticket_type

    # Add registration to the appropriate category list
    context["reg_all"][registration_type[0]]["list"].append(registration)


def orga_registrations_membership(registration: Any, context: dict) -> None:
    """Process membership status for registration display.

    Args:
        registration: Registration instance
        context: Context dictionary with membership data

    """
    member = registration.member
    if member.id in context["memberships"]:
        member.membership = context["memberships"][member.id]
    else:
        get_user_membership(member, context["association_id"])
    membership_status_display = member.membership.get_status_display()
    regs_list_add(context, "list_membership", membership_status_display, registration.member)
    registration.membership = member.membership.get_status_display


_slugify_cache: dict[str, str] = {}


def _cached_slugify(name: str) -> str:
    """Return slugified version of name, memoized."""
    if name not in _slugify_cache:
        _slugify_cache[name] = slugify(name)
    return _slugify_cache[name]


def regs_list_add(context: Any, category_list_key: Any, category_name: Any, member: Any) -> None:
    """Add member to categorized registration lists."""
    slugified_key = _cached_slugify(category_name)
    cat = context.setdefault(category_list_key, {})
    if slugified_key not in cat:
        cat[slugified_key] = {"name": category_name, "emails": set(), "players": []}
    entry = cat[slugified_key]
    if member.email not in entry["emails"]:
        entry["emails"].add(member.email)
        entry["players"].append(member.display_member(context))


def _orga_registrations_standard(registration: Any, context: dict) -> None:
    """Process standard registration data including characters and membership.

    Args:
        registration: Registration instance to process
        context: Context dictionary with event data

    """
    # skip if it is gift
    if registration.redeem_code:
        return

    regs_list_add(context, "list_all", "all", registration.member)

    _orga_registration_character(context, registration)

    # membership status
    if "membership" in context["features"]:
        orga_registrations_membership(registration, context)

    # age at run
    if context["registration_reg_que_age"] and registration.member.birth_date and context["run"].start:
        registration.age = calculate_age(registration.member.birth_date, context["run"].start)


def _orga_registration_character(context: dict, registration: Any) -> None:
    """Process character data for registration including factions and customizations.

    Args:
        context: Context dictionary with character data
        registration: Registration instance to update

    """
    if registration.member.uuid not in context["reg_chars"]:
        return

    registration.factions = []
    registration.chars = context["reg_chars"][registration.member.uuid]
    for character in registration.chars:
        if "factions" in character:
            registration.factions.extend(character["factions"])
            for faction_number in character["factions"]:
                if faction_number in context["factions"]:
                    regs_list_add(
                        context,
                        "list_factions",
                        context["factions"][faction_number]["name"],
                        registration.member,
                    )

        if "custom_character" in context["features"]:
            orga_registrations_custom(registration, context, character)

    if "custom_character" in context["features"] and registration.custom:
        for section in context["custom_info"]:
            if not registration.custom[section]:
                continue
            registration.custom[section] = " | ".join(registration.custom[section])


def orga_registrations_custom(registration: Any, context: dict, character_data: Any) -> None:
    """Process custom character information for registration.

    Args:
        registration: Registration instance
        context: Context dictionary with custom field info
        character_data: Character data dictionary

    """
    if not hasattr(registration, "custom"):
        registration.custom = {}

    for custom_field_slug in context["custom_info"]:
        if custom_field_slug not in registration.custom:
            registration.custom[custom_field_slug] = []
        field_value = ""
        if custom_field_slug in character_data:
            field_value = character_data[custom_field_slug]
        if custom_field_slug == "profile" and field_value:
            field_value = f"<img src='{escape(field_value)}' class='reg_profile' />"
        if field_value:
            registration.custom[custom_field_slug].append(field_value)


def registrations_popup(request: HttpRequest, context: dict) -> Any:
    """Handle AJAX popup requests for registration details.

    Args:
        request: HTTP request with popup parameters
        context: Context dictionary with registration data

    Returns:
        dict: Response data for popup

    """
    registration_uuid = request.POST.get("idx", "")
    question_uuid = request.POST.get("tp", "")

    try:
        registration = Registration.objects.get(uuid=registration_uuid, run=context["run"])

        # Get question from cache instead of DB
        cached_questions = get_cached_registration_questions(
            get_event_class_parent(context["event"].id, RegistrationQuestion, context=context)
        )
        question = None
        for q in cached_questions:
            if str(q["uuid"]) == str(question_uuid):
                question = q
                break

        if not question or not can_access_registration_question(context, question.get("allowed_map")):
            return JsonResponse({"k": 0})

        answer = RegistrationAnswer.objects.get(registration=registration, question_id=question["id"])
        # Paragraph and editor answers may hold formatting, any other answer is plain text
        is_html = question["typ"] in [BaseQuestionType.PARAGRAPH, BaseQuestionType.EDITOR]
        answer_html = sanitize_html(answer.text) if is_html else escape(answer.text)
        html_text = f"<h2>{escape(registration)} - {escape(question['name'])}</h2>{answer_html}"
        return JsonResponse({"k": 1, "v": html_text})
    except ObjectDoesNotExist:
        return JsonResponse({"k": 0})


def _orga_registrations_custom_character(context: dict) -> None:
    """Prepare custom character information for registration display.

    Args:
        context: Context dictionary to populate with custom character info

    """
    if "custom_character" not in context["features"]:
        return
    context["custom_info"] = []
    for field_name in ["pronoun", "song", "public", "private", "profile"]:
        if not get_event_config(context["event"].id, "custom_character_" + field_name, context=context):
            continue
        context["custom_info"].append(field_name)


def _orga_registrations_prepare(context: dict) -> None:
    """Prepare registration data including characters, tickets, and questions.

    Args:
        context: Context dictionary to populate with registration data

    """
    context["reg_chars"] = {}
    for character in context["chars"].values():
        if "player_uuid" not in character:
            continue
        if character["player_uuid"] not in context["reg_chars"]:
            context["reg_chars"][character["player_uuid"]] = []
        context["reg_chars"][character["player_uuid"]].append(character)

    context["reg_tickets"] = {}
    # Get tickets from cache and sort by price descending
    tickets = sorted(get_registration_tickets(context["event"].id), key=lambda t: t["price"], reverse=True)
    for ticket in tickets:
        ticket["emails"] = []
        context["reg_tickets"][ticket["id"]] = ticket
    event_questions = get_cached_registration_questions(context["event"].id)
    context["reg_questions"] = _get_registration_fields(context, context["member"], event_questions)
    context["text_field_uuids"] = [
        str(q["uuid"]) for q in event_questions if q["typ"] in [BaseQuestionType.EDITOR, BaseQuestionType.PARAGRAPH]
    ]

    context["no_grouping"] = get_event_config(context["event"].id, "registration_no_grouping", context=context)


def _orga_registrations_discount(context: dict) -> None:
    """Populate context with registration discounts for members if discount feature is enabled."""
    if "discount" not in context["features"]:
        return

    # Initialize discount tracking structures
    context["reg_discounts"] = {}
    discount_items_query = AccountingItemDiscount.objects.filter(registration__run=context["run"])

    # Process each discount item and organize by registration
    for accounting_item_discount in discount_items_query.select_related("registration__member", "disc"):
        regs_list_add(
            context, "list_discount", accounting_item_discount.disc.name, accounting_item_discount.registration.member
        )
        context["reg_discounts"].setdefault(accounting_item_discount.registration_id, []).append(
            accounting_item_discount.disc.name
        )


def _orga_registrations_text_fields(context: dict) -> None:
    """Process editor-type registration questions and add them to context.

    Args:
        context: Context dictionary containing event and registration data

    """
    text_field_uuids = context["text_field_uuids"]

    cached_registration_fields = get_cache_registration_field(context["run"].id, context["run"].event_id)
    for registration in context["registration_list"]:
        registration_uuid = str(registration.uuid)
        if registration_uuid not in cached_registration_fields:
            continue
        for field_uuid in text_field_uuids:
            if field_uuid not in cached_registration_fields[registration_uuid]:
                continue
            (is_redacted, line_number) = cached_registration_fields[registration_uuid][field_uuid]
            setattr(registration, field_uuid + "_red", is_redacted)
            setattr(registration, field_uuid + "_ln", line_number)


def _orga_registrations_char_by_count(context: dict) -> None:
    """Group registrations by number of characters assigned."""
    if "character" not in context["features"]:
        return
    char_by_count: dict[int, list] = {}
    for r in context["registration_list"]:
        if r.redeem_code:
            continue
        count = len(getattr(r, "chars", None) or [])
        char_by_count.setdefault(count, []).append(r)
    context["char_by_count"] = sorted(char_by_count.items())


@login_required
def orga_registrations(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display and manage comprehensive event registration list for organizers.

    Provides detailed registration management interface with filtering, grouping,
    character assignments, ticket types, membership status, accounting info, and
    custom form responses. Supports CSV download and AJAX popup details.

    Args:
        request: HTTP request object with user authentication
        event_slug: Event/run slug identifier

    Returns:
        HttpResponse: Rendered registrations table template
        JsonResponse: AJAX popup content or download file on POST

    Side effects:
        - Caches character and registration data
        - Processes membership statuses for batch operations
        - Calculates accounting totals and payment status

    """
    # Verify user has permission to view registrations
    context = check_event_context(request, event_slug, "orga_registrations")

    # Handle AJAX and download POST requests
    if request.method == "POST":
        # Execute bulk operation on the selected registrations
        if request.POST.get("operation"):
            handle_bulk_registrations(request, context)

        # Return popup detail view for specific registration/question
        if request.POST.get("popup") == "1":
            return registrations_popup(request, context)

        # Generate and return CSV download of all registrations
        if request.POST.get("download") == "1":
            return download(context, Registration, "registration")

    context["page_info"] = OrgaRegistrationForm.page_info

    # Load all cached character, faction, and event data
    get_event_cache_all(context)

    # Prepare registration context with characters, tickets, and questions
    _orga_registrations_prepare(context)

    # Load discount information for all registered members
    _orga_registrations_discount(context)

    # Configure custom character fields if feature enabled
    _orga_registrations_custom_character(context)

    # Check event configs
    for config in ["registration_reg_que_age", "writing_number"]:
        context[config] = get_event_config(
            context["event"].id,
            config,
            context=context,
        )

    # Initialize registration grouping and list dictionaries
    context["reg_all"] = {}
    context["list_factions"] = {}

    # Query active (non-cancelled, non-pending) registrations ordered by last update
    que = get_active_registrations(context["run"].id).order_by("-updated")
    context["registration_list"] = list(que.select_related("member"))

    _registrations_prepare_membership(context)

    # The age is shown only when computed from a birth date shared with the association
    if context["registration_reg_que_age"]:
        members = [r.member for r in context["registration_list"]]
        hide_unshared_fields(members, context["association_id"], ("birth_date",))

    # Process each registration to add computed fields
    for r in context["registration_list"]:
        # Add standard fields: characters, membership status, age
        _orga_registrations_standard(r, context)

        # Add discount information if available
        if "discount" in context["features"] and r.id in context["reg_discounts"]:
            r.discounts = context["reg_discounts"][r.id]

        # Add questbuilder trait information
        _orga_registrations_traits(r, context)

        # Categorize by ticket type and add to appropriate group
        _orga_registrations_tickets(r, context)

    # Sort registration groups for consistent display
    context["reg_all"] = sorted(context["reg_all"].items())

    # Process editor-type question responses for popup display
    _orga_registrations_text_fields(context)

    _orga_registrations_char_by_count(context)

    # Enable bulk upload functionality
    context["upload"] = "registrations"
    handle_bulk_registrations(request, context)
    context["download"] = 1

    # Enable export view if configured
    if get_event_config(context["event"].id, "show_export", context=context):
        context["export"] = "registration"

    _load_preferences_columns(context)

    return render(request, "larpmanager/orga/registration/registrations.html", context)


def _registrations_prepare_membership(context: dict) -> None:
    """Batch-load membership statuses for all registered members."""
    context["memberships"] = {}
    if "membership" not in context["features"]:
        return

    # Create lookup dictionary for efficient membership access
    members_id = [r.member_id for r in context["registration_list"]]
    for el in Membership.objects.filter(association_id=context["association_id"], member_id__in=members_id):
        context["memberships"][el.member_id] = el

    # Bulk-create memberships for members that don't have one yet
    missing_ids = [mid for mid in members_id if mid not in context["memberships"]]
    if not missing_ids:
        return
    Membership.objects.bulk_create(
        [Membership(member_id=mid, association_id=context["association_id"]) for mid in missing_ids],
        ignore_conflicts=True,
    )
    for el in Membership.objects.filter(association_id=context["association_id"], member_id__in=missing_ids):
        context["memberships"][el.member_id] = el


def _load_preferences_columns(context: dict) -> None:
    """Load and configure column visibility preferences for registration list.

    Loads user's saved column visibility preferences from member configuration.
    If no preferences are set, enables the ticket column (and additional tickets
    column, if the feature is active) by default.

    Args:
        context: Context dictionary containing member, event, and reg_questions data

    Side effects:
        Updates context["default_fields"] with JSON string of visible column selectors

    """
    # Load user's saved column visibility preferences
    default_fields_str = context["member"].get_config(f"open_registration_{context['event'].id}")

    # Parse default fields, handling empty or invalid JSON
    # Replace single quotes with double quotes for valid JSON
    try:
        if default_fields_str and default_fields_str.strip():
            default_fields_str = default_fields_str.replace("'", '"')
            default_fields = json.loads(default_fields_str)
        else:
            default_fields = []
    except (json.JSONDecodeError, ValueError):
        default_fields = []

    # If user hasn't set preferences, automatically open default columns
    if not default_fields:
        default_types = {"ticket"}
        if "additional_tickets" in context.get("features", {}):
            default_types.add("additional_tickets")
        default_fields.extend(
            f".lq_{question_uuid}"
            for question_uuid, question in context["reg_questions"].items()
            if question["typ"] in default_types
        )

    context["default_fields"] = json.dumps(default_fields)


@login_required
def orga_registrations_accounting(request: HttpRequest, event_slug: str) -> JsonResponse:
    """Retrieve accounting data for event registrations."""
    context = check_event_context(request, event_slug, "orga_registrations")
    res = _orga_registrations_acc(context)
    return JsonResponse(res)


def _get_question_form_list(context: dict, question: dict) -> tuple[dict[str, str | list[str]], list[str]]:
    """Map registration uuids to their answer to a question; also return uuids whose answer was truncated.

    Choices are returned as list of option names, any other answer as plain text without markup. Values
    are HTML-escaped, since the page inserts them as markup.
    """
    max_length = 100
    kind = get_answer_kind(question["typ"])
    answers = load_registration_answers(context["event"].id, [question], context, registration__run=context["run"])
    res = {}
    popup = []
    for registration_id, registration_uuid in Registration.objects.filter(run=context["run"]).values_list("id", "uuid"):
        if not answers.has_answer(question["id"], registration_id):
            continue
        key = str(registration_uuid)
        if kind is AnswerKind.CHOICE:
            res[key] = [escape(name) for name in answers.get_items(question["id"], registration_id)]
            continue
        value = answers.get_value(question["id"], registration_id)
        if question["typ"] in (BaseQuestionType.PARAGRAPH, BaseQuestionType.EDITOR):
            value = strip_paragraph_tags(value)
        if question["typ"] == BaseQuestionType.EDITOR:
            value = html_clean(value).strip()
        if kind is AnswerKind.TEXT and len(value) >= max_length:
            value = value[:max_length]
            popup.append(key)
        res[key] = escape(value)
    return res, popup


@login_required
def orga_registration_form_list(request: HttpRequest, event_slug: str) -> Any:
    """Handle registration form list management for event organizers.

    Args:
        request: Django HTTP request object
        event_slug: Event slug identifier

    Returns:
        JsonResponse: Registration form data for organizer interface

    """
    context = check_event_context(request, event_slug, "orga_registrations")

    q_uuid = request.POST.get("q_uuid")

    # Get question from cache instead of DB query
    q = next(
        (
            question
            for question in get_cached_registration_questions(context["event"].id)
            if str(question["uuid"]) == str(q_uuid)
        ),
        None,
    )
    if not q or not can_access_registration_question(context, q.get("allowed_map")):
        return None

    res, popup = _get_question_form_list(context, q)

    return JsonResponse({"res": res, "popup": popup, "q_uuid": str(q["uuid"])})


@login_required
def orga_registration_form_email(request: HttpRequest, event_slug: str) -> JsonResponse:
    """Generate email lists for registration question choices in JSON format.

    Returns email addresses and names of registrants grouped by their
    answers to single or multiple choice registration questions. Values are HTML-escaped,
    since the page inserts them as markup.

    Args:
        request: HTTP request object containing POST data with question ID
        event_slug: Event slug identifier

    Returns:
        JsonResponse: Dictionary mapping choice names to lists of emails and names.
                     Format: {choice_name: {"emails": [...], "names": [...]}}
                     Returns empty response if question type is not single/multiple choice
                     or if user lacks permission.

    """
    # Check user permissions for accessing registration data
    context = check_event_context(request, event_slug, "orga_registrations")

    # Extract question ID from POST request
    q_uuid = request.POST.get("q_uuid")

    # Query registration question with optional allowed users annotation
    q = RegistrationQuestion.objects
    if "reg_que_allowed" in context["features"]:
        q = q.annotate(allowed_map=ArrayAgg("allowed__id"))
    q = q.get(event=context["event"], uuid=q_uuid)

    # Check if user has permission to access this specific question
    if "reg_que_allowed" in context["features"] and q.allowed_map and q.allowed_map[0]:
        run_id = context["run"].id
        organizer = 1 in context["all_runs"].get(run_id, {})
        if not organizer and context["member"].id not in q.allowed_map:
            return None

    res = {}

    # Only process single or multiple choice questions
    if q.typ not in [BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE]:
        return None

    # Build mapping of option IDs to option names
    cho = {}
    for opt in RegistrationOption.objects.filter(question=q):
        cho[opt.id] = opt.name

    # Query all choices for this question from active registrations
    que = RegistrationChoice.objects.filter(
        question=q, registration__run=context["run"], registration__cancellation_date__isnull=True
    )

    # Group emails and names by selected option
    for el in que.select_related("registration", "registration__member"):
        if el.option_id not in res:
            res[el.option_id] = {"emails": [], "names": []}
        res[el.option_id]["emails"].append(escape(el.registration.member.email))
        res[el.option_id]["names"].append(escape(el.registration.member.display_member(context)))

    # Convert option IDs to option names in final result
    n_res = {}
    for opt_id, value in res.items():
        n_res[escape(cho[opt_id])] = value

    return JsonResponse(n_res)


@login_required
def orga_registrations_new(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Create a new registration for an event."""
    return orga_registrations_edit(request, event_slug, None)


def _save_registration_edit(
    request: HttpRequest,
    context: dict,
    form: OrgaRegistrationForm,
    registration_uuid: str | None,
    *,
    is_frame: bool,
) -> HttpResponse:
    """Persist a validated registration form and return the appropriate response."""
    registration = form.save()

    # Handle registration deletion if requested
    if request.POST.get("delete") == "1":
        save_log(context, Registration, registration, None, operation_type=LogOperationType.DELETE)
        cancel_reg(registration)
        messages.success(request, _("Registration cancelled"))
        if is_frame:
            return render(request, "elements/dashboard/form_success.html", context)
        return redirect("orga_registrations", event_slug=context["run"].get_slug())

    save_log(context, Registration, registration, registration_uuid)

    for warning in form.full_options_warnings:
        messages.warning(request, warning)

    # Save registration-specific questions and answers
    form.save_registration_questions(registration)

    # Process quest builder data if feature is enabled
    if "questbuilder" in context["features"]:
        _save_questbuilder(context, form, registration)

    # Apply the EasyVerein member discounts by the current membership status
    if not registration.cancellation_date and apply_easyverein_discounts(registration, context["association_id"]):
        recompute_registration(registration)

    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)

    # Redirect based on user choice: continue adding or return to list
    if context["continue_add"]:
        return redirect("orga_registrations_new", context["run"].get_slug())

    return redirect("orga_registrations", event_slug=context["run"].get_slug())


@login_required
def orga_registrations_edit(request: HttpRequest, event_slug: str, registration_uuid: str) -> HttpResponse:
    """Edit or create a registration for an event.

    This function handles both creating new registrations (when num=0) and editing
    existing ones. It processes form submission, handles registration questions,
    and manages quest builder features if available.

    Args:
        request: The HTTP request object containing user data and form submission
        event_slug: Event/run identifier used to locate the specific event
        registration_uuid: Registration UUID - use "0" for creating new registration

    Returns:
        HttpResponse: Rendered registration edit form template or redirect response
                     to registration list on successful form submission

    Raises:
        Http404: If the event or registration (when num > 0) is not found
        PermissionDenied: If user lacks required event permissions

    """
    # Check user permissions and initialize context with event data
    context = check_event_context(request, event_slug, "orga_registrations")
    get_event_cache_all(context)

    # Set additional context flags for template rendering
    context["orga_characters"] = has_event_permission(request, context, context["event"].slug, "orga_characters")
    context["continue_add"] = "continue" in request.POST

    # Check if this is an iframe request
    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    # Load existing registration if editing (num != 0)
    if registration_uuid:
        get_registration(context, registration_uuid)

    # Handle form submission (POST request)
    if request.method == "POST":
        # Initialize form with existing instance for editing or new instance for creation
        if registration_uuid:
            form = OrgaRegistrationForm(
                request.POST,
                instance=context["registration"],
                context=context,
                request=request,
            )
        else:
            form = OrgaRegistrationForm(request.POST, context=context)

        # Process valid form submission
        if form.is_valid():
            return _save_registration_edit(request, context, form, registration_uuid, is_frame=is_frame)

    # Handle GET request: initialize form for display
    elif registration_uuid:
        # Load form with existing registration data for editing
        form = OrgaRegistrationForm(instance=context["registration"], context=context)
    else:
        # Create empty form for new registration
        form = OrgaRegistrationForm(context=context)

    # Prepare final context for template rendering
    context["form"] = form
    context["add_another"] = 1
    context["num"] = registration_uuid
    if registration_uuid:
        context["name"] = str(context["registration"].member)

    if is_frame:
        return render(request, "elements/dashboard/form_frame.html", context)

    return render(request, "larpmanager/orga/edit.html", context)


@login_required
def orga_registrations_delete(request: HttpRequest, event_slug: str, registration_uuid: str) -> HttpResponse:
    """Delete registration for event - Handle as cancellation."""
    context = check_event_context(request, event_slug, "orga_registrations")

    get_registration(context, registration_uuid)

    if request.method == "POST":
        cancel_reg(context["registration"])
        messages.success(request, _("Registration cancelled"))
        return render(request, "elements/dashboard/form_success.html", context)

    registration = context["registration"]
    text = _("Registration")
    context["el_name"] = f"{text} - {registration.member}"
    if registration.ticket:
        context["el_name"] += f" - {registration.ticket.name}"
    return render(request, "elements/dashboard/delete_confirm.html", context)


@login_required
def orga_registrations_customization(request: HttpRequest, event_slug: str, character_uuid: str) -> HttpResponse:
    """Handle organization customization of player registration character relationships.

    Args:
        request: HTTP request object
        event_slug: Event slug string
        character_uuid: Character uuid

    Returns:
        HttpResponse: Rendered edit form or redirect to registrations page

    """
    context = check_event_context(request, event_slug, "orga_registrations")
    get_event_cache_all(context)
    character = get_element_event(context, character_uuid, Character)
    rcr = RegistrationCharacterRel.objects.get(
        character_id=character.id,
        registration__run_id=context["run"].id,
        registration__cancellation_date__isnull=True,
    )

    if request.method == "POST":
        form = RegistrationCharacterRelForm(request.POST, context=context, instance=rcr)
        if form.is_valid():
            form.save()
            save_log(context, RegistrationCharacterRel, rcr, None, operation_type=LogOperationType.UPDATE)
            messages.success(request, _("Player customisation updated!"))
            return redirect("orga_registrations", event_slug=context["run"].get_slug())
    else:
        form = RegistrationCharacterRelForm(instance=rcr, context=context)

    context["form"] = form
    context["num"] = character_uuid
    context["name"] = character.name
    return render(request, "larpmanager/orga/edit.html", context)


@login_required
def orga_registrations_reload(request: HttpRequest, event_slug: str) -> HttpResponseRedirect:
    """Reload registrations for an event run by triggering background checks."""
    # Check user permissions for the event
    context = check_event_context(request, event_slug, "orga_registrations")

    # Collect all active (non-pending) registration IDs for the current run
    registration_ids = [registration.id for registration in get_active_registrations(context["run"].id)]

    # Trigger background registration checks
    reload_registrations(registration_ids)
    return redirect("orga_registrations", event_slug=context["run"].get_slug())


@login_required
def orga_registration_discounts(request: HttpRequest, event_slug: str, registration_uuid: str) -> HttpResponse:
    """Handle registration discounts management for organizers."""
    context = check_event_context(request, event_slug, "orga_registrations")
    get_registration(context, registration_uuid)

    # Get active discounts for this registration
    context["active"] = AccountingItemDiscount.objects.filter(
        registration=context["registration"],
    ).select_related("disc")

    # Get discounts of this run not already applied to the registration, nor applied automatically
    context["available"] = (
        context["run"]
        .discounts.exclude(typ__in=NOT_MANUAL_DISCOUNT_TYPES)
        .exclude(id__in=context["active"].values_list("disc_id", flat=True))
    )
    context["automatic_discount_types"] = NOT_MANUAL_DISCOUNT_TYPES

    return render(request, "larpmanager/orga/registration/discounts.html", context)


@login_required
@confirm_post
def orga_registration_discount_add(
    request: HttpRequest, event_slug: str, registration_uuid: str, discount_uuid: str
) -> Any:
    """Add a discount to a member's registration.

    Args:
        request: HTTP request object
        event_slug: Event slug
        registration_uuid: Registration UUID
        discount_uuid: Discount UUID

    Returns:
        HttpResponseRedirect: Redirect to registration discounts page

    """
    context = check_event_context(request, event_slug, "orga_registrations")
    get_registration(context, registration_uuid)
    get_discount(context, discount_uuid)

    if context["discount"].typ in NOT_MANUAL_DISCOUNT_TYPES:
        msg = "Discount applied automatically"
        raise Http404(msg)

    # Skip if the same discount is already applied to this registration
    (_item, created) = AccountingItemDiscount.objects.get_or_create(
        registration=context["registration"],
        disc=context["discount"],
        defaults={
            "value": context["discount"].initial_deduction,
            "association_id": context["association_id"],
        },
    )
    if created:
        context["registration"].save()
    return redirect(
        "orga_registration_discounts",
        event_slug=context["run"].get_slug(),
        registration_uuid=context["registration"].uuid,
    )


@login_required
@confirm_post
def orga_registration_discount_del(
    request: HttpRequest, event_slug: str, registration_uuid: str, discount_uuid: str
) -> HttpResponse:
    """Delete a discount from a registration and redirect to discounts page."""
    # Check event permissions and get context
    context = check_event_context(request, event_slug, "orga_registrations")

    # Get the registration object
    get_registration(context, registration_uuid)
    get_discount(context, discount_uuid)

    # Delete the discount accounting item for this registration and save registration
    AccountingItemDiscount.objects.filter(
        disc=context["discount"],
        registration=context["registration"],
    ).delete()
    context["registration"].save()

    # Redirect to registration discounts page
    return redirect(
        "orga_registration_discounts",
        event_slug=context["run"].get_slug(),
        registration_uuid=context["registration"].uuid,
    )


@login_required
def orga_registration_requests(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Display pending signup requests, with their answers to the request questions."""
    context = check_event_context(request, event_slug, "orga_registration_requests")
    context["requests_owner_run"] = get_requests_owner_run(context["event"], context=context)
    if not context["requests_owner_run"]:
        context["requests_pointing_events"] = get_pointing_event_names(context["event"], context=context)
    context["list"] = list(
        Registration.objects.filter(run=context["run"], pending=True).order_by("-created").select_related("member")
    )

    questions = get_accessible_registration_questions(context, applicable=RegistrationQuestionApplicable.REQUEST)
    context["questions"] = questions

    registration_ids = [registration.id for registration in context["list"]]
    answers = load_registration_answers(context["event"].id, questions, context, registration_id__in=registration_ids)
    for registration in context["list"]:
        registration.request_cells = [answers.get_value(question.id, registration.id) for question in questions]

    return render(request, "larpmanager/orga/registration_requests.html", context)


@login_required
def orga_registration_request_approve(request: HttpRequest, event_slug: str, registration_uuid: str) -> HttpResponse:
    """Approve a pending signup request: the player can then complete the normal registration.

    Shows a confirmation page before applying the change: bare frame popup when opened
    via the iframe modal, full-chrome confirm page on a direct GET otherwise.
    If the event takes the requests of others, that page asks where to assign the player.
    """
    context = check_event_context(request, event_slug, "orga_registration_requests")
    assignable_runs = get_assignable_runs(context["run"], context=context)
    if assignable_runs:
        return _assign_registration_request(request, context, registration_uuid, assignable_runs)

    get_registration(context, registration_uuid)

    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    if request.method != "POST":
        context["frame"] = is_frame
        context["el_name"] = str(context["registration"].member)
        template = "elements/dashboard/approve_confirm.html" if is_frame else "elements/confirm_action.html"
        return render(request, template, context)

    registration = context["registration"]
    registration.pending = False
    registration.save()

    send_registration_request_accepted_email(registration)
    messages.success(request, _("Signup request approved!"))

    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)
    return redirect("orga_registration_requests", event_slug=context["run"].get_slug())


def _assign_registration_request(
    request: HttpRequest, context: dict, registration_uuid: str, assignable_runs: list[Run]
) -> HttpResponse:
    """Approve a pending signup request into the runs chosen by the organizer, warning if it is not pending."""
    registration = get_object_uuid(
        Registration, registration_uuid, queryset_base=Registration.all_objects, run=context["run"]
    )
    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    runs: list[Run] = []
    if registration.pending and not registration.deleted and not registration.cancellation_date:
        choices = [(run.uuid, str(run)) for run in assignable_runs]
        if request.method == "POST":
            form = SignupRequestAssignForm(request.POST, choices=choices)
        else:
            form = SignupRequestAssignForm(choices=choices)

        # Shown on a GET, and again with its errors on an invalid POST
        if not form.is_valid():
            context.update({"form": form, "frame": is_frame, "el_name": str(registration.member)})
            return render(request, "elements/dashboard/request_assign.html", context)

        runs = [run for run in assignable_runs if run.uuid in form.cleaned_data["runs"]]

    if runs and assign_request(registration.id, runs):
        send_registration_request_assigned_email(registration.member, runs, registration.run_id)
        messages.success(request, _("Signup request approved!"))
    else:
        messages.warning(request, _("This signup request has already been handled"))

    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)
    return redirect("orga_registration_requests", event_slug=context["run"].get_slug())


@login_required
def orga_registration_request_reject(request: HttpRequest, event_slug: str, registration_uuid: str) -> HttpResponse:
    """Reject a pending signup request, soft-deleting it and notifying the player.

    Shows a confirmation page before applying the change: bare frame popup when opened
    via the iframe modal, full-chrome confirm page on a direct GET otherwise.
    """
    context = check_event_context(request, event_slug, "orga_registration_requests")
    get_registration(context, registration_uuid)

    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"

    if request.method != "POST":
        context["frame"] = is_frame
        context["el_name"] = str(context["registration"].member)
        template = "elements/dashboard/delete_confirm.html" if is_frame else "elements/confirm_action.html"
        return render(request, template, context)

    context["registration"].delete()
    messages.success(request, _("Signup request rejected!"))

    if is_frame:
        return render(request, "elements/dashboard/form_success.html", context)
    return redirect("orga_registration_requests", event_slug=context["run"].get_slug())


def _leave_out_easyverein_money(registration: Registration, booked: Decimal) -> None:
    """Take the money paid in EasyVerein, that is paid back there, off the payments of a registration."""
    registration.easyverein_booked = booked
    if booked:
        money_paid = registration.payments.get(PaymentChoices.MONEY, 0) - booked
        registration.payments[PaymentChoices.MONEY] = max(0, money_paid)


@login_required
def orga_cancellations(request: HttpRequest, event_slug: str) -> Any:
    """Display cancelled registrations for event organizers.

    Args:
        request: Django HTTP request object
        event_slug: Event slug identifier

    Returns:
        HttpResponse: Rendered cancellations page with cancelled registration list

    """
    context = check_event_context(request, event_slug, "orga_cancellations")
    context["list"] = (
        Registration.objects.filter(run=context["run"])
        .exclude(cancellation_date__isnull=True)
        .order_by("-cancellation_date")
        .select_related("member")
    )
    regs_id = []
    members_map = {}
    for r in context["list"]:
        regs_id.append(r.id)
        members_map[r.member_id] = r.id

    payments = {}
    for el in AccountingItemPayment.objects.filter(member_id__in=members_map.keys(), registration__run=context["run"]):
        registration_id = members_map[el.member_id]
        if registration_id not in payments:
            payments[registration_id] = []
        payments[registration_id].append(el)

    refunds = {}
    for el in AccountingItemOther.objects.filter(run_id=context["run"].id, cancellation=True):
        registration_id = members_map[el.member_id]
        if registration_id not in refunds:
            refunds[registration_id] = []
        refunds[registration_id].append(el)

    # What was paid in EasyVerein is paid back there: only the rest is to reimburse
    context["easyverein_booked"] = get_easyverein_booked(context["list"], context["association_id"])

    # Check if payed, check if already approved reimburse
    for r in context["list"]:
        accounting_payments = None
        if r.id in payments:
            accounting_payments = payments[r.id]
        get_registration_payments(r, accounting_payments)
        _leave_out_easyverein_money(r, context["easyverein_booked"].get(r.id, 0))

        r.accounting_refunds = None
        if r.id in refunds:
            r.accounting_refunds = refunds[r.id]
        get_accounting_refund(r)

        r.days = get_time_diff(context["run"].end, timezone.localtime(r.cancellation_date).date())

    if context["run"].development == DevelopStatus.CANC:
        context["active_registrations"] = Registration.objects.filter(
            run=context["run"], cancellation_date__isnull=True
        ).exists()
    return render(request, "larpmanager/orga/accounting/cancellations.html", context)


@login_required
def orga_cancel_run(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Show the effect of cancelling all registrations of a cancelled run, and apply it on POST."""
    context = check_event_context(request, event_slug, "orga_cancellations")
    run = context["run"]

    if run.development != DevelopStatus.CANC:
        messages.error(request, _("The event must be in cancelled status"))
        return redirect("orga_cancellations", event_slug=run.get_slug())

    if request.method == "POST":
        cancelled_count = cancel_run(run)
        messages.success(request, _("Registrations cancelled") + f": {cancelled_count}")
        return redirect("orga_cancellations", event_slug=run.get_slug())

    context["summary"] = get_cancel_run_summary(run)
    return render(request, "larpmanager/orga/accounting/cancel_run.html", context)


@login_required
def orga_cancellation_refund(request: HttpRequest, event_slug: str, registration_uuid: str) -> HttpResponse:
    """Handle cancellation refunds for tokens and credits.

    Processes refund requests for cancelled registrations, creating accounting
    entries for token and credit refunds and marking registration as refunded.
    The money paid in EasyVerein is paid back there, and cannot be refunded here.

    Args:
        request: The HTTP request object containing user data and POST parameters
        event_slug: Event identifier string for the run
        registration_uuid: The registration uuid to process refund for

    Returns:
        HttpResponse: Redirect to cancellations page on POST success,
                     or rendered refund form template on GET

    Note:
        Creates AccountingItemOther entries for both token and credit refunds
        when amounts are greater than zero, then marks registration as refunded.

    """
    # Check user permissions and get event context
    context = check_event_context(request, event_slug, "orga_cancellations")

    # Retrieve and validate the registration
    get_registration(context, registration_uuid)

    # Get payment history, without the money paid back in EasyVerein
    registration = context["registration"]
    get_registration_payments(registration)
    easyverein_booked = get_easyverein_booked([registration], context["association_id"]).get(registration.id, 0)
    _leave_out_easyverein_money(registration, easyverein_booked)

    # Process refund form submission
    if request.method == "POST":
        # Extract refund amounts from form data
        try:
            ref_token = int(request.POST.get("inp_token", 0) or 0)
            ref_credit = int(request.POST.get("inp_credit", 0) or 0)
        except (ValueError, TypeError):
            ref_token = 0
            ref_credit = 0

        if easyverein_booked and ref_token + ref_credit > math.ceil(sum(registration.payments.values())):
            messages.error(
                request, _("The money paid in EasyVerein is paid back there: refund at most the rest of the payments")
            )
            return redirect(request.path)

        # Wrap refund operations in atomic transaction to prevent partial refunds
        with transaction.atomic():
            # Check if already refunded to prevent duplicate refunds
            if not context["registration"].refunded:
                # Create token refund accounting entry if amount > 0
                if ref_token > 0:
                    AccountingItemOther.objects.get_or_create(
                        oth=OtherChoices.TOKEN,
                        run=context["run"],
                        descr="Refund",
                        member=context["registration"].member,
                        association_id=context["association_id"],
                        value=ref_token,
                        cancellation=True,
                        defaults={},
                    )

                # Create credit refund accounting entry if amount > 0
                if ref_credit > 0:
                    AccountingItemOther.objects.get_or_create(
                        oth=OtherChoices.CREDIT,
                        run=context["run"],
                        descr="Refund",
                        member=context["registration"].member,
                        association_id=context["association_id"],
                        value=ref_credit,
                        cancellation=True,
                        defaults={},
                    )

                # Mark registration as refunded and save changes
                context["registration"].refunded = True
                context["registration"].save()

        # Redirect back to cancellations overview
        return redirect("orga_cancellations", event_slug=context["run"].get_slug())

    # Preselected percentage of the registration fee refunded, if configured
    refund_perc = get_association_config(context["association_id"], "cancellation_refund_perc", context=context)
    if refund_perc:
        context["refund_perc_index"] = int(refund_perc) // 10

    # Preselected refund method, if configured
    context["refund_method"] = get_association_config(
        context["association_id"], "cancellation_refund_method", context=context
    )

    # Render the refund form template
    return render(request, "larpmanager/orga/accounting/cancellation_refund.html", context)


@login_required
def orga_pre_registrations(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Handle pre-registrations view for organization users."""
    # Check user permissions and get event context
    context = check_event_context(request, event_slug, "orga_pre_registrations")

    # Get pre-registration data for the event
    context["dc"] = get_pre_registration(context["event"])

    # Retrieve pre-registration preferences from association config
    context["preferences"] = get_association_config(context["association_id"], "pre_reg_preferences")

    return render(request, "larpmanager/orga/registration/pre_registrations.html", context)


@login_required
def orga_lottery(request: HttpRequest, event_slug: str) -> HttpResponse:
    """Manage registration lottery system for event organizers.

    This function handles the lottery process for event registrations, allowing organizers
    to randomly select participants from lottery tier registrations and upgrade them to
    a specific ticket tier.

    Args:
        request: HTTP request object containing POST data for lottery execution
        event_slug: Event slug identifier for the specific event

    Returns:
        HttpResponse: Rendered lottery template with either the lottery form or
                     results showing chosen registrations

    Raises:
        Http404: When lottery is already filled (no more spots available for upgrade)

    """
    # Check user permissions for lottery management
    context = check_event_context(request, event_slug, "orga_lottery")

    # Handle lottery execution when form is submitted
    if request.method == "POST" and request.POST.get("submit"):
        # Get current lottery statistics and context
        lottery_info(request, context)

        # Calculate how many registrations need to be upgraded
        to_upgrade = context["num_draws"] - context["num_def"]
        if to_upgrade <= 0:
            msg = "already filled!"
            raise Http404(msg)

        # Fetch all lottery tier registrations for this event run
        regs = Registration.objects.filter(run=context["run"], ticket__tier=TicketTier.LOTTERY)
        regs = list(regs)

        # Randomly shuffle and select registrations for upgrade
        shuffle(regs)
        chosen = regs[0:to_upgrade]

        # Get the target ticket for upgrading selected registrations
        ticket = get_object_or_404(RegistrationTicket, event_id=context["run"].event_id, name=context["ticket"])

        # Upgrade chosen registrations to the target ticket tier
        for el in chosen:
            el.ticket = ticket
            el.save()
            # TODO: Consider sending notification email to selected participants

        # Store chosen registrations in context for template display
        context["chosen"] = chosen

    # Refresh lottery information for template rendering
    lottery_info(request, context)
    return render(request, "larpmanager/orga/registration/lottery.html", context)


def calculate_age(date_of_birth: date, reference_date: date) -> int:
    """Calculate age in years between two dates."""
    return (
        reference_date.year
        - date_of_birth.year
        - ((reference_date.month, reference_date.day) < (date_of_birth.month, date_of_birth.day))
    )


@require_POST
def orga_registration_member(request: HttpRequest, event_slug: str) -> JsonResponse:
    """Handle member registration actions from organizer interface.

    Processes member assignment to events and manages registration status
    changes including validation and permission checks.

    Args:
        request: The HTTP request object containing POST data with member ID
        event_slug: Event identifier string

    Returns:
        JsonResponse: Contains success status and member details HTML if successful,
                     or error status if member/registration not found

    Raises:
        ObjectDoesNotExist: When member or registration cannot be found

    """
    # Check organizer permissions for registration management
    context = check_event_context(request, event_slug, ["orga_registrations", "orga_characters"])
    member_uuid = request.POST.get("mid")

    # Validate member existence
    try:
        member = Member.objects.get(uuid=member_uuid)
    except ObjectDoesNotExist:
        return JsonResponse({"k": 0})

    # Verify member has an active registration for this event, or plays one of its characters
    is_registered = get_active_registrations(context["run"].id).filter(member=member).exists()
    if (
        not is_registered
        and not Character.objects.filter(
            event_id=get_event_class_parent(context["event"].id, Character, context=context), player=member
        ).exists()
    ):
        return JsonResponse({"k": 0})

    # Build member information HTML starting with name and profile
    text = f"<h2>{member.display_real()}</h2>"

    # Add profile image if available
    if member.profile:
        text += f"<img src='{member.profile_thumb.url}' class='member-popup-thumb' />"

    # Always include email address
    text += f"<p><b>Email</b>: {member.email}</p>"

    # Define fields to exclude from display based on permissions
    exclude = ["profile", "newsletter", "language", "presentation"]

    # Add sensitive data to exclusion list if user lacks permission
    if not has_event_permission(request, context, event_slug, "orga_sensitive"):
        exclude.extend(
            [
                "diet",
                "safety",
                "legal_name",
                "birth_date",
                "birth_place",
                "birth_province",
                "nationality",
                "gender",
                "fiscal_code",
                "document_type",
                "document",
                "document_issued",
                "document_expiration",
                "accessibility",
                "residence_address",
            ],
        )

    # Process and display configured member fields
    member_cls: type[Member] = Member
    member_fields = sorted(context["members_fields"])
    hide_unshared_fields([member], context["association_id"])
    member_field_correct(member, member_fields)

    # Iterate through each configured field and add to display
    for field_name in member_fields:
        if not field_name or field_name in exclude:
            continue

        # Get field metadata and value for display
        field_label = member_cls._meta.get_field(field_name).verbose_name  # noqa: SLF001  # Django model metadata
        value = getattr(member, field_name)

        # Only display fields with actual values
        if value:
            text += f"<p><b>{field_label}</b>: {value}</p>"

    # Append member status flags, if the pseudo-feature is active for the association
    if member_flags_active(context["association_id"], context):
        text += get_member_flags_html(member, context["association_id"])

    return JsonResponse({"k": 1, "v": text})
