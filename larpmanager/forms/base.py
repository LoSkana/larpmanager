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

import html
import logging
import re
from decimal import Decimal
from functools import cached_property
from typing import TYPE_CHECKING, Any

from django import forms
from django.core.exceptions import FieldDoesNotExist, ObjectDoesNotExist, ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db.models import ForeignKey, ManyToManyField, Q, TextChoices
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django_select2 import forms as s2forms

from larpmanager.cache.basic import get_event_association_id, get_run_basic_cache
from larpmanager.cache.config import get_association_config, get_config_default, get_event_config
from larpmanager.cache.question import get_cached_registration_questions, skip_registration_question
from larpmanager.forms.utils import (
    CharacterDualListWidget,
    ReadOnlyChoiceWidget,
    ReadOnlyWidget,
    WritingTinyMCE,
    css_delimeter,
)
from larpmanager.forms.widgets import DescriptionCheckboxSelectMultiple, DescriptionRadioSelect, RankingWidget
from larpmanager.models.association import Association
from larpmanager.models.event import Event, Run
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionStatus,
    RegistrationAnswer,
    RegistrationChoice,
    RegistrationOption,
    RegistrationQuestion,
    RegistrationQuestionApplicable,
    RegistrationQuestionType,
    WritingQuestionType,
    get_min_length_types,
    get_writing_max_length,
    is_unit_price_allowed,
    parse_quantity,
)
from larpmanager.models.registration import RegistrationTicket
from larpmanager.models.utils import (
    decimal_to_str,
    display_filename,
    generate_id,
    get_attr,
    get_option_form_text as util_get_option_form_text,
    strip_tags,
    upload_storage_name,
)
from larpmanager.models.writing import Faction, get_event_class_parent, get_event_elements
from larpmanager.utils.core.validators import upload_file_validator
from larpmanager.utils.io.media import organization_path, skin_css_storage
from larpmanager.utils.registrations.capacity import get_remaining_option_spots
from larpmanager.utils.registrations.questions import sanitize_ranking

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from django.db.models import QuerySet

    from larpmanager.models.base import BaseModel

logger = logging.getLogger(__name__)

DEFAULT_LIKERT_MAX = 5

# Storage folder of the files uploaded as answers
ANSWER_FILE_FOLDER = "writing_answer"

# Stored path of an uploaded answer file, with or without the organization prefix
_ANSWER_FILE_PATH = re.compile(rf"(?:^|/){ANSWER_FILE_FOLDER}/[a-z0-9]{{16}}_[^/]+$")

# Short uuid of a model instance
_SHORT_UUID = re.compile(r"^[a-z0-9]{1,12}$")

# Tags showing nothing by themselves, unlike the media ones
_TEXT_TAG = re.compile(r"<(?!(?:img|iframe|video|audio|embed|object|svg)\b)[^>]*>", re.IGNORECASE)


def is_answer_file(text: str | None) -> bool:
    """Return whether an answer text is the stored path of an uploaded file."""
    return bool(text and _ANSWER_FILE_PATH.search(text))


def is_option_ranking(text: str | None, question: dict) -> bool:
    """Return whether an answer text is a ranking of the options of the question, some maybe removed since."""
    item_uuids = (text or "").split(",")
    option_uuids = {str(option["uuid"]) for option in question.get("options") or []}
    return not option_uuids.isdisjoint(item_uuids) and all(_SHORT_UUID.match(item_uuid) for item_uuid in item_uuids)


def has_rich_text(value: str | None) -> bool:
    """Return whether an HTML text shows some content: a visible text or a media."""
    return bool(html.unescape(_TEXT_TAG.sub("", value or "")).strip())


class FormMixin:
    """Mixin for common form operations."""

    @cached_property
    def _is_edit(self) -> bool:
        """Return True when the form edits an already saved instance."""
        instance = getattr(self, "instance", None)
        return bool(instance and instance.pk)

    @cached_property
    def _collapse_unselected(self) -> bool | None:
        """Return the collapse state for option widgets, or None when collapsing must stay off.

        Single field edits (double click on a list cell) and dashboard element forms always show
        every option, since there the user is deliberately changing that single field. Writing
        forms opened in a frame keep collapsing, as they are full element edits.
        """
        params = getattr(self, "params", None) or {}
        if params.get("excel_edit") or params.get("is_modal"):
            return None
        if params.get("frame") and not params.get("is_writing"):
            return None
        return self._is_edit

    def configure_field_event(self, field_name: str, event: Event) -> None:
        """Configure a form field's widget and queryset for a specific event."""
        field = self.fields[field_name]
        field.widget.set_event(event)
        field.queryset = self._keep_saved_values(field_name, field.widget.get_queryset())

    def configure_field_association(self, field_name: str, association_id: int) -> None:
        """Configure a form field's widget and queryset for a specific association."""
        field = self.fields[field_name]
        field.widget.set_association_id(association_id)
        field.queryset = self._keep_saved_values(field_name, field.widget.get_queryset())

    def configure_field_run(self, field_name: str, run: Run) -> None:
        """Configure a form field's widget and queryset for a specific run."""
        field = self.fields[field_name]
        field.widget.set_run(run)
        field.queryset = self._keep_saved_values(field_name, field.widget.get_queryset())

    def _keep_saved_values(self, field_name: str, queryset: QuerySet) -> QuerySet:
        """Extend the queryset with the values saved on the instance that it would otherwise exclude.

        Without them an edit form would render the field empty and drop (or reject) the saved values on save.
        """
        instance = getattr(self, "instance", None)
        if not instance:
            return queryset

        try:
            model_field = instance._meta.get_field(field_name)  # noqa: SLF001  # Django model metadata
        except FieldDoesNotExist:
            return queryset

        if isinstance(model_field, ForeignKey):
            current_id = getattr(instance, model_field.attname)
            saved_ids = {current_id} if current_id else set()
        elif isinstance(model_field, ManyToManyField) and instance.pk:
            saved_ids = set(getattr(instance, field_name).values_list("pk", flat=True))
        else:
            return queryset

        if not saved_ids:
            return queryset

        missing_ids = saved_ids - set(queryset.filter(pk__in=saved_ids).values_list("pk", flat=True))
        if not missing_ids:
            return queryset

        return queryset.model.objects.filter(Q(pk__in=queryset.values("pk")) | Q(pk__in=missing_ids)).order_by(
            *queryset.query.order_by
        )

    def delete_field(self, field_key: str) -> None:
        """Remove a field from the form if it exists."""
        if field_key in self.fields:
            del self.fields[field_key]

    def event_field_if_feature(self, field_name: str, feature: str, event: Event) -> None:
        """Configure an event scoped field, removing it when its feature is not active."""
        if feature not in self.params["features"]:
            self.delete_field(field_name)
        elif field_name in self.fields:
            self.configure_field_event(field_name, event)


class BaseForm(FormMixin, forms.Form):
    """Base for all non-models form."""


