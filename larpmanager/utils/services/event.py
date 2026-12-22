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

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import F, Prefetch, Q
from django.utils.translation import gettext_lazy as _, override

from larpmanager.accounting.registration import check_automatic_discounts_runs
from larpmanager.cache.accounting import clear_registration_accounting_cache
from larpmanager.cache.basic import _get_event_parent_id, get_run_basic_cache, reset_event_basic_cache
from larpmanager.cache.bulk import reset_bulk_options_cache
from larpmanager.cache.button import clear_event_button_cache
from larpmanager.cache.character import clear_event_cache_all_runs, clear_run_cache_and_media
from larpmanager.cache.config import get_event_config, reset_event_configs, reset_run_configs
from larpmanager.cache.event_text import clear_event_text_cache
from larpmanager.cache.experience import clear_event_exp_cache, get_exp_effective_event_id
from larpmanager.cache.feature import clear_event_features_cache, get_event_features
from larpmanager.cache.fields import clear_event_fields_cache
from larpmanager.cache.links import clear_run_event_links_cache
from larpmanager.cache.question import (
    clear_registration_questions_cache,
    clear_writing_questions_cache,
)
from larpmanager.cache.registration_counts import clear_registration_counts_cache
from larpmanager.cache.registration_lookup import clear_registration_tickets_cache, get_registration_tickets
from larpmanager.cache.rels import clear_event_relationships_cache
from larpmanager.cache.role import remove_event_role_cache
from larpmanager.cache.run import get_event_and_children_run_ids, reset_cache_config_run, reset_cache_run
from larpmanager.cache.text_fields import reset_text_fields_cache
from larpmanager.cache.widget import clear_widget_cache
from larpmanager.cache.wwyltd import reset_orga_configs_cache
from larpmanager.forms.event import OrgaAppearanceForm
from larpmanager.mail.registration import notify_character_full_options
from larpmanager.models.access import EventRole, get_event_organizers_by_event
from larpmanager.models.base import Feature, auto_set_uuid, debug_set_uuid
from larpmanager.models.event import Event, EventConfig, Run
from larpmanager.models.experience import SystemExp
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    QuestionStatus,
    QuestionVisibility,
    RegistrationQuestion,
    RegistrationQuestionApplicable,
    RegistrationQuestionType,
    WritingQuestion,
    WritingQuestionType,
)
from larpmanager.models.registration import Registration, RegistrationCharacterRel, RegistrationTicket, TicketTier
from larpmanager.models.writing import Character, Faction, FactionType, get_event_class_parent, get_event_elements
from larpmanager.utils.auth.permission import has_event_permission
from larpmanager.utils.core.clone_guard import is_clone_active
from larpmanager.utils.core.copy import copy_appearance_fields
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.registrations.characters import (
    get_character_full_options,
    get_character_full_options_message,
)
from larpmanager.utils.registrations.signals import apply_registration_post_save_updates
from larpmanager.utils.services.inventory import generate_base_inventories

if TYPE_CHECKING:
    from django.http import HttpRequest


def get_character_filter(character: Any, character_registrations: Any, active_filters: Any) -> bool:
    """Check if character should be included based on filter criteria."""
    if "free" in active_filters and character.id in character_registrations:
        return False
    return not ("mirror" in active_filters and character.mirror_id and character.mirror_id in character_registrations)


def get_event_filter_characters(context: dict, character_filters: Any) -> None:
    """Get filtered characters organized by factions for event display.

    Args:
        context (dict): Event context to update
        character_filters (list): Character filter criteria

    Side effects:
        Updates context with filtered factions and characters lists

    """
    character_registrations = {
        relation.character_id: relation.registration
        for relation in RegistrationCharacterRel.objects.filter(
            registration__run=context["run"],
            registration__cancellation_date__isnull=True,
        ).select_related("registration", "registration__member")
    }

    context["factions"] = []
    if "faction" in context["features"] and context["show_faction"]:
        context["factions"] = _get_primary_factions_filtered(context, character_registrations, character_filters)

    if not context["factions"]:
        context["factions"].append(_get_default_faction_filtered(context, character_registrations, character_filters))


