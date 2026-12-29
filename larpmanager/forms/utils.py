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

import itertools
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

from django import forms
from django.conf import settings as conf_settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet, UniqueConstraint
from django.forms.widgets import MediaAsset, Textarea, Widget
from django.middleware.csp import get_nonce
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import format_html, format_html_join
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _
from django_recaptcha.widgets import ReCaptchaV3
from django_select2 import forms as s2forms
from lxml import etree
from tinymce.widgets import TinyMCE
from xhtml2pdf.context import pisaContext
from xhtml2pdf.w3c.cssParser import CSSParseError

from larpmanager.cache.basic import get_event_association_id
from larpmanager.cache.config import get_event_config
from larpmanager.cache.question import get_cached_writing_questions
from larpmanager.models.access import AssociationRole, EventRole, PermissionModule
from larpmanager.models.casting import Trait
from larpmanager.models.event import (
    DevelopStatus,
    Event,
    Run,
)
from larpmanager.models.experience import AbilityExp, AbilityTemplateExp, AbilityTypeExp, SystemExp
from larpmanager.models.form import (
    QuestionApplicable,
    WritingAnswer,
    WritingOption,
    WritingQuestion,
    WritingQuestionType,
)
from larpmanager.models.inventory import PoolLabel, PoolType
from larpmanager.models.member import Member, Membership, MembershipStatus
from larpmanager.models.miscellanea import WarehouseArea, WarehouseContainer, WarehouseItem, WarehouseTag
from larpmanager.models.registration import (
    Registration,
    RegistrationSection,
    RegistrationTicket,
)
from larpmanager.models.writing import (
    Character,
    Faction,
    FactionType,
    Plot,
    get_event_elements,
)
from larpmanager.utils.auth.permission import LITE_PERMISSIONS
from larpmanager.utils.services.playing_filter import filter_playing_characters

if TYPE_CHECKING:
    from collections.abc import Collection

    from django.http import HttpRequest

    from larpmanager.forms.base import BaseModelForm

# defer script loaded by form

css_delimeter = "/*@#§*/"


def _find_stray_closing_brace(value: str) -> bool:
    """Return True if the CSS has a '}' with no matching '{', ignoring comments and strings."""
    depth = 0
    index = 0
    length = len(value)
    while index < length:
        char = value[index]
        if char == "/" and value.startswith("/*", index):
            end = value.find("*/", index + 2)
            index = length if end == -1 else end + 2
            continue
        if char in {'"', "'"}:
            index += 1
            while index < length and value[index] != char:
                # a backslash escapes the next character, quote included
                index += 2 if value[index] == "\\" else 1
            index += 1
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return True
        index += 1
    return False


def validate_css(value: str) -> None:
    """Reject invalid CSS (use xhtml2pdf's own parser, which understands PDF at-rules like @page/@frame)."""
    if not value:
        return

    # xhtml2pdf's parser loops forever on a '}' that closes nothing, so reject those first
    if _find_stray_closing_brace(value):
        raise forms.ValidationError(_("Invalid CSS: unexpected '}' closing a block that was never opened."))

    # The CSS is written inside a style tag, which it must not close
    if "</style" in value.lower():
        raise forms.ValidationError(_("Invalid CSS: %(error)s") % {"error": "</style>"})

    context = pisaContext("")
    context.parseCSS()
    try:
        context.cssParser.parse(value)
    except CSSParseError as exc:
        raise forms.ValidationError(_("Invalid CSS: %(error)s") % {"error": exc}) from exc
    except Exception as exc:
        raise forms.ValidationError(_("Invalid CSS: %(error)s") % {"error": exc}) from exc


def validate_html(value: str) -> None:
    """Reject structurally broken HTML fragments (mismatched/unclosed tags) that would break PDF layout."""
    if not value:
        return

    parser = etree.HTMLParser(recover=True)
    etree.fromstring(f"<div>{value}</div>", parser=parser)
    errors = [str(err) for err in parser.error_log if err.level_name in ("ERROR", "FATAL")]
    if errors:
        raise forms.ValidationError(_("Invalid HTML: %(error)s") % {"error": errors[0]})


def render_js(cls: Any, *, attrs: dict | None = None) -> list[str]:
    """Render JavaScript includes with defer attribute for forms."""
    attrs = {"defer": True, **(attrs or {})}
    return [
        path.render(attrs={key: value for key, value in attrs.items() if key not in path.attributes})
        if isinstance(path, MediaAsset)
        else path.__html__()
        for path in cls._js
    ]


forms.widgets.Media.render_js = render_js


# special widget


class NonceReCaptchaV3(ReCaptchaV3):
    """ReCaptcha v3 widget whose inline script carries the request CSP nonce."""

    def __init__(self, *args: Any, request: HttpRequest | None = None, **kwargs: Any) -> None:
        """Store the CSP nonce of the request rendering the widget."""
        super().__init__(*args, **kwargs)
        self.csp_nonce = get_nonce(request) if request is not None else None

    def get_context(self, name: str, value: Any, attrs: dict | None) -> dict:
        """Expose the CSP nonce to the widget template."""
        context = super().get_context(name, value, attrs)
        context["csp_nonce"] = self.csp_nonce
        return context


class ReadOnlyWidget(Widget):
    """Widget for displaying read-only form fields."""

    input_type = None
    template_name = "forms/widgets/read_only.html"


class ReadOnlyChoiceWidget(forms.Select):
    """Widget displaying the labels of the selected choices as read-only text."""

    template_name = "forms/widgets/read_only_choice.html"

    def __init__(self, attrs: dict | None = None, prices: dict | None = None) -> None:
        """Keep the prices of the choices, to give the price of the selection to the registration summary."""
        super().__init__(attrs)
        self.prices = prices or {}

    def get_context(self, name: str, value: Any, attrs: dict | None) -> dict:
        """Add the labels of the selected choices, their total price, and the values of all choices to the context.

        The values let the scripts of the page check the requirements pointing to these choices.
        """
        context = super().get_context(name, value, attrs)
        values = value if isinstance(value, (list, tuple)) else [value]
        values = {str(single) for single in values if single not in (None, "")}
        context["widget"]["selected_labels"] = [
            option_label for option_value, option_label in self.choices if str(option_value) in values
        ]
        option_values = [str(option_value) for option_value, _label in self.choices if option_value]
        context["widget"]["option_values"] = option_values
        context["widget"]["selected_values"] = [
            option_value for option_value in option_values if option_value in values
        ]
        price = sum((Decimal(str(self.prices.get(single) or 0)) for single in values), Decimal(0))
        context["widget"]["price"] = str(price) if price else ""
        return context