class BaseModelForm(FormMixin, forms.ModelForm):
    """Base form class with context parameter handling.

    Extends Django's ModelForm to support additional context parameters
    that can be passed during form initialization.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with optional context parameters.

        This method sets up the form with context data, removes unnecessary fields,
        configures widgets, and initializes tracking dictionaries for form state.

        Args:
            *args: Positional arguments passed to parent ModelForm.
            **kwargs: Keyword arguments that may include:
                - context: Context data dictionary
                - run: Run instance for form context
                - request: HTTP request object

        Note:
            Automatically removes 'deleted' and 'temp' fields if present.
            Sets up character widget with event context when available.
            Configures automatic fields as hidden or removes them based on instance state.

        """
        # Initialize parent class and extract context parameters
        super().__init__()
        if "context" in kwargs:
            self.params = kwargs.pop("context")
        else:
            self.params = {}

        # Extract run and request parameters if provided
        for k in ["run", "request"]:
            if k in kwargs:
                self.params[k] = kwargs.pop(k)

        # Call parent ModelForm initialization with remaining arguments
        super(forms.ModelForm, self).__init__(*args, **kwargs)

        # Set to use uuid
        for field in self.fields.values():
            # Check if field is a ModelChoiceField / ModelMultipleChoiceField
            if isinstance(field, forms.ModelChoiceField):
                # Skip if it's a Select2 or CharacterDualListWidget (handles its own UUID→PK mapping)
                if isinstance(
                    field.widget,
                    (s2forms.ModelSelect2Widget, s2forms.ModelSelect2MultipleWidget, CharacterDualListWidget),
                ):
                    continue

                field.to_field_name = "uuid"

        # Remove system fields that shouldn't be user-editable
        for m in ["deleted", "temp", "order"]:
            self.delete_field(m)

        # Configure characters field widget with event context
        if "characters" in self.fields:
            self.configure_field_event("characters", self.params.get("event"))

        # Handle automatic fields based on instance state
        self.handle_automatic()

        # Initialize tracking dictionaries for form state management
        self.mandatory = []
        self.answers = {}
        self.singles = {}
        self.multiples = {}
        self.unavail = {}
        self.max_lengths = {}
        self._has_mandatory = False
        self.has_final_choices = False

    @property
    def has_mandatory(self) -> bool:
        """Whether any visible field is required, for the "(*) fields are required" note."""
        return self._has_mandatory or any(f.required for f in self.fields.values())

    def handle_automatic(self) -> None:
        """Handle automatic fields, that should be automatically populated."""
        for s in self.get_automatic_field():
            if s in self.fields:
                if self.instance.pk:
                    # Remove automatic fields for existing instances
                    self.delete_field(s)
                else:
                    # Hide automatic fields for new instances
                    self.fields[s].widget = forms.HiddenInput()
                    self.fields[s].required = False

    def get_automatic_field(self) -> Any:
        """Get list of fields that should be automatically populated."""
        automatic_fields = ["event", "association"]
        if hasattr(self, "auto_run"):
            automatic_fields.extend(["run"])
        return automatic_fields

    def allow_run_choice(self) -> None:
        """Configure run selection field based on available runs.

        Sets up the run choice field, considering campaign switches and
        hiding the field if only one run is available. When campaign_switch
        is enabled, includes runs from parent/child events in the same campaign.

        Notes:
            - Hides run field if only one run is available
            - For existing instances, deletes the field entirely
            - For new instances, uses HiddenInput widget
            - Orders runs by end date

        """
        # Get base runs for the current event
        available_runs = Run.objects.filter(event=self.params.get("event"))

        # If campaign switch is active, expand to include related events
        if get_association_config(self.params.get("event").association_id, "campaign_switch", context=self.params):
            # Start with current event ID
            related_event_ids = {self.params.get("event").id}

            # Add child events
            child_event_ids = Event.objects.filter(parent_id=self.params.get("event").id).values_list("pk", flat=True)
            related_event_ids.update(child_event_ids)

            # Add parent and sibling events if current event has a parent
            if self.params.get("event").parent_id:
                related_event_ids.add(self.params.get("event").parent_id)
                sibling_event_ids = Event.objects.filter(parent_id=self.params["event"].parent_id).values_list(
                    "pk",
                    flat=True,
                )
                related_event_ids.update(sibling_event_ids)

            # Filter runs by all related event IDs
            available_runs = Run.objects.filter(event_id__in=related_event_ids)

        # Optimize query and order by end date
        available_runs = available_runs.select_related("event").order_by("end")

        # Handle field visibility based on number of available runs
        if len(available_runs) <= 1:
            # For both existing and new instances, remove field entirely
            self.delete_field("run")
            # Store the run value for clean_run()
            self._auto_run_value = self.params["run"]
        else:
            # Multiple runs available
            self.fields["run"] = forms.ChoiceField(
                choices=[(run.uuid, str(run)) for run in available_runs],
                required=self.fields["run"].required,
                label=self.fields["run"].label,
                help_text=self.fields["run"].help_text,
            )
            # Set initial value from existing instance or current run parameter
            if self.instance.pk and hasattr(self.instance, "run") and self.instance.run:
                self.initial["run"] = self.instance.run.uuid
            else:
                self.initial["run"] = self.params["run"].uuid
            # noinspection PyUnresolvedReferences
            del self.auto_run

    def clean_run(self) -> Run | None:
        """Return the appropriate Run instance based on form configuration."""
        # Use params if auto_run is set, otherwise use cleaned form data
        if hasattr(self, "auto_run"):
            return self.params["run"]

        # Get the value from cleaned_data
        run_value = self.cleaned_data["run"]

        if not run_value:
            return None

        # If it's already a Run instance, return it
        if not isinstance(run_value, Run):
            # Otherwise, it's a UUID (from ChoiceField), convert to Run instance
            try:
                run_value = Run.objects.select_related("event").get(uuid=run_value)
            except ObjectDoesNotExist as err:
                msg = _("Select a valid choice. That choice is not one of the available choices.")
                raise ValidationError(msg) from err

        # Validate run belongs to current association
        if "event" in self.params and get_event_association_id(run_value.event_id) != get_event_association_id(
            self.params["event"].id
        ):
            msg = _("Selected event does not belong to this organization")
            raise ValidationError(msg)

        return run_value

    def clean_event(self) -> Event:
        """Return the appropriate event based on form configuration.

        Returns event directly if choose_event exists, otherwise returns parent event
        based on element type.
        """
        # Return selected event if form has choose_event field
        if hasattr(self, "choose_event"):
            return self.cleaned_data["event"]

        # Get parent event based on element type from params
        typ = self.params["elementTyp"]
        event = self.params["event"]
        parent_id = get_event_class_parent(event.id, typ, context=self.params)
        if parent_id == event.id:
            return event
        return Event.objects.get(pk=parent_id)

    def clean_association(self) -> Association:
        """Return association from params."""
        return Association.objects.get(pk=self.params["association_id"])

    def clean_name(self) -> str:
        """Validate that the name is unique within the event."""
        return self._validate_unique_event("name")

    def clean_display(self) -> str:
        """Validate display field uniqueness within event."""
        return self._validate_unique_event("display")

    def _validate_unique_event(self, field_name: str) -> Any:
        """Validate field uniqueness within event scope.

        This method ensures that a field value is unique within the context of a specific
        event or association, preventing duplicate entries that could cause conflicts.

        Args:
            field_name: Name of the field to validate for uniqueness

        Returns:
            any: The validated field value if unique

        Raises:
            ValidationError: If the value is not unique within the event scope

        """
        # Get the field value and event context parameters
        field_value = self.cleaned_data.get(field_name)
        event = self.params.get("event")
        element_type = self.params.get("elementTyp")

        if event and element_type:
            # Determine the appropriate event ID based on the element type
            parent_event_id = get_event_class_parent(event.id, element_type, context=self.params)

            # Build the base queryset for uniqueness checking
            model = self._meta.model
            if model == Event:
                # For Event model, filter by association ID
                queryset = model.objects.filter(**{field_name: field_value}, association_id=event.association_id)
            else:
                # For other models, filter by event ID
                queryset = model.objects.filter(**{field_name: field_value}, event_id=parent_event_id)

            # Apply additional filters if question context exists and model has question field
            question = self.params.get("question")
            if question and hasattr(model, "question"):
                queryset = queryset.filter(question_id=question.id)

            # Filter by applicability if the check method exists
            if hasattr(self, "check_applicable"):
                queryset = queryset.filter(applicable=self.check_applicable)

            # Exclude current instance from uniqueness check during updates
            if self.instance.pk:
                queryset = queryset.exclude(pk=self.instance.pk)

            # Raise validation error if duplicate exists
            if queryset.exists():
                raise ValidationError(_("%(field)s already used") % {"field": field_name.capitalize()})

        return field_value

    def save(self, commit: bool = True) -> BaseModel:  # noqa: FBT001, FBT002
        """Save form instance with custom field handling."""
        # Handle auto run
        if hasattr(self, "_auto_run_value"):
            self.instance.run = self._auto_run_value

        # Call parent save method to get the instance
        instance = super(forms.ModelForm, self).save(commit=commit)

        # Process each field in the form (only when committing, as M2M requires a DB id)
        if commit:
            self.save_select2_m2m(instance)

        return instance

    def save_select2_m2m(self, instance: Any) -> None:
        """Save all ModelSelect2MultipleWidget fields on the given instance."""
        for field in self.fields:
            if hasattr(self, "custom_field") and field in self.custom_field:
                continue
            if isinstance(self.fields[field].widget, (s2forms.ModelSelect2MultipleWidget, CharacterDualListWidget)):
                self._save_multi(field, instance)

    def _save_multi(self, field: str, instance: Any) -> None:
        """Save many-to-many field relationships for a model instance.

        Compares the initial values with cleaned form data to determine
        which relationships to add or remove, then updates the instance
        accordingly.

        Args:
            field: The field name for the many-to-many relationship
            instance: The model instance to update

        """
        # Get the initial set of related object primary keys
        if field in self.initial:
            old = set()
            for el in self.initial[field]:
                if hasattr(el, "pk"):
                    old.add(el.pk)
                else:
                    old.add(str(el))
        else:
            old = set()

        # Get the new set of primary keys from cleaned form data
        new = set(self.cleaned_data[field].values_list("pk", flat=True))

        # Get the attribute manager for the many-to-many field
        attr = get_attr(instance, field)

        # Remove relationships that are no longer selected
        for ch in old - new:
            attr.remove(ch)

        # Add new relationships that were selected
        for ch in new - old:
            attr.add(ch)


class MinLengthQuestionFormMixin:
    """Handle the optional minimum length field of the question edit forms."""

    def init_min_length(self) -> None:
        """Make the minimum length optional (blank means no minimum)."""
        if "min_length" in self.fields:
            self.fields["min_length"].required = False

    def clean_min_length(self) -> int:
        """Treat blank minimum as 0, and reset it for question types that do not support it."""
        value = self.cleaned_data.get("min_length") or 0
        if self.cleaned_data.get("typ", self.instance.typ) not in get_min_length_types():
            return 0
        return value


class BaseModelFormRun(BaseModelForm):
    """Form class for run-specific operations.

    Extends MyForm with automatic run handling functionality.
    Sets auto_run to True by default for run-related forms.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with auto_run flag enabled."""
        self.auto_run = True
        super().__init__(*args, **kwargs)


def max_selections_validator(max_choices: int) -> callable:
    """Create a validator that limits the number of selectable options."""

    def validator(selected_values: list) -> None:
        """Validate that selected values do not exceed maximum allowed choices."""
        # Check if the number of selected values exceeds the maximum allowed
        if len(selected_values) > max_choices:
            # Raise validation error with localized message
            raise ValidationError(_("You have exceeded the maximum number of selectable options"))

    return validator


def min_selections_validator(min_choices: int) -> callable:
    """Create a validator that requires a minimum number of selected options."""

    def validator(selected_values: list) -> None:
        """Validate that selected values reach the minimum required choices."""
        if len(selected_values) < min_choices:
            raise ValidationError(
                _("Select at least %(number)d options") % {"number": min_choices},
            )

    return validator