def _filter_characters_for_display(characters: Any, character_registrations: dict, character_filters: Any) -> list:
    """Return visible characters matching the filters, with their display data set."""
    filtered = []
    for character in characters:
        if character.hide or not get_character_filter(character, character_registrations, character_filters):
            continue
        character.data = character.show_red()
        filtered.append(character)
    return filtered


def _get_primary_factions_filtered(context: dict, character_registrations: dict, character_filters: Any) -> list:
    """Return primary factions, in order, each with its non-empty list of filtered characters."""
    faction_query = (
        get_event_elements(context["event"].id, Faction, context=context).filter(typ=FactionType.PRIM).order_by("order")
    )
    character_prefetch = Prefetch(
        "characters",
        queryset=Character.objects.filter(hide=False).order_by("number"),
    )
    factions = []
    for faction in faction_query.prefetch_related(character_prefetch):
        faction.chars = _filter_characters_for_display(
            faction.characters.all(), character_registrations, character_filters
        )
        if faction.chars:
            faction.data = faction.show_red()
            factions.append(faction)
    return factions


def _get_default_faction_filtered(context: dict, character_registrations: dict, character_filters: Any) -> Faction:
    """Return a placeholder faction holding all filtered characters, with their registration data."""
    characters = list(get_event_elements(context["event"].id, Character, context=context).filter(hide=False))
    for character in characters:
        if character.id in character_registrations:
            character.registration = character_registrations[character.id]
            character.member = character.registration.member

    default_faction = Faction()
    default_faction.number = 0
    default_faction.name = "all"
    default_faction.data = default_faction.show_red()
    # Sort characters by number for consistent ordering
    default_faction.chars = _filter_characters_for_display(
        sorted(characters, key=lambda c: c.number), character_registrations, character_filters
    )
    return default_faction


def has_access_character(request: HttpRequest, context: dict) -> bool:
    """Check if user has access to view/edit a specific character."""
    if not request.user.is_authenticated:
        return False

    if has_event_permission(request, context, context["event"].slug, "orga_characters"):
        return True

    current_member_uuid = context["member"].uuid

    if "owner_uuid" in context["char"] and context["char"]["owner_uuid"] == current_member_uuid:
        return True

    return bool("player_uuid" in context["char"] and context["char"]["player_uuid"] == current_member_uuid)


def update_run_plan_on_event_change(run_instance: Any) -> None:
    """Set run plan from association default if not already set."""
    if not run_instance.plan and run_instance.event:
        plan_updates = {"plan": run_instance.event.association.plan}
        Run.objects.filter(pk=run_instance.pk).update(**plan_updates)


def prepare_campaign_event_data(event_instance: Any) -> None:
    """Prepare campaign event data before saving.

    Args:
        event_instance: Event instance being saved

    """
    if event_instance.pk:
        try:
            event_instance._old_parent_id = _get_event_parent_id(event_instance.pk)  # noqa: SLF001  # Internal flag for parent change detection
        except ObjectDoesNotExist:
            event_instance._old_parent_id = None  # noqa: SLF001  # Internal flag for parent change detection
    else:
        event_instance._old_parent_id = None  # noqa: SLF001  # Internal flag for parent change detection


def create_default_event_setup(event: Any) -> None:
    """Set up event with runs, tickets, and forms after save.

    Args:
        event: Event instance that was saved

    """
    if event.deleted:
        return

    if event.template:
        return

    if not event.runs.exists():
        Run.objects.create(event=event, number=1)
        skin_features = event.association.skin.default_features.filter(overall=False)
        if skin_features.exists():
            event.features.add(*skin_features)

    event_features = get_event_features(event.id)

    save_event_tickets(event_features, event)

    save_event_registration_form(event_features, event)

    save_event_character_form(event_features, event)

    if "experience" in event_features and not get_event_elements(event.id, SystemExp).exists():
        target_id = get_event_class_parent(event.id, SystemExp)
        SystemExp.objects.get_or_create(event_id=target_id, number=1, defaults={"name": "XP"})

    clear_event_features_cache(event.id)

    clear_event_fields_cache(event.id)


