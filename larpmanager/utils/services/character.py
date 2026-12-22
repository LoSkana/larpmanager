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

import logging
import re
from typing import Any

from django.db import transaction
from django.http import Http404
from django.utils.translation import gettext_lazy as _

from larpmanager.cache.character import get_event_cache_all
from larpmanager.cache.config import get_event_config
from larpmanager.cache.experience import get_event_exp_systems
from larpmanager.cache.feature import get_event_features
from larpmanager.cache.fields import visible_writing_fields
from larpmanager.cache.question import get_cached_writing_questions
from larpmanager.cache.registration import search_player
from larpmanager.cache.run import get_event_and_children_run_ids
from larpmanager.cache.writing import get_character_element_fields
from larpmanager.models.casting import AssignmentTrait, Trait
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    QuestionStatus,
    WritingAnswer,
    WritingChoice,
    WritingQuestionType,
)
from larpmanager.models.miscellanea import PlayerRelationship
from larpmanager.models.registration import RegistrationCharacterRel
from larpmanager.models.utils import strip_tags
from larpmanager.models.writing import (
    Character,
    CharacterStatus,
    Faction,
    FactionType,
    Guild,
    GuildMembershipStatus,
    PlotCharacterRel,
    Relationship,
    get_event_class_parent,
)
from larpmanager.utils.auth.permission import has_event_permission
from larpmanager.utils.core.common import get_element
from larpmanager.utils.core.exceptions import HiddenError, NotFoundError
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.registrations.characters import check_character_payment_lock
from larpmanager.utils.services.event import has_access_character
from larpmanager.utils.services.experience import add_char_addit, get_character_calls

logger = logging.getLogger(__name__)


def get_character_relationships(context: dict, *, restrict: bool = True) -> None:
    """Get character relationships with faction and player input data.

    Retrieves and processes character relationships from both system-defined
    relationships and player-inputted relationships. Updates the context with
    formatted relationship data including faction information and text content.

    Args:
        context: Context dictionary containing character, event, run, chars, and factions data.
            Must include 'character', 'event', 'run', and may include 'chars', 'factions'.
        restrict: Whether to filter out relationships with empty text content.
            Defaults to True.

    Returns:
        None: Function modifies context in-place, adding 'rel' list and 'pr' dict.

    Side Effects:
        - Updates context['rel'] with sorted list of relationship data
        - Updates context['pr'] with player relationship objects

    """
    relationship_text_mapping = {}
    character_data_mapping = {}
    auto_uuids: set[str] = set()

    _build_relationships_mappings(context, character_data_mapping, relationship_text_mapping, auto_uuids)

    _build_player_relationships_mappings(context, character_data_mapping, relationship_text_mapping)

    # Build final relationship list sorted by text length
    context["rel"] = []
    for character_uuid in sorted(
        relationship_text_mapping,
        key=lambda k: len(relationship_text_mapping[k]),
        reverse=True,
    ):
        # Skip if character data not found
        if character_uuid not in character_data_mapping:
            logger.debug(
                "Character UUID %s not found in data keys: %s...",
                character_uuid,
                list(character_data_mapping.keys())[:5],
            )
            continue

        relationship_entry = character_data_mapping[character_uuid]
        # Filter empty relationships if restrict is enabled, keeping the ones created from references
        if restrict and len(relationship_text_mapping[character_uuid]) == 0 and character_uuid not in auto_uuids:
            continue

        # Add relationship text and calculate font size based on content length
        relationship_entry["text"] = relationship_text_mapping[character_uuid]
        context["rel"].append(relationship_entry)