def min_length_validator(minimum_allowed_length: int) -> callable:
    """Create a validator that requires a minimum text length after stripping HTML tags (empty text is accepted)."""

    def validator(html_value: str) -> None:
        """Validate that the plain text, if any, is at least minimum_allowed_length long."""
        plain_text = strip_tags(html_value).strip()
        if plain_text and len(plain_text) < minimum_allowed_length:
            raise ValidationError(
                _("Enter at least %(number)d characters") % {"number": minimum_allowed_length},
            )

    return validator


def min_quantity_validator(minimum_quantity: int) -> callable:
    """Create a validator that requires a minimum quantity (zero means not answered, and is accepted)."""

    def validator(quantity: int) -> None:
        """Validate that a non-zero quantity is at least minimum_quantity."""
        if quantity and quantity < minimum_quantity:
            raise ValidationError(
                _("Enter at least %(number)d, or 0") % {"number": minimum_quantity},
            )

    return validator


def text_length_validators(question: dict) -> list[callable]:
    """Return the validators of the maximum and minimum text length of a question."""
    validators = []
    if question.get("max_length"):
        validators.append(max_length_validator(question["max_length"]))
    if question.get("min_length"):
        validators.append(min_length_validator(question["min_length"]))
    return validators


def max_length_validator(maximum_allowed_length: int) -> callable:
    """Create a validator that limits text length after stripping HTML tags.

    This validator removes HTML tags from the input text before checking length,
    ensuring that HTML markup doesn't count toward the character limit.

    Args:
        maximum_allowed_length: Maximum allowed text length after HTML stripping.

    Returns:
        A validator function that raises ValidationError if text exceeds maximum_allowed_length.

    Raises:
        ValidationError: When stripped text length exceeds the maximum allowed.

    """

    def validator(html_value: str) -> None:
        """Validate that plain text length does not exceed maximum_allowed_length."""
        # Strip HTML tags from the input value to get plain text
        plain_text = strip_tags(html_value)

        # Check if the plain text exceeds the maximum allowed length
        if len(plain_text) > maximum_allowed_length:
            raise ValidationError(_("You have exceeded the maximum text length"))

    return validator


def get_question_key(question: dict | BaseModel) -> str:
    """Gets the key of a form custom question.

    Args:
        question: Question dict or model instance with uuid field

    Returns:
        Form field key for the question

    """
    uuid = question["uuid"] if isinstance(question, dict) else question.uuid
    return f"que_{uuid}"