class DatePickerInput(forms.DateInput):
    """Native date input widget for forms."""

    input_type = "date"

    def __init__(self, attrs: dict | None = None, format: str | None = None) -> None:  # noqa: A002
        """Render the value in the ISO format required by native date inputs."""
        super().__init__(attrs, format or "%Y-%m-%d")


class DateTimePickerInput(forms.DateTimeInput):
    """Native date and time input widget for forms."""

    input_type = "datetime-local"

    def __init__(self, attrs: dict | None = None, format: str | None = None) -> None:  # noqa: A002
        """Render the value in the ISO format required by native datetime-local inputs."""
        super().__init__(attrs, format or "%Y-%m-%dT%H:%M")


class TimePickerInput(forms.TimeInput):
    """Native time input widget for forms."""

    input_type = "time"

    def __init__(self, attrs: dict | None = None, format: str | None = None) -> None:  # noqa: A002
        """Render the value in the format required by native time inputs."""
        super().__init__(attrs, format or "%H:%M")


SLUG_UNAVAILABLE_ERROR = _("This URL is not available: check the suggested one or choose another one")
SLUG_USED_ERROR = _("Slug already used!")
SLUG_RESERVED_ERROR = _("Reserved word, please choose another!")
SLUG_RESELECT_FILE_ERROR = _("Please select this file again")
# Characters of a slug that a numbered variant can replace at the maximum length
SLUG_SUFFIX_MAX_DIGITS = 6

# Hyphens are excluded because run URLs use them to separate the run number
UrlSlugValidator = RegexValidator(
    r"^[0-9a-z]*$", _("Only lowercase letters and numbers allowed, no spaces or special characters")
)


class SlugInput(forms.TextInput):
    """Slug input collapsed behind a preview; left closed, the slug is generated from the name."""

    input_type = "slug"
    template_name = "forms/widgets/slug.html"
    opened = False
    auto = False
    help_text = ""

    def value_from_datadict(self, data: Any, files: Any, name: str) -> Any:
        """Read the value, remembering if it was generated instead of chosen by the user."""
        self.auto = self.auto or data.get(f"{name}_auto") == "1"
        return super().value_from_datadict(data, files, name)

    def get_context(self, name: str, value: Any, attrs: dict | None) -> dict:
        """Add to the context whether the input starts open, if its value is generated, and its help text."""
        context = super().get_context(name, value, attrs)
        context["widget"]["opened"] = self.opened or bool(value)
        context["widget"]["auto"] = self.auto or not value
        context["widget"]["help_text"] = self.help_text
        return context


class SlugFormMixin:
    """Validate a slug field, generating the slug from the "name" field when left blank.

    The field stays collapsed unless the slug cannot be used: the user is then asked to
    confirm a suggestion, so that nothing is saved under an unexpected URL.
    Subclasses define where a slug must be unique and which slugs are reserved.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Make the slug optional, moving its help text inside the collapsed section."""
        super().__init__(*args, **kwargs)

        if "slug" in self.fields:
            field = self.fields["slug"]
            field.required = False
            field.validators.append(UrlSlugValidator)
            field.widget.help_text = field.help_text
            field.help_text = ""

    def slug_scope(self) -> QuerySet:
        """Return the objects among which the slug must be unique."""
        raise NotImplementedError

    def reserved_slugs(self) -> Collection[str]:
        """Return the slugs that cannot be used."""
        raise NotImplementedError

    @cached_property
    def _reserved_slugs(self) -> Collection[str]:
        """Return the reserved slugs, computed once per form."""
        return self.reserved_slugs()

    def slug_error(self, slug: str) -> str | None:
        """Return the reason why a slug cannot be used, or None if it is available."""
        if slug in self._reserved_slugs:
            return SLUG_RESERVED_ERROR

        if self.slug_scope().filter(slug=slug).exists():
            return SLUG_USED_ERROR

        return None

    def clean(self) -> dict[str, Any] | None:
        """Ask to select uploaded files again when the slug must be fixed."""
        cleaned_data = super().clean()

        if "slug" in self.errors:
            self._ask_files_again()

        return cleaned_data

    def _ask_files_again(self) -> None:
        """Report uploaded files, as browsers cannot fill a file input again and they would be silently lost."""
        for name in self.fields:
            if self.add_prefix(name) in self.files:
                self.add_error(name, SLUG_RESELECT_FILE_ERROR)

    def clean_slug(self) -> str:
        """Validate the slug, or generate one when left blank or matching the slug of the name."""
        data: str = self.cleaned_data["slug"]

        if not data or data == self.slug_from_name():
            return self.generate_slug()

        error = self.slug_error(data)
        if error:
            raise ValidationError(error)

        return data

    def slug_from_name(self) -> str:
        """Build an alphanumeric slug from the validated name, empty if there is none."""
        name = self.cleaned_data.get("name", "")
        return slugify(name).replace("-", "").replace("_", "")[: self.fields["slug"].max_length]

    def generate_slug(self) -> str:
        """Build the slug from the name, empty if the name is invalid as the form already reports it.

        Raises:
            ValidationError: If the name gives no usable slug, or the slug is not available.

        """
        if "name" not in self.cleaned_data:
            return ""

        base = self.slug_from_name()

        if not base:
            self.fields["slug"].widget.opened = True
            raise ValidationError(_("The URL cannot be built from this name, please choose one"))

        if self.slug_error(base) is None:
            return base

        self.suggest_slug(base)
        raise ValidationError(SLUG_UNAVAILABLE_ERROR)

    def suggest_slug(self, base: str) -> None:
        """Open the slug field with the first available numbered variant."""
        field = self.fields["slug"]
        prefix = base[: field.max_length - SLUG_SUFFIX_MAX_DIGITS]
        taken = set(self.slug_scope().filter(slug__startswith=prefix).values_list("slug", flat=True))

        for counter in itertools.count(2):
            suffix = str(counter)
            suggestion = f"{base[: field.max_length - len(suffix)]}{suffix}"
            if suggestion not in taken and suggestion not in self._reserved_slugs:
                break

        field.widget.opened = True
        field.widget.auto = True
        self.data = self.data.copy()
        self.data[self.add_prefix("slug")] = suggestion

    def save_unique_slug(self) -> Any:
        """Save the form, reporting a slug taken by a concurrent request as a form error.

        Returns:
            The saved instance, or None if the slug was taken.

        """
        # The slug is set only on creation, so an edit cannot conflict
        if self.instance.pk:
            return self.save()

        try:
            with transaction.atomic():
                return self.save()
        except IntegrityError as error:
            if not self._is_slug_conflict(error):
                raise
            self._report_taken_slug()
            return None

    def _report_taken_slug(self) -> None:
        """Report a slug found taken on save, suggesting another one only if it was generated."""
        base = self.slug_from_name()

        if base and (self.fields["slug"].widget.auto or self.cleaned_data["slug"] == base):
            self.suggest_slug(base)
            self.add_error("slug", SLUG_UNAVAILABLE_ERROR)
        else:
            self.add_error("slug", SLUG_USED_ERROR)

        self._ask_files_again()

    def _is_slug_conflict(self, error: IntegrityError) -> bool:
        """Return whether the error comes from a database constraint on the slug."""
        diagnostics = getattr(error.__cause__, "diag", None)
        violated = getattr(diagnostics, "constraint_name", None)
        return any(
            isinstance(constraint, UniqueConstraint) and "slug" in constraint.fields and constraint.name == violated
            for constraint in self._meta.model._meta.constraints  # noqa: SLF001
        )