def _build_player_relationships_mappings(
    context: dict, character_data_mapping: dict, relationship_text_mapping: dict
) -> None:
    """Build mappings for player-inputted relationships and store in context.

    Processes PlayerRelationship objects for the current player's character,
    overriding system relationships where applicable and adding character data
    for relationships that don't exist in the system.

    Args:
        context: Context dictionary containing character, run, and factions data.
            Must include 'char' with 'player_id', and 'run'. Updates context['pr']
            with player relationship objects.
        character_data_mapping: Dictionary mapping character UUIDs to character data.
            Updated in-place with character data for any new relationships.
        relationship_text_mapping: Dictionary mapping character UUIDs to relationship
            text. Updated in-place, overriding system relationships with player input.

    Side Effects:
        - Updates character_data_mapping with new character data if needed
        - Updates relationship_text_mapping with player-inputted text
        - Sets context['pr'] with player relationships mapping by UUID

    """
    player_relationships_mapping = {}
    # Update with player-inputted relationship data
    player_id = None
    if context.get("character") and context.get("run"):
        rcr = (
            RegistrationCharacterRel.objects.filter(
                character=context["character"],
                registration__run=context["run"],
            )
            .values_list("registration__member_id", flat=True)
            .first()
        )
        player_id = rcr
    if player_id:
        for player_relationship in PlayerRelationship.objects.select_related(
            "target", "registration", "registration__member"
        ).filter(
            registration__member_id=player_id,
            registration__run=context["run"],
        ):
            target_uuid = str(player_relationship.target.uuid)
            player_relationships_mapping[target_uuid] = player_relationship
            # Player input overrides system relationships
            relationship_text_mapping[target_uuid] = player_relationship.text

            # Add character data if not already present (fixes bug where player relationships
            # with characters that don't have system relationships are lost)
            if target_uuid not in character_data_mapping:
                target_character = player_relationship.target
                character_data = target_character.show(context["run"])
                search_player(target_character, character_data, context)
                # Build faction list for display purposes
                character_data["factions_list"] = []
                for faction_number in character_data["factions"]:
                    if not faction_number or faction_number not in context["factions"]:
                        continue
                    faction_data = context["factions"][faction_number]
                    # Skip empty names or secret factions
                    if not faction_data["name"] or faction_data["typ"] == FactionType.SECRET:
                        continue
                    character_data["factions_list"].append(faction_data["name"])
                character_data["factions_list"] = ", ".join(character_data["factions_list"])
                character_data_mapping[target_uuid] = character_data

    # Store player relationships for additional processing
    context["pr"] = player_relationships_mapping


def _build_relationships_mappings(
    context: dict,
    character_data_mapping: dict,
    relationship_text_mapping: dict,
    auto_uuids: set[str],
) -> None:
    """Build mappings for system-defined character relationships.

    Processes Relationship objects for the source character, retrieves target
    character data with faction information, and populates the mapping dictionaries.
    Uses character UUIDs as keys for security.

    Args:
        context: Context dictionary containing character, event, run, and factions data.
            Must include 'character' (source), 'event', 'run', and may include cached
            'chars' data and 'factions' for faction lookups.
        character_data_mapping: Dictionary to populate with character UUID to character
            data mappings. Updated in-place.
        relationship_text_mapping: Dictionary to populate with character UUID to
            relationship text mappings. Updated in-place.
        auto_uuids: Set to populate with the UUIDs of targets of relationships created from references.

    Side Effects:
        - Updates character_data_mapping with character data for all relationship targets
        - Updates relationship_text_mapping with relationship text for all targets
        - Each character data includes a 'factions_list' field with comma-separated
          faction names (excluding secret factions)

    """
    # Process character relationships from the source
    queryset = Relationship.objects.values_list("target__number", "text", "auto").filter(source=context["character"])
    relationship_rows = list(queryset)

    # Collect numbers of characters not already in cache
    cached_chars = context.get("chars", {})
    missing_numbers = [row[0] for row in relationship_rows if row[0] not in cached_chars]

    # Bulk fetch missing characters
    bulk_fetched: dict = {}
    if missing_numbers:
        for target_character in Character.objects.select_related("event", "player").filter(
            event=context["event"],
            number__in=missing_numbers,
        ):
            bulk_fetched[target_character.number] = target_character

    for target_character_number, relationship_text, is_auto in relationship_rows:
        # Check if character data is already cached in context
        if target_character_number in cached_chars:
            character_data = cached_chars[target_character_number]
        elif target_character_number in bulk_fetched:
            target_character = bulk_fetched[target_character_number]
            character_data = target_character.show(context["run"])
            search_player(target_character, character_data, context)
        else:
            continue

        # Build faction list for display purposes
        character_data["factions_list"] = []
        for faction_number in character_data["factions"]:
            if not faction_number or faction_number not in context["factions"]:
                continue
            faction_data = context["factions"][faction_number]
            # Skip empty names or secret factions
            if not faction_data["name"] or faction_data["typ"] == FactionType.SECRET:
                continue
            character_data["factions_list"].append(faction_data["name"])

        # Join faction names and store character data
        character_data["factions_list"] = ", ".join(character_data["factions_list"])
        character_data_mapping[character_data["uuid"]] = character_data
        relationship_text_mapping[character_data["uuid"]] = relationship_text
        if is_auto:
            auto_uuids.add(character_data["uuid"])