def save_event_tickets(features: Any, instance: object) -> None:
    """Create default registration tickets for event.

    Args:
        features (dict): Enabled features for the event
        instance: Event instance to create tickets for

    """
    # create tickets if not exists
    tickets = [
        ("", TicketTier.STANDARD, "Standard"),
        ("waiting", TicketTier.WAITING, "Waiting"),
        ("filler", TicketTier.FILLER, "Reserve"),
    ]

    existing_tiers = {t["tier"] for t in get_registration_tickets(instance.id)}
    for ticket in tickets:
        if ticket[0] and ticket[0] not in features:
            continue
        if ticket[1] not in existing_tiers:
            RegistrationTicket.objects.create(event=instance, tier=ticket[1], name=ticket[2])


def save_event_character_form(features: dict, instance: object) -> None:
    """Create character form questions based on enabled features.

    This function initializes character form questions for an event based on the
    enabled features. It creates default writing question types and adds feature-specific
    writing elements as needed.

    Args:
        features: Dictionary of enabled features for the event, where keys are
                 feature names and values indicate if they're active
        instance: Event instance to create form for

    Returns:
        None

    Note:
        - Returns early if 'character' feature is not enabled
        - Uses parent event's form if instance has a parent
        - Activates organization language before processing

    """
    # Early return if character feature is not enabled
    if "character" not in features:
        return

    # Use parent event's form if this event has a parent
    if instance.parent:
        return

    # Activate the organization's language for proper localization
    with override(_get_orga_lang(instance)):
        # Define default question types with their properties: only the name is required
        def_tps = {
            WritingQuestionType.NAME: ("Name", QuestionStatus.MANDATORY, QuestionVisibility.PUBLIC, 1000, 1),
            WritingQuestionType.TEASER: ("Presentation", QuestionStatus.OPTIONAL, QuestionVisibility.PUBLIC, 10000, 2),
            WritingQuestionType.SHEET: ("Text", QuestionStatus.OPTIONAL, QuestionVisibility.PRIVATE, 50000, 3),
        }

        # Get basic custom question types from the system - 'file' is organizer-repeatable
        # like the basic types, not an auto-managed singleton field like title/cover/hide
        custom_tps = BaseQuestionType.get_basic_types() | {WritingQuestionType.FILE}

        # Initialize character form questions with both custom and default types
        _init_character_form_questions(custom_tps, def_tps, features, instance)

        # Add quest and trait writing elements if questbuilder feature is enabled
        if "questbuilder" in features:
            _init_writing_element(instance, def_tps, [QuestionApplicable.QUEST, QuestionApplicable.TRAIT])

        # Add prologue writing elements if prologue feature is enabled
        if "prologue" in features:
            _init_writing_element(instance, def_tps, [QuestionApplicable.PROLOGUE])

        # Add faction writing elements if faction feature is enabled
        if "faction" in features:
            extra = [typ for typ in [WritingQuestionType.HIDE, WritingQuestionType.LOCKED] if typ in features]
            _init_writing_element(instance, def_tps, [QuestionApplicable.FACTION], extra_types=extra or None)

        # Add guild writing elements if guild feature is enabled
        if "guild" in features:
            _init_writing_element(instance, def_tps, [QuestionApplicable.GUILD])

        # Add plot writing elements with modified teaser settings if plot feature is enabled
        if "plot" in features:
            # Create a copy of default types with modified teaser for plot concept
            plot_tps = dict(def_tps)
            plot_tps[WritingQuestionType.TEASER] = (
                "Concept",
                QuestionStatus.OPTIONAL,
                QuestionVisibility.PUBLIC,
                3000,
                2,
            )
            _init_writing_element(instance, plot_tps, [QuestionApplicable.PLOT])


