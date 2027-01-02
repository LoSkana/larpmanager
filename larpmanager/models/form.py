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

from typing import TYPE_CHECKING, Any, ClassVar

from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from imagekit.models import ImageSpecField
from pilkit.processors import ResizeToFit

from larpmanager.models.base import BaseModel, OrderMixin, UuidMixin
from larpmanager.models.event import Event
from larpmanager.models.member import Member
from larpmanager.models.registration import (
    Registration,
    RegistrationQuestionApplicable,
    RegistrationSection,
    RegistrationTicket,
)
from larpmanager.models.utils import UploadToPathAndRename
from larpmanager.models.writing import CharacterStatus, Faction

if TYPE_CHECKING:
    from decimal import Decimal


class BaseQuestionType(models.TextChoices):
    """Base question types for forms with static utility methods."""

    SINGLE = "s", _("Single choice")
    MULTIPLE = "m", _("Multiple choice")
    TEXT = "t", _("Single-line text")
    PARAGRAPH = "p", _("Multi-line text")
    EDITOR = "e", _("Advanced text editor")
    QUANTITY = "n", _("Quantity")

    @staticmethod
    def get_answer_types() -> Any:
        """Get question types that use text answers."""
        return {BaseQuestionType.TEXT, BaseQuestionType.PARAGRAPH, BaseQuestionType.EDITOR, BaseQuestionType.QUANTITY}

    @staticmethod
    def get_choice_types() -> Any:
        """Get question types that use choice options."""
        return {BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE}

    @staticmethod
    def get_basic_types() -> Any:
        """Get all basic question types."""
        return BaseQuestionType.get_answer_types() | BaseQuestionType.get_choice_types()

    @classmethod
    def get_mapping(cls) -> Any:
        """Return mapping of question types to string identifiers."""
        return {
            BaseQuestionType.SINGLE: "single-choice",
            BaseQuestionType.MULTIPLE: "multi-choice",
            BaseQuestionType.TEXT: "short-text",
            BaseQuestionType.PARAGRAPH: "long-text",
            BaseQuestionType.EDITOR: "advanced",
            BaseQuestionType.QUANTITY: "quantity",
        }


def parse_quantity(text: str | None) -> int:
    """Return the quantity stored in the answer of a quantity question (0 if empty or invalid)."""
    try:
        return max(int(text), 0)
    except (TypeError, ValueError):
        return 0


def is_unit_price_allowed(price: Decimal | None, max_quantity: int | None) -> bool:
    """Return whether a unit price can be charged: a negative one (discount) needs a maximum quantity."""
    if not price:
        return False
    return price > 0 or bool(max_quantity and max_quantity > 0)


def get_charged_quantity(text: str | None, max_quantity: int | None) -> int:
    """Return the quantity to charge from the answer, capped at the maximum quantity if set."""
    quantity = parse_quantity(text)
    if max_quantity and max_quantity > 0:
        quantity = min(quantity, max_quantity)
    return quantity


def extend_textchoices(name: str, base: models.TextChoices, extra: list[tuple[str, str, str]]) -> Any:
    """Extend Django TextChoices with additional options."""
    members = [(m.name, (m.value, m.label)) for m in base] + [(n, (v, lbl)) for (n, v, lbl) in extra]
    return models.TextChoices(name, members)


WritingQuestionType = extend_textchoices(
    "WritingQuestionType",
    BaseQuestionType,
    [
        ("NAME", "name", _("Name")),
        ("TEASER", "teaser", _("Presentation")),
        ("SHEET", "text", _("Sheet")),
        ("COVER", "cover", _("Cover")),
        ("FACTIONS", "faction", _("Factions")),
        ("TITLE", "title", _("Title")),
        ("CONCEPT", "concept", _("Concept")),
        ("MIRROR", "mirror", _("Mirror")),
        ("FILE", "file", _("File")),
        ("HIDE", "hide", _("Hide")),
        ("LOCKED", "locked", _("Locked")),
        ("PROGRESS", "progress", _("Progress")),
        ("ASSIGNED", "assigned", _("Assignment")),
        ("COMPUTED", "c", _("Computed")),
    ],
)


def get_def_writing_types() -> Any:
    """Get default writing question types."""
    return {WritingQuestionType.NAME, WritingQuestionType.TEASER, WritingQuestionType.SHEET, WritingQuestionType.TITLE}


