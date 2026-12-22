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

import csv
import io
import json
import logging
from collections.abc import Callable
from typing import Any

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Count, Exists, Model, OuterRef, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils.html import escape
from django.utils.translation import gettext_lazy as _

from larpmanager.cache.character import get_event_cache_all
from larpmanager.cache.config import get_event_config
from larpmanager.cache.question import get_cached_writing_questions
from larpmanager.cache.rels import get_event_rels_cache
from larpmanager.cache.text_fields import ALLOWED_TYPES, get_cache_text_field
from larpmanager.cache.writing import get_cached_relationship_tags
from larpmanager.models.access import get_event_staffers
from larpmanager.models.casting import Quest, QuestType, Trait
from larpmanager.models.event import ProgressStep
from larpmanager.models.experience import AbilityExp
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    WritingAnswer,
    WritingQuestionType,
    get_def_writing_types,
)
from larpmanager.models.registration import RegistrationCharacterRel
from larpmanager.models.writing import (
    Character,
    CharacterStatus,
    Faction,
    Guild,
    GuildMembership,
    GuildMembershipStatus,
    Plot,
    Prologue,
    RelationshipTag,
    SpeedLarp,
    Writing,
    get_event_class_parent,
    replace_character_names,
)
from larpmanager.templatetags.show_tags import sanitize_html, show_char, show_trait
from larpmanager.utils.core.common import check_field
from larpmanager.utils.core.exceptions import ReturnNowError
from larpmanager.utils.edit.autosave import set_auto_save_writing
from larpmanager.utils.edit.backend import _setup_char_finder
from larpmanager.utils.io.download import download
from larpmanager.utils.io.download.core import csv_response
from larpmanager.utils.services.answers import strip_paragraph_tags
from larpmanager.utils.services.bulk import (
    handle_bulk_characters,
    handle_bulk_factions,
    handle_bulk_plots,
    handle_bulk_quest,
    handle_bulk_trait,
)

logger = logging.getLogger(__name__)


def orga_list_progress_assign(context: dict, typ: type[Model]) -> None:
    """Set up progress and assignment tracking for writing elements.

    Populates the context dictionary with progress steps, assignments, and their
    respective mapping counters based on available features. Counts occurrences
    of each progress step and assignment combination in the provided list.

    Args:
        context: Context dictionary to populate with progress/assignment data.
             Must contain 'features', 'event', and 'list' keys.
        typ: Model type being processed (Character, Plot, etc.)

    Returns:
        None: Function modifies context in-place

    Side Effects:
        Updates context with the following keys:
        - progress_steps: Dict mapping progress step IDs to their string representations
        - progress_steps_map: Counter dict for progress step occurrences
        - assigned: Dict mapping member IDs to their display names
        - assigned_map: Counter dict for assignment occurrences
        - progress_assigned_map: Counter dict for progress/assignment combinations
        - typ: String representation of the model type

    """
    features = context["features"]
    event = context["event"]

    # Initialize progress tracking if feature is enabled
    if "progress" in features:
        context["progress_steps"] = {
            step.id: str(step) for step in ProgressStep.objects.filter(event=event).order_by("order")
        }
        context["progress_steps_map"] = dict.fromkeys(context["progress_steps"], 0)

    # Initialize assignment tracking if feature is enabled
    if "assigned" in features:
        context["assigned"] = {member.id: member.show_nick() for member in get_event_staffers(event.id)}
        context["assigned_map"] = dict.fromkeys(context["assigned"], 0)

    # Initialize combined progress/assignment tracking if both features enabled
    if "progress" in features and "assigned" in features:
        context["progress_assigned_map"] = {
            f"{progress_id}_{assigned_id}": 0
            for progress_id in context["progress_steps"]
            for assigned_id in context["assigned"]
        }

    # Count occurrences of progress steps and assignments in the list
    for element in context["list"]:
        progress_id = element.progress_id
        assigned_id = element.assigned_id

        # Increment progress step counter
        if "progress" in features and progress_id in context.get("progress_steps_map", {}):
            context["progress_steps_map"][progress_id] += 1

        # Increment assignment counter
        if "assigned" in features and assigned_id in context.get("assigned_map", {}):
            context["assigned_map"][assigned_id] += 1

        # Increment combined progress/assignment counter
        if "progress" in features and "assigned" in features:
            key = f"{progress_id}_{assigned_id}"
            if key in context.get("progress_assigned_map", {}):
                context["progress_assigned_map"][key] += 1

    # Store simplified model type name for template usage
    context["typ"] = str(typ._meta).replace("larpmanager.", "")  # type: ignore[attr-defined]  # noqa: SLF001  # Django model metadata