def _init_writing_element(
    instance: object,
    default_question_types: Any,
    question_applicables: Any,
    extra_types: list | None = None,
) -> None:
    """Initialize writing questions for specific applicables in an event instance.

    Args:
        instance: Event instance to initialize writing elements for
        default_question_types: Dictionary of default question types and their configurations
        question_applicables: List of QuestionApplicable types to create questions for
        extra_types: Optional list of additional special question types to add

    """
    for applicable in question_applicables:
        existing_qs = get_event_elements(instance.id, WritingQuestion).filter(applicable=applicable)

        if not existing_qs.exists():
            writing_questions = [
                WritingQuestion(
                    event=instance,
                    typ=question_type,
                    name=_(config[0]),
                    status=config[1],
                    visibility=config[2],
                    max_length=config[3],
                    applicable=applicable,
                    order=config[4],
                )
                for question_type, config in default_question_types.items()
            ]
            # Manually set UUIDs since bulk_create doesn't trigger pre_save signals
            for question in writing_questions:
                auto_set_uuid(question)
            WritingQuestion.objects.bulk_create(writing_questions)

            # Update UUIDs for debug mode after bulk_create (when IDs are assigned)
            # Note: bulk_create doesn't trigger post_save, so we need to manually update
            for question in writing_questions:
                debug_set_uuid(question, created=True)

            clear_writing_questions_cache(instance.id)

        if extra_types:
            existing_types = set(existing_qs.values_list("typ", flat=True))
            for typ in extra_types:
                if typ not in existing_types:
                    WritingQuestion.objects.create(
                        event=instance,
                        typ=typ,
                        name=_(typ.capitalize()),
                        status=QuestionStatus.HIDDEN,
                        visibility=QuestionVisibility.HIDDEN,
                        max_length=1000,
                        applicable=applicable,
                    )
                    clear_writing_questions_cache(instance.id)


def _init_character_form_questions(
    custom_types: set,
    default_types: dict,
    features: dict,
    instance: object,
) -> None:
    """Initialize character form questions during model setup.

    Sets up default and custom question types for character creation forms,
    managing question creation and deletion based on enabled features and
    existing question configurations.

    Args:
        custom_types: Set of custom question types to exclude from processing
        default_types: Dictionary mapping default question types to their configuration
                (name, status, visibility, max_length)
        features: Dict of enabled feature names
        instance: Event instance to create questions for

    Returns:
        None

    """
    # Get existing character questions and their types
    existing_questions = get_event_elements(instance.id, WritingQuestion).filter(
        applicable=QuestionApplicable.CHARACTER
    )
    existing_types = set(existing_questions.values_list("typ", flat=True).distinct())

    # Get all available question types, excluding custom ones
    choices = dict(WritingQuestionType.choices)
    available_types = choices.keys()
    available_types -= custom_types

    # Create default question types if no questions exist yet
    if not existing_types:
        for question_type, config in default_types.items():
            WritingQuestion.objects.create(
                event=instance,
                typ=question_type,
                name=_(config[0]),
                status=config[1],
                visibility=config[2],
                max_length=config[3],
                applicable=QuestionApplicable.CHARACTER,
            )

    # Determine which types should not be removed (defaults + experience feature)
    protected_types = set(default_types.keys())
    if "experience" in features:
        protected_types.add(WritingQuestionType.COMPUTED)
    available_types -= protected_types

    # Process each remaining question type based on feature availability
    for question_type in sorted(available_types):
        # Create question if feature is enabled but question doesn't exist
        if question_type in features and question_type not in existing_types:
            WritingQuestion.objects.create(
                event=instance,
                typ=question_type,
                name=_(question_type.capitalize()),
                status=QuestionStatus.HIDDEN,
                visibility=QuestionVisibility.HIDDEN,
                max_length=1000,
                applicable=QuestionApplicable.CHARACTER,
            )
        # Remove question if feature is disabled but question exists
        if question_type not in features and question_type in existing_types:
            WritingQuestion.objects.filter(event=instance, typ=question_type).delete()


