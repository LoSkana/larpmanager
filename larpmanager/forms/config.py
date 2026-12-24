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

from abc import abstractmethod
from enum import IntEnum
from typing import TYPE_CHECKING, Any

from colorfield.forms import ColorField as ColorFormField
from django import forms
from django.core.files.storage import default_storage
from django.core.validators import RegexValidator
from django.forms import Textarea
from django.utils.html import escape, format_html, format_html_join
from django.utils.translation import gettext_lazy as _

from larpmanager.cache.config import SECRET_CONFIGS, reset_element_configs, save_all_element_configs
from larpmanager.forms.base import BaseModelForm
from larpmanager.forms.utils import AssociationMemberS2WidgetMulti, CSRFTinyMCE, get_members_queryset
from larpmanager.models.utils import display_filename, upload_storage_name
from larpmanager.utils.core.validators import FileTypeValidator
from larpmanager.utils.io.media import organization_path
from larpmanager.utils.io.pdf.engine import PDF_FONT_EXTENSIONS, PDF_FONT_TYPES, PDF_PAGE_SIZE_CHOICES
from larpmanager.utils.services.secrets import encrypt_secret

if TYPE_CHECKING:
    from larpmanager.models.base import BaseModel

SECRET_HELP_TEXT = _("It is stored encrypted, leave empty to keep the current one")


class ConfigType(IntEnum):
    """Represents ConfigType model."""

    CHAR = 1
    BOOL = 2
    HTML = 3
    INT = 4
    TEXTAREA = 5
    MEMBERS = 6
    MULTI_BOOL = 7
    CHOICE = 8
    FILE = 9
    COLOR = 10


class MultiCheckboxWidget(forms.CheckboxSelectMultiple):
    """Represents MultiCheckboxWidget model."""

    def render(self, name: str, value: list | None, attrs: dict | None = None, renderer: Any = None) -> str:  # noqa: ARG002
        """Render the checkbox widget as HTML.

        Args:
            name: The name attribute for the input elements
            value: List of selected values, defaults to empty list if None
            attrs: HTML attributes dictionary for the widget
            renderer: Optional renderer (unused in this implementation)

        Returns:
            Safe HTML string containing the rendered checkbox elements

        """
        value = value or []

        # Build list of checkbox elements as tuples for format_html_join
        checkbox_elements = []
        for i, (option_value, option_label) in enumerate(self.choices):
            # Generate unique ID for each checkbox using the base name and index
            checkbox_id = f"{escape(attrs.get('id', name))}_{i}"

            # Check if current option value is in the selected values list
            checked = "checked" if str(option_value) in value else ""

            # Build the complete HTML for this checkbox
            checkbox_elements.append(
                (
                    name,
                    option_value,
                    checkbox_id,
                    checked,
                    checkbox_id,
                    option_label,
                ),
            )

        # Use format_html_join to safely generate the HTML
        return format_html_join(
            "\n",
            '<div class="feature_checkbox"><input type="checkbox" name="{}" value="{}" id="{}" {}> <label for="{}">{}</label></div>',
            checkbox_elements,
        )