class RoleCheckboxWidget(forms.CheckboxSelectMultiple):
    """Custom checkbox widget for role permission selection with help text."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize widget with feature help text and mapping."""
        self.feature_help = kwargs.pop("help_text", {})
        self.feature_map = kwargs.pop("feature_map", {})
        super().__init__(*args, **kwargs)

    def render(
        self,
        name: str,
        value: list[str] | None,
        attrs: dict[str, str] | None = None,
        renderer: Any = None,  # noqa: ARG002
    ) -> str:
        """Render checkbox widget with tooltips and help links.

        Generates HTML for a checkbox widget where each option includes:
        - A checkbox input with proper ID and value
        - A label associated with the checkbox
        - A help icon that triggers tutorial functionality
        - Tooltip text with additional information

        Args:
            name: The form field name used for the checkbox group
            value: List of currently selected option values, or None if no selection
            attrs: Dictionary of HTML attributes to apply to the widget, may be None
            renderer: Form renderer instance (unused in this implementation)

        Returns:
            Safe HTML string containing the complete checkbox widget markup

        """
        # Ensure value is a list for membership checking
        value = value or []

        # Localized text for help icon tooltip
        know_more = _("click on the icon to open the tutorial")

        # Build list of checkbox elements as tuples for format_html_join
        checkbox_elements = []
        for i, (option_value, option_label) in enumerate(self.choices):
            # Create unique ID for each checkbox using index
            checkbox_id = f"{attrs.get('id', name)}_{i}"

            # Determine if this option should be checked
            checked = "checked" if option_value in value else ""

            # Get help text for this specific feature option
            help_text = self.feature_help.get(option_value, "")
            feature_value = self.feature_map.get(option_value, "")

            # Add tuple with all the data needed for this checkbox
            checkbox_elements.append(
                (
                    help_text,
                    know_more,
                    name,
                    option_value,
                    checkbox_id,
                    checked,
                    checkbox_id,
                    option_label,
                    feature_value,
                ),
            )

        # Use format_html_join to safely generate the HTML
        return format_html_join(
            "\n",
            '<div class="feature_checkbox"><input type="checkbox" name="{2}" value="{3}" id="{4}" {5}> '
            '<label for="{6}">{7}</label> '
            '<a href="#" class="lm_tooltip" feat="{8}"><span class="hide lm_tooltiptext">{0} ({1})</span>'
            '<i class="fas fa-question-circle"></i></a></div>',
            checkbox_elements,
        )


class TranslatedModelMultipleChoiceField(forms.ModelMultipleChoiceField):
    """Model multiple choice field with translated labels."""

    def label_from_instance(self, obj: Any) -> str:
        """Get translated label for model instance."""
        return _(obj.name)


def prepare_permissions_role(form: BaseModelForm, typ: type) -> None:
    """Prepare permission fields for role forms based on enabled features.

    Creates dynamic form fields for permissions organized by modules,
    with checkboxes for available permissions based on enabled features.

    Args:
        form: Form instance to add permission fields to. Must have instance, params,
              fields, and modules attributes.
        typ: Permission model type (AssociationPermission or EventPermission class).
             Must have objects manager with filter, select_related methods.

    Returns:
        None: Modifies form in-place by adding permission fields and setting attributes.

    Side Effects:
        - Adds permission fields to form.fields dict
        - Sets form.modules list with field names
        - Sets form.prevent_canc=True for role number 1 (executives)

    """
    # Early return for executive role (number 1) - prevent cancellation
    if form.instance and form.instance.number == 1:
        form.prevent_canc = True
        return

    # Initialize modules list for storing field names
    form.modules = []

    # Extract enabled features from form parameters
    enabled_features = set(form.params.get("features", []))

    # Get currently selected permission IDs for existing instances
    selected_permission_ids = set()
    if getattr(form.instance, "pk", None):
        selected_permission_ids = set(form.instance.permissions.values_list("pk", flat=True))

    # Build base queryset for permissions - filter by enabled features and visibility
    base_queryset = (
        typ.objects.filter(hidden=False)
        .select_related("feature", "module")
        .filter(Q(feature__placeholder=True) | Q(feature__slug__in=enabled_features))
        .order_by("module__order", "number", "pk")
    )

    # Hide demo-restricted permissions when in demo mode
    if form.params.get("lite_mode", False):
        base_queryset = base_queryset.filter(slug__in=LITE_PERMISSIONS)

    # Group permissions by module for organized display
    permissions_by_module = defaultdict(list)
    for permission in base_queryset:
        permissions_by_module[permission.module_id].append(permission)

    # Ensure modules attribute exists on form
    form.modules = getattr(form, "modules", [])

    # Create form fields for each module that has permissions
    for module in PermissionModule.objects.order_by("order"):
        module_permissions = permissions_by_module.get(module.id, [])
        if not module_permissions:
            continue

        # Generate unique field name for this module
        field_name = f"perm_{module.pk}"

        # Create module label with icon markup
        label = format_html("<i class='fa-solid fa-{}'></i> {}", module.icon, _(module.name))

        # Determine which permissions should be initially selected
        module_permission_ids = [permission.pk for permission in module_permissions]
        initial_values = [
            permission_id for permission_id in selected_permission_ids if permission_id in module_permission_ids
        ]

        # Create the multiple choice field with custom widget
        form.fields[field_name] = TranslatedModelMultipleChoiceField(
            required=False,
            queryset=typ.objects.filter(pk__in=module_permission_ids).order_by("number", "pk"),
            widget=RoleCheckboxWidget(
                help_text={permission.pk: _(permission.descr) for permission in module_permissions},
                feature_map={permission.pk: permission.feature_id for permission in module_permissions},
            ),
            label=label,
            initial=initial_values,
        )

        # Track field name for template rendering
        form.modules.append(field_name)