def save_event_registration_form(features: dict, instance: object) -> None:
    """Create registration form questions based on enabled features.

    This function manages the creation and deletion of registration questions
    for an event based on the features that are enabled. It ensures that
    default question types are always present and adds/removes feature-specific
    questions as needed.

    Args:
        features: Dictionary of enabled features for the event, where keys
            are feature names and values indicate if the feature is active.
        instance: Event instance to create the registration form for.

    Returns:
        None

    """
    # Activate the organization's language for proper translations
    with override(_get_orga_lang(instance)):
        # Define default question types that should always be present
        def_tps = {RegistrationQuestionType.TICKET}

        # Help text descriptions for default question types
        help_texts = {
            RegistrationQuestionType.TICKET: _("Your registration ticket"),
        }

        # Get basic question types that are always available
        basic_tps = BaseQuestionType.get_basic_types()

        # Query existing questions and get their types
        que = get_event_elements(instance.id, RegistrationQuestion)
        types = set(que.values_list("typ", flat=True).distinct())

        # Get all available question type choices and filter out basic types
        choices = dict(RegistrationQuestionType.choices)
        all_types = choices.keys()
        all_types -= basic_tps
        # Faction preference is matchmaker-only and handled separately;
        # Likert scale and ranking are not tied to a feature flag
        all_types -= {
            RegistrationQuestionType.FACTION_PREFERENCE,
            RegistrationQuestionType.LIKERT,
            RegistrationQuestionType.RANKING,
        }

        # Create default question types if they don't exist
        for el in def_tps:
            if el not in types:
                RegistrationQuestion.objects.create(
                    event=instance,
                    typ=el,
                    name=choices[el],
                    description=help_texts.get(el, ""),
                    status=QuestionStatus.MANDATORY,
                )

        # Determine which types should not be removed (protected types)
        not_to_remove = set(def_tps)
        all_types -= not_to_remove

        # Define help texts for feature-specific question types
        help_texts = {
            "additional_tickets": _("Reserve additional tickets beyond your own"),
            "pay_what_you_want": _("Freely indicate the amount of your donation"),
            "reg_surcharges": _("Registration surcharge"),
            "reg_quotas": _(
                "Select how many payments to split the fee into (total amount and deadlines are divided equally starting from the registration date)",
            ),
        }

        # Process each feature-specific question type
        for el in sorted(all_types):
            # Add question if feature is enabled but question doesn't exist
            if el in features and el not in types:
                RegistrationQuestion.objects.create(
                    event=instance,
                    typ=el,
                    name=_(choices[el].capitalize()),
                    description=help_texts.get(el, ""),
                    status=QuestionStatus.OPTIONAL,
                )
            # Remove question if feature is disabled but question exists
            if el not in features and el in types:
                RegistrationQuestion.objects.filter(event=instance, typ=el).delete()

        # Default matchmaker question: when the matchmaker feature is active and the
        # event has no matchmaker-applicable question yet, add a faction preference one
        if "matchmaker" in features:
            matchmaker_questions = get_event_elements(instance.id, RegistrationQuestion).filter(
                applicable=RegistrationQuestionApplicable.MATCHMAKER,
            )
            if not matchmaker_questions.exists():
                RegistrationQuestion.objects.create(
                    event=instance,
                    typ=RegistrationQuestionType.FACTION_PREFERENCE,
                    applicable=RegistrationQuestionApplicable.MATCHMAKER,
                    name=_("Faction preference"),
                    description=_("Order the factions from your most (top) to least (bottom) preferred"),
                    status=QuestionStatus.OPTIONAL,
                )


def _get_orga_lang(instance: Event) -> str:
    """Return the most common language among event organizers.

    Falls back to English if no organizers are found.

    Args:
        instance: Event instance to get organizers from.

    """
    # Count language frequency among organizers
    language_frequency = {}
    for organizer in get_event_organizers_by_event(instance.id):
        organizer_language = organizer.language

        # Track language occurrence count
        if organizer_language not in language_frequency:
            language_frequency[organizer_language] = 1
        else:
            language_frequency[organizer_language] += 1

    # Select most common language or default to English
    return max(language_frequency, key=language_frequency.get) if language_frequency else "en"