class BaseRegistrationForm(BaseModelFormRun):
    """Base form class for registration-related forms.

    Provides common functionality for handling registration questions,
    answers, and form validation. Supports both gift registrations
    and regular registrations with dynamic form field generation.
    """

    gift = False
    _inline_widgets_min_version = 20
    answer_class = RegistrationAnswer
    choice_class = RegistrationChoice
    option_class = RegistrationOption
    question_class = RegistrationQuestion
    instance_key = "registration_id"

    class Meta:
        abstract = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with link tracking and section structures."""
        super().__init__(*args, **kwargs)
        # Track visible links for form navigation
        self.show_link = []
        # Store form sections organized by category
        self.sections = {}

    @cached_property
    def _use_inline_widgets_v20(self) -> bool:
        """Return True if effective_version >= 20 (radio/checkbox with inline descriptions)."""
        return int(self.params.get("effective_version", 0)) >= self._inline_widgets_min_version

    @cached_property
    def _collapse_min(self) -> int:
        """Return the minimum number of options needed to show the collapse toggle."""
        event = self.params.get("event")
        if not event:
            return 2
        try:
            return int(get_event_config(event.id, "collapse_options_min", context=self.params))
        except (TypeError, ValueError):
            return get_config_default("collapse_options_min")

    def _init_registration_question(self, instance: Any | None, event_id: int) -> None:
        """Initialize registration questions and answers from existing instance.

        Loads existing answers and choices from the database for a given registration
        instance, then initializes the available choice options for the event's
        registration questions.

        Args:
            instance: Registration instance to load data from. Can be None for new registrations.
            event_id: id of the Event providing context for question filtering and options.

        Returns:
            None: This method modifies instance attributes in place.

        """
        # Load existing answers if instance exists and has been saved
        if instance and instance.pk:
            # Populate answers dictionary with existing text/numeric answers
            for answer in self.answer_class.objects.filter(**{self.instance_key: instance.id}):
                self.answers[answer.question_id] = answer

            # Populate choice dictionaries with existing single/multiple choice answers
            for choice_answer in self.choice_class.objects.filter(**{self.instance_key: instance.id}).select_related(
                "question",
                "option",
            ):
                # Handle single choice questions - store the selected choice
                if choice_answer.question.typ == BaseQuestionType.SINGLE:
                    self.singles[choice_answer.question_id] = choice_answer
                # Handle multiple choice questions - store as a set of selected choices
                elif choice_answer.question.typ == BaseQuestionType.MULTIPLE:
                    if choice_answer.question_id not in self.multiples:
                        self.multiples[choice_answer.question_id] = set()
                    self.multiples[choice_answer.question_id].add(choice_answer)

        # Finalize question initialization with event context (loads cached questions)
        self._init_questions(event_id)

    def _init_questions(self, event_id: int) -> None:
        """Initialize questions for the given event."""
        self.questions = get_cached_registration_questions(event_id)

    @property
    def no_percentage_discount_fields(self) -> list[str]:
        """Return the field keys of the questions whose prices the percentage discounts may not reduce."""
        return [
            get_question_key(question) for question in self.questions if not question.get("percentage_discounts", True)
        ]

    def get_options_query(self, event: Event) -> QuerySet:
        """Return ordered options for questions in the given event."""
        return self.option_class.objects.filter(question__event=event).order_by("order")

    def get_option_form_text(self, option: dict) -> str:
        """Generate form display text for an option dict."""
        currency_symbol = self.params.get("currency_symbol")
        event_association = self.params.get("run").event.association if not currency_symbol else None
        return util_get_option_form_text(option, currency_symbol, event_association)

    def _resolve_option(
        self,
        option: dict,
        chosen_options: list | None,
        registration_count: dict | None,
        question_uuid: str | None,
    ) -> tuple[str, int | None, bool]:
        """Check availability and ticket compatibility for one option.

        Returns (display_name, remaining_availability, is_valid).
        """
        option_display_name = self.get_option_form_text(option)
        remaining_availability: int | None = None

        if registration_count and option.get("max_available", 0) > 0:
            option_display_name, is_valid, remaining_availability = self.check_option(
                chosen_options, option_display_name, option, registration_count, question_uuid
            )
            if not is_valid:
                return option_display_name, None, False

        if registration_count and "tickets_map" in option:
            valid_ticket_ids = [ticket_id for ticket_id in option["tickets_map"] if ticket_id is not None]
            registration = self.params.get("registration")
            if valid_ticket_ids and registration and registration.ticket_id not in valid_ticket_ids:
                return option_display_name, None, False

        return option_display_name, remaining_availability, True

    @staticmethod
    def _option_prices(question: dict) -> dict[str, Any]:
        """Return the price of the options of a question by option UUID."""
        return {str(option["uuid"]): option.get("price") or 0 for option in question.get("options") or []}

    def get_choice_options(
        self,
        question: dict,
        chosen_options: list | None = None,
        registration_count: dict | None = None,
    ) -> tuple[list[tuple], str, dict, dict]:
        """Build form choice options for a question with availability and ticket validation.

        Processes available options for a registration question, applying availability
        constraints and ticket validation rules to generate valid form choices.

        Args:
            question: Question dict to retrieve and process options for
            chosen_options: Previously selected options for validation checks
            registration_count:  Registration count data used for availability verification

        Returns:
            tuple[list[tuple], str, dict, dict]: A tuple containing:
                - List of (option_id, display_name) tuples for form choices
                - Help text string with question description
                - Dict mapping option UUID strings to their descriptions
                - Dict mapping option UUID strings to card metadata (name, price, available)

        """
        choices = []
        help_text = question["description"]
        descriptions = {}
        metadata = {}

        # Early return if no options available for this question
        available_options = question.get("options")
        if not available_options:
            return choices, help_text, descriptions, metadata

        # Resolve currency symbol once (only needed for v20+ card metadata)
        cs = None
        if self._use_inline_widgets_v20:
            cs = self.params.get("currency_symbol")
            if not cs and self.params.get("run"):
                cs = self.params["run"].event.association.get_currency_symbol()

        for option in available_options:
            option_display_name, remaining_availability, is_valid = self._resolve_option(
                option, chosen_options, registration_count, question.get("uuid")
            )
            if not is_valid:
                continue

            option_uuid = str(option["uuid"])

            # Build card metadata only for v20+ widgets
            if self._use_inline_widgets_v20:
                price = option.get("price", 0) if isinstance(option, dict) else getattr(option, "price", 0)
                price_text = None
                if price and cs:
                    price_text = f"{decimal_to_str(price)}{cs}"
                metadata[option_uuid] = {
                    "name": option["name"] if isinstance(option, dict) else option.name,
                    "price": price_text,
                    "available": remaining_availability,
                }

            choices.append((option_uuid, option_display_name))
            if option.get("description"):
                descriptions[option_uuid] = option["description"]
                if not self._use_inline_widgets_v20:
                    help_text += f'<p id="hp_{option["uuid"]!s}"><b>{option["name"]}</b> {option["description"]}</p>'

        return choices, help_text, descriptions, metadata

    def check_option(
        self,
        previously_chosen_options: list,
        display_name: str,
        option: dict,
        registration_count_by_option: dict,
        question_uuid: str | None = None,
    ) -> tuple[str, bool, int | None]:
        """Check option availability and update display name with availability info.

        Verifies if an option is available for selection based on current registrations
        and maximum capacity. Updates the display name to show availability count.

        Args:
            previously_chosen_options: List of previously chosen options for the current registration
            display_name: Display name for the option to be potentially modified
            option: Option dict to check for availability
            registration_count_by_option: Dictionary containing registration count data by option key
            question_uuid: UUID of the parent question (needed for tracking unavailable options)

        Returns:
            tuple[str, bool, int | None]: A tuple containing:
                - updated_name: Display name with availability info appended
                - is_valid: Boolean indicating if the option is valid/available
                - remaining: Remaining availability count, or None if already chosen / no limit

        """
        # Check if this option was already chosen by the user
        option_already_chosen = False
        is_valid = True
        remaining_out: int | None = None

        if previously_chosen_options:
            for choice in previously_chosen_options:
                if choice.option_id == option["id"]:
                    option_already_chosen = True

        # If option wasn't previously chosen, check availability
        if not option_already_chosen:
            # Calculate remaining availability based on current registrations
            remaining_availability = self.get_remaining_spots(option, registration_count_by_option)

            # Handle unavailable options or add availability info to name
            if remaining_availability <= 0:
                # Track unavailable options by question UUID
                if question_uuid:
                    if question_uuid not in self.unavail:
                        self.unavail[question_uuid] = []
                    self.unavail[question_uuid].append(str(option["uuid"]))
            else:
                # Append availability count to the display name
                display_name += " - (" + _("Available") + f" {remaining_availability})"
                remaining_out = remaining_availability

        return display_name, is_valid, remaining_out

    def _validate_multiple_choice(self, form_data: dict, question: dict, field_key: str) -> None:
        """Validate multiple choice question selections.

        Args:
            form_data: Form data dictionary
            question: Question dict to validate
            field_key: Form field key for this question
        """
        question_uuid = question["uuid"]
        for sel in form_data[field_key]:
            # Skip empty selections
            if not sel:
                continue

            # Check if selected option is unavailable
            if sel in self.unavail.get(question_uuid, {}):
                self.add_error(field_key, _("Option no longer available"))

    def _validate_single_choice(self, form_data: dict, question: dict, field_key: str) -> None:
        """Validate single choice question selection."""
        # Skip empty selections
        if not form_data[field_key]:
            return

        question_uuid = question["uuid"]
        # Check if selected option is unavailable
        if form_data[field_key] in self.unavail.get(question_uuid, {}):
            self.add_error(field_key, _("Option no longer available"))

    def clean(self) -> dict:
        """Validate form data and check registration constraints.

        Validates that selected options in multiple choice and single choice
        questions are still available and not in the unavailable list.

        Returns:
            dict: The cleaned form data dictionary containing validated field values.

        Raises:
            ValidationError: If any selected option is no longer available or
                           validation rules are violated.

        """
        form_data = super().clean()

        # Skip validation if no questions are defined on the form
        if hasattr(self, "questions"):
            # Iterate through all questions to validate selected options
            for question in self.questions:
                key = get_question_key(question)

                # Skip if this question's data is not in the form submission
                if key not in form_data:
                    continue

                # Handle multiple choice questions
                if question["typ"] == BaseQuestionType.MULTIPLE:
                    self._validate_multiple_choice(form_data, question, key)

                # Handle single choice questions
                elif question["typ"] == BaseQuestionType.SINGLE:
                    self._validate_single_choice(form_data, question, key)

        return form_data

    def clean_ticket(self) -> RegistrationTicket:
        """Get ticket and validate it belongs to the current run's event."""
        ticket_value = self.cleaned_data.get("ticket")
        try:
            return RegistrationTicket.objects.get(uuid=ticket_value, event_id=self.params["run"].event_id)
        except ObjectDoesNotExist as err:
            msg = _("Invalid ticket selection")
            raise ValidationError(msg) from err

    def get_remaining_spots(self, option: dict, counts: dict) -> int:
        """Return the spots left for a limited option."""
        return get_remaining_option_spots(option["id"], option.get("max_available", 0), counts)

    def init_orga_fields(self, registration_section: str | None = None) -> list[str]:
        """Initialize form fields for organizer view with registration questions.

        This method processes registration questions for an event and creates
        corresponding form fields that organizers can use to manage registrations.
        It filters questions based on availability and permissions.

        Args:
            registration_section: Optional registration section name to override the
                        question's default section assignment.

        Returns:
            List of initialized field keys that were successfully created.

        """
        # Get the event id from the current run context
        event_id = self.params["run"].event_id
        self._init_registration_question(self.instance, event_id)

        # Initialize container for field keys that will be created
        field_keys = []

        # Process each registration question for field creation
        for question in self.questions:
            # Skip questions that don't meet visibility/permission criteria
            if skip_registration_question(
                question, self.instance, self.params["features"], self.params, is_organizer=True
            ):
                continue

            # Create form field for this question (organizer context)
            field_key = self._init_field(question, registration_counts=None, is_organizer=True)
            if not field_key:
                continue

            # Add the field key to our collection
            field_keys.append(field_key)

            # Determine section name for field grouping
            section_name = registration_section
            if question.get("section_name"):
                section_name = question["section_name"]

            # Assign field to section if section name is available
            if section_name:
                self.sections["id_" + field_key] = section_name

        return field_keys

    def check_editable(self, registration_question: dict) -> bool:  # noqa: ARG002
        """Always allow editing."""
        return True

    def _init_field(
        self,
        question: dict,
        registration_counts: dict[str, Any] | None = None,
        *,
        is_organizer: bool = True,
    ) -> str | None:
        """Initialize form field for a writing question.

        Creates and configures a form field based on the writing question type and settings.
        Handles different question statuses, validation requirements, and organizer vs user contexts.

        Args:
            question: Question dict to create field for
            registration_counts: Registration count data for field initialization, defaults to None
            is_organizer: Whether this is an organizer form, defaults to True

        Returns:
            Form field key string if field was created, None if question was skipped
            (computed questions or non-editable questions for users)

        """
        # Skip computed questions entirely - they don't need form fields
        if question["typ"] == WritingQuestionType.COMPUTED:
            return None

        # Generate unique field key based on question UUID
        field_key = get_question_key(question)

        # Set default field states for organizer context
        is_field_active = True
        is_required = False

        # Apply user-specific field logic when not in organizer mode
        if not is_organizer:
            field_state = self._user_field_state(question)
            if field_state is None:
                return None
            is_field_active, is_required = field_state

        # Initialize field type and apply type-specific configuration
        field_key = self.init_type(
            field_key,
            question,
            registration_counts,
            is_organizer=is_organizer,
            is_required=is_required,
            is_field_active=is_field_active,
        )
        if not field_key:
            return field_key

        # Apply user-specific field state (disabled/enabled)
        if not is_organizer:
            self._apply_field_state(field_key, is_field_active=is_field_active)
            # An active read only question is a ticket still to be chosen, final as the locked ones
            if is_field_active and question["status"] in (QuestionStatus.DISABLED, QuestionStatus.LOCKED):
                self._mark_final_choice(field_key)

        # Configure max length validation for applicable question types, if the field can be changed
        max_length = question.get("max_length") or 0
        min_length = (question.get("min_length") or 0) if question["typ"] in get_min_length_types() else 0
        if is_field_active and (max_length or min_length) and question["typ"] in get_writing_max_length():
            self.max_lengths[f"id_{field_key}"] = (max_length, question["typ"], min_length)

        # Mark mandatory fields with visual indicator and track for validation
        if question["status"] == QuestionStatus.MANDATORY:
            self.fields[field_key].label += " (*)"
            self._has_mandatory = True
            self.mandatory.append("id_" + field_key)

        # Set basic type flag for template rendering logic
        question["basic_typ"] = question["typ"] in BaseQuestionType.get_basic_types()

        return field_key

    def _user_field_state(self, question: dict) -> tuple[bool, bool] | None:
        """Return (is_field_active, is_required) for a user form, or None when the question is skipped."""
        # Check if question is editable for current user context
        if not self.check_editable(question):
            return None

        # Hide questions marked as hidden from users
        if question["status"] == QuestionStatus.HIDDEN:
            return None

        # Show disabled questions read only, but skip them on creation as there is nothing to show
        if question["status"] == QuestionStatus.DISABLED:
            # The ticket is always needed: it can be chosen while the registration has none
            if question["typ"] == RegistrationQuestionType.TICKET and not self._has_saved_value(question):
                return True, True
            return (False, False) if self._is_edit else None

        # Locked questions can be filled while they have no value (the ticket always being required)
        if question["status"] == QuestionStatus.LOCKED:
            is_field_active = not self._has_saved_value(question)
            return is_field_active, is_field_active and question["typ"] == RegistrationQuestionType.TICKET

        return True, question["status"] == QuestionStatus.MANDATORY

    def _has_saved_value(self, question: dict) -> bool:
        """Return whether the question has a value saved on the instance, ignoring the prefilled ones."""
        if not self._is_edit:
            return False

        # Look only where the current type stores its value: others may be left from a previous type
        if question["typ"] == BaseQuestionType.SINGLE:
            return question["id"] in self.singles
        if question["typ"] == BaseQuestionType.MULTIPLE:
            return question["id"] in self.multiples
        if question["id"] in self.answers:
            return self._has_answer_text(question)

        # The initial ticket may come from the link, or be the only one available
        if question["typ"] == RegistrationQuestionType.TICKET:
            return bool(self.instance.ticket_id)

        # Special questions are stored on the instance itself
        value = self.initial.get(self._get_special_field_key(question["typ"]))
        if question["typ"] in (WritingQuestionType.TEASER, WritingQuestionType.SHEET):
            value = has_rich_text(value)
        return bool(value)

    def _has_answer_text(self, question: dict) -> bool:
        """Return whether the question has an answer text that is a value of its current type."""
        answer = self.answers.get(question["id"])
        if not answer or not answer.text:
            return False
        if question["typ"] in (RegistrationQuestionType.RANKING, RegistrationQuestionType.FACTION_PREFERENCE):
            rankable_uuids = {item_uuid for item_uuid, _name in self._get_ranking_items(question)}
            return bool(rankable_uuids & set(answer.text.split(",")))
        if question["typ"] in (BaseQuestionType.QUANTITY, RegistrationQuestionType.LIKERT):
            return answer.text.strip().isdigit()
        if question["typ"] == WritingQuestionType.FILE:
            return is_answer_file(answer.text)
        if self._is_leftover_answer(question):
            return False
        return question["typ"] != BaseQuestionType.EDITOR or has_rich_text(answer.text)

    def _is_leftover_answer(self, question: dict) -> bool:
        """Return whether a text question holds a file or a ranking, saved when it was of another type."""
        answer = self.answers.get(question["id"])
        text_types = (BaseQuestionType.TEXT, BaseQuestionType.PARAGRAPH, BaseQuestionType.EDITOR)
        if not answer or question["typ"] not in text_types:
            return False
        return is_answer_file(answer.text) or is_option_ranking(answer.text, question)

    def _mark_final_choice(self, field_key: str) -> None:
        """Warn that the value of the field cannot be changed once saved."""
        self.has_final_choices = True
        hint = _("Final choice, it cannot be changed once saved")
        help_text = self.fields[field_key].help_text
        self.fields[field_key].help_text = f'<span class="choice-hint">{hint}</span>' + (
            f" - {help_text}" if help_text else ""
        )

    def _apply_field_state(self, field_key: str, *, is_field_active: bool) -> None:
        """Mark the field as disabled and add a read only hint to its help text when not editable.

        A read only field keeps its stored value, so it is not validated against the current limits.
        """
        self.fields[field_key].disabled = not is_field_active
        if is_field_active:
            return

        if isinstance(self.fields[field_key], forms.FileField):
            self._replace_read_only_file(field_key)

        self.fields[field_key].validators = []

        hint = _("Read only")
        help_text = self.fields[field_key].help_text
        self.fields[field_key].help_text = f'<span class="choice-hint">{hint}</span>' + (
            f" - {help_text}" if help_text else ""
        )

    def _replace_read_only_file(self, field_key: str) -> None:
        """Replace a file field of the model with a text field holding the stored path.

        A disabled file field would read the stored file from the storage on every save.
        """
        field = self.fields[field_key]
        help_text = field.help_text
        stored_file = self.initial.get(field_key)
        if stored_file:
            link = format_html(
                '<a href="{}" target="_blank">{}</a>', stored_file.url, display_filename(stored_file.name)
            )
            help_text = f"{help_text} {link}" if help_text else str(link)

        self.fields[field_key] = forms.CharField(
            required=False, widget=ReadOnlyWidget(), label=field.label, help_text=help_text
        )
        self.fields[field_key].disabled = True
        self.fields[field_key].key = field_key

    def init_type(
        self,
        field_key: str,
        question: dict,
        registration_counts: dict,
        *,
        is_organizer: bool,
        is_required: bool,
        is_field_active: bool = True,
    ) -> str:
        """Initialize form field based on question type.

        Creates and configures the appropriate form field type based on the question's
        type attribute. Handles multiple choice, single choice, text input, paragraph,
        editor, and special question types.

        Args:
            field_key: Field key identifier used to reference the form field
            is_organizer: Organization context flag indicating organizational scope
            question: Question dict containing type and configuration information
            registration_counts: Dictionary containing registration count data for choices
            is_required: Whether the field should be marked as required
            is_field_active: Whether the field can be changed by the user

        Returns:
            The field key identifier, potentially modified for special question types

        Note:
            For special question types, the key may be replaced with a new identifier
            generated by the init_special method.

        """
        # Handle multiple choice questions (checkboxes, multi-select)
        if question["typ"] == BaseQuestionType.MULTIPLE:
            self.init_multiple(
                field_key,
                question,
                registration_counts,
                is_organizer=is_organizer,
                is_required=is_required,
                is_field_active=is_field_active,
            )

        # Handle single choice questions (radio buttons, dropdowns)
        elif question["typ"] == BaseQuestionType.SINGLE:
            self.init_single(
                field_key,
                question,
                registration_counts,
                is_organizer=is_organizer,
                is_required=is_required,
                is_field_active=is_field_active,
            )

        # Handle ranking drag-reorder fields (options, or factions for faction preference)
        elif question["typ"] in (RegistrationQuestionType.RANKING, RegistrationQuestionType.FACTION_PREFERENCE):
            self.init_ranking(field_key, question, is_required=is_required, is_field_active=is_field_active)

        # Handle the field types built from the question alone (text, editor, file, quantity, Likert scale)
        elif simple_init := self._get_simple_field_init(question["typ"]):
            simple_init(field_key, question, is_required=is_required, is_field_active=is_field_active)

        # Handle special question types (custom implementations)
        else:
            field_key = self.init_special(question, is_required=is_required)

        # Assign the key attribute to the created field for reference
        if field_key:
            self.fields[field_key].key = field_key

        return field_key

    def _get_simple_field_init(self, question_type: str) -> Callable | None:
        """Return the method initializing a field of the given type from the question alone, if any."""
        return {
            BaseQuestionType.TEXT: self.init_text,
            WritingQuestionType.CONCEPT: self.init_text,
            BaseQuestionType.PARAGRAPH: self.init_paragraph,
            BaseQuestionType.EDITOR: self.init_editor,
            WritingQuestionType.FILE: self.init_file,
            BaseQuestionType.QUANTITY: self.init_quantity,
            RegistrationQuestionType.LIKERT: self.init_likert,
        }.get(question_type)

    @staticmethod
    def _get_special_field_key(question_type: str) -> str:
        """Return the form field of a special question type: the mapped one if any, else the type itself."""
        return {
            "faction": "factions_list",
            "additional_tickets": "additionals",
            "pay_what_you_want": "pay_what",
            "reg_quotas": "quotas",
            "reg_surcharges": "surcharge",
        }.get(question_type, question_type)

    def init_special(self, question: dict, *, is_required: bool) -> str | None:
        """Initialize special form field configurations.

        Configures special form fields based on the question type, mapping certain
        question types to their corresponding field names and applying question
        properties like label, help text, and validation rules.

        Args:
            question: Question dict containing type, name, description, and
                     validation configuration data
            is_required: Whether the field should be marked as required

        Returns:
            The field key if successfully initialized, None if the field
            doesn't exist in the form

        """
        field_key = self._get_special_field_key(question["typ"])

        # Early return if field doesn't exist in form
        if field_key not in self.fields:
            return None

        # Configure basic field properties from question data
        self.fields[field_key].label = question["name"]
        self.fields[field_key].help_text = question["description"]
        self.reorder_field(field_key)
        self.fields[field_key].required = is_required

        # Apply length validation for text-based fields
        if field_key in ["name", "teaser", "text"]:
            self.fields[field_key].validators = text_length_validators(question)

        return field_key

    def init_editor(self, field_key: str, question: dict, *, is_required: bool, is_field_active: bool = True) -> None:
        """Initialize a TinyMCE editor field for a form question.

        Args:
            field_key: The field key/name to use in the form
            question: Question dict containing field configuration
            is_required: Whether the field is required
            is_field_active: Whether the field should be editable (if False, shows as read-only HTML)

        """
        # Set up validators based on question configuration
        length_validators = text_length_validators(question)

        # Choose widget based on whether field is active
        widget = WritingTinyMCE() if is_field_active else ReadOnlyWidget()

        # Create the CharField with widget
        self.fields[field_key] = forms.CharField(
            required=is_required,
            widget=widget,
            label=question["name"],
            help_text=question["description"],
            validators=length_validators,
        )

        # Set initial value if answer exists
        if question["id"] in self.answers and not self._is_leftover_answer(question):
            self.initial[field_key] = self.answers[question["id"]].text

        # Add field to show_link list for frontend handling only if active
        if is_field_active:
            self.show_link.append(f"id_{field_key}")

    def init_file(self, field_key: str, question: dict, *, is_required: bool, is_field_active: bool = True) -> None:
        """Initialize a file upload field for a form question.

        The uploaded file is stored on the default storage and its path kept in the
        answer's text field.

        Args:
            field_key: The field key/name to use in the form
            question: Question dict containing field configuration
            is_required: Whether the field is required
            is_field_active: Whether the field should be editable (if False, shows as read-only)

        """
        help_text = question["description"]
        # Ignore a text left from a previous type of the question
        path = self.answers[question["id"]].text if question["id"] in self.answers else None
        has_file = is_answer_file(path)
        if has_file:
            help_text = format_html(
                '{} <a href="{}" target="_blank">{}</a>',
                help_text,
                default_storage.url(path),
                display_filename(path),
            )

        if is_field_active:
            self.fields[field_key] = forms.FileField(
                required=is_required,
                widget=forms.ClearableFileInput(),
                label=question["name"],
                help_text=help_text,
                validators=[upload_file_validator()],
            )
        else:
            # A disabled file field would reject the stored path as value
            self.fields[field_key] = forms.CharField(
                required=False, widget=ReadOnlyWidget(), label=question["name"], help_text=help_text
            )

        # Fall back to the stored path when no new file is submitted
        if has_file:
            self.initial[field_key] = path

    def init_paragraph(
        self, field_key: str, question_config: dict, *, is_required: bool, is_field_active: bool = True
    ) -> None:
        """Initialize a paragraph text field for the form.

        Args:
            field_key: Form field key
            question_config: Question dict with configuration
            is_required: Whether field is required
            is_field_active: Whether the field should be editable (if False, shows as read-only HTML)

        """
        # Configure validators based on question settings
        length_validators = text_length_validators(question_config)

        # Choose widget based on whether field is active
        widget = forms.Textarea(attrs={"rows": 4}) if is_field_active else ReadOnlyWidget()

        # Create textarea field with question properties
        self.fields[field_key] = forms.CharField(
            required=is_required,
            widget=widget,
            label=question_config["name"],
            help_text=question_config["description"],
            validators=length_validators,
        )

        # Set initial value if answer exists
        if question_config["id"] in self.answers and not self._is_leftover_answer(question_config):
            self.initial[field_key] = self.answers[question_config["id"]].text

    def init_text(
        self, field_key: str, form_question: dict, *, is_required: bool, is_field_active: bool = True
    ) -> None:
        """Initialize a text field with validators and initial values.

        Args:
            field_key: The field key/name to use in the form
            form_question: Question dict containing field configuration
            is_required: Whether the field is required
            is_field_active: Whether the field should be editable (if False, shows as read-only text)
        """
        # Create validators based on max_length constraint
        field_validators = text_length_validators(form_question)

        # Choose widget based on whether field is active
        widget = forms.TextInput() if is_field_active else ReadOnlyWidget()

        # Create the form field with proper configuration
        self.fields[field_key] = forms.CharField(
            required=is_required,
            widget=widget,
            label=form_question["name"],
            help_text=form_question["description"],
            validators=field_validators,
        )

        # Set initial value if answer exists
        if form_question["id"] in self.answers and not self._is_leftover_answer(form_question):
            self.initial[field_key] = self.answers[form_question["id"]].text

    def _get_ranking_items(self, question: dict) -> list[tuple[str, str]]:
        """Return the (uuid, name) items to rank: the event visible factions for faction preference, else the options."""
        if question["typ"] == RegistrationQuestionType.FACTION_PREFERENCE:
            event = self.params["run"].event
            visible_factions = (
                get_event_elements(event.id, Faction, context=self.params).filter(hide=False).order_by("order")
            )
            return [(str(faction.uuid), faction.name) for faction in visible_factions]
        return [(str(option["uuid"]), option["name"]) for option in question["options"]]

    @staticmethod
    def _get_max_rank(question: dict) -> int:
        """Return how many items have to be ranked (0 means all); faction preference always ranks all."""
        if question["typ"] == RegistrationQuestionType.FACTION_PREFERENCE:
            return 0
        return question.get("max_length") or 0

    def init_ranking(
        self, field_key: str, form_question: dict, *, is_required: bool, is_field_active: bool = True
    ) -> None:
        """Initialize a drag-reorder ranking field.

        The submitted value is a comma-separated ordered list of the ranked uuids, stored
        in ``RegistrationAnswer.text`` like a plain text answer. The default order of a locked question
        is not submitted until confirmed, as saving it would make it final. A read only ranking shows
        only the saved order.
        """
        names_by_uuid = dict(self._get_ranking_items(form_question))
        # A read only order is shown whole, even if the number of items to rank has been reduced
        max_rank = self._get_max_rank(form_question) if is_field_active else 0

        # Start from the previously saved order, dropping items no longer available
        ordered_uuids: list[str] = []
        if form_question["id"] in self.answers:
            saved_order = self.answers[form_question["id"]].text.split(",")
            ordered_uuids = [item_uuid for item_uuid in saved_order if item_uuid in names_by_uuid]

        # Append any item not yet ranked (new items, or first-time fill-in)
        if is_field_active:
            ordered_uuids.extend(item_uuid for item_uuid in names_by_uuid if item_uuid not in ordered_uuids)

        needs_confirm = is_field_active and self._is_unanswered_locked(form_question)

        self.fields[field_key] = forms.CharField(
            required=is_required,
            widget=RankingWidget(
                items=[(item_uuid, names_by_uuid[item_uuid]) for item_uuid in ordered_uuids],
                max_rank=max_rank,
                needs_confirm=needs_confirm,
            ),
            label=form_question["name"],
            help_text=form_question["description"],
        )

        ranked_uuids = ordered_uuids[:max_rank] if max_rank else ordered_uuids
        self.initial[field_key] = "" if needs_confirm else ",".join(ranked_uuids)

    def _is_unanswered_locked(self, question: dict) -> bool:
        """Return whether the question gets locked once answered, and has no answer text yet."""
        return question["status"] == QuestionStatus.LOCKED and not self._has_answer_text(question)

    def init_quantity(self, field_key: str, question: dict, *, is_required: bool, is_field_active: bool = True) -> None:
        """Initialize a quantity field: a whole number from 0 to max_length (0 = no limit), stored as text answer.

        A registration question with a unit price shows the price per unit, and exposes it to the fee summary.
        """
        max_quantity = question.get("max_length") or None
        attrs = {"min": 0, "class": "quantity-input"}
        if max_quantity:
            attrs["max"] = max_quantity

        unit_price = Decimal(question.get("price") or 0)
        help_text = question["description"]
        if is_unit_price_allowed(unit_price, max_quantity):
            attrs["data-unit-price"] = str(unit_price)
            currency_symbol = self.params.get("currency_symbol")
            if not currency_symbol and self.params.get("run"):
                currency_symbol = get_run_basic_cache(self.params["run"].id)["currency_symbol"]
            price_text = _("%(price)s%(currency)s per unit") % {
                "price": decimal_to_str(unit_price),
                "currency": currency_symbol or "",
            }
            help_text = f"{help_text} ({price_text})" if help_text else price_text

        if not is_field_active:
            attrs["readonly"] = "readonly"

        min_quantity = question.get("min_length") or 0
        if min_quantity:
            min_text = _("minimum %(number)d") % {"number": min_quantity}
            help_text = f"{help_text} ({min_text})" if help_text else min_text

        self.fields[field_key] = forms.IntegerField(
            required=is_required,
            min_value=0,
            max_value=max_quantity,
            widget=forms.NumberInput(attrs=attrs),
            label=question["name"],
            help_text=help_text,
            validators=[min_quantity_validator(min_quantity)] if min_quantity else [],
        )

        # An invalid text is shown as 0 only if read only: in a field to fill it would store an answer never given
        if question["id"] in self.answers:
            answer_text = self.answers[question["id"]].text
            if answer_text and answer_text.strip() and (not is_field_active or self._has_answer_text(question)):
                self.initial[field_key] = parse_quantity(answer_text)

    def init_likert(self, field_key: str, question: dict, *, is_required: bool, is_field_active: bool = True) -> None:
        """Initialize a Likert scale field, rendered as radio choices from 1 to max_length.

        The submitted value is the selected integer, stored as text answer.
        """
        scale_max = question.get("max_length") or DEFAULT_LIKERT_MAX
        choices = [(str(value), str(value)) for value in range(1, scale_max + 1)]

        widget = (
            forms.RadioSelect(attrs={"class": "my-radio-class likert-radio"})
            if is_field_active
            else ReadOnlyChoiceWidget()
        )

        self.fields[field_key] = forms.ChoiceField(
            required=is_required,
            choices=choices,
            widget=widget,
            label=question["name"],
            help_text=question["description"],
        )

        if question["id"] in self.answers:
            stored_value = self.answers[question["id"]].text
            self.initial[field_key] = stored_value
            # A read only value is kept even when the scale has been reduced below it
            if not is_field_active and stored_value and (stored_value, stored_value) not in choices:
                self.fields[field_key].choices = [*choices, (stored_value, stored_value)]

    def _add_saved_choices(self, choices: list[tuple], question: dict, saved_choices: Iterable) -> list[tuple]:
        """Return the choices with the saved options no longer offered added, to show them in a read only field."""
        offered = {str(value) for value, _label in choices}
        options = {str(option["uuid"]): option for option in question.get("options") or []}
        missing = []
        for saved_choice in saved_choices:
            if not saved_choice.option:
                continue
            option_uuid = str(saved_choice.option.uuid)
            if option_uuid in offered:
                continue
            option = options.get(option_uuid)
            label = self.get_option_form_text(option) if option else saved_choice.option.name
            missing.append((option_uuid, label))
        return [*choices, *missing]

    def init_single(
        self,
        field_key: str,
        question: dict,
        registration_counts: dict,
        *,
        is_organizer: bool,
        is_required: bool,
        is_field_active: bool = True,
    ) -> None:
        """Initialize single choice form field.

        Args:
            field_key: Form field key for the choice field
            is_organizer: Whether this is an organizational form context
            question: Question dict containing choices configuration and metadata
            registration_counts: Registration counts dictionary for quota tracking
            is_required: Whether the field is required for form validation
            is_field_active: Whether the field can be changed (if False, shows the selection read-only)

        Side Effects:
            - Creates and adds a single choice field to self.fields
            - Sets initial value in self.initial if a previous selection exists

        """
        if is_organizer:
            # Get choice options for organizational context
            (available_choices, help_text, descriptions, metadata) = self.get_choice_options(question)

            # Add default "Not selected" option if no previous selection exists and not using inline widgets
            if question["id"] not in self.singles and not self._use_inline_widgets_v20:
                available_choices.insert(0, (0, "--- " + _("Not selected")))
        else:
            # Prepare list of previously chosen options for user context
            previously_chosen_options = []
            if question["id"] in self.singles:
                previously_chosen_options.append(self.singles[question["id"]])

            # Get choice options with quota tracking for user registration
            (available_choices, help_text, descriptions, metadata) = self.get_choice_options(
                question,
                previously_chosen_options,
                registration_counts,
            )

            if not is_field_active:
                available_choices = self._add_saved_choices(available_choices, question, previously_chosen_options)
            elif question["status"] == QuestionStatus.LOCKED and not self._use_inline_widgets_v20:
                # Without an empty entry the browser preselects the first option, and saving makes it final
                available_choices.insert(0, ("", "--- " + _("Not selected")))

        # Create the choice field with determined options and configuration
        field_kwargs: dict = {
            "required": is_required,
            "choices": available_choices,
            "label": question["name"],
            "help_text": help_text,
        }
        if not is_field_active:
            field_kwargs["widget"] = ReadOnlyChoiceWidget(prices=self._option_prices(question))
        elif self._use_inline_widgets_v20:
            hint = _("Choose one option")
            field_kwargs["help_text"] = f'<span class="choice-hint">{hint}</span>' + (
                f" - {help_text}" if help_text else ""
            )
            field_kwargs["widget"] = DescriptionRadioSelect(
                attrs={"class": "my-radio-class"},
                descriptions=descriptions,
                metadata=metadata,
                collapse_unselected=self._collapse_unselected,
                collapse_min=self._collapse_min,
            )
        self.fields[field_key] = forms.ChoiceField(**field_kwargs)

        # Set initial value from previous selection if it exists and is still valid
        if question["id"] in self.singles and self.singles[question["id"]].option:
            option_uuid_str = str(self.singles[question["id"]].option.uuid)
            # Only set initial value if the option is still available in the current context
            if any(choice[0] == option_uuid_str for choice in available_choices):
                self.initial[field_key] = option_uuid_str
        else:
            self._init_single_default(field_key, question, available_choices, is_field_active=is_field_active)

    def init_multiple(
        self,
        field_key: str,
        question: dict,
        registration_counts: dict,
        *,
        is_organizer: bool,
        is_required: bool,
        is_field_active: bool = True,
    ) -> None:
        """Set up multiple choice form field handling.

        Creates a multiple choice field with checkboxes for form questions that allow
        multiple selections. Handles both organizational and regular forms with
        different choice option processing.

        Args:
            field_key: Form field identifier used as the field name
            question: Question dict containing choices configuration and metadata
            registration_counts: Dictionary mapping registration types to their current counts
                       for quota tracking purposes
            is_organizer: True if this is an organizational form, False for regular forms
            is_required: True if the field must be filled, False if optional
            is_field_active: Whether the field can be changed (if False, shows the selection read-only)

        Side Effects:
            - Creates a MultipleChoiceField in self.fields[field_key]
            - Sets initial values in self.initial[field_key] if previous selections exist
            - Applies max_selections_validator if question has max_length limit

        """
        # Process choice options differently for organizational vs regular forms
        if is_organizer:
            (available_choices, help_text, descriptions, metadata) = self.get_choice_options(question)
        else:
            previously_selected_choices = []
            # Retrieve previously selected choices if they exist
            if question["id"] in self.multiples:
                previously_selected_choices = self.multiples[question["id"]]
            (available_choices, help_text, descriptions, metadata) = self.get_choice_options(
                question,
                previously_selected_choices,
                registration_counts,
            )
            if not is_field_active:
                available_choices = self._add_saved_choices(available_choices, question, previously_selected_choices)

        # Add validator for maximum selection limit if specified
        field_validators = [max_selections_validator(question["max_length"])] if question.get("max_length") else []
        if question.get("min_length"):
            field_validators.append(min_selections_validator(question["min_length"]))

        # Create the multiple choice field with checkbox widget
        if not is_field_active:
            widget = ReadOnlyChoiceWidget(prices=self._option_prices(question))
        elif self._use_inline_widgets_v20:
            widget = DescriptionCheckboxSelectMultiple(
                attrs={"class": "my-checkbox-class"},
                descriptions=descriptions,
                metadata=metadata,
                collapse_unselected=self._collapse_unselected,
                collapse_min=self._collapse_min,
            )
            hint = _("Select one or more options")
            help_text = f'<span class="choice-hint">{hint}</span>' + (f" - {help_text}" if help_text else "")
        else:
            widget = forms.CheckboxSelectMultiple(attrs={"class": "my-checkbox-class"})
        self.fields[field_key] = forms.MultipleChoiceField(
            required=is_required,
            choices=available_choices,
            widget=widget,
            label=question["name"],
            help_text=help_text,
            validators=field_validators,
        )

        # Set initial values from previously selected options that are still available
        if question["id"] in self.multiples:
            available_choice_uuids = {choice[0] for choice in available_choices}
            initial_option_uuids = [
                str(selected_choice.option.uuid)
                for selected_choice in self.multiples[question["id"]]
                if selected_choice.option and str(selected_choice.option.uuid) in available_choice_uuids
            ]
            self.initial[field_key] = initial_option_uuids
        elif self._registration_defaults_allowed(question, is_field_active=is_field_active):
            self.initial[field_key] = self._available_registration_defaults(question, available_choices)

    def _registration_defaults_allowed(self, question: dict, *, is_field_active: bool) -> bool:
        return (
            self.option_class is RegistrationOption
            and question.get("applicable") == RegistrationQuestionApplicable.REGISTRATION
            and not self.instance.pk
            and not self.is_bound
            and is_field_active
        )

    def _init_single_default(
        self, field_key: str, question: dict, choices: list[tuple], *, is_field_active: bool
    ) -> None:
        if self._registration_defaults_allowed(question, is_field_active=is_field_active):
            defaults = self._available_registration_defaults(question, choices)
            if defaults:
                self.initial[field_key] = defaults[0]

    def _available_registration_defaults(self, question: dict, choices: list[tuple]) -> list[str]:
        available = {str(value) for value, _label in choices}
        unavailable = self.unavail.get(question["uuid"], self.unavail.get(str(question["uuid"]), []))
        return [
            str(option["uuid"])
            for option in question.get("options", [])
            if option.get("default") and str(option["uuid"]) in available and str(option["uuid"]) not in unavailable
        ]

    def reorder_field(self, field_name: str) -> None:
        """Move field to end of fields dictionary."""
        # Remove field from current position and re-add at the end
        field = self.fields.pop(field_name)
        self.fields[field_name] = field

    def save_registration_questions(self, instance: Any, *, is_organizer: Any = True) -> None:
        """Save registration question answers to database, leaving untouched the read only ones.

        Args:
            instance: Registration instance to save answers for
            is_organizer (bool): Whether to save organizational questions

        """
        for question in self.questions:
            if skip_registration_question(
                question, instance, self.params["features"], self.params, is_organizer=is_organizer
            ):
                continue

            key = get_question_key(question)
            field = self.fields.get(key)
            # A read only field may not hold the whole stored answer (e.g. options no longer offered)
            if key not in self.cleaned_data or (field and field.disabled):
                continue
            oid = self.cleaned_data[key]

            if question["typ"] == BaseQuestionType.MULTIPLE:
                self.save_registration_multiple(instance, oid, question)
            elif question["typ"] == BaseQuestionType.SINGLE:
                self.save_registration_single(instance, oid, question)
            elif question["typ"] in [
                BaseQuestionType.TEXT,
                BaseQuestionType.PARAGRAPH,
                BaseQuestionType.EDITOR,
                WritingQuestionType.CONCEPT,
                RegistrationQuestionType.LIKERT,
            ]:
                self.save_registration_text(instance, oid, question)
            elif question["typ"] == BaseQuestionType.QUANTITY:
                self.save_registration_text(instance, None if oid is None else str(oid), question)
            elif question["typ"] == WritingQuestionType.FILE:
                self.save_registration_file(instance, oid, question)
            elif question["typ"] in (RegistrationQuestionType.RANKING, RegistrationQuestionType.FACTION_PREFERENCE):
                self.save_registration_ranking(instance, oid, question)

    def save_registration_ranking(self, instance: Any, value: str | None, question: dict) -> None:
        """Sanitize and save the submitted ranking.

        Strips out any uuid that isn't a currently rankable item, so a tampered hidden-field
        value can't smuggle in arbitrary data. A ranking of a locked question without any
        rankable item has not been confirmed, so it is not saved.
        """
        valid_uuids = [item[0] for item in self._get_ranking_items(question)]
        if self._is_unanswered_locked(question) and not set(valid_uuids) & set((value or "").split(",")):
            return
        ranking = sanitize_ranking(value, valid_uuids, max_rank=self._get_max_rank(question))
        self.save_registration_text(instance, ranking, question)

    def save_registration_text(
        self,
        instance: Any,
        value: str | None,
        question: dict,
    ) -> None:
        """Save or update a text answer for a registration question.

        Args:
            instance: The registration/application instance to attach the answer to.
            value: The new text value to save, or None to delete the answer.
            question: The question dict being answered.

        Notes:
            - Preserves disabled field values in organizer forms.
            - Only creates new answers when content is provided.

        """
        question_id = question["id"]
        # Check if an answer already exists for this question
        if question_id in self.answers:
            if not value:
                # The field does not show an answer of a previous type: leaving it empty does not delete it
                if self._is_leftover_answer(question):
                    return
                # For disabled questions in organizer forms, don't delete existing answers
                # unless the organizer explicitly submitted an empty value for an editable field
                orga = getattr(self, "orga", False)
                is_disabled = question.get("status") == "d"

                # Keep existing value for disabled fields in organizer forms
                if orga and is_disabled:
                    pass
                else:
                    self.answers[question_id].delete()
            elif value != self.answers[question_id].text:
                # Update existing answer if the value has changed
                self.answers[question_id].text = value
                self.answers[question_id].save()
        elif value:
            # Only create new answers if there's actually content
            self.answer_class.objects.get_or_create(
                **{"question_id": question_id, self.instance_key: instance.id},
                defaults={"text": value},
            )

    def save_registration_file(self, instance: Any, value: Any, question: dict) -> None:
        """Save or update a file answer for a writing question.

        Args:
            instance: The writing element instance to attach the answer to.
            value: An uploaded file to store, the previous stored path when
                unchanged, or a falsy value when nothing has ever been uploaded.
            question: The question dict being answered.

        """
        # Nothing to do: no new upload and no previous value to keep
        if not value:
            return

        question_id = question["id"]

        # Unchanged: the value is just the previously stored path, echoed back by the field
        if isinstance(value, str):
            return

        # New upload: store the file and keep its path in the answer text
        path = default_storage.save(
            organization_path(upload_storage_name(ANSWER_FILE_FOLDER, value.name), instance), value
        )

        if question_id in self.answers:
            self.answers[question_id].text = path
            self.answers[question_id].save()
        else:
            self.answer_class.objects.get_or_create(
                **{"question_id": question_id, self.instance_key: instance.id},
                defaults={"text": path},
            )

    def save_registration_single(self, instance: Any, option_uuid: str | None, question: dict) -> None:
        """Save or update a single-choice question response.

        Args:
            instance: The parent instance (registration/application)
            option_uuid: The option UUID as string (or None)
            question: The question dict

        """
        # Skip if no option UUID provided
        if not option_uuid:
            return

        question_id = question["id"]

        # Look up option by UUID from serialized options list
        option = None
        for opt in question.get("options", []):
            if str(opt["uuid"]) == str(option_uuid):
                option = opt
                break

        if not option:
            # Option not found or invalid UUID
            return

        # Update existing choice: delete if requested, otherwise update option
        if question_id in self.singles:
            if self.singles[question_id].option_id != option["id"]:
                self.singles[question_id].option_id = option["id"]
                self.singles[question_id].save()
        # Create new choice
        else:
            self.choice_class.objects.get_or_create(
                **{"question_id": question_id, self.instance_key: instance.id, "option_id": option["id"]}
            )

    def save_registration_multiple(
        self,
        instance: Any,
        option_uuids: list[str] | None,
        question: dict,
    ) -> None:
        """Save multiple-choice registration answers by syncing selected options.

        Creates new choices for added options and deletes removed ones.
        """
        question_id = question["id"]

        # Convert option UUIDs to option IDs by looking them up from serialized options
        uuid_to_id = {str(opt["uuid"]): opt["id"] for opt in question.get("options", [])}
        selected_option_ids = {uuid_to_id[uuid_str] for uuid_str in option_uuids or [] if uuid_str in uuid_to_id}

        # If question already has existing choices, sync the differences
        if question_id in self.multiples:
            old = {el.option_id for el in self.multiples[question_id]}

            # Create new choices for added options
            for add in selected_option_ids - old:
                self.choice_class.objects.get_or_create(
                    **{"question_id": question_id, self.instance_key: instance.id, "option_id": add}
                )

            # Delete choices for removed options
            rem = old - selected_option_ids
            self.choice_class.objects.filter(
                **{"question_id": question_id, self.instance_key: instance.id, "option_id__in": rem},
            ).delete()
        else:
            # Create all choices from scratch if none exist
            for pkoid in selected_option_ids:
                self.choice_class.objects.get_or_create(
                    **{"question_id": question_id, self.instance_key: instance.id, "option_id": pkoid}
                )

    def clean_pay_what(self) -> Any:
        """Ensure pay_what has a valid integer value, defaulting to 0 if None or empty."""
        data = self.cleaned_data.get("pay_what")
        # Convert None or empty string to 0 to prevent NULL constraint violations
        return data if data is not None else 0