def writing_popup(request: HttpRequest, context: dict, typ: type[Model]) -> JsonResponse:
    """Handle writing element popup requests.

    Args:
        request: Django HTTP request object containing POST data with idx and tp parameters
        context: Context dictionary containing event data and cached information
        typ: Django model class for the writing element type (Character, Plot, etc.)

    Returns:
        JsonResponse containing either:
            - Error response with 400 status for invalid parameters
            - Success response with k=1 and HTML content in v field
            - Not found response with k=0 for missing objects or attributes

    Raises:
        ObjectDoesNotExist: When the requested writing element is not found

    """
    # Load all cached event data into context
    get_event_cache_all(context)

    # Parse and validate the index parameter from POST data (UUID string)
    element_uuid = request.POST.get("idx", "")
    if not element_uuid:
        return JsonResponse({"error": "Invalid idx parameter"}, status=400)

    # Extract the type parameter for attribute lookup
    attribute_type = request.POST.get("tp", "")

    applicable = QuestionApplicable.get_applicable(typ._meta.model_name)  # noqa: SLF001  # Django model metadata
    questions_list = get_cached_writing_questions(context["event"].id, applicable)
    # Convert questions list to dict keyed by UUID for lookup
    questions = {str(q["uuid"]): q for q in questions_list}

    # Retrieve the writing element from database using parent event context
    try:
        writing_element = typ.objects.get(
            uuid=element_uuid, event_id=get_event_class_parent(context["event"].id, typ, context=context)
        )
    except ObjectDoesNotExist:
        return JsonResponse({"k": 0})

    # Check if this is a character question request
    if attribute_type in questions:
        question = questions[attribute_type]
        try:
            writing_answer = WritingAnswer.objects.get(element_id=writing_element.id, question_id=question["id"])
            # Paragraph and editor answers may hold formatting, any other answer is plain text
            is_html = question["typ"] in [BaseQuestionType.PARAGRAPH, BaseQuestionType.EDITOR]
            text = writing_answer.text or ""
            answer_html = sanitize_html(text) if is_html else escape(strip_paragraph_tags(text))
            html_text = f"<h2>{escape(writing_element)} - {escape(question['name'])}</h2>{answer_html}"
            return JsonResponse({"k": 1, "v": html_text})
        except ObjectDoesNotExist:
            return JsonResponse({"k": 0})

    # Verify the requested attribute exists on the element
    if not hasattr(writing_element, attribute_type):
        return JsonResponse({"k": 0})

    # Build HTML response with element title and the field name configured in the form
    field_name = next((q["name"] for q in questions_list if q["typ"] == attribute_type), attribute_type)
    html_content = f"<h2>{escape(writing_element)} - {escape(field_name)}</h2>"

    # Render content based on element type (traits/quests vs characters)
    if typ in [Trait, Quest]:
        html_content += show_trait(context, getattr(writing_element, attribute_type), context["run"], include_tooltip=1)
    else:
        html_content += show_char(context, getattr(writing_element, attribute_type), context["run"], include_tooltip=1)

    return JsonResponse({"k": 1, "v": html_content})


def writing_example(context: dict, typ: Any) -> Any:
    """Generate example writing content for a given type.

    Args:
        context: Context dictionary with event information
        typ (str): Type of writing element to generate example for

    Returns:
        dict: Example content and structure for the writing type

    """
    example_csv_rows = typ.get_example_csv(context["features"])

    csv_buffer = io.StringIO()
    csv_writer = csv.writer(csv_buffer, quoting=csv.QUOTE_ALL)
    csv_writer.writerows(example_csv_rows)

    response = csv_response("example.csv")
    response.write(csv_buffer.getvalue())

    return response