def get_character_sheet(context: dict) -> None:
    """Build complete character sheet data for display."""
    context["sheet_char"] = context["character"].show_complete()

    get_character_sheet_fields(context)

    get_character_sheet_factions(context)

    get_character_sheet_guilds(context)

    get_character_sheet_plots(context)

    get_character_sheet_questbuilder(context)

    get_character_sheet_speedlarp(context)

    get_character_sheet_prologue(context)

    get_character_sheet_exp(context)

    get_character_sheet_inventory(context)


def get_character_sheet_inventory(context: dict) -> None:
    """Populate the character sheet with inventory summary data."""
    if "inventory" not in context["features"]:
        return

    context["sheet_inventory"] = context["character"].inventory.all()
    context["sheet_inventory_totals"] = context["character"].get_total_pool_balances()


def get_character_sheet_exp(context: dict) -> None:
    """Populate the character sheet with ability data grouped by type.

    Args:
        context: Context dictionary containing character data and features.
             Expected to have 'features' dict and 'character' object with
             exp_ability_list attribute.

    Returns:
        None: Modifies context dictionary in-place by adding 'sheet_abilities'.

    """
    # Check if experience feature is enabled before processing
    if "experience" not in context["features"]:
        return

    event_id = context["character"].event_id
    context["exp_auto_buy"] = get_event_config(event_id, "exp_auto_buy")
    context["exp_name"] = get_event_config(event_id, "exp_name")

    # Initialize abilities dictionary for grouping by type
    context["sheet_abilities"] = {}

    # Group abilities by their type name
    abilities = list(
        context["character"].exp_ability_list.select_related("typ", "template").order_by("typ__order", "order", "name")
    )
    context["sheet_calls"] = get_character_calls(event_id, abilities)
    for ability in abilities:
        if not ability.typ or not ability.typ.name:
            continue
        # Ensure ability has valid type and name before processing
        if ability.typ.name not in context["sheet_abilities"]:
            context["sheet_abilities"][ability.typ.name] = []
        context["sheet_abilities"][ability.typ.name].append(ability)

    # Add additional character data to context
    add_char_addit(context["character"])

    # Build per-system experience data for display
    context["exp_systems_data"] = [
        {
            "name": sys.name,
            "uuid": str(sys.uuid),
            "tot": context["character"].addit.get(f"exp_tot_{sys.uuid}", 0),
            "used": context["character"].addit.get(f"exp_used_{sys.uuid}", 0),
            "avail": context["character"].addit.get(f"exp_avail_{sys.uuid}", 0),
        }
        for sys in get_event_exp_systems(context["event"].id)
        if not sys.hidden
    ]


def get_character_sheet_prologue(context: dict) -> None:
    """Add character prologues to context if prologue feature is enabled."""
    if "prologue" not in context["features"]:
        return

    # Initialize empty list for sheet prologues
    context["sheet_prologues"] = []

    # Process each prologue in order and add complete data
    for prologue in context["character"].prologues_list.order_by("typ__number"):
        prologue.data = prologue.show_complete()
        context["sheet_prologues"].append(prologue)


def get_character_sheet_speedlarp(context: dict) -> None:
    """Populate context with speedlarp sheet data if feature is enabled."""
    if "speedlarp" not in context["features"]:
        return

    # Initialize speedlarp sheets list
    context["sheet_speedlarps"] = []

    # Process each speedlarp ordered by type
    for speedlarp in context["character"].speedlarps_list.order_by("typ"):
        speedlarp.data = speedlarp.show_complete()
        context["sheet_speedlarps"].append(speedlarp)