class ConfigForm(BaseModelForm):
    """Form for Config."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the form with configuration fields and custom elements.

        Args:
            *args: Variable length argument list passed to parent class.
            **kwargs: Arbitrary keyword arguments passed to parent class.

        """
        super().__init__(*args, **kwargs)

        # Set up initial configurations
        self.collect_configs()

        # Restrict sections to a demo type's allow-list, if any, and auto-open them
        self._filter_fields_by_demo_type()

        # Get all element configurations and add custom fields
        res = self._get_all_element_configs()
        for el in self.config_fields:
            self._add_custom_field(el, res)

        # If in frame mode with a specific section, remove fields from other sections
        if self.params.get("frame") and self.jump_section:
            self._filter_fields_by_section()

    def collect_configs(self) -> None:
        """Reset the configuration state and fill config_fields from set_configs."""
        self.config_fields = []
        self._section = None
        self._section_slug = None
        self.jump_section = None
        self.set_configs()

    @abstractmethod
    def set_configs(self) -> None:
        """No-op method placeholder."""

    def _filter_fields_by_section(self) -> None:
        """Remove all fields that don't belong to jump_section when in frame mode.

        This method filters out configuration fields from other sections when
        the form is being displayed in a modal frame focused on a specific section.

        Side effects:
            - Removes fields from self.fields that don't belong to jump_section
            - Updates self.sections to only contain fields from jump_section
            - Updates self.config_fields to only contain configs from jump_section
            - Sets show_sections to True to auto-open the section

        """
        # Filter config_fields to keep only those in the target section
        self.config_fields = [cf for cf in self.config_fields if cf["section"] == self.jump_section]

        # Get keys of fields to keep
        fields_to_keep = {cf["key"] for cf in self.config_fields}

        # Remove fields not in the target section
        fields_to_remove = [key for key in self.fields if key not in fields_to_keep]
        for key in fields_to_remove:
            del self.fields[key]

        # Update sections dict to only contain fields from target section
        if hasattr(self, "sections"):
            self.sections = {k: v for k, v in self.sections.items() if v == self.jump_section}

        # Auto-open the section in frame mode
        self.show_sections = True

        # Flag to hide section headers in frame mode
        self.hide_section_headers = True

    def set_section(self, section_slug: str, section_name: str) -> None:
        """Set the current section for grouping configuration fields."""
        self._section = section_name
        self._section_slug = section_slug
        if self.params.get("jump_section", "") == section_slug:
            self.jump_section = section_name

    def _filter_fields_by_demo_type(self) -> None:
        """Restrict config sections to a demo type's allow-list, if any, and auto-open them."""
        allowed_config = self.params.get("demo_allowed_config")
        if not allowed_config:
            return
        self.config_fields = [cf for cf in self.config_fields if cf["section_slug"] in allowed_config]
        self.show_sections = True

    def add_configs(
        self,
        configuration_key: str,
        config_type: ConfigType,
        field_label: str,
        field_help_text: str,
        extra_data: Any = None,
    ) -> None:
        """Add a configuration field to be rendered in the form.

        Args:
            configuration_key: Configuration key name
            config_type: Type of configuration field (ConfigType enum)
            field_label: Display label for the field
            field_help_text: Help text to show with the field
            extra_data: Additional data for specific field types

        Side effects:
            Appends field definition to config_fields list

        """
        self.config_fields.append(
            {
                "key": configuration_key,
                "type": config_type,
                "section": self._section,
                "section_slug": self._section_slug,
                "label": field_label,
                "help_text": field_help_text,
                "extra": extra_data,
            },
        )

    def save(self, commit: bool = True) -> BaseModel:  # noqa: FBT001, FBT002
        """Save the form instance with configuration values.

        Args:
            commit: Whether to save the instance to the database immediately.
                   Defaults to True.

        Returns:
            The saved model instance.

        """
        # Save the parent form instance
        instance = super().save(commit=commit)

        # Collect configuration values from custom fields
        config_values = {}
        for el in self.config_fields:
            self._get_custom_field(el, config_values)

        # Save all collected configuration values to the config target
        config_target = self._get_config_save_target(instance)
        save_all_element_configs(config_target, config_values)

        # Reset configuration cache for the config target
        # noinspection PyProtectedMember
        reset_element_configs(config_target.id, config_target._meta.model_name.lower())  # noqa: SLF001

        # Final save to persist all changes
        instance.save()

        return instance

    def _get_config_save_target(self, instance: BaseModel) -> BaseModel:
        """Return the object configs should be saved to. Override to redirect."""
        return instance

    def _get_custom_field(self, field_definition: dict, result_dict: dict) -> None:
        """Extract and format configuration field value from form data.

        Args:
            field_definition: Configuration field definition
            result_dict: Dictionary to store extracted values

        Side effects:
            Updates result_dict dictionary with formatted field value

        """
        field_key = field_definition["key"]

        field_value = self.cleaned_data[field_key]
        if field_value is None:
            return

        # Secrets are stored encrypted, keeping the existing value if left empty
        if field_key in SECRET_CONFIGS:
            secret = field_value.strip()
            if secret:
                result_dict[field_key] = encrypt_secret(self._get_config_association_id(), secret)
            return

        if field_definition["type"] == ConfigType.FILE:
            result_dict[field_key] = self._store_config_file(field_value, self.instance)
            return

        if field_definition["type"] == ConfigType.MEMBERS:
            field_value = ",".join([str(member.id) for member in field_value])
        else:
            field_value = str(field_value)
            # Rich text may contain links
            if field_definition["type"] != ConfigType.HTML:
                field_value = field_value.replace(r"//", r"/")

        result_dict[field_key] = field_value

    def _get_config_association_id(self) -> int:
        """Return the id of the organization the configuration belongs to."""
        return getattr(self.instance, "association_id", None) or self.instance.pk

    @staticmethod
    def _store_config_file(field_value: Any, owner: Any = None) -> str:
        """Store an uploaded config file and return its storage path.

        Args:
            field_value: Uploaded file, the previously stored path when unchanged,
                or a falsy value when the file was cleared.
            owner: Instance the configuration belongs to, used to store the file below its organization.

        Returns:
            Storage path of the file, empty string when cleared.

        """
        # File cleared by the user
        if not field_value:
            return ""

        # Unchanged: the field echoed back the stored path
        if isinstance(field_value, str):
            return field_value

        # New upload: save it on the default storage
        return default_storage.save(
            organization_path(upload_storage_name("element_config", field_value.name), owner), field_value
        )

    @staticmethod
    def _get_form_field(field_type: ConfigType, label: str, help_text: str, extra: Any = None) -> forms.Field | None:
        """Create appropriate Django form field based on configuration type.

        Args:
            field_type:  Type of configuration field that determines which Django form field to create
            label: Human-readable label text displayed for the form field
            help_text: Descriptive text shown to help users understand the field purpose
            extra:Additional configuration data specific to certain field types (e.g., choices for MULTI_BOOL)

        Returns:
            forms.Field or None: Django form field instance matching the specified type, or None if field_type is unknown

        Notes:
            Supported field types include CHAR, BOOL, HTML, INT, TEXTAREA, MEMBERS, and MULTI_BOOL.
            The MEMBERS type requires extra parameter to contain association data for queryset filtering.

        """
        # Map each configuration type to its corresponding Django form field factory
        field_type_to_form_field = {
            # Basic text input field for short strings, with optional validators from extra
            ConfigType.CHAR: lambda: forms.CharField(
                label=label, help_text=help_text, required=False, validators=extra or []
            ),
            # Checkbox field with custom styling for boolean values
            ConfigType.BOOL: lambda: forms.BooleanField(
                label=label,
                help_text=help_text,
                required=False,
                widget=forms.CheckboxInput(attrs={"class": "checkbox_single"}),
            ),
            # Rich text editor field for HTML content
            ConfigType.HTML: lambda: forms.CharField(
                label=label,
                widget=CSRFTinyMCE(),
                help_text=help_text,
                required=False,
            ),
            # Numeric input field with integer validation
            ConfigType.INT: lambda: forms.IntegerField(label=label, help_text=help_text, required=False),
            # Multi-line text area for longer text content
            # `extra` is either a plain max_length int, or a dict {"max_length": int, "validators": [...]}
            ConfigType.TEXTAREA: lambda: forms.CharField(
                label=label,
                widget=Textarea(attrs={"rows": 5}),
                help_text=help_text,
                required=False,
                max_length=extra.get("max_length") if isinstance(extra, dict) else extra,
                validators=extra.get("validators", []) if isinstance(extra, dict) else [],
            ),
            # Multi-select field for choosing association members
            ConfigType.MEMBERS: lambda: forms.ModelMultipleChoiceField(
                label=label,
                queryset=get_members_queryset(extra),
                widget=AssociationMemberS2WidgetMulti,
                required=False,
                help_text=help_text,
            ),
            # Multiple checkbox field for selecting multiple boolean options
            ConfigType.MULTI_BOOL: lambda: forms.MultipleChoiceField(
                label=label,
                choices=extra,
                widget=MultiCheckboxWidget,
                required=False,
                help_text=help_text,
            ),
            # File upload field, whose storage path is kept in the config value
            ConfigType.FILE: lambda: forms.FileField(
                label=label,
                help_text=help_text,
                required=False,
                widget=forms.ClearableFileInput(),
                validators=extra.get("validators", []) if isinstance(extra, dict) else [],
            ),
            # Color picker field, empty when no color is chosen
            ConfigType.COLOR: lambda: ColorFormField(label=label, help_text=help_text, required=False),
            # Dropdown select field for single choice from a list
            ConfigType.CHOICE: lambda: forms.ChoiceField(
                label=label,
                choices=extra,
                required=False,
                help_text=help_text,
            ),
        }

        # Get the factory function for the specified field type
        field_factory_function = field_type_to_form_field.get(ConfigType(field_type))
        # Create and return the form field instance, or None if type is unsupported
        return field_factory_function() if field_factory_function else None

    def _add_custom_field(self, config: dict, configuration_values: dict) -> None:
        """Add a custom configuration field to the form.

        Args:
            config : dict
                Configuration field definition containing 'key', 'type', 'label',
                'help_text', 'section', and optionally 'extra'
            configuration_values : dict
                Dictionary of existing configuration values

        This method has side effects:
            - Adds field to form.fields and sets initial values
            - Updates sections mapping for UI organization
            - Initializes custom_field list if not present

        """
        # Extract key and initial value from configuration
        field_key = config["key"]
        initial_value = str(configuration_values[field_key]) if field_key in configuration_values else None

        # Initialize custom_field list if it doesn't exist
        if not hasattr(self, "custom_field"):
            self.custom_field = []
        self.custom_field.append(field_key)

        # Get field type and extra configuration for specific field types
        field_type = config["type"]
        extra_config = (
            config["extra"]
            if field_type
            in [
                ConfigType.MEMBERS,
                ConfigType.MULTI_BOOL,
                ConfigType.CHAR,
                ConfigType.CHOICE,
                ConfigType.TEXTAREA,
                ConfigType.FILE,
            ]
            else None
        )

        # Create and add the form field
        self.fields[field_key] = self._get_form_field(field_type, config["label"], config["help_text"], extra_config)

        # Secrets are never shown back
        if field_key in SECRET_CONFIGS:
            initial_value = None
            self.fields[field_key].widget = forms.PasswordInput(
                render_value=False, attrs={"autocomplete": "new-password"}
            )

        # Show a link to the currently stored file
        if field_type == ConfigType.FILE and initial_value:
            self.fields[field_key].help_text = format_html(
                '{} <a href="{}" target="_blank">{}</a>',
                config["help_text"],
                default_storage.url(initial_value),
                display_filename(initial_value),
            )

        # Configure widget for MEMBERS field type
        if field_type == ConfigType.MEMBERS:
            self.configure_field_association(field_key, config["extra"])
            if initial_value:
                initial_value = [s.strip() for s in initial_value.split(",")]

        # Initialize sections dictionary and set field section
        if not hasattr(self, "sections"):
            self.sections = {}
        self.sections["id_" + field_key] = config["section"]

        # Set initial value with type conversion for boolean fields
        if initial_value:
            if field_type == ConfigType.BOOL:
                initial_value = initial_value == "True"
            self.initial[field_key] = initial_value

    def _get_all_element_configs(self) -> dict[str, str]:
        """Get all existing configuration values for the instance."""
        config_mapping = {}
        if self.instance.pk:
            for config in self.instance.configs.all():
                config_mapping[config.name] = config.value
        return config_mapping