def writing_post(request: HttpRequest, context: dict, writing_element_type: Any, template_name: Any) -> None:
    """Handle POST requests for writing operations.

    Args:
        request: Django HTTP request object
        context: Context dictionary with event data
        writing_element_type: Writing element type class
        template_name: Template name

    Raises:
        ReturnNowError: When download operation needs to return immediately

    """
    if not request.POST:
        return

    if request.POST.get("download") == "1":
        raise ReturnNowError(download(context, writing_element_type, template_name))

    if request.POST.get("example") == "1":
        raise ReturnNowError(writing_example(context, writing_element_type))

    if request.POST.get("popup") == "1":
        raise ReturnNowError(writing_popup(request, context, writing_element_type))


def writing_list(
    request: HttpRequest,
    context: dict,
    writing_type: type[Model],
    template_name: str,
) -> HttpResponse:
    """Handle writing list display with POST processing and bulk operations.

    Manages writing element lists with form submission processing,
    bulk operations, and proper context preparation for different writing types.

    Args:
        request: The HTTP request object containing user data and parameters
        context: Context dictionary containing event data and other shared state
        writing_type: Model class type for the writing element (Character, Plot, etc.)
        template_name: Name string used for template and URL routing

    Returns:
        HttpResponse: Rendered template response for the writing list page

    Note:
        This function modifies the context dictionary in-place and handles various
        writing types through conditional logic and specialized helper functions.

    """
    # Process any POST data for writing operations
    writing_post(request, context, writing_type, template_name)

    # Handle bulk operations on writing elements
    writing_bulk(context, request, writing_type)

    # Extract event from context for query operations
    event = context["event"]
    context["nm"] = template_name

    # Get text fields configuration and writing query results
    text_fields, writing = writing_list_query(context, event, writing_type)

    # Apply type-specific context modifications based on model type
    for model_class, list_handler in _get_writing_list_handlers():
        if issubclass(writing_type, model_class):
            list_handler(context)

    # Setup writing-specific context if writing elements exist
    if writing:
        # noinspection PyProtectedMember, PyUnresolvedReferences
        context["label_typ"] = writing_type._meta.model_name  # noqa: SLF001  # Django model metadata
        context["writing_typ"] = QuestionApplicable.get_applicable(context["label_typ"])

        # Configure upload/download paths if writing type is applicable
        if context["writing_typ"]:
            context["upload"] = f"{template_name}s"
            context["download"] = f"{template_name}s"

        # Setup progress assignment and text field handling
        orga_list_progress_assign(context, writing_type)  # pyright: ignore[reportArgumentType]
        writing_list_text_fields(context, text_fields, writing_type)

        # Prepare final context elements for rendering
        _prepare_writing_list(context)
        _setup_char_finder(context, writing_type)
        _get_custom_form(context)

    if "split_lists" not in context:
        context["split_lists"] = [{"title": "", "list": context["list"]}]

    if check_field(writing_type, "order"):
        context["reorder_model"] = f"orga_{template_name}s"

    # Render the appropriate template based on the name parameter
    return render(request, "larpmanager/orga/writing/" + template_name + "s.html", context)


def _writing_list_ability_exp(context: dict) -> None:
    """Prefetch prerequisites for ability lists."""
    context["list"] = context["list"].prefetch_related("prerequisites")


def _writing_list_relationship_tag(context: dict) -> None:
    """Annotate the number of tagged relationship sides, to avoid a count query per tag."""
    context["list"] = context["list"].annotate(
        relationships_count=Count("relationships", filter=Q(relationships__deleted=None)),
    )


def _get_writing_list_handlers() -> list[tuple[type[Model], Callable[[dict], None]]]:
    """Return (model class, context handler) pairs applied to writing lists of matching type."""
    return [
        (Character, writing_list_char),
        (Plot, writing_list_plot),
        (Faction, writing_list_faction),
        (Guild, writing_list_guild),
        (SpeedLarp, writing_list_speedlarp),
        (Prologue, writing_list_prologue),
        (Quest, writing_list_quest),
        (QuestType, writing_list_questtype),
        (AbilityExp, _writing_list_ability_exp),
        (RelationshipTag, _writing_list_relationship_tag),
    ]