class AppearanceTheme(TextChoices):
    """Available appearance themes."""

    NEBULA = "nebula", "Nebula"
    AURORA = "aurora", "Aurora"
    ECLIPSE = "eclipse", "Eclipse"
    HALO = "halo", "Halo"


THEME_HELP_TEXT = _(
    "<b>Nebula</b>: mixed dark and light theme (default). "
    "<b>Aurora</b>: full light theme. "
    "<b>Eclipse</b>: full dark theme. "
    "<b>Halo</b>: custom (enables custom CSS, colors, and background)."
    "<b>---</b>: will use default values. "
)


class BaseModelCssForm(BaseModelForm):
    """Form class for handling CSS customization.

    Manages CSS file upload, editing, and processing for styling
    customization with support for backgrounds, fonts, and color themes.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and load existing CSS from storage if instance exists."""
        super().__init__(*args, **kwargs)

        # Skip CSS loading for new instances
        if not self.instance.pk:
            return

        # Load and parse existing CSS file
        path = self.get_css_path(self.instance)
        if skin_css_storage.exists(path):
            try:
                with skin_css_storage.open(path) as css_file:
                    css = css_file.read().decode("utf-8")
                # Extract CSS content before delimiter if present
                if css_delimeter in css:
                    css = css.split(css_delimeter)[0]
                self.initial[self.get_input_css()] = css
            except (OSError, UnicodeDecodeError, PermissionError):
                logger.exception("Failed to load CSS file")
                # Continue without loading CSS - form will work with empty CSS

    def save(self, commit: bool = True) -> Any:  # noqa: FBT001, FBT002, ARG002
        """Save form instance with generated CSS code and custom CSS file."""
        # Generate unique CSS identifier
        self.instance.css_code = generate_id(32)

        # Save instance and write CSS file
        instance = super(BaseModelForm, self).save()
        self.save_css(instance)

        return instance

    def save_css(self, instance: Event | Association) -> None:
        """Save CSS content to file with automatic styling additions.

        Generates and saves CSS content by combining user-defined styles with
        automatic styling based on instance properties (background, font, colors).

        Args:
            instance: Model instance (either Event or Asssociation) containing styling configuration data.
                Expected to have attributes: background, background_red, font,
                slug, pri_rgb, sec_rgb, ter_rgb.

        Returns:
            None: Saves CSS file to storage, no return value.

        """
        # Get file path and base CSS content from form data
        path = self.get_css_path(instance)
        css = self.cleaned_data[self.get_input_css()]
        css += css_delimeter

        # Add background image styling if instance has background
        if instance.background:
            css += f"""body {{
                background-image: url('{instance.background_red.url}');
           }}"""

        # Add custom font face and header styling if font is specified
        if instance.font:
            css += f"""@font-face {{
                font-family: '{instance.slug}';
                src: url('{instance.font.url}');
                font-display: swap;
           }}"""
            css += f"""h1, h2 {{
                font-family: {instance.slug};
           }}"""

        # Add CSS custom properties for color themes
        if instance.pri_rgb:
            css += f":root {{--pri-rgb: {hex_to_rgb(instance.pri_rgb)}; }}"
        if instance.sec_rgb:
            css += f":root {{--sec-rgb: {hex_to_rgb(instance.sec_rgb)}; }}"
        if instance.ter_rgb:
            css += f":root {{--ter-rgb: {hex_to_rgb(instance.ter_rgb)}; }}"

        # Save generated CSS content to the local media root
        skin_css_storage.save(path, ContentFile(css.encode("utf-8")))

    @staticmethod
    def get_css_path(association_skin: Association | Event) -> str:  # noqa: ARG004
        """Returns empty string (CSS path logic not implemented)."""
        return ""

    @staticmethod
    def get_input_css() -> str:
        """Return CSS class string for input styling."""
        return ""