class PdfStyleConfigMixin:
    """Add to a ConfigForm the options defining the styling of the generated PDF."""

    def add_pdf_style_configs(self, *, handout: bool = False) -> None:
        """Add the page layout, background, fonts, sizes and colors options of the PDF.

        Args:
            handout: Whether the PDF is a handout, instead of a character sheet.

        """
        self.set_section("pdf", "PDF")

        # Page format of the generated sheets
        self.add_configs(
            "pdf_page_size",
            ConfigType.CHOICE,
            _("Page size"),
            _("Format of the generated pages."),
            extra_data=PDF_PAGE_SIZE_CHOICES,
        )

        # Page margin, in centimeters
        self.add_configs(
            "pdf_margin",
            ConfigType.CHAR,
            _("Page margin"),
            _("Empty space left on each side of the page, in centimeters."),
            extra_data=[RegexValidator(r"^\d{1,2}(\.\d{1,2})?$", _("Insert a number of centimeters, like 2 or 1.5"))],
        )

        # Automatic header, with organization, character (or handout) and event name
        self.add_configs(
            "pdf_header",
            ConfigType.BOOL,
            _("Header"),
            _("Show on top of each page the name of the organization, of the handout and of the event.")
            if handout
            else _("Show on top of each page the name of the organization, of the character and of the event."),
        )

        # Automatic footer, with event name and page numbers
        self.add_configs(
            "pdf_footer",
            ConfigType.BOOL,
            _("Footer"),
            _("Show on bottom of each page the name of the event, and the page number."),
        )

        # Background image, stretched over the whole page
        self.add_configs(
            "pdf_background",
            ConfigType.FILE,
            _("Background image"),
            _("Image applied as background, expanded to cover the whole page."),
            extra_data={
                "validators": [
                    FileTypeValidator(
                        ["image/jpeg", "image/png", "image/gif", "image/webp"],
                        allowed_extensions=(".jpg", ".jpeg", ".png", ".gif", ".webp"),
                    ),
                ],
            },
        )

        # Font applied to the titles
        self.add_configs(
            "pdf_font_title",
            ConfigType.FILE,
            _("Title font"),
            _("Font file (TTF) applied to the titles.")
            if handout
            else _("Font file (TTF) applied to the name of the character, and to the titles."),
            extra_data={"validators": [FileTypeValidator(PDF_FONT_TYPES, allowed_extensions=PDF_FONT_EXTENSIONS)]},
        )

        # Font applied to the text
        self.add_configs(
            "pdf_font_text",
            ConfigType.FILE,
            _("Text font"),
            _("Font file (TTF) applied to all the other text."),
            extra_data={"validators": [FileTypeValidator(PDF_FONT_TYPES, allowed_extensions=PDF_FONT_EXTENSIONS)]},
        )

        # Sizes of the text, in percent of the standard one
        self.add_configs(
            "pdf_size_title",
            ConfigType.INT,
            _("Title size"),
            _("Size of the titles, in percent (100 is the standard size).")
            if handout
            else _("Size of the name of the character, and of the titles, in percent (100 is the standard size)."),
        )

        self.add_configs(
            "pdf_size_text",
            ConfigType.INT,
            _("Text size"),
            _("Size of all the other text, in percent (100 is the standard size)."),
        )

        # Colors of the various elements of the page
        self.add_configs(
            "pdf_color_title",
            ConfigType.COLOR,
            _("Title color"),
            _("Color of the titles.") if handout else _("Color of the name of the character, and of the titles."),
        )

        self.add_configs(
            "pdf_color_text",
            ConfigType.COLOR,
            _("Text color"),
            _("Color of all the other text."),
        )

        self.add_configs(
            "pdf_color_link",
            ConfigType.COLOR,
            _("Link color"),
            _("Color of the links."),
        )

        self.add_configs(
            "pdf_color_bold",
            ConfigType.COLOR,
            _("Highlight color"),
            _("Color of the text in bold."),
        )

        self.add_configs(
            "pdf_color_border",
            ConfigType.COLOR,
            _("Separator color"),
            _("Color of the lines under the header, and over the footer.")
            if handout
            else _("Color of the lines under the header, over the footer, and separating the sections."),
        )