def writing_bulk(context: dict, request: HttpRequest, typ: Any) -> None:
    """Handle bulk operations for different writing element types."""
    type_to_bulk_handler = {
        Character: handle_bulk_characters,
        Faction: handle_bulk_factions,
        Plot: handle_bulk_plots,
        Quest: handle_bulk_quest,
        Trait: handle_bulk_trait,
    }

    if typ in type_to_bulk_handler:
        type_to_bulk_handler[typ](request, context)


def _get_custom_form(context: dict) -> None:
    """Set up custom form questions and field names for writing elements.

    Args:
        context: Context dictionary to populate with form data

    Side effects:
        Updates context with form_questions and fields_name dictionaries

    """
    if not context["writing_typ"]:
        return

    # default name for fields
    context["fields_name"] = {WritingQuestionType.NAME.value: _("Name")}

    questions = get_cached_writing_questions(context["event"].id, context["writing_typ"])
    context["form_questions"] = {}
    for question in questions:
        question["basic_typ"] = question["typ"] in BaseQuestionType.get_basic_types()
        if question["typ"] in context["fields_name"]:
            context["fields_name"][question["typ"]] = question["name"]
        else:
            context["form_questions"][question["uuid"]] = question


def writing_list_query(context: dict, event: Any, model_type: Any) -> tuple[list[str], bool]:
    """Build optimized database query for writing element lists.

    Constructs an efficient Django ORM query for retrieving writing elements
    with appropriate select_related and prefetch_related optimizations based
    on the model type and available features.

    Args:
        context: Context dictionary to store query results under 'list' key.
        event: Event instance used to determine the parent event for filtering.
        model_type: Writing element model class to query against.

    Returns:
        A tuple containing:
            - list[str]: Text fields that were deferred from the query
            - bool: Whether the model is a Writing subclass

    """
    # Determine if this is a Writing model and set up basic query structure
    is_writing_model = issubclass(model_type, Writing)
    deferred_text_fields = ["teaser", "text"]
    context["list"] = model_type.objects.filter(event_id=get_event_class_parent(event.id, model_type, context=context))

    # Optimize query with select_related for Writing models with progress tracking
    if is_writing_model and hasattr(model_type, "progress"):
        context["list"] = context["list"].select_related("progress", "assigned")

    # Defer large text fields for Writing models to improve performance
    if is_writing_model:
        for field_name in deferred_text_fields:
            context["list"] = context["list"].defer(field_name)

    # Apply ordering based on available fields: order > number > updated
    if check_field(model_type, "order"):
        context["list"] = context["list"].order_by("order")
    elif check_field(model_type, "number"):
        context["list"] = context["list"].order_by("number")
    else:
        context["list"] = context["list"].order_by("-updated")

    return deferred_text_fields, is_writing_model


def writing_list_text_fields(context: dict, text_fields: Any, writing_element_type: Any) -> None:
    """Add editor/paragraph-type question fields to text fields list and retrieve cached data."""
    writing_questions = get_cached_writing_questions(context["event"].id, context["writing_typ"])
    text_fields.extend([question["uuid"] for question in writing_questions if question["typ"] in ALLOWED_TYPES])
    retrieve_cache_text_field(context, text_fields, writing_element_type)


def retrieve_cache_text_field(context: dict, text_fields: Any, element_type: Any) -> None:
    """Retrieve and attach cached text field data to writing elements.

    Args:
        context: Context dictionary with list of elements
        text_fields: List of text field names to cache
        element_type: Writing element model class

    """
    cached_text_fields = get_cache_text_field(
        element_type, get_event_class_parent(context["event"].id, element_type, context=context)
    )
    for element in context["list"]:
        if element.uuid not in cached_text_fields:
            continue
        for field_name in text_fields:
            if field_name not in cached_text_fields[element.uuid]:
                continue
            (rendered_text, line_count) = cached_text_fields[element.uuid][field_name]
            setattr(element, field_name + "_red", rendered_text)
            setattr(element, field_name + "_ln", line_count)