def get_min_length_types() -> set[str]:
    """Return the question types that accept a minimum (characters, options or quantity)."""
    return {
        BaseQuestionType.TEXT,
        BaseQuestionType.PARAGRAPH,
        BaseQuestionType.EDITOR,
        BaseQuestionType.MULTIPLE,
        BaseQuestionType.QUANTITY,
        WritingQuestionType.NAME,
        WritingQuestionType.TEASER,
        WritingQuestionType.SHEET,
    }


def validate_min_length(question: WritingQuestion | RegistrationQuestion) -> None:
    """Raise a ValidationError if the minimum of the question exceeds its maximum."""
    if question.typ not in get_min_length_types():
        return
    if question.min_length and question.max_length and question.min_length > question.max_length:
        raise ValidationError({"min_length": _("The minimum cannot be greater than the maximum")})


def get_writing_max_length() -> Any:
    """Get maximum length for writing content.

    Returns:
        int: Maximum character length for writing fields

    """
    return {
        WritingQuestionType.NAME,
        WritingQuestionType.SHEET,
        WritingQuestionType.TEASER,
        WritingQuestionType.TEXT,
        WritingQuestionType.CONCEPT,
        WritingQuestionType.PARAGRAPH,
        WritingQuestionType.MULTIPLE,
        WritingQuestionType.EDITOR,
    }


RegistrationQuestionType = extend_textchoices(
    "RegistrationQuestionType",
    BaseQuestionType,
    [
        ("TICKET", "ticket", _("Ticket")),
        ("ADDITIONAL", "additional_tickets", _("Additional")),
        ("PWYW", "pay_what_you_want", _("Pay what you want")),
        ("QUOTA", "reg_quotas", _("Payment Installments")),
        ("SURCHARGE", "reg_surcharges", _("Surcharge")),
        ("FACTION_PREFERENCE", "faction_preference", _("Faction preference")),
        ("LIKERT", "l", _("Likert scale")),
        ("RANKING", "r", _("Ranking")),
    ],
)


class QuestionStatus(models.TextChoices):
    """Status choices for form questions determining requirement level."""

    OPTIONAL = "o", _("Optional")
    MANDATORY = "m", _("Mandatory")
    DISABLED = "d", _("Read only")
    LOCKED = "l", _("Locked once answered")
    HIDDEN = "h", _("Hidden")

    @classmethod
    def get_mapping(cls) -> Any:
        """Return mapping of question status values to string identifiers."""
        return {
            QuestionStatus.OPTIONAL: "optional",
            QuestionStatus.MANDATORY: "mandatory",
            QuestionStatus.DISABLED: "disabled",
            QuestionStatus.LOCKED: "locked",
            QuestionStatus.HIDDEN: "hidden",
        }


class QuestionVisibility(models.TextChoices):
    """Visibility choices for form questions controlling access level."""

    SEARCHABLE = "s", _("Searchable")
    PUBLIC = "c", _("Public")
    PRIVATE = "e", _("Private")
    HIDDEN = "h", _("Hidden")

    @classmethod
    def get_mapping(cls) -> Any:
        """Return mapping of visibility values to string identifiers."""
        return {
            QuestionVisibility.SEARCHABLE: "searchable",
            QuestionVisibility.PUBLIC: "public",
            QuestionVisibility.PRIVATE: "private",
            QuestionVisibility.HIDDEN: "hidden",
        }


class QuestionApplicable(models.TextChoices):
    """Defines which models questions can be applied to."""

    CHARACTER = "c", "character"
    PLOT = "p", "plot"
    FACTION = "f", "faction"
    QUEST = "q", "quest"
    TRAIT = "t", "trait"
    PROLOGUE = "r", "prologue"
    GUILD = "g", "guild"

    @classmethod
    def get_applicable(cls, model_name: str) -> str | None:
        """Get the applicable value for a given model name."""
        # Iterate through choices to find matching model name
        for choice_value, choice_label in cls.choices:
            if model_name.lower() == choice_label.lower():
                return choice_value
        return None

    @staticmethod
    def get_applicable_inverse(question_applicable_type: str) -> type:
        """Get the Django model class for a QuestionApplicable type."""
        # noinspection PyUnresolvedReferences
        # Get the lowercase label from QuestionApplicable enum
        model_name = QuestionApplicable(question_applicable_type).label.lower()
        # Retrieve and return the corresponding Django model
        return apps.get_model("larpmanager", model_name)

    @classmethod
    def get_mapping(cls) -> Any:
        """Return mapping of type values to labels."""
        return dict(cls.choices)


