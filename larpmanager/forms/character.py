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
import contextlib
import html
import re
from functools import cached_property
from typing import Any, ClassVar

from django import forms
from django.conf import settings as conf_settings
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from larpmanager.cache.config import get_event_config
from larpmanager.cache.question import get_cached_writing_questions, get_character_dependencies
from larpmanager.cache.registration_counts import get_registration_counts, get_run_assigned_character_ids
from larpmanager.cache.rels import refresh_character_relationships_background
from larpmanager.cache.writing import get_cached_relationship_tags
from larpmanager.forms.base import BaseModelForm, MinLengthQuestionFormMixin, get_question_key
from larpmanager.forms.utils import (
    AssociationMemberS2Widget,
    CharacterDualListWidget,
    EventPlotS2WidgetMulti,
    EventWritingOptionS2WidgetMulti,
    FactionS2WidgetMulti,
    OrgaEventCharacterS2WidgetUuid,
    RunStaffS2Widget,
    S2WidgetMulti,
    TicketS2WidgetMulti,
    WritingTinyMCE,
    character_label,
    get_character_concepts,
)
from larpmanager.forms.writing import BaseWritingForm, WritingForm
from larpmanager.models.base import Feature
from larpmanager.models.experience import AbilityExp, DeliveryExp
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    QuestionStatus,
    QuestionVisibility,
    WritingOption,
    WritingQuestion,
    WritingQuestionType,
)
from larpmanager.models.registration import RegistrationCharacterRel
from larpmanager.models.utils import strip_tags
from larpmanager.models.writing import (
    Character,
    CharacterConfig,
    CharacterStatus,
    Faction,
    FactionType,
    Plot,
    PlotCharacterRel,
    Relationship,
    RelationshipTag,
    TextVersionChoices,
    get_event_class_parent,
    get_event_elements,
)
from larpmanager.utils.core.guard import experience_recalc_deferred
from larpmanager.utils.edit.backend import save_version
from larpmanager.utils.registrations.characters import will_auto_assign_character
from larpmanager.utils.services.experience import calculate_character_experience_points

# Length of the plain text over which a rich text field starts collapsed in the player form
COLLAPSE_TEXT_LENGTH = 500