def save_permissions_role(instance: EventRole | AssociationRole, form: BaseModelForm) -> None:
    """Save selected permissions for a role instance.

    Args:
        instance: Role instance to save permissions for
        form: Form containing selected permission data

    Side effects:
        Clears existing permissions and adds selected ones
        Skips permission saving for role number 1 (executives)

    """
    instance.save()
    if form.instance and form.instance.number == 1:
        return

    sel = []
    for el in form.modules:
        sel.extend([e.pk for e in form.cleaned_data[el]])

    instance.permissions.clear()
    instance.permissions.add(*sel)

    instance.save()


class _MinInputZeroMixin:
    """Show the first elements on click instead of requiring typed input.

    Also omits data-allow-clear="false": select2 reads data attributes as strings,
    so "false" would be truthy and show the clear button on required fields.
    """

    def build_attrs(self, base_attrs: dict, extra_attrs: dict | None = None) -> dict:
        attrs = super().build_attrs(base_attrs, extra_attrs=extra_attrs)
        attrs["data-minimum-input-length"] = 0
        if attrs.get("data-allow-clear") == "false":
            del attrs["data-allow-clear"]
        return attrs


class S2Widget(_MinInputZeroMixin, s2forms.ModelSelect2Widget):
    """Project base single-select Select2 widget (shows first elements on click)."""


class S2WidgetMulti(_MinInputZeroMixin, s2forms.ModelSelect2MultipleWidget):
    """Project base multi-select Select2 widget (shows first elements on click)."""


class EventS2Widget(S2Widget):
    """Represents EventS2Widget model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def set_allowed(self, event_ids: list[int]) -> None:
        """Restrict the widget to the given events."""
        self.allowed = event_ids

    def get_queryset(self) -> QuerySet[Event]:
        """Get non-template events for the association, optionally limited to the allowed ones."""
        # Filter non-template events for the association
        queryset = Event.objects.filter(association_id=self.association_id, template=False)

        # Keep only the given events if allowed attribute is set
        if hasattr(self, "allowed"):
            queryset = queryset.filter(pk__in=self.allowed)

        return queryset


class CampaignS2Widget(S2Widget):
    """Represents CampaignS2Widget model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def label_from_instance(self, obj: object) -> str:
        """Return string representation of the given object."""
        return str(obj)

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def set_exclude(self, exclude: int) -> None:
        """Set the exclude flag."""
        self.excl = exclude

    def get_queryset(self) -> QuerySet[Event]:
        """Return events excluding templates and child events."""
        # Filter for parent events only, excluding templates
        queryset = Event.objects.filter(parent_id__isnull=True, association_id=self.association_id, template=False)

        # Exclude specific event if specified
        if hasattr(self, "excl"):
            queryset = queryset.exclude(pk=self.excl)

        return queryset


class TemplateS2Widget(S2Widget):
    """Represents TemplateS2Widget model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def get_queryset(self) -> QuerySet[Event]:
        """Return queryset of template events for the association."""
        return Event.objects.filter(association_id=self.association_id, template=True)


class AssocMS2:
    """Represents AssocMS2 model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "surname__icontains",
        "nickname__icontains",
        "user__email__icontains",
    ]

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def get_queryset(self) -> QuerySet:
        """Return members queryset for this association."""
        return get_members_queryset(self.association_id)

    @staticmethod
    def label_from_instance(obj: Member) -> str:
        """Return formatted label with member name and email."""
        return f"{obj.display_real()} - {obj.email}"


class AssociationMemberS2WidgetMulti(AssocMS2, S2WidgetMulti):
    """Represents AssociationMemberS2WidgetMulti model."""


class AssociationMemberS2Widget(AssocMS2, S2Widget):
    """Represents AssociationMemberS2Widget model."""


class RunMemberS2Widget(S2Widget):
    """Widget to select only members that have signed up to that run."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "surname__icontains",
        "nickname__icontains",
        "user__email__icontains",
    ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and set allowed attribute to None."""
        super().__init__(*args, **kwargs)
        self.allowed_member_ids = None

    def set_run(self, run: Run) -> None:
        """Set allowed members for a run based on registrations and event roles."""
        # Get registered members for this run (non-cancelled)
        registration_queryset = Registration.objects.filter(run=run, cancellation_date__isnull=True)
        self.allowed_member_ids = set(registration_queryset.values_list("member_id", flat=True))

        # Add members with event roles
        event_role_queryset = EventRole.objects.filter(event_id=run.event_id).prefetch_related("members")
        self.allowed_member_ids.update(event_role_queryset.values_list("members__id", flat=True))

        # Set required attribute
        # noinspection PyUnresolvedReferences
        self.attrs["required"] = "required"

    def get_queryset(self) -> QuerySet[Member]:
        """Return members filtered by allowed IDs."""
        return Member.objects.filter(pk__in=self.allowed_member_ids)

    def label_from_instance(self, obj: Any) -> str:
        """Generate label combining object display name and email."""
        # noinspection PyUnresolvedReferences
        return f"{obj.display_real()} - {obj.email}"