def _get_registration_mapping() -> dict[str, str | None]:
    """Return mapping of registration form types to their gating feature (None = always available).

    A gate prefixed with "config:" refers to an EventConfig boolean rather than a Feature slug.
    """
    return {
        "registration": None,
        "matchmaker": "matchmaker",
        "request": "config:registration_approval_process",
        "debrief": "debrief",
    }


REGISTRATION_TYPE_TO_APPLICABLE = {
    "registration": RegistrationQuestionApplicable.REGISTRATION,
    "matchmaker": RegistrationQuestionApplicable.MATCHMAKER,
    "request": RegistrationQuestionApplicable.REQUEST,
    "debrief": RegistrationQuestionApplicable.DEBRIEF,
}

REGISTRATION_APPLICABLE_TO_TYPE = {value: key for key, value in REGISTRATION_TYPE_TO_APPLICABLE.items()}


class WritingQuestion(UuidMixin, OrderMixin, BaseModel):
    """Form questions for character writing and story elements."""

    typ = models.CharField(
        max_length=10,
        choices=WritingQuestionType.choices,
        default=BaseQuestionType.SINGLE,
        help_text=_("Question type"),
        verbose_name=_("Type"),
    )

    search = models.CharField(max_length=1000, editable=False)

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="form_questions")

    name = models.CharField(max_length=100, verbose_name=_("Name"), help_text=_("Question name (keep it short)"))

    description = models.CharField(
        max_length=1000,
        blank=True,
        default="",
        verbose_name=_("Description"),
        help_text=_("Optional - Extended description (displayed in small gray text)"),
    )

    status = models.CharField(
        max_length=1,
        choices=QuestionStatus.choices,
        default=QuestionStatus.OPTIONAL,
        verbose_name=_("Status"),
    )

    visibility = models.CharField(
        max_length=1,
        choices=QuestionVisibility.choices,
        default=QuestionVisibility.PRIVATE,
        verbose_name=_("Visibility"),
    )

    editable = models.CharField(
        default="c,s,r,a",
        max_length=20,
        null=True,
        blank=True,
        verbose_name=_("Editable"),
        help_text=_(
            "This field can be edited by the participant only when the character is in one of the selected statuses",
        ),
    )

    max_length = models.IntegerField(
        default=0,
        verbose_name=_("Maximum length"),
        help_text=_(
            "For text questions, maximum number of characters; For multiple options, maximum "
            "number of options (0 = no limit)",
        ),
    )

    min_length = models.IntegerField(
        default=0,
        validators=[MinValueValidator(0)],
        verbose_name=_("Minimum length"),
        help_text=_(
            "For text questions, minimum number of characters; For multiple options, minimum "
            "number of options; For quantity questions, minimum quantity (0 = no minimum, checked only when answered)",
        ),
    )

    printable = models.BooleanField(
        default=True,
        verbose_name=_("Printable"),
        help_text=_("Enter whether the field is printed in PDF generations"),
    )

    applicable = models.CharField(
        max_length=1,
        choices=QuestionApplicable.choices,
        default=QuestionApplicable.CHARACTER,
        verbose_name=_("Applicable"),
        help_text=_("Select the types of writing elements that this question applies to"),
    )

    requirements = models.ManyToManyField(
        "WritingOption",
        related_name="gated_questions",
        blank=True,
        verbose_name=_("Prerequisites"),
        help_text=_("Enter other options that must be selected for this question to be shown"),
    )

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.event} - {self.name[:30]}"

    def clean(self) -> None:
        """Validate that the minimum does not exceed the maximum."""
        super().clean()
        validate_min_length(self)

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the question, forcing concept questions to stay hidden from participants."""
        if self.typ == WritingQuestionType.CONCEPT:
            self.visibility = QuestionVisibility.HIDDEN
            self.status = QuestionStatus.HIDDEN
        super().save(*args, **kwargs)

    def show(self) -> dict[str, Any]:
        """Return JSON-serializable dictionary of object attributes."""
        js = {}
        # Update JSON dict with description, name, and order attributes
        for s in ["description", "name", "order"]:
            self.upd_js_attr(js, s)
        return js

    @staticmethod
    def skip(registration: Any, features: Any, params: Any = None, *, is_organizer: Any = False) -> bool:  # noqa: ARG004
        """Default behavior: never skip processing."""
        return False

    def get_editable(self) -> Any:
        """Return list of editable character statuses."""
        return self.editable.split(",") if self.editable else []

    def set_editable(self, editable_list: Any) -> None:
        """Set editable character statuses from list."""
        self.editable = ",".join(editable_list)

    def get_editable_display(self) -> Any:
        """Return comma-separated display of editable character statuses."""
        return ", ".join([str(label) for value, label in CharacterStatus.choices if value in self.get_editable()])

    def as_dict(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """Serialize question to dictionary for caching with nested options."""
        data = super().as_dict(many_to_many=False)

        # Ensure fields with falsy defaults are always included
        data["description"] = self.description
        data["order"] = self.order
        data["max_length"] = self.max_length
        data["min_length"] = self.min_length
        data["printable"] = self.printable

        # Add display values for choice fields (for template rendering)
        data["get_typ_display"] = self.get_typ_display()
        data["get_status_display"] = self.get_status_display()
        data["get_visibility_display"] = self.get_visibility_display()
        data["get_editable_display"] = self.get_editable_display()

        # Add editable as computed field
        data["editable"] = self.get_editable()

        # Add nested options
        data["options"] = [opt.as_dict() for opt in self.options.all()]

        # Add options_list for backward compatibility with templates
        data["options_list"] = data["options"]

        return data

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(
                fields=["event", "applicable", "status"],
                condition=Q(deleted__isnull=True),
                name="wq_evt_app_stat_act",
            ),
            models.Index(fields=["event", "applicable"], condition=Q(deleted__isnull=True), name="wq_evt_app_act"),
        ]


class WritingOption(UuidMixin, OrderMixin, BaseModel):
    """Represents WritingOption model."""

    search = models.CharField(max_length=1000, editable=False)

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="char_options")

    question = models.ForeignKey(WritingQuestion, on_delete=models.CASCADE, related_name="options")

    name = models.CharField(
        max_length=50,
        verbose_name=_("Name"),
        help_text=_("Option name, displayed within the question (keep it short)"),
    )

    description = models.CharField(
        max_length=500,
        blank=True,
        default="",
        verbose_name=_("Description"),
        help_text=_("Optional - Additional information about the option, displayed below the question"),
    )

    max_available = models.IntegerField(
        default=0,
        validators=[MinValueValidator(0)],
        help_text=_(
            "Optional - Maximum number of characters assigned to participants of each run that can select it "
            "(0 = unlimited)"
        ),
    )

    requirements = models.ManyToManyField(
        "self",
        related_name="dependents_inv",
        symmetrical=False,
        blank=True,
        verbose_name=_("Prerequisites"),
        help_text=_("Enter other options that must be selected for this option to be selectable"),
    )

    default = models.BooleanField(
        default=False,
        verbose_name=_("Default"),
        help_text=_(
            "Indicate whether this option is assigned automatically, when the question cannot be "
            "answered by the participant and no option was chosen; if several options are marked, "
            "the first one whose prerequisites are satisfied is assigned",
        ),
    )

    tickets = models.ManyToManyField(
        RegistrationTicket,
        related_name="character_options",
        blank=True,
        help_text=_(
            "If you select one (or more) tickets, the option will only be available to "
            "participants who have selected that ticket",
        ),
    )

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.question} {self.name}"

    def show(self) -> dict[str, Any]:
        """Return JSON representation with available fields and attributes."""
        # Initialize response with max available count
        js = {"max_available": self.max_available}

        # Update with name, description, and order attributes
        for s in ["name", "description", "order"]:
            self.upd_js_attr(js, s)

        return js

    def as_dict(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """Serialize option to dictionary for caching.

        Explicitly includes fields with falsy defaults (description="", order=0, max_available=0).
        """
        data = super().as_dict(many_to_many=False)

        # Ensure fields with falsy defaults are always included
        data["description"] = self.description
        data["order"] = self.order
        data["max_available"] = self.max_available
        data["default"] = self.default

        # Preserve tickets_map annotation if it exists (added by cache queries)
        if hasattr(self, "tickets_map"):
            value = self.tickets_map or []
            data["tickets_map"] = [item for item in value if item is not None]

        return data


class WritingChoice(BaseModel):
    """Choices for WritingChoice."""

    question = models.ForeignKey(WritingQuestion, on_delete=models.CASCADE, related_name="choices")

    option = models.ForeignKey(WritingOption, on_delete=models.CASCADE, related_name="choices")

    element_id = models.IntegerField()

    def __str__(self) -> str:
        """Return string representation."""
        # Return string representation showing element ID, question name, and option name
        # noinspection PyUnresolvedReferences
        return f"{self.element_id} ({self.question.name}) {self.option.name}"

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["element_id", "question"], condition=Q(deleted__isnull=True), name="wch_elem_q_act"),
            models.Index(fields=["element_id"], condition=Q(deleted__isnull=True), name="wch_elem_act"),
        ]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["element_id", "option"],
                condition=Q(deleted__isnull=True),
                name="unique_writing_choice",
            ),
        ]


class WritingAnswer(BaseModel):
    """Represents WritingAnswer model."""

    question = models.ForeignKey(WritingQuestion, on_delete=models.CASCADE, related_name="answers")

    text = models.TextField(max_length=100000)

    element_id = models.IntegerField()

    def __str__(self) -> str:
        """Return string representation with element ID, question name, and text preview."""
        # noinspection PyUnresolvedReferences
        return f"{self.element_id} ({self.question.name}) {self.text[:100]}"

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["element_id", "question"], condition=Q(deleted__isnull=True), name="wan_elem_q_act"),
            models.Index(fields=["element_id"], condition=Q(deleted__isnull=True), name="wan_elem_act"),
        ]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["element_id", "question"],
                condition=Q(deleted__isnull=True),
                name="unique_writing_answer",
            ),
        ]


class RegistrationQuestion(UuidMixin, OrderMixin, BaseModel):
    """Represents RegistrationQuestion model."""

    typ = models.CharField(
        max_length=50,
        choices=RegistrationQuestionType.choices,
        default=BaseQuestionType.SINGLE,
        help_text=_("Question type"),
        verbose_name=_("Type"),
    )

    search = models.CharField(max_length=1000, editable=False)

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="questions")

    name = models.CharField(max_length=100, verbose_name=_("Name"), help_text=_("Question name (keep it short)"))

    description = models.CharField(
        max_length=1000,
        blank=True,
        default="",
        verbose_name=_("Description"),
        help_text=_("Optional - Extended description (displayed in small gray text)"),
    )

    status = models.CharField(
        max_length=1,
        choices=QuestionStatus.choices,
        default=QuestionStatus.OPTIONAL,
        verbose_name=_("Status"),
    )

    max_length = models.IntegerField(
        default=0,
        verbose_name=_("Maximum length"),
        help_text=_(
            "Optional - For text questions, maximum number of characters; For multiple options, maximum "
            "number of options; For Likert scale questions, maximum value of the scale; For ranking "
            "questions, number of options to rank (0 = no limit)",
        ),
    )

    min_length = models.IntegerField(
        default=0,
        validators=[MinValueValidator(0)],
        verbose_name=_("Minimum length"),
        help_text=_(
            "For text questions, minimum number of characters; For multiple options, minimum "
            "number of options; For quantity questions, minimum quantity (0 = no minimum, checked only when answered)",
        ),
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Unit price"),
        help_text=_(
            "For quantity questions, price of each unit: the participant pays the quantity times this price "
            "(a negative value is a discount for each unit, allowed only with a maximum quantity)"
        ),
    )

    percentage_discounts = models.BooleanField(
        default=True,
        verbose_name=_("Percentage discounts"),
        help_text=_(
            "If checked, percentage discounts that apply to the options also reduce "
            "the prices of this question; uncheck it for what costs the same for everyone"
        ),
    )

    factions = models.ManyToManyField(
        Faction,
        related_name="registration_questions",
        blank=True,
        verbose_name=_("Faction list"),
        help_text=_(
            "Optional - If you select one (or more) factions, the question will only be shown to participants "
            "with characters in all chosen factions",
        ),
    )

    profile = models.ImageField(
        max_length=500,
        upload_to=UploadToPathAndRename("reg_questions/"),
        blank=True,
        null=True,
        verbose_name=_("Image"),
        help_text=_("Optional - Image displayed within the question"),
    )

    profile_thumb = ImageSpecField(
        source="profile",
        processors=[ResizeToFit(width=600)],
        format="JPEG",
        options={"quality": 90},
    )

    tickets = models.ManyToManyField(
        RegistrationTicket,
        related_name="registration_tickets",
        blank=True,
        verbose_name=_("Ticket list"),
        help_text=_(
            "If you select one (or more) tickets, the question will only be shown to participants "
            "who have selected one of those tickets",
        ),
    )

    section = models.ForeignKey(
        RegistrationSection,
        on_delete=models.CASCADE,
        related_name="questions",
        null=True,
        blank=True,
        verbose_name=_("Section"),
        help_text=_(
            "The question will be shown in the selected section (if left empty it will shown at the start of the form)",
        ),
    )

    allowed = models.ManyToManyField(
        Member,
        related_name="questions_allowed",
        blank=True,
        verbose_name=_("Allowed"),
        help_text=_(
            "Staff members who are allowed to be able to see the responses of participants (leave blank to let everyone see)",
        ),
    )

    giftable = models.BooleanField(
        default=False,
        verbose_name=_("Giftable"),
        help_text=_("Enter whether the option can be included in the gifted signups"),
    )

    applicable = models.CharField(
        max_length=1,
        choices=RegistrationQuestionApplicable.choices,
        default=RegistrationQuestionApplicable.REGISTRATION,
        verbose_name=_("Applicable"),
        help_text=_("Select which form this question belongs to"),
    )

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.event} - {self.name[:30]}"

    def clean(self) -> None:
        """Validate the minimum against the maximum, and a negative unit price only with a maximum quantity."""
        super().clean()
        validate_min_length(self)
        if (
            self.price is not None
            and self.price < 0
            and self.applicable == RegistrationQuestionApplicable.REGISTRATION
            and (self.typ != BaseQuestionType.QUANTITY or not is_unit_price_allowed(self.price, self.max_length))
        ):
            raise ValidationError(
                {"price": _("A negative unit price (discount) requires a maximum quantity, to limit the discount")}
            )

    @property
    def registration_type(self) -> str:
        """Return the url slug of the form the question belongs to (e.g. "registration", "request")."""
        return REGISTRATION_APPLICABLE_TO_TYPE[self.applicable]

    def show(self) -> dict[str, Any]:
        """Return JSON-serializable dict with description and name attributes."""
        js = {}
        for s in ["description", "name"]:
            self.upd_js_attr(js, s)
        return js

    def as_dict(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        """Serialize question to dictionary for caching with nested options and computed fields."""
        data = super().as_dict(many_to_many=False)

        # Add display values for choice fields (for template rendering)
        data["get_typ_display"] = self.get_typ_display()
        data["get_status_display"] = self.get_status_display()

        # Add section-related computed fields
        data["section_order"] = self.section.order if self.section else None
        data["section_name"] = self.section.name if self.section else None
        data["section_description"] = self.section.description if self.section else None

        # Add image URLs if available
        data["profile_url"] = self.profile.url if self.profile else None
        data["profile_thumb_url"] = self.profile_thumb.url if self.profile_thumb else None

        # Add nested options
        data["options"] = [opt.as_dict() for opt in self.options.all()]

        # Add options_list for backward compatibility with templates
        data["options_list"] = data["options"]

        # Preserve annotations if they exist (added by cache queries)
        for annotation in ["tickets_map", "factions_map", "allowed_map"]:
            if hasattr(self, annotation):
                value = getattr(self, annotation) or []
                data[annotation] = [item for item in value if item is not None]

        return data

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="rq_evt_act"),
            models.Index(fields=["event", "status"], condition=Q(deleted__isnull=True), name="rq_evt_stat_act"),
            models.Index(fields=["event", "applicable"], condition=Q(deleted__isnull=True), name="rq_evt_app_act"),
        ]


class RegistrationOption(UuidMixin, OrderMixin, BaseModel):
    """Represents RegistrationOption model."""

    search = models.CharField(max_length=1000, editable=False)

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="options")

    question = models.ForeignKey(RegistrationQuestion, on_delete=models.CASCADE, related_name="options")

    name = models.CharField(
        max_length=170,
        verbose_name=_("Name"),
        help_text=_("Option name, displayed within the question (keep it short)"),
    )

    description = models.CharField(
        max_length=500,
        blank=True,
        default="",
        verbose_name=_("Description"),
        help_text=_("Optional - Additional information about the option, displayed below the question"),
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Price"),
        help_text=_("Amount added to the registration fee if selected; a negative amount reduces the fee"),
    )

    default = models.BooleanField(
        default=False,
        verbose_name=_("Default"),
        help_text=_("Preselect this option for new registrations"),
    )

    max_available = models.IntegerField(
        default=0,
        validators=[MinValueValidator(0)],
        verbose_name=_("Maximum number"),
        help_text=_("Optional - Maximum number of times it can be selected across all registrations (0 = unlimited)"),
    )

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.question} {self.name[:30]} ({self.price}€)"

    def get_price(self) -> Any:
        """Return the option price."""
        return self.price

    def show(self) -> dict[str, Any]:
        """Return ticket tier display data as dictionary.

        Returns:
            Dictionary with tier name, price, description, question, and max availability.

        """
        # Build base dictionary with max availability
        js = {"max_available": self.max_available}

        # Add name, price, and description attributes
        for s in ["name", "price", "description"]:
            self.upd_js_attr(js, s)

        # Add associated question name
        # noinspection PyUnresolvedReferences
        js["question"] = self.question.name

        return js

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="ro_evt_act"),
            models.Index(fields=["question"], condition=Q(deleted__isnull=True), name="ro_quest_act"),
        ]


class RegistrationChoice(BaseModel):
    """Choices for RegistrationChoice."""

    question = models.ForeignKey(RegistrationQuestion, on_delete=models.CASCADE, related_name="choices")

    option = models.ForeignKey(RegistrationOption, on_delete=models.CASCADE, related_name="choices")

    registration = models.ForeignKey(Registration, on_delete=models.CASCADE, related_name="choices")

    def __str__(self) -> str:
        """Return string representation showing registration, question and option."""
        # noinspection PyUnresolvedReferences
        return f"{self.registration} ({self.question.name}) {self.option.name}"

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["registration", "question"], condition=Q(deleted__isnull=True), name="rc_reg_q_act"),
            models.Index(fields=["registration"], condition=Q(deleted__isnull=True), name="rc_reg_act"),
        ]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["registration", "option"],
                condition=Q(deleted__isnull=True),
                name="unique_registration_choice",
            ),
        ]


class RegistrationAnswer(BaseModel):
    """Represents RegistrationAnswer model."""

    question = models.ForeignKey(RegistrationQuestion, on_delete=models.CASCADE, related_name="answers")

    text = models.TextField(max_length=5000)

    registration = models.ForeignKey(Registration, on_delete=models.CASCADE, related_name="answers")

    def __str__(self) -> str:
        """Return string representation with registration, question name, and truncated text."""
        # noinspection PyUnresolvedReferences
        return f"{self.registration} ({self.question.name}) {self.text[:100]}"

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["registration", "question"], condition=Q(deleted__isnull=True), name="ra_reg_q_act"),
            models.Index(fields=["registration"], condition=Q(deleted__isnull=True), name="ra_reg_act"),
        ]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["registration", "question"],
                condition=Q(deleted__isnull=True),
                name="unique_registration_answer",
            ),
        ]


def _get_writing_elements() -> list[tuple[str, str, QuestionApplicable]]:
    """Return list of writing elements with their display names and applicable types."""
    # Define available writing elements with their identifiers, translated names, and applicable types
    return [
        ("character", _("Characters"), QuestionApplicable.CHARACTER),
        ("faction", _("Factions"), QuestionApplicable.FACTION),
        ("guild", _("Guilds"), QuestionApplicable.GUILD),
        ("plot", _("Plots"), QuestionApplicable.PLOT),
        ("quest", _("Quests"), QuestionApplicable.QUEST),
        ("trait", _("Traits"), QuestionApplicable.TRAIT),
        ("prologue", _("Prologues"), QuestionApplicable.PROLOGUE),
    ]


def _get_writing_mapping() -> dict[str, str]:
    """Return mapping of writing types to their corresponding modules.

    Returns:
        Dictionary mapping writing types to module names.

    """
    # Core writing type mappings
    return {
        "character": "character",
        "faction": "faction",
        "guild": "guild",
        "plot": "plot",
        "quest": "questbuilder",
        "trait": "questbuilder",
        "prologue": "prologue",
    }