def get_character_sheet_questbuilder(context: dict) -> None:
    """Build character sheet with quest and trait relationships.

    Args:
        context: Context dictionary with character, quest, and trait data

    Side effects:
        Updates context with sheet_traits containing complete trait and quest information

    """
    if "questbuilder" not in context["features"]:
        return

    if "char" not in context:
        return

    if "player_uuid" not in context["char"] or "traits" not in context["char"]:
        return

    context["sheet_traits"] = []
    trait_numbers = [context["traits"][tn]["number"] for tn in context["char"]["traits"]]

    # Bulk fetch all needed traits
    trait_objects_by_number = {
        t.number: t
        for t in Trait.objects.select_related("quest").filter(
            event=context["event"],
            number__in=trait_numbers,
        )
    }

    for trait_number in context["char"]["traits"]:
        trait_element = context["traits"][trait_number]
        trait_object = trait_objects_by_number.get(trait_element["number"])
        if not trait_object:
            continue
        trait_data = trait_object.show_complete()
        trait_data["quest"] = trait_object.quest.show_complete()

        trait_data["rels"] = []
        for related_trait_number in trait_element["traits"]:
            if related_trait_number not in context["traits"]:
                continue
            character_number = context["traits"][related_trait_number]["char"]
            trait_data["rels"].append(context["chars"][character_number])

        context["sheet_traits"].append(trait_data)


def get_character_sheet_plots(context: dict) -> None:
    """Add character plot information to context if plot feature is enabled."""
    if "plot" not in context["features"]:
        return

    context["sheet_plots"] = []

    # Get the plot relations of the current event for the character, ordered by sequence
    plot_relations = context["character"].get_plot_characters(context["event"].id)

    for plot_relation in plot_relations:
        # Start with the base plot text
        combined_text = plot_relation.plot.text

        # Add separator and additional text if both exist
        if combined_text and plot_relation.text:
            combined_text += "<hr />"
        if plot_relation.text:
            combined_text += plot_relation.text

        # Add plot entry to context
        context["sheet_plots"].append({"name": plot_relation.plot.name, "text": combined_text})


def get_character_sheet_factions(context: dict, *, only_visible: bool = False) -> None:
    """Retrieve and process faction data for character sheet display.

    Fetches factions associated with a character, along with their writing answers
    and choices, then adds the processed data to the context for rendering.

    Args:
        context: Context dictionary containing character, event, features, and other
             rendering data. Modified in-place to add 'sheet_factions' key.
        only_visible: Whether to include only visible fields. Defaults to False.

    Returns:
        None: Function modifies context dictionary in-place.

    """
    # Early return if faction feature is not enabled
    if "faction" not in context["features"]:
        return

    # If we show all the factions (player / staffer)
    all_factions = {}
    if not only_visible:
        faction_event = get_event_class_parent(context["event"].id, "faction", context=context)
        faction_ids = []
        for faction in context["character"].factions_list.filter(event=faction_event).order_by("order"):
            all_factions[faction.id] = faction.show_complete()
    # Show only public
    else:
        faction_numbers = context["char"].get("factions")
        for faction_number in faction_numbers:
            faction_id = context.get("fac_mapping", {}).get(faction_number)
            all_factions[faction_id] = context["factions"].get(faction_number)

    context["sheet_factions"] = []

    # Prepare writing fields query data for faction-applicable questions
    fields_data = visible_writing_fields(context, QuestionApplicable.FACTION, only_visible=only_visible)

    # Build comprehensive answer mapping: faction_id -> {question_id -> text/choices}
    faction_ids = list(all_factions.keys())
    faction_answers_map = _get_factions_answers_choices(context, fields_data, faction_ids)

    # Process each faction and prepare display data
    for faction_id, faction_data in all_factions.items():
        if not faction_data:
            continue

        # Merge in writing fields from pre-fetched bulk data
        faction_writing_fields = faction_answers_map.get(faction_id, {})
        questions = fields_data.get("questions", {})
        faction_data.update(
            {
                "questions": questions,
                "options": fields_data.get("options", {}),
                "fields": faction_writing_fields,
                "only_text": not any(q.get("typ") == "e" for q in questions.values()),
            },
        )

        # Add processed faction data to context
        context["sheet_factions"].append(faction_data)