class RunStaffS2Widget(S2Widget):
    """Widget to select only staff of a run."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "surname__icontains",
        "nickname__icontains",
        "user__email__icontains",
    ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and set allowed attribute to None."""
        super().__init__(*args, **kwargs)
        self.allowed_member_ids = None

    def set_run(self, run: Run) -> None:
        """Set allowed members for a run based on event roles."""
        event_role_queryset = EventRole.objects.filter(event_id=run.event_id).prefetch_related("members")
        self.allowed_member_ids = set(event_role_queryset.values_list("members__id", flat=True))

    def get_queryset(self) -> QuerySet[Member]:
        """Return members filtered by allowed IDs."""
        return Member.objects.filter(pk__in=self.allowed_member_ids)

    def label_from_instance(self, obj: Any) -> str:
        """Generate label combining object display name and email."""
        # noinspection PyUnresolvedReferences
        return f"{obj.show_nick()}"


def get_association_people(association_id: int) -> list[tuple[int, str]]:
    """Get list of people associated with an association for form choices."""
    que = Membership.objects.select_related("member").filter(association_id=association_id)
    que = que.exclude(status=MembershipStatus.EMPTY).exclude(status=MembershipStatus.REWOKED)
    return [(f.member_id, f"{f.member!s} - {f.member.email}") for f in que]


def get_run_choices(self: Any, *, past: bool = False) -> None:
    """Generate run choices for form fields.

    Args:
        self: Form instance with params containing association ID
        past: If True, filter to recent past runs only

    Side effects:
        Creates or updates 'run' field in form with run choices
        Sets initial value if run is in params

    """
    choices = [("", "-----")]
    runs = (
        Run.objects.filter(event__association_id=self.params.get("association_id"))
        .select_related("event")
        .order_by("-end")
    )
    if past:
        reference_date = timezone.localdate() - timedelta(days=30)
        runs = runs.filter(end__gte=reference_date, development__in=[DevelopStatus.SHOW, DevelopStatus.DONE])
    choices.extend([(run.uuid, str(run)) for run in runs])

    if "run" not in self.fields:
        self.fields["run"] = forms.ChoiceField(label=_("Session"))

    self.fields["run"].choices = choices
    if "run" in self.params:
        self.initial["run"] = self.params.get("run").uuid