def assign_previous_campaign_character(registration: Any) -> None:
    """Auto-assign last character from previous campaign run to new registration.

    Automatically assigns the character from the most recent campaign run to a new
    registration if the event is part of a campaign series. Only applies when the
    member doesn't already have a character assigned to the current run.

    Args:
        registration: Registration instance to assign character to. Must have
            a member and run associated with it.

    Returns:
        None

    Note:
        - Only works for campaign events with a parent event
        - Skipped if the campaign_disable_auto_assign config is enabled
        - Skips cancelled registrations
        - Preserves custom character attributes from previous run
        - Does nothing if character already assigned to current run

    """
    # Skip if registration has no member or is cancelled
    if not registration.member or registration.cancellation_date:
        return

    # Only proceed if this is a campaign event with parent
    run_cache = get_run_basic_cache(registration.run_id)
    parent_id = run_cache["parent_id"]
    event_id = run_cache["event_id"]
    if "campaign" not in get_event_features(event_id) or not parent_id:
        return

    # Skip if automatic assignment is disabled for the campaign
    if get_event_config(event_id, "campaign_disable_auto_assign"):
        return

    # Skip if member already has a character assigned to this run
    if (
        RegistrationCharacterRel.objects.filter(
            registration__member=registration.member, registration__run=registration.run
        ).count()
        > 0
    ):
        return

    # Find the most recent character the member had in this campaign series
    previous_character_relation = (
        RegistrationCharacterRel.objects.filter(
            Q(registration__run__event__parent_id=parent_id) | Q(registration__run__event_id=parent_id),
            registration__member=registration.member,
            registration__cancellation_date__isnull=True,
        )
        .exclude(registration__run__event_id=event_id)
        .order_by("-registration__run__end")
        .first()
    )

    # Only proceed if previous character exists and is active
    if not previous_character_relation or not previous_character_relation.character.is_active:
        return

    with transaction.atomic():
        # Skip the character if its limited options have no spots left in this run
        full_options = get_character_full_options(
            registration.run_id, previous_character_relation.character_id, lock=True
        )
        if full_options:
            notify_character_full_options(
                registration,
                previous_character_relation.character,
                full_options,
                getattr(registration, "_notify_request", None),
            )
            # Warn the organizer saving the registration, if any
            organizer_warnings = getattr(registration, "_full_options_warnings", None)
            if organizer_warnings is not None:
                organizer_warnings.append(
                    get_character_full_options_message(previous_character_relation.character, full_options)
                )
            return

        new_character_relation = RegistrationCharacterRel.objects.create(
            registration=registration,
            character=previous_character_relation.character,
        )

    # Copy custom character attributes from previous run
    for custom_attribute_name in ["name", "pronoun", "song", "public", "private"]:
        if hasattr(previous_character_relation, "custom_" + custom_attribute_name):
            attribute_value = getattr(previous_character_relation, "custom_" + custom_attribute_name)
            setattr(new_character_relation, "custom_" + custom_attribute_name, attribute_value)
    new_character_relation.save()


def reload_registration(registration: Registration) -> None:
    """Realign a registration with the event configuration: assigned character, ticket options and accounting."""
    if registration.pending:
        return
    assign_previous_campaign_character(registration)
    apply_registration_post_save_updates(registration)


@background_auto(queue="acc")
def reload_registrations(registration_ids: list[int]) -> None:
    """Realign multiple registrations with the event configuration."""
    for registration in Registration.objects.filter(pk__in=registration_ids):
        reload_registration(registration)


def inherit_previous_campaign_data(event: Event) -> None:
    """Copy roles and appearance of the most recent campaign event into an event just attached to the campaign.

    Runs only when the event's parent changed (creation included) and the campaign feature is active.
    Each part is copied only if its config (campaign_inherit_roles, campaign_inherit_appearance) is enabled.
    """
    parent_id = event.parent_id
    if event.deleted or event.template or not parent_id:
        return

    if getattr(event, "_old_parent_id", None) == parent_id:
        return

    features = get_event_features(event.id)
    if "campaign" not in features:
        return

    inherit_roles = get_event_config(event.id, "campaign_inherit_roles")
    inherit_appearance = get_event_config(event.id, "campaign_inherit_appearance")
    if not inherit_roles and not inherit_appearance:
        return

    # Most recent event of the campaign, by last run end date
    previous_run = (
        Run.objects.filter(Q(event__parent_id=parent_id) | Q(event_id=parent_id), event__deleted__isnull=True)
        .exclude(event_id=event.id)
        .order_by(F("end").desc(nulls_last=True), "-pk")
        .first()
    )
    if not previous_run:
        return

    if inherit_roles:
        _inherit_campaign_roles(event, previous_run.event_id)

    if inherit_appearance:
        _inherit_campaign_appearance(event, previous_run.event, features)


def _inherit_campaign_roles(event: Event, source_event_id: int) -> None:
    """Copy roles matched by number; members and permissions are added without removing existing ones."""
    source_roles = EventRole.objects.filter(event_id=source_event_id).prefetch_related("members", "permissions")
    with transaction.atomic():
        for source_role in source_roles:
            (target_role, _created) = EventRole.objects.get_or_create(
                event_id=event.id,
                number=source_role.number,
                defaults={"name": source_role.name},
            )
            target_role.permissions.add(*source_role.permissions.all())
            target_role.members.add(*source_role.members.all())