def _get_factions_answers_choices(context: dict, fields_data: dict, faction_ids: list) -> dict:
    """Build comprehensive answer mapping: faction_id -> {question_id -> text/choices}."""
    # Determine which questions should be visible based on configuration
    visible_question_ids = []
    if "questions" in fields_data:
        for question_id in fields_data["questions"]:
            question_config_key = str(question_id)
            # Skip questions that are not configured to show for factions
            if "show_all" not in context and question_config_key not in context.get("show_faction", {}):
                continue
            visible_question_ids.append(question_id)

    faction_answers_map = {}
    if visible_question_ids:
        # Bulk fetch all writing answers for performance
        for faction_id, question__uuid, answer_text in WritingAnswer.objects.filter(
            element_id__in=faction_ids,
            question__uuid__in=visible_question_ids,
            question__typ__in=[
                BaseQuestionType.TEXT,
                BaseQuestionType.PARAGRAPH,
                BaseQuestionType.EDITOR,
                BaseQuestionType.QUANTITY,
                WritingQuestionType.COMPUTED,
            ],
        ).values_list("element_id", "question__uuid", "text"):
            # Initialize nested dictionary structure as needed
            if faction_id not in faction_answers_map:
                faction_answers_map[faction_id] = {}
            faction_answers_map[faction_id][question__uuid] = answer_text

        # Bulk fetch all writing choices and group by faction and question
        for faction_id, question__uuid, option_uuid in WritingChoice.objects.filter(
            element_id__in=faction_ids,
            question__uuid__in=visible_question_ids,
            question__typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE],
        ).values_list("element_id", "question__uuid", "option__uuid"):
            # Initialize nested dictionary and list structures as needed
            if faction_id not in faction_answers_map:
                faction_answers_map[faction_id] = {}
            if question__uuid not in faction_answers_map[faction_id]:
                faction_answers_map[faction_id][question__uuid] = []
            faction_answers_map[faction_id][question__uuid].append(option_uuid)
    return faction_answers_map


def get_character_sheet_guilds(context: dict, *, only_visible: bool = False) -> None:
    """Retrieve and process guild data for character sheet display.

    Fetches guilds the character has an accepted membership in, along with
    their writing answers and choices, then adds the processed data to the
    context for rendering.

    Args:
        context: Context dictionary containing character, event, features, and other
             rendering data. Modified in-place to add 'sheet_guilds' key.
        only_visible: Whether to include only visible fields. Defaults to False.

    Returns:
        None: Function modifies context dictionary in-place.

    """
    if "guild" not in context["features"]:
        return

    all_guilds = {}
    if not only_visible:
        guild_event = get_event_class_parent(context["event"].id, "guild", context=context)
        accepted_guilds = (
            Guild.objects.filter(
                event=guild_event,
                memberships__character=context["character"],
                memberships__status=GuildMembershipStatus.ACCEPTED,
            )
            .order_by("order")
            .distinct()
        )
        for guild in accepted_guilds:
            all_guilds[guild.id] = guild.show_complete()
    else:
        guild_numbers = context["char"].get("guilds", [])
        for guild_number in guild_numbers:
            guild_id = context.get("guild_mapping", {}).get(guild_number)
            all_guilds[guild_id] = context["guilds"].get(guild_number)

    context["sheet_guilds"] = []

    fields_data = visible_writing_fields(context, QuestionApplicable.GUILD, only_visible=only_visible)

    guild_ids = list(all_guilds.keys())
    guild_answers_map = _get_guilds_answers_choices(context, fields_data, guild_ids)

    for guild_id, guild_data in all_guilds.items():
        if not guild_data:
            continue

        guild_writing_fields = guild_answers_map.get(guild_id, {})
        questions = fields_data.get("questions", {})
        guild_data.update(
            {
                "questions": questions,
                "options": fields_data.get("options", {}),
                "fields": guild_writing_fields,
                "only_text": not any(q.get("typ") == "e" for q in questions.values()),
            },
        )

        context["sheet_guilds"].append(guild_data)