class BaseAccForm(BaseForm):
    """Base form class for accounting and payment processing.

    Handles payment method selection and fee configuration
    for association-specific accounting operations.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with payment methods from context.

        Args:
            *args: Variable positional arguments passed to parent class.
            **kwargs: Variable keyword arguments including required 'context' key.

        """
        self.context = kwargs.pop("context")
        super().__init__(*args, **kwargs)

        # Build choices list from available payment methods
        self.methods = self.context["methods"]
        cho = [(s, self.methods[s]["name"]) for s in self.methods]
        self.fields["method"] = forms.ChoiceField(choices=cho)

        # Load payment fees configuration for the association
        self.context["user_fees"] = get_association_config(
            self.context["association_id"],
            "payment_fees_user",
            context=self.context,
        )


def hex_to_rgb(hex_color: Any) -> Any:
    """Template filter to convert hex color to RGB values.

    Args:
        hex_color (str): Hex color string (e.g., '#FF0000')

    Returns:
        str: Comma-separated RGB values (e.g., '255,0,0'), or original value if invalid format

    """
    if not hex_color:
        return ""

    hex_without_hash = str(hex_color).lstrip("#")

    # Validate hex format: exactly 6 hexadecimal characters
    if not re.match(r"^[0-9A-Fa-f]{6}$", hex_without_hash):
        return hex_color  # Return original value if invalid format

    try:
        rgb_values = [str(int(hex_without_hash[i : i + 2], 16)) for i in (0, 2, 4)]
        return ",".join(rgb_values)
    except (ValueError, IndexError):
        return hex_color  # Return original value if conversion fails