def _prepare_writing_list(context: dict) -> None:
    """Prepare context data for writing list display and configuration."""
    questions = get_cached_writing_questions(context["event"].id, context["writing_typ"])

    try:
        name_question = next(q for q in questions if q["typ"] == WritingQuestionType.NAME)
        context["name_que_uuid"] = name_question["uuid"]
    except StopIteration as e:
        logger.debug("Name question not found for writing type %s: %s", context["writing_typ"], e)

    model_name = context["label_typ"].lower()
    context["default_fields"] = context["member"].get_config(f"open_{model_name}_{context['event'].id}")
    if context["default_fields"] == "[]" and context.get("writing_typ"):
        def_types = get_def_writing_types()
        question_field_list = [f"q_{q['uuid']}" for q in questions if q["typ"] in def_types]
        if model_name == "character" and "user_character" in context["features"]:
            question_field_list.insert(0, "player")
        if question_field_list:
            context["default_fields"] = json.dumps(question_field_list)

    set_auto_save_writing(context)

    context["writing_unimportant"] = get_event_config(context["event"].id, "writing_unimportant", context=context)


def writing_list_plot(context: dict) -> None:
    """Build character associations for plot list display."""
    event_relationships = get_event_rels_cache(context["event"].id).get("plots", {})

    for plot in context["list"]:
        plot.character_rels = event_relationships.get(plot.id, {}).get("character_rels", [])


def writing_list_faction(context: dict) -> None:
    """Enriches faction objects with their character relationships from event cache."""
    # Retrieve cached faction relationships for the event
    faction_relationships = get_event_rels_cache(context["event"].id).get("factions", {})

    # Attach character relationships to each faction in the list
    for faction in context["list"]:
        faction.character_rels = faction_relationships.get(faction.id, {}).get("character_rels", [])


def writing_list_guild(context: dict) -> None:
    """Attach accepted character memberships to each guild in the list."""
    guild_ids = [guild.id for guild in context["list"]]
    memberships = (
        GuildMembership.objects.filter(guild_id__in=guild_ids, status=GuildMembershipStatus.ACCEPTED)
        .select_related("character")
        .order_by("character__number")
    )

    rels_by_guild: dict[int, list] = {}
    for membership in memberships:
        rels_by_guild.setdefault(membership.guild_id, []).append(
            (membership.character.uuid, membership.character.name),
        )

    for guild in context["list"]:
        char_rels = rels_by_guild.get(guild.id, [])
        guild.character_rels = {"list": char_rels, "count": len(char_rels)}


def writing_list_speedlarp(context: dict) -> None:
    """Enriches speedlarp list items with their character relationships from event cache."""
    # Retrieve speedlarp relationships from cached event data
    speedlarp_relationships = get_event_rels_cache(context["event"].id).get("speedlarps", {})

    # Attach character relationships to each speedlarp item
    for speedlarp_item in context["list"]:
        speedlarp_item.character_rels = speedlarp_relationships.get(speedlarp_item.id, {}).get("character_rels", [])


def writing_list_prologue(context: dict) -> None:
    """Enrich prologue list items with character relationships from cache."""
    # Retrieve cached prologue relationships for the event
    prologue_relationships = get_event_rels_cache(context["event"].id).get("prologues", {})

    # Attach character relationships to each prologue in the list
    for prologue in context["list"]:
        prologue.character_rels = prologue_relationships.get(prologue.id, {}).get("character_rels", [])


def writing_list_quest(context: dict) -> None:
    """Enrich quest list with trait relationships from cache."""
    # Retrieve cached quest relationships for the event
    quest_relationships = get_event_rels_cache(context["event"].id).get("quests", {})

    # Attach trait relationships to each quest in the list
    for quest in context["list"]:
        quest.trait_rels = quest_relationships.get(quest.id, {}).get("trait_rels", [])


def writing_list_questtype(context: dict) -> None:
    """Add quest relationships to each quest type in the context list."""
    # Retrieve cached quest type relationships for the event
    quest_type_relationships = get_event_rels_cache(context["event"].id).get("questtypes", {})

    # Attach quest relationships to each quest type element
    for quest_type in context["list"]:
        quest_type.quest_rels = quest_type_relationships.get(quest_type.id, {}).get("quest_rels", [])