def _get_guilds_answers_choices(context: dict, fields_data: dict, guild_ids: list) -> dict:
    """Build comprehensive answer mapping: guild_id -> {question_id -> text/choices}."""
    visible_question_ids = []
    if "questions" in fields_data:
        for question_id in fields_data["questions"]:
            question_config_key = str(question_id)
            if "show_all" not in context and question_config_key not in context.get("show_guild", {}):
                continue
            visible_question_ids.append(question_id)

    guild_answers_map = {}
    if visible_question_ids:
        for guild_id, question__uuid, answer_text in WritingAnswer.objects.filter(
            element_id__in=guild_ids,
            question__uuid__in=visible_question_ids,
            question__typ__in=[
                BaseQuestionType.TEXT,
                BaseQuestionType.PARAGRAPH,
                BaseQuestionType.EDITOR,
                BaseQuestionType.QUANTITY,
                WritingQuestionType.COMPUTED,
            ],
        ).values_list("element_id", "question__uuid", "text"):
            if guild_id not in guild_answers_map:
                guild_answers_map[guild_id] = {}
            guild_answers_map[guild_id][question__uuid] = answer_text

        for guild_id, question__uuid, option_uuid in WritingChoice.objects.filter(
            element_id__in=guild_ids,
            question__uuid__in=visible_question_ids,
            question__typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE],
        ).values_list("element_id", "question__uuid", "option__uuid"):
            if guild_id not in guild_answers_map:
                guild_answers_map[guild_id] = {}
            if question__uuid not in guild_answers_map[guild_id]:
                guild_answers_map[guild_id][question__uuid] = []
            guild_answers_map[guild_id][question__uuid].append(option_uuid)
    return guild_answers_map


def get_character_sheet_fields(context: dict) -> None:
    """Update character sheet context with character element fields."""
    # Check if character feature is enabled
    if "character" not in context["features"]:
        return

    # Update sheet character context with element fields
    character_id = _get_character_cache_id(context)
    context["sheet_char"].update(get_character_element_fields(context, character_id, only_visible=False))


def get_char_check(
    request: Any,
    context: dict,
    character_uuid: str,
    *,
    deny_public: bool = False,
    bypass_access_checks: bool = False,
) -> None:
    """Get character with access control checks.

    Retrieves a character from the context and performs various access control
    checks based on user permissions and character visibility settings.

    Args:
        request: Django HTTP request object containing user and session data
        context: Context dictionary containing cached character and event data
        character_uuid: Character uuid to retrieve from the character cache
        deny_public: Whether to apply strict visibility restrictions for non-owners
        bypass_access_checks: Whether to bypass all access checks (admin override)

    Returns:
        None: Modifies context in-place, adding 'char' and potentially 'check' keys

    Raises:
        NotFoundError: If character not found in cache
        HiddenError: If character is hidden from user (not approved, or in a hidden faction)
        Http404: If character access is restricted and user lacks permission

    """
    # Load all event and character data into context cache
    get_event_cache_all(context)

    # Set the current character in context for further processing
    for char in context["chars"].values():
        if char.get("uuid", "") == character_uuid:
            context["char"] = char
            break

    if "char" not in context:
        raise NotFoundError

    is_orga = bypass_access_checks or has_event_permission(request, context, context["event"].slug, "orga_characters")
    is_player = request and request.user.is_authenticated and has_access_character(request, context)

    if not is_orga:
        if not is_player:
            # Public access: hidden characters are not accessible
            if context["char"].get("hide", False):
                raise HiddenError(context["run"].get_slug(), _("Character"))
            if deny_public:
                msg = "Not your character"
                raise Http404(msg)
            # Non-player users see only public fields, never the full sheet
            return
        # Player cannot access their own character until the payment proof is uploaded
        check_character_payment_lock(context)
        if context["char"].get("locked", False):
            # Locked: player sees public fields only (no full sheet)
            return

    get_element(
        context,
        character_uuid,
        "character",
        Character,
        queryset_base=Character.objects.select_related("player"),
    )
    context["check"] = 1


def count_distinct_text_links(text: str) -> int:
    """Count distinct #number character references in HTML text."""
    cleaned = strip_tags(text or "")
    return len(set(re.findall(r"#(\d+)", cleaned)))