class CharacterForm(WritingForm, BaseWritingForm):
    """Form for Character."""

    orga = False

    page_title = _("Character")

    class Meta:
        model = Character
        fields: ClassVar[list] = [
            "progress",
            "name",
            "assigned",
            "title",
            "teaser",
            "text",
            "mirror",
            "hide",
            "locked",
            "cover",
            "player",
            "event",
            "status",
            "access_token",
            "number",
        ]

        widgets: ClassVar[dict] = {
            "teaser": WritingTinyMCE(),
            "text": WritingTinyMCE(),
            "player": AssociationMemberS2Widget,
            "characters": CharacterDualListWidget,
            "assigned": RunStaffS2Widget,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize character form with custom fields and configuration."""
        # Initialize parent form class with all provided arguments
        super().__init__(*args, **kwargs)

        # Initialize storage for field details and metadata
        self.details: dict[str, Any] = {}

        # Questions hidden by their unmet requirements, filled during validation
        self.gated_questions: list[dict] = []

        # Publish the requirements to the page, so the client mirrors the server side gating
        if "dependencies" not in self.params and self.params.get("event"):
            self.params["dependencies"] = get_character_dependencies(
                self.params["event"].id,
                self.params.get("features", []),
            )

        # Default options assigned to the questions the player cannot answer, mapped by question id
        self.default_choices: dict[int, int] = {}

        # Option counts of the run, kept to check the availability of the default options
        self.registration_counts: dict = {}

        # Set up character-specific fields including factions and custom questions
        self._init_character()

        # Auto-save submits forms still being filled in: no field can block the save
        if self.is_auto_save():
            for field in self.fields.values():
                field.required = False

    @cached_property
    def dependencies(self) -> dict[str, list[str]]:
        """Requirements between options, mapped by option uuid."""
        return self._cached_dependencies("options")

    @cached_property
    def question_dependencies(self) -> dict[str, list[str]]:
        """Options required by each question, mapped by question uuid."""
        return self._cached_dependencies("questions")

    def _cached_dependencies(self, kind: str) -> dict[str, list[str]]:
        """Requirement map of the given kind, reused from the context when already loaded."""
        if "dependencies" in self.params:
            return self.params["dependencies"].get(kind, {})

        event = self.params.get("event")
        if not event:
            return {}

        return get_character_dependencies(event.id, self.params.get("features", []))[kind]

    def is_auto_save(self) -> bool:
        """Check whether the form is bound to a background auto-save request."""
        request = self.params.get("request")
        return bool(request and request.method == "POST" and request.POST.get("ajax") == "1")

    def check_editable(self, question: dict) -> bool:
        """Check if a question is editable based on event config and instance status.

        Args:
            question: Question object to check editability for

        Returns:
            True if question is editable, False otherwise

        """
        # If character approval is disabled, all questions are editable
        character_approval_enabled = get_event_config(
            self.params.get("event").id,
            "user_character_approval",
            context=self.params,
        )
        if not character_approval_enabled:
            return True

        # Get allowed statuses for editing this question
        allowed_editable_statuses = question.get("editable", [])

        # If no status restrictions, question is never editable
        if not allowed_editable_statuses:
            return False

        # Check if current instance status allows editing
        return self.instance.status in allowed_editable_statuses

    def _init_custom_fields(self) -> None:
        """Initialize custom form fields for character creation.

        Sets up dynamic form fields based on event configuration and custom field definitions,
        organizing fields into default and custom categories, and handling organizer-specific
        fields.

        Args:
            self: The form instance containing event parameters and organizer status.

        Returns:
            None: This method modifies the form instance in place.

        Note:
            - Uses parent event if current event has a parent
            - Handles different field types based on question configuration
            - Adds organizer-specific fields when applicable

        """
        # Get event, preferring parent event if available for loading questions
        current_event = self.params.get("event")
        event = current_event
        if event.parent:
            event = event.parent

        # Initialize registration questions and get counts
        self._init_registration_question(self.instance, event.id)
        params_run = self.params.get("run")
        registration_counts = get_registration_counts(params_run.id, params_run.event_id)
        self.registration_counts = registration_counts

        # Initialize field categorization sets
        fields_default = {"event"}
        fields_custom = set()

        # Process each question to create form fields
        for question in self.questions:
            field_key = self._init_field(question, registration_counts=registration_counts, is_organizer=self.orga)
            if not field_key:
                continue

            # Categorize fields based on question type length
            if len(question["typ"]) == 1:
                fields_custom.add(field_key)
            else:
                fields_default.add(field_key)

        # Add organizer-specific fields and configurations
        if self.orga:
            for field_key in ["player", "status"]:
                fields_default.add(field_key)
                self.reorder_field(field_key)

            checks = [("writing_external_access", "access_token"), ("writing_number", "number")]
            for check in checks:
                config = get_event_config(current_event.id, check[0], context=self.params)
                if config and self.instance.pk:
                    fields_default.add(check[1])
                    self.reorder_field(check[1])

        # Remove unused fields from form
        all_fields = set(self.fields.keys()) - fields_default
        for field_label in all_fields - fields_custom:
            self.delete_field(field_label)

    def _init_character(self) -> None:
        """Initialize character-specific form data."""
        self.delete_field("number")

        self._init_factions()
        self._init_custom_fields()
        self._mark_gated_options()
        self._expand_short_texts()

    def _expand_short_texts(self) -> None:
        """Collapse behind the "Show" link only the fields already holding a long text."""
        self.show_link = [
            field_id
            for field_id in self.show_link
            if (name := field_id.removeprefix("id_")) in self.fields
            and len(strip_tags(self[name].value()).strip()) > COLLAPSE_TEXT_LENGTH
        ]

    def add_error(self, field: str | None, error: Any) -> None:
        """Add the error, keeping expanded the player fields to be corrected."""
        super().add_error(field, error)
        if not self.orga:
            self.show_link = [
                field_id for field_id in self.show_link if field_id.removeprefix("id_") not in self._errors
            ]

    def _mark_gated_options(self) -> None:
        """Tell the choice widgets which options start hidden by their unmet requirements.

        The gated options are not on the page, so they must not be counted when deciding whether
        the remaining ones are enough to be collapsed behind the "show other options" link.
        """
        if not self.dependencies:
            return

        choice_fields = self._choice_fields()
        if not choice_fields:
            return

        available = {uuid: label for options in choice_fields.values() for uuid, label in options.items()}
        owner = {uuid: key for key, options in choice_fields.items() for uuid in options}
        selected = self._initial_options(choice_fields)

        for field_key, options in choice_fields.items():
            widget = self.fields[field_key].widget
            if not hasattr(widget, "gated_options"):
                continue

            widget.gated_options = {
                uuid for uuid in options if self._missing_requirements(uuid, available, owner, selected)
            }

    def _init_factions(self) -> None:
        """Initialize faction selection field for character form.

        Sets up a multiple choice field for selectable factions if the faction
        feature is enabled for the event.
        """
        if self.params.get("lite_mode") or "faction" not in self.params.get("features"):
            return

        queryset = get_event_elements(self.params.get("run").event_id, Faction, context=self.params).filter(
            selectable=True
        )

        self.fields["factions_list"] = forms.ModelMultipleChoiceField(
            queryset=queryset,
            widget=S2WidgetMulti(search_fields=["name__icontains"]),
            required=False,
            label=_("Factions"),
        )

        self.show_available_factions = _("Show available factions")

        self.initial["factions_list"] = []
        if not self.instance.pk:
            return

        # Factions assigned by the staff that the player cannot select are not a value of the field
        own_factions = self.instance.factions_list.values("pk")
        self.initial["factions_list"] = list(queryset.filter(pk__in=own_factions).values_list("pk", flat=True))

    def _save_multi(self, field: str, instance: Any) -> None:
        """Save multi-select field data for the given instance.

        Handles special processing for factions_list field by managing
        faction relationships through set operations to efficiently
        add/remove faction associations.

        Args:
            field: The field name being processed
            instance: The model instance being saved

        Returns:
            None

        """
        # Skip plots field - it's handled separately in _save_plot()
        if field == "plots":
            return None

        # Handle non-faction fields using parent implementation
        if field != "factions_list":
            return super()._save_multi(field, instance)

        # Only process factions if the factions_list field is present in the form
        if "factions_list" not in self.cleaned_data:
            return None

        # Get new faction IDs from cleaned form data
        new = set(self.cleaned_data["factions_list"].values_list("pk", flat=True))

        # Get the faction event context for filtering existing factions
        faction_event = get_event_class_parent(self.params.get("run").event_id, Faction, context=self.params)

        # Get current faction IDs associated with the instance
        # For non-orga users, only consider selectable factions to preserve staff-assigned non-selectable factions
        old_query = instance.factions_list.filter(event=faction_event)
        if not self.orga:
            old_query = old_query.filter(selectable=True)
        old = set(old_query.values_list("id", flat=True))

        # Remove factions that are no longer selected
        for ch in old - new:
            instance.factions_list.remove(ch)

        # Add newly selected factions
        for ch in new - old:
            instance.factions_list.add(ch)

        return None

    def clean(self) -> dict:
        """Clean and validate form data.

        Validates that only one primary faction is selected from the factions list.
        Inherits base validation from parent class and adds custom faction validation.

        Returns:
            dict: Cleaned form data after validation

        Raises:
            ValidationError: If more than one primary faction is selected

        """
        cleaned_data = super().clean()

        read_only_errors = self._gate_questions()

        self._validate_dependencies()

        # Added last: an error removes the value of its field, needed by the checks above
        for field_key, message in read_only_errors:
            self.add_error(field_key, message)

        self._apply_default_options()

        # Check if factions_list field exists in cleaned data
        if "factions_list" in self.cleaned_data:
            # Count primary factions to ensure only one is selected
            prim = 0
            for el in self.cleaned_data["factions_list"]:
                # Increment counter for each primary faction found
                if el.typ == FactionType.PRIM:
                    prim += 1

            # Validate that no more than one primary faction is selected
            if prim > 1:
                raise ValidationError({"factions_list": _("Select only one primary faction")})

        return cleaned_data

    def _choice_fields(self, *, include_unavailable: bool = False) -> dict[str, dict[str, str]]:
        """Return, for each choice field of the form, the uuid and name of its selectable options.

        Options sold out are left out unless requested: requiring them would build an error the
        user has no way to fix.
        """
        choice_fields = {}
        choice_types = BaseQuestionType.get_choice_types()
        for question in self.questions:
            if question["typ"] not in choice_types:
                continue

            field_key = get_question_key(question)
            if field_key not in self.fields:
                continue

            names = {str(option["uuid"]): option["name"] for option in question.get("options") or []}
            unavailable = set() if include_unavailable else set(self.unavail.get(question["uuid"], []))
            choice_fields[field_key] = {
                str(value): names.get(str(value), label)
                for value, label in self.fields[field_key].choices
                if str(value) and str(value) not in unavailable
            }

        return choice_fields

    def _missing_requirements(
        self,
        option_uuid: str,
        available: dict[str, str],
        owner: dict[str, str],
        selected: set,
    ) -> list[str]:
        """Return the names of the requirement groups of an option that are not satisfied.

        Requirements are grouped by the question they belong to: picking any option of a group
        satisfies it, while every group has to be satisfied. Requirements pointing to options
        not available in the form are ignored.
        """
        groups: dict[str, list[str]] = {}
        for requirement in self.dependencies.get(option_uuid, []):
            if requirement in available:
                groups.setdefault(owner[requirement], []).append(requirement)

        return [
            " / ".join(available[requirement] for requirement in requirements)
            for requirements in groups.values()
            if not set(requirements) & selected
        ]

    def _initial_options(self, choice_fields: dict[str, dict[str, str]]) -> set[str]:
        """Return the uuids of the options held by the choice fields before any change."""
        selected = set()
        for field_key in choice_fields:
            value = self.initial.get(field_key)
            if not value:
                continue
            values = value if isinstance(value, (list, tuple, set)) else [value]
            selected.update(str(single) for single in values)

        return selected

    def filter_gated_choices(self, field_key: str) -> None:
        """Drop from a field the options whose requirements are not met by the stored answers.

        Used when a single field is edited alone (double click on a list cell): the other answers
        are not on the page, so the client side gating cannot run and the check is done here.
        """
        if not self.dependencies or field_key not in self.fields:
            return

        choice_fields = self._choice_fields()
        if field_key not in choice_fields:
            return

        available = {uuid: label for options in choice_fields.values() for uuid, label in options.items()}
        owner = {uuid: key for key, options in choice_fields.items() for uuid in options}
        selected = self._initial_options(choice_fields)

        field = self.fields[field_key]
        field.choices = [
            (value, label)
            for value, label in field.choices
            if not str(value) or not self._missing_requirements(str(value), available, owner, selected)
        ]

    def _selected_options(self, choice_fields: dict[str, dict[str, str]], skip: set[str] | None = None) -> set[str]:
        """Return the uuids of the options chosen in the given choice fields."""
        selected = set()
        for field_key in choice_fields:
            if skip and field_key in skip:
                continue
            value = self.cleaned_data.get(field_key)
            if not value:
                continue
            selected.update(value if isinstance(value, (list, tuple, set)) else [value])

        return selected

    def _gate_questions(self) -> list[tuple[str | None, str]]:
        """Drop the answers of the questions whose required options are not chosen.

        Mirrors the client side, which hides them: the answer is discarded and the question
        cannot block the save, even when mandatory. A read only answer is kept, as the user cannot change it.
        Requirements on the same question are alternatives, requirements on different questions are all needed.

        Returns the errors, with their field, of the changes breaking the requirements of a read only answer.
        """
        # Auto-save is gated too, as it stores answers
        if not self.question_dependencies:
            return []

        # Sold out options stay on the page unless configured otherwise: there they still gate the
        # questions requiring them, as the client cannot see them chosen
        keep_unavailable = not get_event_config(
            self.params["event"].id, "character_form_hide_unavailable", context=self.params
        )
        choice_fields = self._choice_fields(include_unavailable=keep_unavailable)
        gated, kept = self._question_requirements(choice_fields)

        # Hiding a question deselects its options, which can gate others: repeat until stable
        hidden: set[str] = set()
        for _pass in range(len(gated)):
            selected = self._selected_options(choice_fields, skip=hidden)
            newly = {
                key
                for key, (_question, groups) in gated.items()
                if key not in hidden and any(not group & selected for group in groups)
            }
            if not newly:
                break
            hidden |= newly

        self.gated_questions = [gated[field_key][0] for field_key in hidden]
        for field_key in hidden:
            self._errors.pop(field_key, None)
            question = gated[field_key][0]
            self.cleaned_data[field_key] = [] if question["typ"] == BaseQuestionType.MULTIPLE else ""

        return self._read_only_question_errors(kept, choice_fields, hidden)

    def _question_requirements(
        self, choice_fields: dict[str, dict[str, str]]
    ) -> tuple[dict[str, tuple[dict, list[set[str]]]], list[tuple[dict, dict[str, set[str]]]]]:
        """Return the requirements of the questions hidden when they are not met, and of those kept as read only.

        Requirements are grouped by field; those on options not present in the form are treated as satisfied.
        """
        owner = {uuid: key for key, options in choice_fields.items() for uuid in options}

        gated = {}
        kept = []
        for question in self.questions:
            requirements: dict[str, set[str]] = {}
            for requirement in self.question_dependencies.get(str(question["uuid"]), []):
                if requirement in owner:
                    requirements.setdefault(owner[requirement], set()).add(requirement)
            field_key = get_question_key(question)
            if not requirements or field_key not in self.fields:
                continue
            if self.fields[field_key].disabled and self._has_saved_value(question):
                kept.append((question, requirements))
            else:
                gated[field_key] = (question, list(requirements.values()))

        return gated, kept

    def _valid_initial_options(self, choice_fields: dict[str, dict[str, str]]) -> set[str]:
        """Return the initial options the user can still submit, or that are read only.

        Leaves out those of hidden questions, and those with unmet requirements in a field that can be changed:
        dropping one can invalidate others, so the check is repeated until stable.
        """
        available = {uuid: label for options in choice_fields.values() for uuid, label in options.items()}
        owner = {uuid: key for key, options in choice_fields.items() for uuid in options}
        gated, _kept = self._question_requirements(choice_fields)

        valid = self._initial_options(choice_fields)
        while True:
            hidden = {key for key, (_question, groups) in gated.items() if any(not group & valid for group in groups)}
            dropped = {
                uuid
                for uuid in valid
                if uuid in owner
                and (
                    owner[uuid] in hidden
                    or (
                        not self.fields[owner[uuid]].disabled
                        and self._missing_requirements(uuid, available, owner, valid)
                    )
                )
            }
            if not dropped:
                return valid
            valid -= dropped

    def _read_only_question_errors(
        self,
        kept: list[tuple[dict, dict[str, set[str]]]],
        choice_fields: dict[str, dict[str, str]],
        hidden: set[str],
    ) -> list[tuple[str | None, str]]:
        """Return the errors of the changes breaking the requirements of the read only answers.

        Requirements already not met before are ignored, as the user may not be able to satisfy them.
        The error is set on the changed field, or on the whole form when that question is hidden.
        """
        selected = self._selected_options(choice_fields, skip=hidden)
        initial = self._valid_initial_options(choice_fields)

        errors = []
        for question, requirements in kept:
            if any(not group & initial for group in requirements.values()):
                continue
            for field_key, group in requirements.items():
                # A field already refused has no value to check
                if group & selected or field_key in self._errors:
                    continue
                names = [label for uuid, label in choice_fields[field_key].items() if uuid in group]
                message = _("The question '%(question)s' requires: %(missing)s") % {
                    "question": question["name"],
                    "missing": " / ".join(names),
                }
                errors.append((None if field_key in hidden else field_key, message))

        return errors

    def _validate_dependencies(self) -> None:
        """Check that every chosen option has its required options chosen too.

        Mirrors the client side check: requirements on the same question are alternatives,
        requirements on different questions are all needed. An option of a read only field is refused
        only when its requirements were met before, as the user can still restore them.
        """
        # Auto-save is checked too, as it stores choices
        if not self.dependencies:
            return

        choice_fields = self._choice_fields()
        if not choice_fields:
            return

        # Name of every option the user can pick, and the field it belongs to, on any question of the form
        available = {uuid: label for options in choice_fields.values() for uuid, label in options.items()}
        owner = {uuid: field_key for field_key, options in choice_fields.items() for uuid in options}

        selected = self._selected_options(choice_fields)
        initial = self._valid_initial_options(choice_fields)

        for field_key, options in choice_fields.items():
            if self.fields[field_key].disabled:
                self._validate_read_only_options(options, available, owner, selected, initial)
                continue
            for option_uuid in selected & set(options):
                missing = self._missing_requirements(option_uuid, available, owner, selected)
                if missing:
                    self.add_error(
                        field_key,
                        _("The option '%(option)s' requires: %(missing)s")
                        % {"option": options[option_uuid], "missing": ", ".join(missing)},
                    )

    def _validate_read_only_options(
        self,
        options: dict[str, str],
        available: dict[str, str],
        owner: dict[str, str],
        selected: set,
        initial: set,
    ) -> None:
        """Refuse the changes breaking the requirements of the chosen options of a read only field.

        The error is set on the changed field, or on the whole form when that question is hidden.
        """
        hidden = {get_question_key(question) for question in self.gated_questions}
        for option_uuid in selected & set(options):
            missing = self._missing_requirements(option_uuid, available, owner, selected)
            if not missing or self._missing_requirements(option_uuid, available, owner, initial):
                continue

            satisfied = {owner[uuid] for uuid in self.dependencies[option_uuid] if uuid in owner and uuid in selected}
            changed = {owner[uuid] for uuid in self.dependencies[option_uuid] if uuid in owner} - satisfied
            message = _("The option '%(option)s' requires: %(missing)s") % {
                "option": options[option_uuid],
                "missing": ", ".join(missing),
            }
            for field_key in {None if key in hidden else key for key in changed}:
                self.add_error(field_key, message)

    def _apply_default_options(self) -> None:
        """Assign the default options of the single choice questions the player cannot answer.

        A question is filled only when it holds no choice yet, and its field is missing from the form
        or disabled: its options marked as default are evaluated in order, and the first one that is
        available, allowed by the ticket and with its prerequisites satisfied is assigned. Assigning
        an option can satisfy the prerequisites of another default, so the pass is repeated until
        no other question is filled.
        """
        # Organizers can answer every question, so no option is ever assigned automatically
        if self.orga:
            return

        pending = [question for question in self.questions if self._needs_default(question)]
        if not pending:
            return

        # Same maps used to check the prerequisites of the chosen options: requirements pointing to
        # options not available in the form are treated as satisfied
        choice_fields = self._choice_fields()
        available = {uuid: label for options in choice_fields.values() for uuid, label in options.items()}
        owner = {uuid: field_key for field_key, options in choice_fields.items() for uuid in options}
        selected = self._selected_options(choice_fields) | self._answered_options()

        for _pass in range(len(pending)):
            resolved = set()
            for question in pending:
                option = self._first_eligible_default(question, available, owner, selected)
                if not option:
                    continue

                self.default_choices[question["id"]] = option["id"]
                selected.add(str(option["uuid"]))
                resolved.add(question["id"])

            if not resolved:
                break

            pending = [question for question in pending if question["id"] not in resolved]

    def _needs_default(self, question: dict) -> bool:
        """Check whether a question has to be filled with one of its default options."""
        if question["typ"] != BaseQuestionType.SINGLE:
            return False

        if not any(option.get("default") for option in question.get("options") or []):
            return False

        # A question dropped by its unmet prerequisites keeps no answer at all
        if any(gated["id"] == question["id"] for gated in self.gated_questions):
            return False

        # An option already chosen is never replaced
        if question["id"] in self.singles:
            return False

        # A field the player can answer is left to them even when empty. The same goes for a locked question
        # open in any status: organizers can always move the character there, and a default would lock it
        field_key = get_question_key(question)
        field = self.fields.get(field_key)
        opens_later = (
            field is None and question["status"] == QuestionStatus.LOCKED and any(question.get("editable") or [])
        )
        if opens_later or (field is not None and not field.disabled):
            return False

        return not self.cleaned_data.get(field_key)

    def _answered_options(self) -> set[str]:
        """Return the uuids of the options already chosen, including those without a field."""
        chosen = {choice.option_id for choice in self.singles.values()}
        if not chosen:
            return set()

        return {
            str(option["uuid"])
            for question in self.questions
            for option in question.get("options") or []
            if option["id"] in chosen
        }

    def _first_eligible_default(
        self,
        question: dict,
        available: dict[str, str],
        owner: dict[str, str],
        selected: set,
    ) -> dict | None:
        """Return the first default option of a question that can be assigned, if any."""
        defaults = [option for option in question.get("options") or [] if option.get("default")]
        for option in sorted(defaults, key=lambda option: option.get("order") or 0):
            if not self._option_available(question, option):
                continue

            if not self._option_allowed_ticket(option):
                continue

            if self._missing_requirements(str(option["uuid"]), available, owner, selected):
                continue

            return option

        return None

    def _option_available(self, question: dict, option: dict) -> bool:
        """Check that an option is not sold out, reusing the counts computed for the form."""
        if str(option["uuid"]) in self.unavail.get(question["uuid"], []):
            return False

        max_available = option.get("max_available") or 0
        if max_available <= 0 or not self.takes_run_spot:
            return True

        return self.get_remaining_spots(option, self.registration_counts or {}) > 0

    @cached_property
    def takes_run_spot(self) -> bool:
        """Check if the character takes option spots: assigned to the run, or auto-assigned on save."""
        run_id = self.params["run"].id
        if self.instance.pk and get_run_assigned_character_ids(run_id).filter(character_id=self.instance.pk).exists():
            return True

        # Characters of players are auto-assigned on save, if they fit in the free slots
        if self.orga or "user_character" not in self.params.get("features", []):
            return False
        return will_auto_assign_character(self.params, self.instance.pk)

    def check_option(
        self,
        previously_chosen_options: list | None,
        display_name: str,
        option: dict,
        registration_count_by_option: dict,
        question_uuid: str | None = None,
    ) -> tuple[str, bool, int | None]:
        """Check option availability, only for characters taking the spots of the run."""
        if not self.takes_run_spot:
            return display_name, True, None

        return super().check_option(
            previously_chosen_options, display_name, option, registration_count_by_option, question_uuid
        )

    def _option_allowed_ticket(self, option: dict) -> bool:
        """Check that the ticket of the player is one of those the option is restricted to."""
        allowed = [ticket_id for ticket_id in option.get("tickets_map") or [] if ticket_id is not None]
        registration = self.params.get("registration")
        if not allowed or not registration:
            return True

        return registration.ticket_id in allowed

    def save(self, commit: bool = True) -> Any:  # noqa: FBT001, FBT002
        """Save the character, discarding the answers of the questions hidden by their requirements."""
        instance = super().save(commit=commit)

        if self.gated_questions and instance.pk:
            question_ids = [question["id"] for question in self.gated_questions]
            self.choice_class.objects.filter(question_id__in=question_ids, **{self.instance_key: instance.id}).delete()
            self.answer_class.objects.filter(question_id__in=question_ids, **{self.instance_key: instance.id}).delete()

        if self.default_choices and instance.pk:
            for question_id, option_id in self.default_choices.items():
                self.choice_class.objects.get_or_create(
                    question_id=question_id,
                    option_id=option_id,
                    **{self.instance_key: instance.id},
                )

        return instance


class OrgaCharacterForm(CharacterForm):
    """Form for OrgaCharacter."""

    page_info = _("Manage characters of the event")

    page_title = _("Characters")

    load_templates: ClassVar[list] = ["char"]

    load_js: ClassVar[list] = ["characters-relationships"]

    load_form: ClassVar[list] = ["characters-relationships"]

    orga = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with event-specific writing configuration and conditional setup."""
        super().__init__(*args, **kwargs)

        # Init relationships
        self._init_relationships()

        # Skip additional initialization for new instances
        if not self.instance.pk:
            return

        # Initialize experience points configuration
        self._init_exp()

        # Initialize plot-related fields
        self._init_plots()

    def _init_relationships(self) -> None:
        """Init relationships data."""
        if self.params.get("lite_mode") or "relationships" not in self.params.get("features"):
            return

        # Load relationship field max length from event configuration
        self.relationship_max_length = int(
            get_event_config(self.params["event"].id, "writing_relationship_length", context=self.params),
        )

        # For AJAX auto-save: skip widget setup but still load relationship data for saving
        if self.is_auto_save():
            self._load_relationships_data()
            return

        # Process character relationships for display and validation
        self._characters_relationships()

    def _load_relationships_data(self) -> None:
        """Load relationship data from DB into params (needed for saving)."""
        self.params["relationships"] = {}
        if not self.instance.pk:
            return
        rel_by_uuid: dict[str, dict] = {}
        for relationship in self.instance.source.select_related("target").prefetch_related("tags").all():
            other_char = relationship.target
            if other_char.uuid not in rel_by_uuid:
                rel_by_uuid[other_char.uuid] = {"char": other_char}
            rel_by_uuid[other_char.uuid]["direct"] = relationship.text
            rel_by_uuid[other_char.uuid]["tags"] = list(relationship.tags.all())
        for relationship in self.instance.target.select_related("source").all():
            other_char = relationship.source
            if other_char.uuid not in rel_by_uuid:
                rel_by_uuid[other_char.uuid] = {"char": other_char}
            rel_by_uuid[other_char.uuid]["inverse"] = relationship.text
        self.params["relationships"] = rel_by_uuid

    def _set_relationships_labels(self) -> None:
        """Add to each loaded relationship the target character label, with concept for staff."""
        relationships = self.params["relationships"]
        event_id = self.params["event"].id
        concepts = get_character_concepts(event_id, [entry["char"].id for entry in relationships.values()])
        show_number = get_event_config(event_id, "writing_number", context=self.params)
        for entry in relationships.values():
            char = entry["char"]
            entry["label"] = character_label(
                char.number, char.name, char.title, concepts.get(char.id, ""), show_number=show_number
            )

    def _characters_relationships(self) -> None:
        """Set up character relationships data and widgets for editing."""
        context = self.params

        cache_key = "feature_tutorial_relationships"
        rel_tutorial = cache.get(cache_key)
        if rel_tutorial is None:
            rel_tutorial = ""
            with contextlib.suppress(ObjectDoesNotExist):
                rel_tutorial = Feature.objects.get(slug="relationships").tutorial or ""
            cache.set(cache_key, rel_tutorial, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)
        if rel_tutorial:
            context["rel_tutorial"] = rel_tutorial

        context["TINYMCE_DEFAULT_CONFIG"] = conf_settings.TINYMCE_DEFAULT_CONFIG
        context["TINYMCE_DISABLED"] = getattr(conf_settings, "TINYMCE_DISABLED", False)
        widget = OrgaEventCharacterS2WidgetUuid(attrs={"id": "new_rel_select"})
        widget.set_event(context["event"])
        context["new_rel"] = widget.render(name="new_rel_select", value="")

        # Load relationship data from DB (also populates self.params["relationships"])
        self._load_relationships_data()
        self._set_relationships_labels()

        if get_event_config(context["event"].id, "writing_relationship_tags", context=self.params):
            context["relationship_tags"] = get_cached_relationship_tags(context["event"].id)
            for entry in self.params["relationships"].values():
                entry["tag_uuids"] = [tag.uuid for tag in entry.get("tags", [])]

        if not self.instance.pk:
            return

        sorted_relationships = sorted(
            self.params["relationships"].items(),
            key=lambda character_entry: (
                len(character_entry[1].get("direct", "")) + len(character_entry[1].get("inverse", ""))
            ),
            reverse=True,
        )
        context["relationships"] = dict(sorted_relationships)

    def _init_character(self) -> None:
        """Initialize character form fields based on features and event configuration.

        Sets up factions, custom fields, player assignment, approval status,
        mirror character choices, and special character fields.
        """
        self._init_factions()

        self._init_custom_fields()

        if "user_character" in self.params["features"]:
            self.configure_field_association("player", self.params["association_id"])
        else:
            self.delete_field("player")

        if not get_event_config(self.params["event"].id, "user_character_approval", context=self.params):
            self.delete_field("status")

        if not self.params.get("lite_mode") and get_event_config(
            self.params["event"].id, "casting_mirror", context=self.params
        ):
            if "mirror" in self.fields:
                characters_query = get_event_elements(self.params["run"].event_id, Character, context=self.params).all()
                character_choices = [(character.uuid, character.name) for character in characters_query]
                self.fields["mirror"].choices = [("", _("--- NOT ASSIGNED ---")), *character_choices]
        else:
            self.delete_field("mirror")

        # Add active field for campaign feature
        if not self.params.get("lite_mode") and "campaign" in self.params["features"]:
            self.fields["active"] = forms.BooleanField(
                required=False,
                label=_("Active"),
                help_text=_("Inactive characters can't be assigned to players"),
                widget=forms.CheckboxInput(attrs={"class": "checkbox_single"}),
            )
            # Set initial value - default to True unless character has inactive config
            if self.instance.pk:
                is_inactive = self.instance.get_config("inactive")
                self.initial["active"] = not (is_inactive == "True" or is_inactive is True)
            else:
                self.initial["active"] = True

        self._init_special_fields()

        self._mark_gated_options()

    def _init_plots(self) -> None:
        """Initialize plot assignment fields in character forms.

        Sets up plot selection options and plot-related character
        attributes for story-driven character development.
        """
        if self.params.get("lite_mode") or "plot" not in self.params["features"]:
            return

        self.fields["plots"] = forms.ModelMultipleChoiceField(
            label="Plots",
            queryset=get_event_elements(self.params["event"].id, Plot, context=self.params),
            required=False,
            widget=EventPlotS2WidgetMulti,
        )
        self.configure_field_event("plots", self.params["event"])

        # the js builds the role row of a plot as soon as it is selected, before saving
        self.load_js = [*self.load_js, "character-plots"]
        self.plot_role_help_text = _("This text will be added to the %(name)s plot paragraph in the sheet.")
        self.params["TINYMCE_DISABLED"] = getattr(conf_settings, "TINYMCE_DISABLED", False)

        self.plots = self.instance.get_plot_characters(self.params["event"].id)
        self.initial["plots"] = [plot_character.plot_id for plot_character in self.plots]

        self.add_char_finder = []
        self.field_link = {}
        self.plot_reorder_uuids = {}

        if self.plots and self.instance.uuid:
            self.plot_reorder_url = reverse(
                "orga_plots_rels_reorder",
                args=[self.params["run"].get_slug(), self.instance.uuid],
            )

        for plot_character in self.plots:
            plot_name = plot_character.plot.name
            plot_field_name = f"pl_{plot_character.plot_id}"
            plot_field_id = f"id_{plot_field_name}"
            self.fields[plot_field_name] = forms.CharField(
                widget=WritingTinyMCE(),
                label=plot_name,
                help_text=self.plot_role_help_text % {"name": plot_name},
                required=False,
            )

            if plot_character.text:
                self.initial[plot_field_name] = plot_character.text

            if plot_character.plot.text:
                self.details[plot_field_id] = plot_character.plot.text
            self.show_link.append(plot_field_id)
            self.add_char_finder.append(plot_field_id)

            reverse_args = [self.params["run"].get_slug(), plot_character.plot.uuid]
            self.field_link[plot_field_id] = reverse("orga_plots_edit", args=reverse_args)
            self.plot_reorder_uuids[plot_field_id] = plot_character.plot.uuid

    def _save_plot(self, instance: Any) -> None:
        """Save plot associations for a character.

        Args:
            instance: Character instance to save plots for

        """
        if "plot" not in self.params["features"]:
            return

        # Only process plots if the plots field is present in the form
        if "plots" not in self.cleaned_data:
            return

        # Add / remove plots, restricted to the plots of this event (they are not inherited)
        plot_event = get_event_class_parent(self.params["event"].id, Plot, context=self.params)
        selected = set(self.cleaned_data.get("plots", []))
        current = set(Plot.objects.filter(plotcharacterrel__character=instance, event=plot_event))

        to_add = selected - current
        to_remove = current - selected

        if to_remove:
            PlotCharacterRel.objects.filter(character=instance, plot__in=[p.pk for p in to_remove]).delete()

        for plot in to_add:
            PlotCharacterRel.objects.create(character=instance, plot=plot)

        # update texts (rows added client side are not declared fields, read them from raw data)
        # refetch only if the plot set changed, otherwise reuse the list already loaded in _init_plots
        plot_characters = instance.get_plot_characters(self.params["event"].id) if (to_add or to_remove) else self.plots

        to_update = []
        for pr in plot_characters:
            field = f"pl_{pr.plot_id}"
            text = self.cleaned_data[field] if field in self.cleaned_data else self.data.get(field)
            if text is None or text == pr.text:
                continue
            pr.text = text
            to_update.append(pr)
        if to_update:
            PlotCharacterRel.objects.bulk_update(to_update, ["text"])

    def _init_exp(self) -> None:
        """Initialize EPX (ability/delivery) form fields if experience points feature is enabled."""
        if self.params.get("lite_mode") or "experience" not in self.params["features"]:
            return

        # experience ability
        self.fields["exp_ability_list"] = forms.ModelMultipleChoiceField(
            label=_("Abilities"),
            queryset=get_event_elements(self.params["run"].event_id, AbilityExp, context=self.params),
            widget=S2WidgetMulti(search_fields=["name__icontains"]),
            required=False,
        )

        self.initial["exp_ability_list"] = [a.pk for a in self.instance.exp_ability_list.all()]
        self.show_link.append("id_exp_ability_list")

        # delivery list
        self.fields["exp_delivery_list"] = forms.ModelMultipleChoiceField(
            label=_("Award"),
            queryset=get_event_elements(self.params["run"].event_id, DeliveryExp, context=self.params),
            widget=S2WidgetMulti(search_fields=["name__icontains"]),
            required=False,
        )

        self.initial["exp_delivery_list"] = [d.pk for d in self.instance.exp_delivery_list.all()]
        self.show_link.append("id_exp_delivery_list")

    def _save_exp(self, instance: Any) -> None:
        """Save EPX-related data to the instance if experience points feature is enabled."""
        # Check if feature is available
        if "experience" not in self.params["features"]:
            return

        # Set ability list if present in cleaned data
        if "exp_ability_list" in self.cleaned_data:
            instance.exp_ability_list.set(self.cleaned_data["exp_ability_list"])

        # Set delivery list if present in cleaned data
        if "exp_delivery_list" in self.cleaned_data:
            instance.exp_delivery_list.set(self.cleaned_data["exp_delivery_list"])

    def _init_factions(self) -> None:
        """Initialize faction selection fields for character forms.

        Sets up faction choice fields with proper widget configuration
        when faction feature is enabled.
        """
        if self.params.get("lite_mode") or "faction" not in self.params["features"]:
            return

        queryset = get_event_elements(self.params["run"].event_id, Faction, context=self.params)

        self.fields["factions_list"] = forms.ModelMultipleChoiceField(
            queryset=queryset,
            widget=FactionS2WidgetMulti(),
            required=False,
            label=_("Factions"),
        )
        self.configure_field_event("factions_list", self.params["event"])

        self.show_available_factions = _("Show available factions")

        if not self.instance.pk:
            return

        # Initial factions values - uses prefetched data (ordered by number in backend_get)
        self.initial["factions_list"] = [f.pk for f in self.instance.factions_list.all()]

    def _save_relationships(self, instance: Any) -> None:
        """Save character relationships from form data.

        Args:
            instance: Character instance being saved

        """
        if "relationships" not in self.params["features"] or "relationships" not in self.params:
            return

        uuid_to_id = dict(
            get_event_elements(self.params["event"].id, Character, context=self.params).values_list("uuid", "id")
        )

        rel_data = {k: v for k, v in self.data.items() if k.startswith("rel_") and not k.startswith("rel_tags_")}
        # Only process relationships if relationship fields are present in the form
        if not rel_data:
            return
        posted_tags = self._posted_relationship_tags()
        submitted_uuids = set()
        deleted_uuids = set()
        for key, value in rel_data.items():
            match = re.match(r"rel_([a-zA-Z0-9]+)", key)
            if not match:
                continue
            ch_uuid = match.group(1)
            rel_type = "direct"

            # check character uuid is in chars of the event
            if ch_uuid not in uuid_to_id:
                msg = f"char {ch_uuid} not recognized"
                raise Http404(msg)

            submitted_uuids.add(ch_uuid)
            character_id = uuid_to_id[ch_uuid]

            # Strip surrounding whitespace from template indentation (e.g. when TinyMCE
            # initializes on a hidden textarea and does not normalize the surrounding newlines)
            clean_value = value.strip()

            # Decode HTML entities (e.g. &nbsp; -> \xa0) so that TinyMCE's empty-field
            # placeholder <p>&nbsp;</p> is correctly detected as whitespace-only.
            plain_text = html.unescape(strip_tags(clean_value)).strip()

            # if value is empty or contains only HTML whitespace (e.g. <p></p>, <p>&nbsp;</p>)
            if not clean_value or not plain_text:
                if self._clear_relationship_text(character_id, instance, ch_uuid, keep=bool(posted_tags.get(ch_uuid))):
                    deleted_uuids.add(ch_uuid)
                continue

            # if the value is present, and is the same as before, do nothing
            if (
                ch_uuid in self.params["relationships"]
                and rel_type in self.params["relationships"][ch_uuid]
                and clean_value == self.params["relationships"][ch_uuid][rel_type]
            ):
                continue

            # Check text length against configuration using centralized value
            if len(plain_text) > self.relationship_max_length:
                msg = f"Relationship text for character {ch_uuid} exceeds maximum length of {self.relationship_max_length} characters. Current length: {len(plain_text)}"
                raise ValidationError(
                    msg,
                )

            rel = self._get_rel(character_id, instance, rel_type)
            rel.text = clean_value
            rel.auto = False
            save_version(rel, TextVersionChoices.RELATIONSHIP, self.params["member"])
            rel.save()

        self._save_relationship_tags(instance, uuid_to_id, submitted_uuids, deleted_uuids, posted_tags)

    def _clear_relationship_text(self, character_id: int, instance: Any, ch_uuid: str, *, keep: bool) -> bool:
        """Handle a relationship whose text was emptied, returning True when the row was removed.

        A relationship still carrying tags is kept alive with an empty text, so that the tags
        (and any symmetric mirror they created) survive.
        """
        previous = self.params["relationships"].get(ch_uuid, {})
        # if wasn't present, do nothing
        if "direct" not in previous:
            return False

        rel = self._get_rel(character_id, instance, "direct")
        save_version(rel, TextVersionChoices.RELATIONSHIP, self.params["member"], to_delete=True)
        if keep:
            rel.text = ""
            rel.save()
            return False

        rel.delete()
        return True

    def _data_getlist(self, field_name: str) -> list[str]:
        """Read a repeated raw form value, tolerating a plain dict instead of a QueryDict."""
        if hasattr(self.data, "getlist"):
            return self.data.getlist(field_name)
        value = self.data.get(field_name)
        if value is None:
            return []
        return list(value) if isinstance(value, (list, tuple)) else [value]

    def _posted_relationship_tags(self) -> dict[str, list]:
        """Read the relationship tag checkboxes posted for each character, keyed by character uuid.

        Tags are posted as plain checkboxes (`rel_tags_{uuid}`), not a declared form field,
        so they are read directly from raw POST data. Unknown uuids are dropped, so only tags
        belonging to this event can be applied.
        """
        if not get_event_config(self.params["event"].id, "writing_relationship_tags", context=self.params):
            return {}

        prefix = "rel_tags_"
        tag_by_uuid = {
            tag.uuid: tag for tag in get_event_elements(self.params["event"].id, RelationshipTag, context=self.params)
        }
        posted: dict[str, list] = {}
        for key in self.data:
            if not key.startswith(prefix):
                continue
            posted[key[len(prefix) :]] = [
                tag_by_uuid[tag_uuid] for tag_uuid in self._data_getlist(key) if tag_uuid in tag_by_uuid
            ]
        return posted

    def _save_relationship_tags(
        self,
        instance: Any,
        uuid_to_id: dict,
        submitted_uuids: set,
        deleted_uuids: set,
        posted_tags: dict[str, list],
    ) -> None:
        """Apply the posted relationship tags to the relationships of the edited character.

        Only tags flagged as symmetric are mirrored onto the other character's relationship
        back towards this one; asymmetric tags are only set on the relationship being edited.
        """
        if not get_event_config(self.params["event"].id, "writing_relationship_tags", context=self.params):
            return

        # with no tag defined the form renders no checkbox, so an empty post must not clear anything
        if not get_cached_relationship_tags(self.params["event"].id):
            return

        relationships = self.params.get("relationships", {})
        for ch_uuid in submitted_uuids:
            character_id = uuid_to_id[ch_uuid]
            # a deleted relationship took its tags with it, so it counts as having none
            new_tags = [] if ch_uuid in deleted_uuids else posted_tags.get(ch_uuid, [])
            previous_tags = relationships.get(ch_uuid, {}).get("tags", [])

            # nothing to tag and no existing relationship to untag: don't create an empty one
            if not new_tags and not previous_tags:
                continue

            # unchanged tags: the direct relationship and its mirror are already up to date
            if set(new_tags) == set(previous_tags):
                continue

            if ch_uuid not in deleted_uuids:
                self._get_rel(character_id, instance, "direct").tags.set(new_tags)

            self._mirror_symmetric_tags(instance, character_id, new_tags, previous_tags)

    def _mirror_symmetric_tags(self, instance: Any, character_id: int, new_tags: list, previous_tags: list) -> None:
        """Apply on the inverse relationship the symmetric tags added to, or removed from, the direct one."""
        new_symmetric = {tag for tag in new_tags if tag.symmetric}
        previous_symmetric = {tag for tag in previous_tags if tag.symmetric}
        removed_symmetric = previous_symmetric - new_symmetric
        if not new_symmetric and not removed_symmetric:
            return

        if new_symmetric:
            inverse_rel = self._get_rel(character_id, instance, "inverse")
        else:
            # only tags to drop: never create an inverse relationship just to empty it
            inverse_rel = Relationship.objects.filter(source_id=character_id, target_id=instance.pk).first()
            if inverse_rel is None:
                return

        if removed_symmetric:
            inverse_rel.tags.remove(*removed_symmetric)
        if new_symmetric:
            inverse_rel.tags.add(*new_symmetric)

    @staticmethod
    def _get_rel(character_id: int, instance: Any, relationship_type: str) -> Relationship:
        """Get or create a relationship between characters based on type."""
        # Create direct relationship (instance -> character)
        if relationship_type == "direct":
            (relationship, _created) = Relationship.objects.get_or_create(source_id=instance.pk, target_id=character_id)
        # Create reverse relationship (character -> instance)
        else:
            (relationship, _created) = Relationship.objects.get_or_create(target_id=instance.pk, source_id=character_id)
        return relationship

    def clean_number(self) -> None:
        """Ensure character number is unique."""
        return self._validate_unique_event("number")

    def save(self, commit: bool = True) -> object:  # noqa: FBT001, FBT002, ARG002
        """Save the form instance and handle related data.

        Args:
            commit: Whether to save to database.

        Returns:
            The saved instance.

        """
        # Save the main instance and related data under one deferral scope, to have
        # a single experience recompute runs below
        with experience_recalc_deferred():
            instance = super().save()

            # Only process related data if instance has been persisted
            if instance.pk:
                self._save_plot(instance)
                self._save_exp(instance)
                self._save_relationships(instance)
                self._save_active(instance)
                refresh_character_relationships_background(instance.id)

        if instance.pk:
            calculate_character_experience_points(instance)

        return instance

    def _save_active(self, instance: Any) -> None:
        """Save active status to CharacterConfig if campaign feature is enabled."""
        # Check if campaign feature is available
        if "campaign" not in self.params["features"]:
            return

        # Only process if active field is present in cleaned data
        if "active" not in self.cleaned_data:
            return

        # Get the active field value
        is_active = self.cleaned_data["active"]

        # Handle inactive status - create/update CharacterConfig if inactive
        if not is_active:
            # Character is inactive - ensure CharacterConfig exists with inactive=True
            CharacterConfig.objects.update_or_create(
                character=instance,
                name="inactive",
                defaults={"value": "True"},
            )
            # Remove character assignments for runs that haven't started yet
            RegistrationCharacterRel.objects.filter(
                character=instance,
                registration__run__start__gte=timezone.localdate(),
            ).delete()
        else:
            # Character is active - remove CharacterConfig if it exists
            CharacterConfig.objects.filter(character=instance, name="inactive").delete()


class OrgaWritingQuestionForm(MinLengthQuestionFormMixin, BaseModelForm):
    """Form for OrgaWritingQuestion."""

    page_info = _("Manage the questions displayed in the character writing form")

    page_title = _("Sheet")

    class Meta:
        model = WritingQuestion
        exclude: ClassVar[list] = ["order", "applicable"]
        widgets: ClassVar[dict] = {
            "description": forms.Textarea(attrs={"rows": 3, "cols": 40}),
            "requirements": EventWritingOptionS2WidgetMulti,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize WritingQuestionForm with dynamic field configuration.

        Args:
            *args: Variable length argument list passed to parent
            **kwargs: Arbitrary keyword arguments passed to parent

        """
        super().__init__(*args, **kwargs)

        writing_typ = self.params.get("writing_typ")
        if writing_typ:
            label = QuestionApplicable(writing_typ).label.capitalize()
            self.page_title = label + " " + _("Sheet")

        self.init_min_length()

        self._init_type()

        if (
            "user_character" not in self.params["features"]
            or self.params["writing_typ"] != QuestionApplicable.CHARACTER
        ):
            self.delete_field("status")
        else:
            visible_choices = {v for v, _ in self.fields["status"].choices}

            help_texts = {
                QuestionStatus.OPTIONAL: _("The question is shown, and can be filled by the player"),
                QuestionStatus.MANDATORY: _("The question needs to be filled by the player"),
                QuestionStatus.DISABLED: _("The question is shown read only, the player cannot change it"),
                QuestionStatus.LOCKED: _(
                    "The question can be filled while it has no answer, then the player cannot change it"
                ),
                QuestionStatus.HIDDEN: _("The question is not shown to the player"),
            }

            self.fields["status"].help_text = ", ".join(
                f"<b>{choice.label}</b>: {text}"
                for choice, text in help_texts.items()
                if choice.value in visible_choices
            )

        if "print_pdf" not in self.params["features"] or self.params["writing_typ"] == QuestionApplicable.PLOT:
            self.delete_field("printable")

        self._init_editable()

        # remove visibility from plot
        if self.params["writing_typ"] == QuestionApplicable.PLOT:
            self.delete_field("visibility")
        else:
            # set only private and public visibility if different from character
            if self.params["writing_typ"] != QuestionApplicable.CHARACTER:
                self.fields["visibility"].choices = [
                    (choice.value, choice.label)
                    for choice in QuestionVisibility
                    if choice != QuestionVisibility.SEARCHABLE
                ]

            visible_choices = {v for v, _ in self.fields["visibility"].choices}

            help_texts = {
                QuestionVisibility.SEARCHABLE: _("Characters can be filtered according to this question"),
                QuestionVisibility.PUBLIC: _("The answer to this question is publicly visible"),
                QuestionVisibility.PRIVATE: _("The answer to this question is only visible to the participant"),
                QuestionVisibility.HIDDEN: _("The answer is hidden to all participants"),
            }

            self.fields["visibility"].help_text = ", ".join(
                f"<b>{choice.label}</b>: {text}"
                for choice, text in help_texts.items()
                if choice.value in visible_choices
            )

        # concept is staff-only: visibility and status can't be changed
        if self.instance.typ == WritingQuestionType.CONCEPT:
            self.delete_field("visibility")
            self.delete_field("status")

        self.check_applicable = self.params["writing_typ"]

        self._init_requirements()

    def _init_requirements(self) -> None:
        """Initialize the options gating the question, available only on character questions."""
        if self.params["writing_typ"] != QuestionApplicable.CHARACTER:
            self.delete_field("requirements")
            return

        self.event_field_if_feature("requirements", "wri_que_requirements", self.params["event"])

    def _init_type(self) -> None:
        """Initialize character type field choices based on available writing question types.

        Filters question types based on event features and existing usage to populate
        the 'typ' field choices. Removes already used types (except for current instance)
        and filters based on active features.

        Side Effects:
            - Modifies self.fields["typ"].choices
            - Sets self.prevent_canc based on instance type length
        """
        # Get writing questions applicable to current writing type
        writing_questions = get_cached_writing_questions(self.params["event"].id, self.params["writing_typ"])

        # Extract already used question types to avoid duplicates
        already_used_types = list({q["typ"] for q in writing_questions})

        # Handle existing instance - allow editing current type
        if self.instance.pk and self.instance.typ:
            already_used_types.remove(self.instance.typ)
            # Prevent cancellation for multi-character default types
            self.prevent_canc = len(self.instance.typ) > 1

        # Build filtered choices list based on features and usage
        filtered_choices = []
        for choice in WritingQuestionType.choices:
            # Handle feature-related types (length > 1)
            if len(choice[0]) > 1:
                # Skip if type already exists
                if choice[0] in already_used_types:
                    continue

                # Check feature activation for non-default types
                if choice[0] not in ["name", "teaser", "text"] and choice[0] not in self.params["features"]:
                    continue

                # Concept applies only to characters
                if (
                    choice[0] == WritingQuestionType.CONCEPT
                    and self.params["writing_typ"] != QuestionApplicable.CHARACTER
                ):
                    continue

            # Handle character type 'c' - requires 'exp_rules' config
            elif choice[0] == "c" and not get_event_config(self.params["event"].id, "exp_rules"):
                continue

            # Add valid choice to final list
            filtered_choices.append(choice)

        # Apply filtered choices to form field
        self.fields["typ"].choices = filtered_choices

    def _init_editable(self) -> None:
        """Initialize the editable field based on character approval configuration."""
        # Modifiable only applies to character questions
        if self.params.get("writing_typ") != QuestionApplicable.CHARACTER:
            self.delete_field("editable")
            return

        # Check if character approval feature is enabled for this event
        if not get_event_config(self.params["event"].id, "user_character_approval", context=self.params):
            self.delete_field("editable")
        else:
            # Create multiple choice field for character status selection
            self.fields["editable"] = forms.MultipleChoiceField(
                choices=CharacterStatus.choices,
                widget=forms.CheckboxSelectMultiple(attrs={"class": "my-checkbox-class"}),
                required=False,
            )

            # Set initial values: existing instance statuses, or all statuses for new instances
            if self.instance and self.instance.pk:
                self.initial["editable"] = self.instance.get_editable()
            else:
                self.initial["editable"] = [value for value, _ in CharacterStatus.choices]

    def clean_editable(self) -> str:
        """Join editable field values into comma-separated string."""
        return ",".join(self.cleaned_data["editable"])

    def clean(self) -> dict:
        """Force hidden visibility on questions with hidden status."""
        cleaned_data = super().clean()
        if cleaned_data.get("status") == QuestionStatus.HIDDEN and "visibility" in self.fields:
            cleaned_data["visibility"] = QuestionVisibility.HIDDEN
        return cleaned_data

    def save(self, commit: bool = True) -> WritingQuestion:  # noqa: FBT001, FBT002
        """Save form with applicable type from context for new instances."""
        instance = super().save(commit=False)
        # Only set applicable for new instances
        if not instance.pk:
            instance.applicable = self.params["writing_typ"]
        if commit:
            instance.save()
            # the instance was saved by hand: the m2m fields are still pending
            self.save_m2m()
        return instance


class OrgaWritingOptionForm(BaseModelForm):
    """Form for OrgaWritingOption."""

    page_info = _("Manage the selectable options for a character form question")

    page_title = _("Writing options")

    class Meta:
        model = WritingOption
        exclude: ClassVar[list] = ["order", "question"]
        widgets: ClassVar[dict] = {
            "requirements": EventWritingOptionS2WidgetMulti,
            "tickets": TicketS2WidgetMulti,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with feature-based field customization.

        Args:
            *args: Variable positional arguments passed to parent class
            **kwargs: Variable keyword arguments passed to parent class

        Side effects:
            Modifies form fields based on available features and event configuration

        """
        super().__init__(*args, **kwargs)

        if "wri_que_max" not in self.params["features"]:
            self.delete_field("max_available")
        elif "max_available" in self.fields:
            self.fields["max_available"].required = False

        self.event_field_if_feature("tickets", "wri_que_tickets", self.params["event"])
        self.event_field_if_feature("requirements", "wri_que_requirements", self.params["event"])

    def clean_max_available(self) -> int:
        """Treat blank max_available as 0."""
        value = self.cleaned_data.get("max_available")
        return value if value is not None else 0

    def save(self, commit: bool = True) -> WritingOption:  # noqa: FBT001, FBT002
        """Save the form instance, setting question for new instances."""
        if not self.instance.pk and "question" in self.params:
            self.instance.question = self.params["question"]

        return super().save(commit=commit)