def writing_list_char(context: dict) -> None:
    """Enhance character list with feature-specific data and relationships.

    This function modifies the character list in the context by adding feature-specific
    data such as player relationships, registration status, and various relationship types
    based on enabled features.

    Args:
        context: Context dictionary containing:
            - list: QuerySet of characters to enhance
            - features: Dict of enabled features
            - event: Event object for relationship data
            - run: Run object for registration checks (when campaign feature enabled)

    Returns:
        None: Modifies context dictionary in place

    """
    split_by_status = "user_character" in context["features"] and get_event_config(
        context["event"].id, "user_character_approval", context=context
    )

    _writing_list_char_query(context, split_by_status=split_by_status)

    # Add character configs (last point where we modify the query, first point where we manipulate the list)
    char_add_addit(context)

    _writing_list_char_rels(context)

    # ---- MANIPULATE LIST

    if "user_character" in context["features"]:
        for character in context["list"]:
            if character.player:
                character.player_display = character.player.display_member(context)

    _writing_list_char_split(context, split_by_status=split_by_status)


def _writing_list_char_query(context: dict, *, split_by_status: bool) -> None:
    """Extend the character list query with player and registration status data."""
    if "user_character" in context["features"]:
        context["list"] = context["list"].select_related("player")

    # Add registration status annotation for campaign events or status split
    if "campaign" in context["features"] or split_by_status:
        context["list"] = context["list"].annotate(
            has_registration=Exists(
                RegistrationCharacterRel.objects.filter(
                    character=OuterRef("pk"),
                    registration__run_id=context["run"].id,
                    registration__cancellation_date__isnull=True,
                ),
            ),
        )


def _writing_list_char_rels(context: dict) -> None:
    """Attach cached relationship data (relationships, plots, factions, ...) of enabled features to characters."""
    event_relationships = get_event_rels_cache(context["event"].id).get("characters", {})

    rel_keys = [
        f"{feature}_rels"
        for feature in ("relationships", "plot", "faction", "speedlarp", "prologue")
        if feature in context["features"]
    ]

    # Add per-tag relationship counts, when the config is enabled
    if "relationships" in context["features"]:
        context["writing_relationship_tags"] = get_event_config(
            context["event"].id, "writing_relationship_tags", context=context
        )
        if context["writing_relationship_tags"]:
            context["relationship_tags"] = get_cached_relationship_tags(context["event"].id)
            rel_keys.append("relationship_tag_counts")

    for character in context["list"]:
        character_rels = event_relationships.get(character.id, {})
        for key in rel_keys:
            setattr(character, key, character_rels.get(key, {} if key == "relationship_tag_counts" else []))


def _writing_list_char_split(context: dict, *, split_by_status: bool) -> None:
    """Split the character list by approval status and/or registration status, if configured."""
    context["campaign_split_registration"] = get_event_config(
        context["event"].id, "campaign_split_registration", context=context
    )
    campaign_split = "campaign" in context["features"] and context["campaign_split_registration"]
    all_chars = list(context["list"])

    # Split list by registration status if config is enabled
    if not split_by_status:
        if campaign_split:
            context["split_lists"] = [
                {"title": "", "list": [c for c in all_chars if c.has_registration]},
                {"title": _("Characters not participating"), "list": [c for c in all_chars if not c.has_registration]},
            ]
        return

    # Split signed up characters by approval status, then list those not signed up
    if not all_chars:
        return
    signed_up = [c for c in all_chars if c.has_registration]
    context["split_lists"] = [
        {"title": label, "list": [c for c in signed_up if c.status == value], "count": True}
        for value, label in CharacterStatus.choices
    ]
    not_signed_up = {"list": [c for c in all_chars if not c.has_registration], "count": True}
    # campaign split shows them openly, otherwise they are hidden behind a toggle
    if campaign_split:
        not_signed_up["title"] = _("Characters not participating")
    else:
        not_signed_up["title"] = _("Not signed up")
        not_signed_up["hidden"] = "chars_not_signed_up"
    context["split_lists"].append(not_signed_up)


def char_add_addit(context: dict) -> None:
    """Add additional configuration data to all characters in the context list."""
    context["list"] = context["list"].prefetch_related("configs")
    for character in context["list"]:
        character.addit = {config.name: config.value for config in character.configs.all()}


def replace_character_names_before_save(instance: object) -> None:
    """Django signal handler to replace character names before saving."""
    if not instance.pk:
        return

    replace_character_names(instance)