class EventRegS2Widget(S2Widget):
    """Represents EventRegS2Widget model."""

    search_fields: ClassVar[list] = [
        "search__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[Registration]:
        """Return registrations for the current event with optimized prefetching."""
        return Registration.objects.prefetch_related("run", "run__event").filter(run__event=self.event)

    def label_from_instance(self, obj: Any) -> str:
        """Return formatted label for instance, appending cancellation marker if cancelled."""
        s = str(obj)
        # noinspection PyUnresolvedReferences
        if obj.cancellation_date:
            s += " - CANC"
        return s


class AssocRegS2Widget(S2Widget):
    """Represents AssocRegS2Widget model."""

    search_fields: ClassVar[list] = [
        "search__icontains",
    ]

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def get_queryset(self) -> QuerySet[Registration]:
        """Return registrations for the current association with optimized queries."""
        return Registration.objects.prefetch_related("run", "run__event").filter(
            run__event__association_id=self.association_id,
        )

    def label_from_instance(self, obj: Any) -> str:
        """Return label for form field instance, appending cancellation status if present."""
        s = str(obj)
        # Append cancellation indicator if object has been cancelled
        # noinspection PyUnresolvedReferences
        if obj.cancellation_date:
            s += " - CANC"
        return s


class RunS2Widget(S2Widget):
    """Represents RunS2Widget model."""

    search_fields: ClassVar[list] = [
        "search__icontains",
    ]

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def get_queryset(self) -> QuerySet[Run]:
        """Return runs for the current association."""
        return Run.objects.filter(event__association_id=self.association_id)


class RunRegS2Widget(S2Widget):
    """Select2 widget for registrations filtered by run."""

    search_fields: ClassVar[list] = [
        "search__icontains",
    ]

    def set_run(self, run: Run) -> None:
        """Set the run for this instance."""
        self.run = run

    def get_queryset(self) -> QuerySet[Registration]:
        """Return non-cancelled registrations for the current run."""
        return (
            Registration.objects.filter(run=self.run, cancellation_date__isnull=True)
            .select_related("member", "ticket")
            .order_by("member__name", "member__surname")
        )

    def label_from_instance(self, obj: Any) -> str:
        """Return formatted label for registration instance."""
        return str(obj)


class TransferTargetRunS2Widget(S2Widget):
    """Select2 widget for target runs in registration transfers."""

    search_fields: ClassVar[list] = [
        "search__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the current event to exclude runs from the same event."""
        self.event = event

    def get_queryset(self) -> QuerySet[Run]:
        """Return runs from different events that are not concluded or cancelled."""
        return (
            Run.objects.filter(event__association_id=get_event_association_id(self.event.id))
            .exclude(event_id=self.event.id)
            .exclude(development__in=[DevelopStatus.DONE, DevelopStatus.CANC])
            .select_related("event")
            .order_by("-start")
        )


def character_label(
    number: int | None, name: str, title: str = "", concept: str = "", *, show_number: bool = True
) -> str:
    """Return the character label used in selectors, with optional number prefix, title and concept."""
    label = f"#{number} {name}" if show_number else name
    if title:
        label += f" - {title}"
    if concept:
        label += f" ({concept})"
    return label


def _get_concept_question_ids(event_id: int) -> list[int]:
    """Return the ids of the event character concept questions."""
    return [
        question["id"]
        for question in get_cached_writing_questions(event_id, QuestionApplicable.CHARACTER)
        if question["typ"] == WritingQuestionType.CONCEPT
    ]


def get_character_concepts(event_id: int, character_ids: list[int] | None = None) -> dict[int, str]:
    """Return character id to concept answer for the event; staff-only data, never expose to participants."""
    question_ids = _get_concept_question_ids(event_id)
    if not question_ids:
        return {}
    answers = WritingAnswer.objects.filter(question_id__in=question_ids)
    if character_ids is not None:
        answers = answers.filter(element_id__in=character_ids)
    return dict(answers.values_list("element_id", "text"))


def get_character_ids_by_concept(characters: QuerySet[Character], term: str) -> QuerySet:
    """Return ids of the given characters whose concept answer contains the term."""
    return WritingAnswer.objects.filter(
        question__typ=WritingQuestionType.CONCEPT,
        question__applicable=QuestionApplicable.CHARACTER,
        question__deleted__isnull=True,
        text__icontains=term,
        element_id__in=characters.values("id"),
    ).values("element_id")


class EventCharacterS2:
    """Character selector mixin; set show_concept only on staff-facing widgets."""

    show_concept: ClassVar[bool] = False

    _concepts: dict[int, str] | None = None

    _config_context: dict | None = None

    search_fields: ClassVar[list] = [
        "number__icontains",
        "name__icontains",
        "teaser__icontains",
        "title__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[Character]:
        """Return optimized queryset of event characters ordered by number."""
        return (
            get_event_elements(self.event.id, Character)
            .only("id", "uuid", "name", "number", "teaser", "title", "event_id")
            .order_by("number")
        )

    def get_concept(self, obj: Character) -> str:
        """Return the character concept if this widget shows it, loading the event concepts once."""
        if not self.show_concept:
            return ""
        if self._concepts is None:
            self._concepts = get_character_concepts(obj.event_id)
        return self._concepts.get(obj.id, "")

    def label_from_instance(self, obj: Character) -> str:
        """Return character label with title (and concept for staff widgets)."""
        if self._config_context is None:
            self._config_context = {}
        show_number = get_event_config(obj.event_id, "writing_number", context=self._config_context)
        return character_label(obj.number, obj.name, obj.title, self.get_concept(obj), show_number=show_number)

    def filter_queryset(
        self, request: Any, term: str, queryset: QuerySet | None = None, **dependent_fields: Any
    ) -> QuerySet:
        """Filter by search fields, also matching the concept for staff widgets."""
        filtered = super().filter_queryset(request, term, queryset, **dependent_fields)
        if not self.show_concept or not term:
            return filtered
        base = queryset if queryset is not None else self.get_queryset()
        return filtered | base.filter(pk__in=get_character_ids_by_concept(base, term))


class EventCharacterS2WidgetMulti(EventCharacterS2, S2WidgetMulti):
    """Represents EventCharacterS2WidgetMulti model."""


class CharacterDualListWidget(EventCharacterS2, forms.SelectMultiple):
    """Dual-column (available / selected) character picker with AJAX search.

    Renders a two-panel UI instead of the default select2 tag-cloud.
    Available panel: server-side search, max 25 results, excludes already selected.
    Selected panel: client-side filter, always sorted by name, with a count badge.
    Values are exchanged as UUIDs between the browser and the widget; value_from_datadict
    maps them back to PKs so the owning ModelMultipleChoiceField validates normally.
    """

    template_name = "forms/widgets/character_dual.html"

    show_concept: ClassVar[bool] = True

    class Media:
        js: ClassVar[list] = ["larpmanager/assets/js/character-dual.js"]

    def _get_search_url(self) -> str:
        if hasattr(self, "event"):
            return reverse("orga_character_search", args=[self.event.slug])
        return ""

    def _get_selected_chars(self, value: list) -> list[tuple[str, str]]:
        """Return (uuid, label) pairs for all currently selected values, sorted by name.

        Value may be a list of UUIDs (when to_field_name='uuid') or PKs (initial load).
        We try UUID filter first; fall back to PK filter if no results.
        """
        if not value or not hasattr(self, "event"):
            return []
        val_list = [v for v in value if v not in ("", None)]
        if not val_list:
            return []
        show_number = get_event_config(self.event.id, "writing_number")
        base_qs = (
            get_event_elements(self.event.id, Character).only("id", "uuid", "name", "number", "title").order_by("name")
        )
        qs = base_qs.filter(uuid__in=val_list)
        if not qs.exists():
            qs = base_qs.filter(pk__in=val_list)
        concepts = get_character_concepts(self.event.id, [ch.pk for ch in qs])
        return [
            (
                str(ch.uuid),
                character_label(ch.number, ch.name, ch.title, concepts.get(ch.pk, ""), show_number=show_number),
                ch.pk,
            )
            for ch in qs
        ]

    def get_context(self, name: str, value: list, attrs: dict | None) -> dict:
        """Build template context for the dual-list widget."""
        ctx = super().get_context(name, value, attrs)
        ctx["widget"]["search_url"] = self._get_search_url()
        ctx["widget"]["selected_chars"] = self._get_selected_chars(value or [])
        return ctx

    def value_from_datadict(self, data: dict, files: Any, name: str) -> list[str]:  # noqa: ARG002
        """Convert submitted UUID strings to PKs so ModelMultipleChoiceField validates normally."""
        uuids = data.getlist(name)
        if not uuids or not hasattr(self, "event"):
            return uuids
        pks = list(get_event_elements(self.event.id, Character).filter(uuid__in=uuids).values_list("pk", flat=True))
        return [str(pk) for pk in pks]


class EventCharacterS2Widget(EventCharacterS2, S2Widget):
    """Represents EventCharacterS2Widget model."""


class OrgaEventCharacterS2Widget(EventCharacterS2Widget):
    """Staff-only character select2 widget that also shows and searches the concept."""

    show_concept: ClassVar[bool] = True


class EventCharacterS2WidgetUuid(EventCharacterS2, S2Widget):
    """Select2 widget for characters that returns UUID instead of ID as value."""

    def result_from_instance(self, obj: Character, request: Any = None) -> dict:  # noqa: ARG002
        """Override to return UUID instead of ID in select2 results."""
        return {
            "id": obj.uuid,
            "text": self.label_from_instance(obj),
        }


class OrgaEventCharacterS2WidgetUuid(EventCharacterS2WidgetUuid):
    """Staff-only UUID character select2 widget that also shows and searches the concept."""

    show_concept: ClassVar[bool] = True


class GuildInviteS2Widget(EventCharacterS2WidgetUuid):
    """Select2 widget for inviting characters to a guild.

    Excludes hidden characters, characters already in the guild, and characters
    not actively playing in the run.
    """

    def set_guild(self, guild: Any) -> None:
        """Set the guild for this instance."""
        self.guild = guild

    def set_run(self, run: Any) -> None:
        """Set the run for this instance."""
        self.run = run

    def get_queryset(self) -> QuerySet[Character]:
        """Return event characters that are visible, playing in the run, and not already in the guild."""
        queryset = super().get_queryset().filter(hide=False)
        if hasattr(self, "guild"):
            queryset = queryset.exclude(guild_memberships__guild=self.guild)
        if hasattr(self, "run"):
            queryset = filter_playing_characters(queryset, self.run)
        return queryset


class EventPoolLabelS2:
    """Select2 mixin for pool labels scoped to an event."""

    search_fields: ClassVar[list] = ["name__icontains"]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet:
        """Return queryset of event pool labels ordered by number."""
        return get_event_elements(self.event.id, PoolLabel).order_by("number")


class EventPoolLabelS2WidgetMulti(EventPoolLabelS2, S2WidgetMulti):
    """Multi-select widget for pool labels scoped to an event."""


class EventPoolTypeS2:
    """Select2 mixin for pool types scoped to an event."""

    search_fields: ClassVar[list] = ["name__icontains"]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet:
        """Return queryset of event pool types ordered by number."""
        return get_event_elements(self.event.id, PoolType).order_by("number")


class EventPoolTypeS2WidgetMulti(EventPoolTypeS2, S2WidgetMulti):
    """Multi-select widget for pool types scoped to an event."""


class RunCampaignS2:
    """Manages loading run from a campaign."""

    search_fields: ClassVar[list] = [
        "search__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event to look for other campaign events."""
        if event.parent_id:
            # Event is in a campaign - get parent and all siblings
            event_ids = list(Event.objects.filter(parent_id=event.parent_id).values_list("id", flat=True))
            event_ids.append(event.parent_id)
        else:
            # Event is standalone or parent - get this event and all children
            event_ids = list(Event.objects.filter(parent_id=event.id).values_list("id", flat=True))
            event_ids.append(event.id)

        self.event_ids = event_ids

    def get_queryset(self) -> QuerySet[Character]:
        """Return queryset of runs of allowed event ids."""
        return Run.objects.filter(event_id__in=self.event_ids).order_by("-end")


class RunCampaignS2Widget(RunCampaignS2, S2Widget):
    """Represents RunCampaignS2Widget model."""


class EventPlotS2:
    """Represents EventPlotS2 model."""

    search_fields: ClassVar[list] = [
        "number__icontains",
        "name__icontains",
        "teaser__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[Plot]:
        """Return queryset of Plot elements for this event."""
        return get_event_elements(self.event.id, Plot)


class EventPlotS2WidgetMulti(EventPlotS2, S2WidgetMulti):
    """Represents EventPlotS2WidgetMulti model."""


class EventPlotS2Widget(EventPlotS2, S2Widget):
    """Represents EventPlotS2Widget model."""


class EventTraitS2:
    """Represents EventTraitS2 model."""

    search_fields: ClassVar[list] = [
        "number__icontains",
        "name__icontains",
        "teaser__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[Trait]:
        """Return optimized queryset of traits for the event, ordered by number."""
        return (
            get_event_elements(self.event.id, Trait)
            .only("id", "name", "number", "teaser", "event_id")
            .order_by("number")
        )


class EventTraitS2Widget(EventTraitS2, S2Widget):
    """Represents EventTraitS2Widget model."""


class EventWritingOptionS2WidgetMulti(S2WidgetMulti):
    """Represents EventWritingOptionS2WidgetMulti model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "description__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[WritingOption]:
        """Return queryset of WritingOption elements for the event."""
        return get_event_elements(self.event.id, WritingOption)


class FactionS2WidgetMulti(S2WidgetMulti):
    """Represents FactionS2WidgetMulti model."""

    search_fields: ClassVar[list] = [
        "number__icontains",
        "name__icontains",
        "teaser__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[Faction]:
        """Return factions associated with this event."""
        return get_event_elements(self.event.id, Faction)

    def label_from_instance(self, instance: Faction) -> str:
        """Return faction label with type code suffix."""
        # Map faction types to their single-letter codes
        code = {FactionType.PRIM: "P", FactionType.TRASV: "T", FactionType.SECRET: "S"}
        return f"{instance.name} ({code[instance.typ]})"


class AbilityS2WidgetMulti(S2WidgetMulti):
    """Represents AbilityS2WidgetMulti model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[AbilityExp]:
        """Return ability experience entries for this event."""
        return get_event_elements(self.event.id, AbilityExp)


class ComputedFieldS2Widget(S2Widget):
    """Represents selection of event computed fields."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[AbilityExp]:
        """Return ability experience entries for this event."""
        return get_event_elements(self.event.id, WritingQuestion).filter(typ=WritingQuestionType.COMPUTED)


class QuantityFieldS2Widget(S2Widget):
    """Represents selection of event character fields of quantity type."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[WritingQuestion]:
        """Return the character fields of quantity type of this event."""
        return get_event_elements(self.event.id, WritingQuestion).filter(
            typ=WritingQuestionType.QUANTITY, applicable=QuestionApplicable.CHARACTER
        )


class SystemExpS2Widget(S2Widget):
    """Represents selection of an XP system for an event."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[SystemExp]:
        """Return XP systems for this event."""
        return get_event_elements(self.event.id, SystemExp)


class AbilityTypePxS2Widget(S2Widget):
    """Represents selection of an ability type for an event."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[AbilityTypeExp]:
        """Return ability types for this event."""
        return get_event_elements(self.event.id, AbilityTypeExp)


class AbilityTemplateS2WidgetMulti(S2Widget):
    """Represents AbilityTemplateS2WidgetMulti model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[RegistrationTicket]:
        """Return registration tickets for the event."""
        return get_event_elements(self.event.id, AbilityTemplateExp)

    def label_from_instance(self, obj: Any) -> str:
        """Return string representation of the given object."""
        return obj.get_full_name()


class TicketS2WidgetMulti(S2WidgetMulti):
    """Represents TicketS2WidgetMulti model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[RegistrationTicket]:
        """Return registration tickets for the event."""
        return get_event_elements(self.event.id, RegistrationTicket)


class RegistrationSectionS2Widget(S2Widget):
    """Select2 widget for registration sections."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "description__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event for this instance."""
        self.event = event

    def set_applicable(self, applicable: str) -> None:
        """Limit the sections to the ones of a single form."""
        self.applicable = applicable

    def get_queryset(self) -> QuerySet:
        """Return registration sections for the event, of a single form if set."""
        queryset = RegistrationSection.objects.filter(event=self.event)
        if hasattr(self, "applicable"):
            queryset = queryset.filter(applicable=self.applicable)
        return queryset.order_by("order")

    def label_from_instance(self, obj: Any) -> str:
        """Return formatted label for section instance."""
        return str(obj)

    def value_from_datadict(self, data: dict, files: dict, name: str) -> Any:  # noqa: ARG002
        """Get value from form data - expects UUID."""
        return data.get(name)

    def result_from_instance(self, obj: Any, request: Any = None) -> dict:  # noqa: ARG002
        """Override to return UUID instead of ID in select2 results."""
        return {
            "id": str(obj.uuid),
            "text": self.label_from_instance(obj),
        }


class AllowedS2WidgetMulti(S2WidgetMulti):
    """Represents AllowedS2WidgetMulti model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "surname__icontains",
        "nickname__icontains",
        "user__email__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event and compute allowed member IDs from event roles."""
        self.event = event
        # Query event roles with prefetched members
        que = EventRole.objects.filter(event_id=event.id).prefetch_related("members")
        # Extract flattened list of member IDs who have roles in this event
        self.allowed_member_ids = que.values_list("members__id", flat=True)

    def get_queryset(self) -> QuerySet[Member]:
        """Return queryset of members filtered by allowed IDs."""
        return Member.objects.filter(pk__in=self.allowed_member_ids)


class WarehouseContainerS2Widget(S2Widget):
    """Represents WarehouseContainerS2Widget model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "description__icontains",
    ]

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def get_queryset(self) -> QuerySet[WarehouseContainer]:
        """Return warehouse containers for the current association."""
        return WarehouseContainer.objects.filter(association_id=self.association_id)


class WarehouseAreaS2Widget(S2Widget):
    """Represents WarehouseAreaS2Widget model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "description__icontains",
    ]

    def set_event(self, event: Event) -> None:
        """Set the event instance."""
        self.event = event

    def get_queryset(self) -> QuerySet[WarehouseArea]:
        """Return warehouse areas for this event."""
        return get_event_elements(self.event.id, WarehouseArea)


class WarehouseItemS2(S2Widget):
    """Represents WarehouseItemS2 model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "description__icontains",
    ]

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def set_exclude_ids(self, exclude_ids: Any) -> None:
        """Set item IDs to exclude from the queryset."""
        self.exclude_ids = exclude_ids

    def get_queryset(self) -> QuerySet[WarehouseItem]:
        """Return warehouse items filtered by association, optionally excluding some IDs."""
        queryset = WarehouseItem.objects.filter(association_id=self.association_id)
        if getattr(self, "exclude_ids", None):
            queryset = queryset.exclude(id__in=self.exclude_ids)
        return queryset


class WarehouseItemS2WidgetMulti(WarehouseItemS2, S2WidgetMulti):
    """Represents WarehouseItemS2WidgetMulti model."""


class WarehouseItemS2Widget(WarehouseItemS2, S2Widget):
    """Represents WarehouseItemS2Widget model."""


class WarehouseTagS2(S2Widget):
    """Represents WarehouseTagS2 model."""

    search_fields: ClassVar[list] = [
        "name__icontains",
        "description__icontains",
    ]

    def set_association_id(self, association_id: int) -> None:
        """Set the association ID for this widget."""
        self.association_id = association_id

    def get_queryset(self) -> QuerySet[WarehouseTag]:
        """Return warehouse tags filtered by association."""
        return WarehouseTag.objects.filter(association_id=self.association_id)


class WarehouseTagS2WidgetMulti(WarehouseTagS2, S2WidgetMulti):
    """Represents WarehouseTagS2WidgetMulti model."""


class WarehouseTagS2Widget(WarehouseTagS2, S2Widget):
    """Represents WarehouseTagS2Widget model."""


def remove_choice(choices: list[tuple[str, str]], type_to_remove: str) -> list[tuple[str, str]]:
    """Remove a specific choice from a list of choices."""
    filtered_choices = []
    for key, value in choices:
        if key == type_to_remove:
            continue
        filtered_choices.append((key, value))
    return filtered_choices


class RedirectForm(forms.Form):
    """Form for Redirect."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with dynamic slug choices from provided slugs parameter."""
        slugs = self.params = kwargs.pop("slugs")
        super().__init__(*args, **kwargs)

        # Build enumerated choices from slugs list
        cho = [(counter, el) for counter, el in enumerate(slugs)]

        # Add dynamic slug field with enumerated choices
        self.fields["slug"] = forms.ChoiceField(choices=cho, label="Element")


def get_members_queryset(association_id: int) -> QuerySet[Member]:
    """Get queryset of members for an association with accepted status."""
    allowed_statuses = [MembershipStatus.ACCEPTED, MembershipStatus.SUBMITTED, MembershipStatus.JOINED]
    return Member.objects.filter(memberships__association_id=association_id, memberships__status__in=allowed_statuses)


# Name of the global TinyMCE upload handler defined in tinymce-upload.js, which sends the CSRF token
_TINYMCE_CSRF_UPLOAD_HANDLER = "lmTinymceUploadHandler"


class CSRFTinyMCE(TinyMCE):
    """TinyMCE widget with CSRF-aware image upload handler.

    This widget extends the standard TinyMCE widget to include proper CSRF token
    handling for file uploads, preventing 403 Forbidden errors.
    """

    def __init__(self, attrs=None, mce_attrs=None) -> None:  # noqa: ANN001
        """Initialize TinyMCE widget with CSRF-aware upload handler."""
        # Merge custom upload handler with any existing mce_attrs
        mce_attrs = mce_attrs or {}
        mce_attrs["images_upload_handler"] = _TINYMCE_CSRF_UPLOAD_HANDLER

        super().__init__(attrs=attrs, mce_attrs=mce_attrs)


class WritingTinyMCE(CSRFTinyMCE):
    """TinyMCE widget with custom styling for character markers and CSRF upload support."""

    def __init__(self) -> None:
        """Initialize TinyMCE widget with custom styling and CSRF-aware upload handler."""
        mce_attrs = {
            "rows": 20,
            "content_style": ".char-marker { background: yellow !important; }",
        }
        super().__init__(attrs=mce_attrs)

    def render(self, name, value, attrs=None, renderer=None):  # noqa: ANN001, ANN201
        """If running in test mode, do not render tinymce."""
        if getattr(conf_settings, "TINYMCE_DISABLED", False):
            return Textarea(attrs={"rows": 20}).render(name, value, attrs=attrs, renderer=renderer)
        return super().render(name, value, attrs=attrs, renderer=renderer)