def _inherit_campaign_appearance(event: Event, source_event: Event, features: dict) -> None:
    """Copy appearance fields, custom css and theme from the source event."""
    context = {"features": features, "association_id": event.association_id}
    copy_appearance_fields(context, event, source_event)

    # Persist with update to avoid re-triggering the event save signals
    field_names = [*OrgaAppearanceForm.Meta.fields, "css_code"]
    Event.objects.filter(pk=event.pk).update(**{name: getattr(event, name) for name in field_names})

    source_theme = EventConfig.objects.filter(event_id=source_event.id, name="theme").first()
    if source_theme:
        EventConfig.objects.update_or_create(event_id=event.id, name="theme", defaults={"value": source_theme.value})

    reset_event_configs(event.id)
    reset_event_basic_cache(event.id)
    clear_event_cache_all_runs(event.id)


def reset_all_run(run_id: int) -> None:
    """Clear all caches for a given run and its event.

    This function comprehensively clears all cached data related to an event
    and its run, including character data, features, configurations, registrations,
    accounting, and role information.

    Args:
        run_id: Run id

    """
    run_cache = get_run_basic_cache(run_id)
    event_id = run_cache["event_id"]
    run_slug = run_cache["slug"]
    if run_cache["number"] > 1:
        run_slug += f"-{run_cache['number']}"

    # Clear run-specific cache and associated media files
    clear_run_cache_and_media(run_id)
    reset_cache_run(run_cache["association_id"], run_slug)

    # Clear event-level feature and configuration caches
    clear_event_features_cache(event_id)
    clear_run_event_links_cache(event_id)

    # Clear event button cache
    clear_event_button_cache(event_id)

    # Clear event config cache
    reset_event_configs(event_id)

    # Clear run config cache
    reset_run_configs(run_id)
    reset_cache_config_run(run_id)

    # Clear question cache
    clear_writing_questions_cache(event_id)
    clear_registration_questions_cache(event_id)

    # Clear registration-related caches
    clear_registration_counts_cache(run_id)
    clear_registration_accounting_cache(run_id)
    clear_event_fields_cache(event_id)
    clear_event_relationships_cache(event_id)
    clear_event_exp_cache(get_exp_effective_event_id(event_id))
    clear_registration_tickets_cache(event_id)

    # Clear event text caches for every type/language
    clear_event_text_cache(event_id)

    # Clear event role caches
    for event_role_id in EventRole.objects.filter(event_id=event_id).values_list("id", flat=True):
        remove_event_role_cache(event_role_id)

    clear_event_cache_all_runs(event_id)

    # Clear text fields cache
    reset_text_fields_cache(event_id, run_id)

    # Clear widgets
    clear_widget_cache(run_id)

    # Clear orga config field definitions cache (derived from active features)
    reset_orga_configs_cache(event_id)

    # Clear bulk
    reset_bulk_options_cache(event_id)


def on_event_features_m2m_changed(
    sender: type,  # noqa: ARG001
    instance: Event,
    action: str,
    pk_set: set[int] | None,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    """Handle event-feature m2m relationship changes."""
    if action not in ("post_add", "post_remove") or not pk_set:
        return

    # Single bulk query to get all slugs at once
    feature_slugs = list(Feature.objects.filter(pk__in=pk_set).values_list("slug", flat=True))

    if "discount" in feature_slugs and not is_clone_active():
        transaction.on_commit(lambda: refresh_event_automatic_discounts(instance.id))

    # Initialize the newly added features
    if feature_slugs and action == "post_add":
        init_features(instance.id, feature_slugs)


def refresh_event_automatic_discounts(event_id: int) -> None:
    """Apply or withdraw the automatic discounts of an event and its children, after the feature is toggled."""
    clear_event_features_cache(event_id)
    check_automatic_discounts_runs(get_event_and_children_run_ids(event_id))


def init_features(event_id: int, features_dict: list[str]) -> None:
    """Perform initializazion on new features activation."""
    if "inventory" in features_dict:
        # Generate inventories for all existing characters in this event
        for character in get_event_elements(event_id, Character):
            generate_base_inventories(character, check=True)