def get_chars_relations(text: str, character_numbers: list[int]) -> tuple[list[int], list[int]]:
    """Retrieve character relationship data from text content.

    Searches for character references in the format '#number' within the provided text
    and categorizes them as either active (existing) or extinct (no longer valid)
    characters based on the provided valid character numbers.

    Args:
        text (str): Text content to search for character references in format '#number'
        character_numbers (list[int]): List of valid/active character numbers

    Returns:
        tuple[list[int], list[int]]: A tuple containing:
            - active_characters: List of character numbers found in text that exist in character_numbers
            - extinct_characters: List of character numbers found in text that don't exist in character_numbers

    Note:
        The function searches from the highest possible number (max + 100) down to 1
        to ensure longer numbers are matched first, preventing partial matches.

    """
    active_characters = []
    extinct_characters = []

    # Early return if no valid character numbers provided
    if not character_numbers:
        return active_characters, extinct_characters

    # Strip HTML tags from text for clean processing
    cleaned_text = strip_tags(text)

    # Start search from maximum character number plus buffer to catch any high numbers
    max_character_number = character_numbers[0]

    # Search from high to low numbers to avoid partial matching issues
    for number in range(max_character_number + 100, 0, -1):
        character_reference = f"#{number}"

        # Skip if this character reference isn't in the text
        if character_reference not in cleaned_text:
            continue

        # Remove found reference to prevent duplicate matches
        cleaned_text = cleaned_text.replace(character_reference, "")

        # Categorize as active or extinct based on validity
        if number in character_numbers:
            active_characters.append(number)
        else:
            extinct_characters.append(number)

    return active_characters, extinct_characters


def check_missing_mandatory(context: dict) -> None:
    """Check for missing mandatory character writing fields."""
    context["missing_fields"] = []
    missing_question_names = []

    question_type_to_model = {
        **dict.fromkeys(BaseQuestionType.get_answer_types(), WritingAnswer),
        **dict.fromkeys(BaseQuestionType.get_choice_types(), WritingChoice),
    }

    questions = get_cached_writing_questions(context["event"].id, QuestionApplicable.CHARACTER)
    character_id = _get_character_cache_id(context)

    # Collect mandatory questions grouped by model
    mandatory_by_model: dict = {WritingAnswer: [], WritingChoice: []}
    mandatory_question_names: dict = {}
    for question in questions:
        if question["status"] != QuestionStatus.MANDATORY:
            continue
        model = question_type_to_model.get(question["typ"])
        if model:
            mandatory_by_model[model].append(question["id"])
            mandatory_question_names[question["id"]] = question["name"]

    # Bulk fetch answered question ids for each model
    answered_ids: set = set()
    for model, question_ids in mandatory_by_model.items():
        if question_ids:
            answered_ids.update(
                model.objects.filter(
                    element_id=character_id,
                    question_id__in=question_ids,
                ).values_list("question_id", flat=True)
            )

    for question_id, question_name in mandatory_question_names.items():
        if question_id not in answered_ids:
            missing_question_names.append(question_name)

    context["missing_fields"] = ", ".join(missing_question_names)


def _get_character_cache_id(context: dict) -> int:
    """Get id of loaded character in context."""
    if "char" not in context:
        return context["character"].id
    character_number = context["char"]["number"]
    return context["char_mapping"][character_number]


def extract_char_numbers_from_texts(texts: list[str]) -> set[int]:
    """Extract character numbers referenced via #N or @N patterns from a list of texts."""
    combined = strip_tags(" ".join(t for t in texts if t))
    return {int(n) for n in re.findall(r"[#@](\d+)", combined)}


def _collect_sources_map(character: Character) -> dict[int, set[str]]:
    """Build mapping of referenced character numbers to source names."""
    sources_map: dict[int, set[str]] = {}

    def _add_refs(text: str, source_name: str) -> None:
        for number in extract_char_numbers_from_texts([text]):
            sources_map.setdefault(number, set()).add(source_name)

    # The main sheet text is the obvious source, so it is not named
    _add_refs(character.text or "", "")

    for answer in WritingAnswer.objects.filter(element_id=character.pk, deleted__isnull=True).select_related(
        "question"
    ):
        _add_refs(answer.text or "", answer.question.name)

    for pcr in PlotCharacterRel.objects.filter(character=character, deleted__isnull=True).select_related("plot"):
        _add_refs(pcr.text or "", pcr.plot.name)
        _add_refs(pcr.plot.text or "", pcr.plot.name)

    faction_event = get_event_class_parent(character.event_id, "faction")
    faction_qs = character.factions_list.filter(event=faction_event, deleted__isnull=True)
    for faction in faction_qs:
        _add_refs(faction.text or "", faction.name)

    if character.player_id:
        run_ids = get_event_and_children_run_ids(character.event_id)
        for assignment in AssignmentTrait.objects.filter(
            member_id=character.player_id, run_id__in=run_ids, deleted__isnull=True
        ).select_related("trait"):
            if assignment.trait:
                _add_refs(assignment.trait.text or "", assignment.trait.name)

    sources_map.pop(character.number, None)
    return sources_map


def _persist_auto_relationships(character: Character, sources_map: dict[int, set[str]]) -> None:
    """Sync auto Relationship rows for character based on sources_map."""
    with transaction.atomic():
        ref_chars_by_number = {
            c.number: c
            for c in Character.objects.filter(
                event_id=character.event_id, number__in=sources_map.keys(), deleted__isnull=True
            )
        }

        Relationship.objects.filter(source=character, auto=True, deleted__isnull=True).exclude(
            target__number__in=sources_map.keys()
        ).delete()

        existing_manual_targets = set(
            Relationship.objects.filter(source=character, auto=False, deleted__isnull=True).values_list(
                "target__number", flat=True
            )
        )

        for number, sources in sources_map.items():
            if number not in ref_chars_by_number or number in existing_manual_targets:
                continue
            ref_char = ref_chars_by_number[number]
            source_text = ", ".join(f"<b><i>{s}</i></b>" for s in sorted(sources) if s)
            updated = Relationship.objects.filter(
                source=character, target=ref_char, auto=True, deleted__isnull=True
            ).update(text=source_text)
            if not updated:
                Relationship.objects.create(source=character, target=ref_char, auto=True, text=source_text)


def update_character_referenced_chars(character_id: int) -> None:
    """Compute and persist auto Relationships for all characters referenced in this character's content."""
    try:
        character = Character.objects.select_related("event", "player").get(pk=character_id)
    except Character.DoesNotExist:
        return
    if get_event_config(character.event_id, "writing_disable_auto_relationship"):
        return
    sources_map = _collect_sources_map(character)
    _persist_auto_relationships(character, sources_map)


@background_auto(queue="cache-rels", skip_duplicates=True)
def update_character_referenced_chars_background(character_id: int) -> None:
    """Compute and persist auto Relationships for characters referenced in a character's content."""
    update_character_referenced_chars(character_id)


def reset_campaign_character_status(relation: RegistrationCharacterRel) -> bool:
    """Move an approved campaign character back to revision when assigned to a new run.

    Runs only when the campaign and user_character features and the
    user_character_approval and reset_character_status configs are enabled, and only
    for characters already played in a previous run. Returns True if the status was changed.
    """
    character = relation.character
    if character.status != CharacterStatus.APPROVED:
        return False

    features = get_event_features(character.event_id)
    if "campaign" not in features or "user_character" not in features:
        return False

    for config in ["user_character_approval", "reset_character_status"]:
        if not get_event_config(character.event_id, config):
            return False

    played_before = (
        RegistrationCharacterRel.objects.filter(
            character_id=character.id,
            registration__cancellation_date__isnull=True,
            registration__deleted__isnull=True,
        )
        .exclude(registration__run_id=relation.registration.run_id)
        .exists()
    )
    if not played_before:
        return False

    character.status = CharacterStatus.REVIEW
    return True


def auto_assign_character_faction(character: Character) -> None:
    """Auto-assign a character to a faction matching one of its chosen options.

    Runs only when the user_character and faction features and the
    user_character_auto_faction config are enabled. If character approval is
    enabled, only runs for approved characters. Skips characters that already
    have a primary faction; assigns the first visible faction (by order)
    whose name matches one of the character's chosen option names.
    """
    event_id = character.event_id
    features = get_event_features(event_id)
    if "user_character" not in features or "faction" not in features:
        return

    if not get_event_config(event_id, "user_character_auto_faction"):
        return

    if get_event_config(event_id, "user_character_approval") and character.status != CharacterStatus.APPROVED:
        return

    if character.factions_list.filter(typ=FactionType.PRIM).exists():
        return

    option_names = WritingChoice.objects.filter(
        element_id=character.id,
        question__event_id=get_event_class_parent(event_id, "writingquestion"),
        question__applicable=QuestionApplicable.CHARACTER,
    ).values_list("option__name", flat=True)
    if not option_names:
        return

    faction_event_id = get_event_class_parent(event_id, "faction")
    faction = (
        Faction.objects.filter(event_id=faction_event_id, hide=False, name__in=option_names).order_by("order").first()
    )
    if faction:
        character.factions_list.add(faction)
