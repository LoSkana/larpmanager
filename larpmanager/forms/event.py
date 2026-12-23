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

import re
from collections.abc import Collection
from typing import Any, ClassVar

from django import forms
from django.conf import settings as conf_settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.forms import Textarea
from django.utils.translation import gettext_lazy as _, pgettext

from larpmanager.cache.config import (
    get_association_config,
    get_event_config,
    is_event_config_own_child,
    is_event_config_set,
    reset_event_configs,
    save_all_element_configs,
    save_single_config,
)
from larpmanager.cache.feature import clear_event_features_cache, get_event_features, reset_association_features
from larpmanager.cache.question import get_cached_writing_questions
from larpmanager.forms.association import ExePreferencesForm
from larpmanager.forms.base import THEME_HELP_TEXT, AppearanceTheme, BaseModelCssForm, BaseModelForm
from larpmanager.forms.config import ConfigForm, ConfigType, PdfStyleConfigMixin
from larpmanager.forms.feature import FeatureForm, QuickSetupForm
from larpmanager.forms.utils import (
    AssociationMemberS2WidgetMulti,
    CampaignS2Widget,
    DatePickerInput,
    DateTimePickerInput,
    EventS2Widget,
    SlugFormMixin,
    SlugInput,
    TemplateS2Widget,
    WritingTinyMCE,
    prepare_permissions_role,
    remove_choice,
    save_permissions_role,
    validate_css,
)
from larpmanager.forms.widgets import DescriptionRadioSelect
from larpmanager.models.access import EventPermission, EventRole, RoleInvite
from larpmanager.models.association import Association
from larpmanager.models.base import Feature
from larpmanager.models.event import (
    DevelopStatus,
    Event,
    EventButton,
    EventConfig,
    EventText,
    EventTextType,
    ProgressStep,
    RegistrationStatus,
    Run,
)
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionApplicable,
    QuestionVisibility,
    WritingQuestion,
    WritingQuestionType,
    _get_writing_elements,
    _get_writing_mapping,
)
from larpmanager.models.utils import generate_id
from larpmanager.utils.auth.permission import has_event_permission
from larpmanager.utils.core.copy_class import copy_class
from larpmanager.utils.publication.ildb import (
    MAX_LATITUDE,
    MAX_LONGITUDE,
    PromotionAccommodation,
    PromotionAccommodationType,
    PromotionEventType,
    PromotionLanguage,
    PromotionMeals,
    PromotionMood,
    PromotionSetting,
)
from larpmanager.utils.registrations.context import _get_registration_fields
from larpmanager.utils.registrations.shared_requests import (
    get_copied_config_ids,
    get_owner_candidates,
    get_requests_owner_error,
)


class EventCharactersPdfForm(PdfStyleConfigMixin, ConfigForm):
    """Form for configuring PDF export settings for event characters."""

    class Meta:
        model = Event
        fields = ()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the instance with cancellation prevention."""
        # Initialize parent class with all provided arguments
        super().__init__(*args, **kwargs)

        # Set flag to prevent cancellation operations on this instance
        self.prevent_canc: bool = True

    def set_configs(self) -> None:
        """Configure PDF-related settings for the application.

        Sets up the PDF configuration section with the page layout options
        (size, margins, header and footer), the uploads of background image
        and fonts, the colors of the text, and as last option the free CSS
        code to customize anything else.
        """
        self.add_pdf_style_configs()

        # Free CSS code, applied after all the other options, to customize anything else
        self.add_configs(
            "page_css",
            ConfigType.TEXTAREA,
            "CSS",
            _("The CSS code to customize PDF printing."),
            extra_data={"max_length": 50000, "validators": [validate_css]},
        )


class OrgaEventForm(SlugFormMixin, BaseModelForm):
    """Form for managing general event settings and basic configuration."""

    page_title = _("Event")

    page_info = _("Edit the basic settings of this event")

    load_templates: ClassVar[list] = ["event"]

    class Meta:
        model = Event
        fields = (
            "name",
            "slug",
            "tagline",
            "where",
            "authors",
            "description",
            "genre",
            "visible",
            "max_pg",
            "max_waiting",
            "max_filler",
            "website",
            "parent",
            "association",
        )

        widgets: ClassVar[dict] = {"slug": SlugInput, "parent": CampaignS2Widget, "description": WritingTinyMCE}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize event form with field configuration based on context.

        Configures form fields dynamically based on activated features and
        whether the event is being created or edited. Removes unnecessary
        fields from the form when corresponding features are disabled.

        Args:
            *args: Positional arguments passed to parent form class
            **kwargs: Keyword arguments passed to parent form class, including
                     'params' with feature configuration and context data

        Side effects:
            - Modifies form fields by deleting disabled feature fields
            - Sets prevent_canc flag to prevent cancellation
            - Configures campaign parent field widget

        """
        super().__init__(*args, **kwargs)

        # Prevent cancellation for non-executive users
        if "exe" not in self.params:
            self.prevent_canc = True

        # Slug cannot be changed after event creation
        if self.instance.pk:
            self.delete_field("slug")

        # Build list of fields to delete based on disabled features
        # Check each display-related feature and mark fields for removal if disabled
        dl = [
            s
            for s in ["visible", "website", "tagline", "where", "authors", "genre"]
            if s not in self.params.get("features")
        ]

        if "lite_mode" in self.params and self.params.get("lite_mode"):
            dl.append("description")

        # Initialize campaign parent selection and add to deletion list if disabled
        self.init_campaign(dl)

        # Add waiting list configuration field if feature is disabled
        if "waiting" not in self.params.get("features"):
            dl.append("max_waiting")

        # Add filler list configuration field if feature is disabled
        if "filler" not in self.params.get("features"):
            dl.append("max_filler")

        # Remove all marked fields from the form
        for m in dl:
            self.delete_field(m)

    def init_campaign(self, disabled_fields: list) -> None:
        """Initialize campaign field by setting association and exclusions."""
        # Exclude current instance if editing, then set association and queryset for parent widget
        if self.instance and self.instance.pk:
            self.fields["parent"].widget.set_exclude(self.instance.pk)
        self.configure_field_association("parent", self.params.get("association_id"))

        # Remove parent field if campaign feature disabled or no parent options available
        if "campaign" not in self.params.get("features") or not self.fields["parent"].widget.get_queryset().count():
            disabled_fields.append("parent")
            return

    def clean_parent(self) -> Event | None:
        """Reject the event itself and events already in a campaign as parent (campaigns are one level deep)."""
        parent = self.cleaned_data.get("parent")
        if not parent:
            return parent
        if self.instance.pk and parent.pk == self.instance.pk:
            raise ValidationError(_("An event cannot be its own campaign parent"))
        if parent.parent_id:
            raise ValidationError(_("The selected event is already part of a campaign"))
        return parent

    def slug_scope(self) -> QuerySet:
        """Return the events of this association, among which the slug must be unique."""
        return Event.objects.filter(association_id=self.params.get("association_id"))

    def reserved_slugs(self) -> Collection[str]:
        """Return the static URL prefixes, that cannot be used as slugs."""
        return getattr(conf_settings, "STATIC_PREFIXES", ())


class OrgaFeatureForm(FeatureForm):
    """Form for selecting and managing event features."""

    page_title = _("Event features")

    page_info = _(
        "Enable or disable features for this event and all its runs; click a feature name to read its description"
    )

    load_js: ClassVar[list] = ["feature-search"]

    class Meta:
        model = Event
        fields: ClassVar[list] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and features."""
        super().__init__(*args, **kwargs)
        source = self.instance.parent if self.instance.parent_id else self.instance
        self._init_features(is_association=False, source=source)

    def save(self, commit: bool = True) -> Event:  # noqa: FBT001, FBT002, ARG002
        """Save the form instance and update event features cache."""
        instance: Event = super().save(commit=False)

        # Save features to parent if campaign child, otherwise to self
        target = instance.parent if instance.parent_id else instance
        self._save_features(target)

        clear_event_features_cache(target.id)

        return instance


class OrgaConfigForm(ConfigForm):
    """Form for configuring event-specific settings and feature options."""

    page_title = _("Event Configuration")

    page_info = _("View and adjust configuration options for each feature activated on this event")

    section_replace = True

    load_js: ClassVar[list] = ["config-search"]

    class Meta:
        model = Event
        fields = ()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and prevent registration cancellation."""
        super().__init__(*args, **kwargs)
        self.prevent_canc = True

    def clean(self) -> dict:
        """Validate the event chosen to handle the signup requests."""
        cleaned_data = super().clean()
        if "signup_requests_owner" in cleaned_data:
            error = get_requests_owner_error(
                self.instance,
                cleaned_data["signup_requests_owner"],
                self.initial.get("signup_requests_owner"),
                context=self.params,
            )
            if error:
                self.add_error("signup_requests_owner", error)
        self._clean_easyverein_project(cleaned_data)
        return cleaned_data

    def _clean_easyverein_project(self, cleaned_data: dict) -> None:
        """Check that the EasyVerein booking project exists; an unreachable EasyVerein does not block saving."""
        short = str(cleaned_data.get("easyverein_project") or "").strip()
        if not short or short == str(self.initial.get("easyverein_project") or "").strip():
            return
        # Imported here: the EasyVerein services import the PDF utilities, which import the forms
        from larpmanager.utils.services.easyverein.client import EasyvereinClient, EasyvereinError  # noqa: PLC0415
        from larpmanager.utils.services.easyverein.invoice import find_booking_project_id  # noqa: PLC0415

        try:
            project_id = find_booking_project_id(
                EasyvereinClient(self.instance.association_id, interactive=True), short
            )
        except EasyvereinError:
            return
        if not project_id:
            self.add_error("easyverein_project", _("No EasyVerein project has this short name"))

    def save(self, commit: bool = True) -> Event:  # noqa: FBT001, FBT002
        """Save configs to their target, and the ones owned by each campaign event to the event itself."""
        instance = super().save(commit=commit)

        own_values = {}
        for field_definition in self.config_fields:
            if is_event_config_own_child(field_definition["key"]):
                super()._get_custom_field(field_definition, own_values)

        if own_values:
            save_all_element_configs(instance, own_values)
            reset_event_configs(instance.id)

        return instance

    def _get_custom_field(self, field_definition: dict, result_dict: dict) -> None:
        """Leave the configs owned by each campaign event out of the ones saved to the config target."""
        if not is_event_config_own_child(field_definition["key"]):
            super()._get_custom_field(field_definition, result_dict)

    def _get_config_save_target(self, instance: Any) -> Any:
        """Save configs to parent event if one exists, otherwise to the event itself."""
        return instance.parent if instance.parent_id else instance

    def _get_all_element_configs(self) -> dict[str, str]:
        """Read configs from parent event if one exists, so displayed values match runtime behavior."""
        source = self.instance.parent if self.instance.parent_id else self.instance
        config_mapping = {}
        if source.pk:
            for config in source.configs.all():
                config_mapping[config.name] = config.value

        if self.instance.parent_id:
            config_mapping = {
                name: value for name, value in config_mapping.items() if not is_event_config_own_child(name)
            }
            for config in self.instance.configs.all():
                if is_event_config_own_child(config.name):
                    config_mapping[config.name] = config.value

        return config_mapping

    def set_configs(self) -> None:
        """Configure form fields for event settings and features."""
        # 1. Appearance
        self.set_config_display()
        self.set_config_gallery()
        self.set_config_cover()

        # 2. Tickets
        self.set_config_tickets()

        # 3. Registrations
        self.set_config_reg_form()

        # 4. Characters
        self.set_config_writing()
        self.set_config_campaign()
        self.set_config_experience()
        self.set_config_user_character()
        self.set_config_char_form()
        self.set_config_custom()
        self.set_config_casting()
        self.set_config_guild()
        self.set_config_relationships()

        # 5. Miscellanea
        self.set_config_accounting()

        self.set_config_easyverein()

        # 6. Email and communications
        self.set_config_email()
        self.set_config_custom_mail()
        self.set_config_mattermost()

        # 7. Ensemble
        self.set_config_ensemble()

    def set_config_display(self) -> None:
        """Configure visualisation settings for the event management page."""
        self.set_section("visualisation", _("Display"))

        show_shortcuts_label = _("Show shortcuts")
        show_shortcuts_help_text = _(
            "If enabled, automatically show shortcuts on mobile.",
        )
        self.add_configs("show_shortcuts_mobile", ConfigType.BOOL, show_shortcuts_label, show_shortcuts_help_text)

        export_label = _("Export")
        export_help_text = _(
            "If enabled, allows characters and registrations to be exported to an easily readable page."
        )
        self.add_configs("show_export", ConfigType.BOOL, export_label, export_help_text)

        collapse_min_label = _("Collapse options minimum")
        collapse_min_help_text = _(
            "Indicate the minimum number of options a form field must have to hide the unselected ones "
            "behind the 'Show other options' link; if empty, the default of 5 is used."
        )
        self.add_configs("collapse_options_min", ConfigType.INT, collapse_min_label, collapse_min_help_text)

        limitations_label = _("Show availability")
        limitations_help_text = _(
            "If enabled, show players a page with the remaining spots for tickets, options and discounts "
            "that have a limited number."
        )
        self.add_configs("show_limitations", ConfigType.BOOL, limitations_label, limitations_help_text)

    def set_config_cover(self) -> None:
        """Configure character cover image settings."""
        if "cover" in self.params.get("features"):
            self.set_section("cover", _("Character cover"))
            field_label = _("Use full-size image")
            field_help_text = _("If enabled, displays the original full-sized image instead of the thumbnail version.")
            self.add_configs("cover_orig", ConfigType.BOOL, field_label, field_help_text)

    def set_config_email(self) -> None:
        """Configure email notification settings."""
        self.set_section("email", _("Email notifications"))
        disable_assignment_label = _("Disable assignment")
        disable_assignment_help_text = _(
            "If enabled, does not send a notification to the participant when a character is assigned.",
        )
        self.add_configs("mail_character", ConfigType.BOOL, disable_assignment_label, disable_assignment_help_text)

    def set_config_mattermost(self) -> None:
        """Configure the Mattermost team of the event."""
        if "mattermost" not in self.params.get("features"):
            return

        self.set_section("mattermost", "Mattermost")

        field_label = _("Team")
        field_help_text = _(
            "Name of the Mattermost team (as in its address) that participants with a confirmed "
            "registration join. The channels are set in each ticket."
        )
        self.add_configs("mattermost_team", ConfigType.CHAR, field_label, field_help_text)

    def set_config_custom_mail(self) -> None:
        """Configure custom mail server settings."""
        if "custom_mail" in self.params.get("features"):
            self.set_section("custom_mail_server", _("Customised mail server"))
            field_help_text = ""

            field_label = "TLD"
            self.add_configs("mail_server_use_tls", ConfigType.BOOL, field_label, field_help_text)

            field_label = "Host Address"
            self.add_configs("mail_server_host", ConfigType.CHAR, field_label, field_help_text)

            field_label = "Port"
            self.add_configs("mail_server_port", ConfigType.INT, field_label, field_help_text)

            field_label = "Username"
            self.add_configs("mail_server_host_user", ConfigType.CHAR, field_label, field_help_text)

            field_label = "Password"
            self.add_configs("mail_server_host_password", ConfigType.CHAR, field_label, field_help_text)

    def set_config_ensemble(self) -> None:
        """Configure ensemble character learning page settings."""
        if "ensemble" not in self.params.get("features"):
            return

        self.set_section("ensemble", _("Ensemble"))

        self.add_configs(
            "ensemble_show_player",
            ConfigType.BOOL,
            _("Show player name"),
            _("If enabled, shows the player's name alongside their character."),
        )

        self.add_configs(
            "ensemble_default_mode",
            ConfigType.CHOICE,
            _("Default view mode"),
            _("The initial display mode when opening the ensemble page."),
            extra_data=[("book", _("Book")), ("cards", _("Cards")), ("compact", _("Compact list"))],
        )

    def set_config_tickets(self) -> None:
        """Configure ticket tiers and registration sub-features."""
        self.set_section("tickets", _("Tickets"))

        staff_ticket_label = "Staff"
        staff_ticket_help_text = _("If enabled, allow ticket tier: Staff.")
        self.add_configs("ticket_staff", ConfigType.BOOL, staff_ticket_label, staff_ticket_help_text)

        npc_ticket_label = "NPC"
        npc_ticket_help_text = _("If enabled, allow ticket tier: NPC.")
        self.add_configs("ticket_npc", ConfigType.BOOL, npc_ticket_label, npc_ticket_help_text)

        collaborator_ticket_label = "Collaborator"
        collaborator_ticket_help_text = _("If enabled, allow ticket tier: Collaborator.")
        self.add_configs(
            "ticket_collaborator",
            ConfigType.BOOL,
            collaborator_ticket_label,
            collaborator_ticket_help_text,
        )

        seller_ticket_label = "Seller"
        seller_ticket_help_text = _("If enabled, allow ticket tier: Seller.")
        self.add_configs("ticket_seller", ConfigType.BOOL, seller_ticket_label, seller_ticket_help_text)

        audience_ticket_label = "Audience"
        audience_ticket_help_text = _("If enabled, allow ticket tier: Audience.")
        self.add_configs("ticket_audience", ConfigType.BOOL, audience_ticket_label, audience_ticket_help_text)

        sold_label = _("Show sold tickets")
        sold_help_text = _(
            "If enabled, show on the event page the total number of tickets sold, plus the number sold "
            "for each enabled ticket."
        )
        self.add_configs("ticket_sold", ConfigType.BOOL, sold_label, sold_help_text)

        if "reduced" in self.params["features"]:
            self.set_section("reduced", _("Patron / Reduced"))
            reduced_ratio_label = "Ratio"
            reduced_ratio_help_text = _(
                "The ratio between reduced and patron tickets, multiplied by 10. "
                "Example: 10 -> 1 reduced ticket for 1 patron ticket. 20 -> 2 reduced tickets for "
                "1 patron ticket. 5 -> 1 reduced ticket for 2 patron tickets",
            )
            self.add_configs("reduced_ratio", ConfigType.INT, reduced_ratio_label, reduced_ratio_help_text)

            reduced_unpaid_label = _("Count unpaid tickets")
            reduced_unpaid_help_text = _(
                "If enabled, patron tickets not yet paid are also counted in the ratio. "
                "If disabled, only patron tickets with at least one payment are counted."
            )
            self.add_configs("reduced_unpaid", ConfigType.BOOL, reduced_unpaid_label, reduced_unpaid_help_text)

        if "filler" in self.params["features"]:
            self.set_section("filler", _("Reserve"))
            filler_free_registration_label = _("Allow reserve signup anytime")
            filler_free_registration_help_text = _(
                "If enabled, participants can sign up for the reserve list at any time. "
                "If disabled, reserve signups open only after the event capacity is reached."
            )
            self.add_configs(
                "filler_always",
                ConfigType.BOOL,
                filler_free_registration_label,
                filler_free_registration_help_text,
            )

        if "lottery" in self.params["features"]:
            self.set_section("lottery", _("Lottery"))

            lottery_num_draws_label = _("Number of extractions")
            lottery_num_draws_help_text = _("Number of tickets to be drawn.")
            self.add_configs("lottery_num_draws", ConfigType.INT, lottery_num_draws_label, lottery_num_draws_help_text)

            lottery_conversion_ticket_label = _("Conversion ticket")
            lottery_conversion_ticket_help_text = _("Name of the ticket into which to convert.")
            self.add_configs(
                "lottery_ticket",
                ConfigType.CHAR,
                lottery_conversion_ticket_label,
                lottery_conversion_ticket_help_text,
            )

    def set_config_gallery(self) -> None:
        """Configure gallery settings for event forms."""
        if "character" not in self.params.get("features"):
            return

        self.set_section("gallery", _("Gallery"))

        label = _("Require login")
        help_text = _("If enabled, the characters will not be displayed to those not logged in to the system.")
        self.add_configs("gallery_hide_login", ConfigType.BOOL, label, help_text)

        label = _("Require registration")
        help_text = _(
            "If enabled, the characters will not be displayed to those who are not registered to the event.",
        )
        self.add_configs("gallery_hide_signup", ConfigType.BOOL, label, help_text)

        if "character" in self.params.get("features"):
            label = _("Hide unassigned characters")
            help_text = _(
                "If enabled, does not show characters in the gallery who have not been assigned a participant.",
            )
            self.add_configs("gallery_hide_uncasted_characters", ConfigType.BOOL, label, help_text)

            label = _("Hide participants without a character")
            help_text = _(
                "If enabled, does not show participants in the gallery who have not been assigned a character.",
            )
            self.add_configs("gallery_hide_uncasted_players", ConfigType.BOOL, label, help_text)

    def set_config_reg_form(self) -> None:
        """Configure registration form settings and display options.

        Sets up configuration fields for registration form display,
        grouping options, and participant visibility settings.

        This method creates a configuration section for registration-related
        settings and adds various boolean configuration options that control
        how registration forms are displayed and processed.
        """
        # Create the registration configuration section
        self.set_section("registrations", _("Registrations"))

        # Configure table grouping behavior
        grouping_label = _("Disable grouping")
        grouping_help_text = _(
            "If enabled, all registrations are displayed in a single table rather than being separated by type.",
        )
        self.add_configs("registration_no_grouping", ConfigType.BOOL, grouping_label, grouping_help_text)

        # Configure staff visibility permissions for registration questions
        allowed_label = _("Allowed")
        allowed_help_text = _(
            "If enabled, lets you set which staff members may see participants' answers to each registration question.",
        )
        self.add_configs("registration_reg_que_allowed", ConfigType.BOOL, allowed_label, allowed_help_text)

        # Control visibility of unavailable registration options
        hide_unavailable_label = _("Hide not available")
        hide_unavailable_help_text = _(
            "If enabled, options no longer available in the registration form are hidden, instead of being displayed disabled.",
        )
        self.add_configs(
            "registration_hide_unavailable",
            ConfigType.BOOL,
            hide_unavailable_label,
            hide_unavailable_help_text,
        )

        # Enable faction-based question visibility
        faction_selection_label = _("Faction selection")
        faction_selection_help_text = _(
            "If enabled, allows a registration form question to be visible only if the participant is assigned to certain factions.",
        )
        self.add_configs(
            "registration_reg_que_faction",
            ConfigType.BOOL,
            faction_selection_label,
            faction_selection_help_text,
        )

        # Enable ticket-based question visibility
        ticket_selection_label = _("Ticket selection")
        ticket_selection_help_text = _(
            "If enabled, allows a registration form question to be visible based on the selected registration ticket.",
        )
        self.add_configs(
            "registration_reg_que_tickets",
            ConfigType.BOOL,
            ticket_selection_label,
            ticket_selection_help_text,
        )

        # Enable age-based question visibility
        age_selection_label = _("Age selection")
        age_selection_help_text = _(
            "If enabled, allows a registration form question to be visible based on the participant's age.",
        )
        self.add_configs("registration_reg_que_age", ConfigType.BOOL, age_selection_label, age_selection_help_text)

        # Disable self-service cancellation
        disable_cancellation_label = _("Disable cancellation")
        disable_cancellation_help_text = _(
            "If enabled, participants cannot cancel their own registration; A cancellation request email will be sent to the staff instead."
        )
        self.add_configs(
            "player_cancellation_disable",
            ConfigType.BOOL,
            disable_cancellation_label,
            disable_cancellation_help_text,
        )

        # Require organizer approval before a player can complete signup
        approval_process_label = _("Approval process")
        approval_process_help_text = _(
            "If enabled, players cannot sign up directly; they submit a signup request that an organizer must approve before they can complete registration.",
        )
        self.add_configs(
            "registration_approval_process",
            ConfigType.BOOL,
            approval_process_label,
            approval_process_help_text,
        )

        self.set_config_requests_owner()

    def set_config_requests_owner(self) -> None:
        """Configure which event handles the signup requests, if the event receives them or already sends them away."""
        choices = [("", _("This event"))]

        # Without a saved event the form only lists its options
        if getattr(self.instance, "pk", None):
            if not self._show_requests_owner():
                return
            choices.extend(
                (candidate.uuid, candidate.name)
                for candidate in get_owner_candidates(self.instance, context=self.params)
            )

        self.add_configs(
            "signup_requests_owner",
            ConfigType.CHOICE,
            _("Signup requests handled by"),
            _(
                "If set, players send their signup request to the selected event instead of this one; its organizers choose which events to admit them to when they approve it.",
            ),
            extra_data=choices,
        )

    def _show_requests_owner(self) -> bool:
        """Return True if the event is not a template, and has the approval process enabled or a saved owner."""
        if self.instance.template:
            return False
        return bool(
            get_event_config(self.instance.id, "registration_approval_process", context=self.params)
            or get_event_config(self.instance.id, "signup_requests_owner", context=self.params)
        )

    def set_config_char_form(self) -> None:
        """Configure character form options for events with character feature enabled.

        Sets up configuration fields for character form behavior including
        visibility options, maximum selections, ticket requirements, and dependencies.
        """
        if "character" not in self.params.get("features"):
            return

        self.set_section("char_form", _("Character Sheet"))

        label = _("Hide not available")
        help_text = _(
            "If enabled, options no longer available in the form are hidden, instead of being displayed disabled.",
        )
        self.add_configs("character_form_hide_unavailable", ConfigType.BOOL, label, help_text)

        label = _("Maximum available")
        help_text = _("If enabled, an option can be chosen a maximum number of times.")
        self.add_configs("character_form_wri_que_max", ConfigType.BOOL, label, help_text)

        label = _("Ticket selection")
        help_text = _("If enabled, allows an option to be visible only to participants with a selected ticket.")
        self.add_configs("character_form_wri_que_tickets", ConfigType.BOOL, label, help_text)

        label = _("Requirements")
        help_text = _("If enabled, allows an option to be visible only if other options are selected.")
        self.add_configs("character_form_wri_que_requirements", ConfigType.BOOL, label, help_text)

        config_label = _("Title")
        config_help_text = _("Enables field 'title', a short (2-3 words) text added to the character's name.")
        self.add_configs("writing_title", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Concept")
        config_help_text = _(
            "Enables field 'concept', a short text hidden from participants, shown to staff next to the character's name when selecting characters."
        )
        self.add_configs("writing_concept", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Number")
        config_help_text = _("Enables the 'number' field, a unique numerical ID used to reference the character.")
        self.add_configs("writing_number", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Cover image")
        config_help_text = _(
            "Enables the 'cover' field to show a specific image in the gallery until the character is assigned to a participant.",
        )
        self.add_configs("writing_cover", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("File")
        config_help_text = _("Enables question type 'file', letting players download a file uploaded by the organizer.")
        self.add_configs("writing_file", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Hide")
        config_help_text = _("Enables the 'hide' field, which hides a writing element from participants.")
        self.add_configs("writing_hide", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Locked")
        config_help_text = _(
            "Enables the 'locked' field, which prevents players from viewing the full character sheet even when it is assigned."
        )
        self.add_configs("writing_locked", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Assignment")
        config_help_text = _(
            "Enables the 'assigned' field, which tracks the staff member responsible for each writing element.",
        )
        self.add_configs("writing_assigned", ConfigType.BOOL, config_label, config_help_text)

    def set_config_writing(self) -> None:
        """Configure writing system settings for events.

        Sets up background writing features, character story elements,
        and writing deadline configurations for character development.
        """
        if "character" not in self.params.get("features"):
            return

        self.set_section("writing", _("Characters"))

        config_label = _("Field visibility")
        config_help_text = _(
            "Normally all character fields (public or private) are shown; with this configuration you can select which ones to display at any given time.",
        )
        self.add_configs("writing_field_visibility", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Played characters")
        config_help_text = _(
            "Number of characters each participant plays in the event (default=1).",
        )
        self.add_configs("character_play_max", ConfigType.INT, config_label, config_help_text)

        config_label = _("Disable character finder")
        config_help_text = (
            _("Disable the system that finds the character number when a special reference symbol is written:")
            + " (#, @, ^)."
        )
        self.add_configs("writing_disable_char_finder", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Replacing names")
        config_help_text = _("If enabled, character names will be automatically replaced by a reference.")
        self.add_configs("writing_substitute", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Paste as text")
        config_help_text = _(
            "If enabled, automatically removes formatting when pasting text into the WYSIWYG editor.",
        )
        self.add_configs("writing_paste_text", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Disable Auto save")
        config_help_text = _("If enabled, automatic saving while editing writing elements will be disabled.")
        self.add_configs("writing_disable_auto", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("External access")
        config_help_text = _(
            "If enabled, generates secret URLs for sharing the full character sheet with a user who has not signed up.",
        )
        self.add_configs("writing_external_access", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Unimportant")
        config_help_text = _(
            "If enabled, allows tracking plots or relationships that are less important to the character.",
        )
        self.add_configs("writing_unimportant", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Check")
        config_help_text = _("If enabled, enables the consistency check tool for character sheets.")
        self.add_configs("writing_check", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Reading")
        config_help_text = _("If enabled, enables the reading view for writing elements.")
        self.add_configs("writing_reading", ConfigType.BOOL, config_label, config_help_text)

    def set_config_relationships(self) -> None:
        """Configure relationships options."""
        if "relationships" not in self.params.get("features"):
            return

        self.set_section("relationships", _("Relationships"))

        config_label = _("Relationships max length")
        config_help_text = _("Set the maximum length of character relationships (default: 10,000 characters).")
        self.add_configs("writing_relationship_length", ConfigType.INT, config_label, config_help_text)

        config_label = _("Disable auto relationships")
        config_help_text = _("If enabled, auto-relationships from character references will not be created.")
        self.add_configs("writing_disable_auto_relationship", ConfigType.BOOL, config_label, config_help_text)

        config_label = _("Relationship tags")
        config_help_text = _(
            "If enabled, lets you define reusable tags (e.g. love, rivalry) to apply to character "
            "relationships, applied to both sides of the relationship when the tag is symmetric.",
        )
        self.add_configs("writing_relationship_tags", ConfigType.BOOL, config_label, config_help_text)

    def set_config_campaign(self) -> None:
        """Configure campaign-related settings."""
        if "campaign" not in self.params["features"]:
            return

        self.set_section("campaign", _("Campaign"))

        split_label = _("Split by participation")
        split_help_text = _(
            "If enabled, show two separate tables on the characters page, one for characters participating in this run and one for non-participating characters."
        )
        self.add_configs("campaign_split_registration", ConfigType.BOOL, split_label, split_help_text)

        independent_factions_label = _("Independent factions")
        independent_factions_help_text = _("If enabled, do not use the parent event's factions.")
        self.add_configs(
            "campaign_faction_indep",
            ConfigType.BOOL,
            independent_factions_label,
            independent_factions_help_text,
        )

        disable_auto_assign_label = _("Disable automatic assignment")
        disable_auto_assign_help_text = _(
            "If enabled, upon registration participants are not automatically assigned the character they "
            "played in the previous run.",
        )
        self.add_configs(
            "campaign_disable_auto_assign",
            ConfigType.BOOL,
            disable_auto_assign_label,
            disable_auto_assign_help_text,
        )

        inherit_roles_label = _("Inherit roles")
        inherit_roles_help_text = _(
            "If enabled, a new event added to the campaign receives the roles, with their members and "
            "permissions, of the most recent event of the campaign.",
        )
        self.add_configs("campaign_inherit_roles", ConfigType.BOOL, inherit_roles_label, inherit_roles_help_text)

        inherit_appearance_label = _("Inherit appearance")
        inherit_appearance_help_text = _(
            "If enabled, a new event added to the campaign receives the appearance (theme, colors, images, "
            "fonts and custom CSS) of the most recent event of the campaign.",
        )
        self.add_configs(
            "campaign_inherit_appearance",
            ConfigType.BOOL,
            inherit_appearance_label,
            inherit_appearance_help_text,
        )

    def set_config_experience(self) -> None:
        """Configure the experience points settings, if the experience feature is enabled."""
        if "experience" not in self.params["features"]:
            return

        self.set_section("experience", _("Experience points"))

        # Display name configuration - label shown for experience points in the character sheet
        name_label = _("Name")
        name_help_text = _(
            "Name shown for experience points in the character sheet (default is 'Experience points').",
        )
        self.add_configs("exp_name", ConfigType.CHAR, name_label, name_help_text)

        # Player selection configuration - allows participants to choose abilities
        player_selection_label = _("Player selection")
        player_selection_help_text = _(
            "If enabled, participants may add abilities themselves, by selecting from those that are visible, and whose pre-requisites they meet.",
        )
        self.add_configs("exp_user", ConfigType.BOOL, player_selection_label, player_selection_help_text)

        # Ability tree configuration - graph of abilities and prerequisites shown to participants
        ability_tree_label = _("Ability tree")
        ability_tree_help_text = _(
            "If enabled, participants can see the abilities arranged as a tree of prerequisites, to plan which ones to aim for.",
        )
        self.add_configs("exp_tree", ConfigType.BOOL, ability_tree_label, ability_tree_help_text)

        # Undo period configuration - time window for ability revocation
        undo_period_label = _("Undo period")
        undo_period_help_text = _(
            "Time window (in hours) during which the user can revoke a chosen ability and recover spent XP (default is 0).",
        )
        self.add_configs("exp_undo", ConfigType.INT, undo_period_label, undo_period_help_text)

        # Initial experience points configuration
        initial_experience_points_label = _("Initial experience points")
        initial_experience_points_help_text = _("Initial value of experience points for all characters.")
        self.add_configs(
            "exp_start",
            ConfigType.INT,
            initial_experience_points_label,
            initial_experience_points_help_text,
        )

        # Ability templates configuration
        ability_templates_label = _("Ability templates")
        ability_templates_help_text = _(
            "If enabled, enables ability templates that can be reused across multiple abilities.",
        )
        self.add_configs("exp_templates", ConfigType.BOOL, ability_templates_label, ability_templates_help_text)

        # Rules configuration
        rules_label = _("Rules")
        rules_help_text = _(
            "If enabled, enables rules for computed character fields based on abilities.",
        )
        self.add_configs("exp_rules", ConfigType.BOOL, rules_label, rules_help_text)

        # Modifiers configuration
        modifiers_label = _("Modifiers")
        modifiers_help_text = _(
            "If enabled, enables modifiers that can adjust ability costs based on prerequisites and requirements.",
        )
        self.add_configs("exp_modifiers", ConfigType.BOOL, modifiers_label, modifiers_help_text)

        # Criteria configuration
        criterions_label = _("Criteria")
        criterions_help_text = _(
            "If enabled, this feature enables criteria that conditionally modify experience point totals based on prerequisites and requirements.",
        )
        self.add_configs("exp_criterions", ConfigType.BOOL, criterions_label, criterions_help_text)

        # Calls configuration
        calls_label = _("Calls")
        calls_help_text = _(
            "If enabled, the character sheet shows a summary of the game calls written in uppercase in the description of the known abilities.",
        )
        self.add_configs("exp_calls", ConfigType.BOOL, calls_label, calls_help_text)

        # Exclusive groups configuration
        exclusives_label = _("Exclusive groups")
        exclusives_help_text = _(
            "If enabled, you can define groups of abilities of which a character can obtain only a maximum number",
        )
        self.add_configs("exp_exclusives", ConfigType.BOOL, exclusives_label, exclusives_help_text)

        # Auto buy configuration
        auto_buy_label = _("Auto buy")
        auto_buy_help_text = _(
            "If enabled, characters automatically and repeatedly acquire the most expensive available ability with their remaining XP, until no more can be bought.",
        )
        self.add_configs("exp_auto_buy", ConfigType.BOOL, auto_buy_label, auto_buy_help_text)

        # Free abilities configuration
        no_free_label = _("Disable free abilities")
        no_free_help_text = _(
            "If enabled, characters no longer automatically acquire abilities with a cost of zero.",
        )
        self.add_configs("exp_no_free", ConfigType.BOOL, no_free_label, no_free_help_text)

        # Multiple XP systems configuration
        multiple_systems_label = _("Multiple systems")
        multiple_systems_help_text = _(
            "If enabled, enables managing multiple experience systems for the event. Each ability and award can be assigned to a specific system.",
        )
        self.add_configs("exp_systems", ConfigType.BOOL, multiple_systems_label, multiple_systems_help_text)

    def set_config_user_character(self) -> None:
        """Configure the player character creation settings, if the user_character feature is enabled."""
        if "user_character" not in self.params["features"]:
            return

        self.set_section("user_character", _("Character creation"))

        # Maximum character limit configuration
        max_characters_label = _("Maximum number")
        max_characters_help_text = _("Maximum number of characters the player can create (default=1).")
        self.add_configs("user_character_max", ConfigType.INT, max_characters_label, max_characters_help_text)

        # Character approval process configuration
        character_approval_label = _("Approval")
        character_approval_help_text = _("If enabled, activates a staff-managed approval process for characters.")
        self.add_configs(
            "user_character_approval",
            ConfigType.BOOL,
            character_approval_label,
            character_approval_help_text,
        )

        # Payment proof requirement configuration, only relevant if the payment feature is active
        if "payment" in self.params["features"]:
            payment_required_label = _("Payment required")
            payment_required_help_text = _(
                "If enabled, players can create, choose or access their characters only after uploading a "
                "payment proof (or making a payment) for their registration.",
            )
            self.add_configs(
                "user_character_payment_required",
                ConfigType.BOOL,
                payment_required_label,
                payment_required_help_text,
            )

        # Automatic faction assignment configuration, only relevant if the faction feature is active
        if "faction" in self.params["features"]:
            auto_faction_label = _("Automatic faction assignment")
            auto_faction_help_text = _(
                "If enabled, when a character has no primary faction yet, it is automatically assigned to a "
                "visible faction whose name matches one of the character's chosen options.",
            )
            self.add_configs(
                "user_character_auto_faction",
                ConfigType.BOOL,
                auto_faction_label,
                auto_faction_help_text,
            )

        # Status reset of returning characters, only relevant if the campaign feature is active
        if "campaign" in self.params["features"]:
            reset_status_label = _("Reset status")
            reset_status_help_text = _(
                "If enabled, when an approved character already played in a previous run is assigned to a new "
                "run, its status is set back to revision.",
            )
            self.add_configs(
                "reset_character_status",
                ConfigType.BOOL,
                reset_status_label,
                reset_status_help_text,
            )

    def set_config_guild(self) -> None:
        """Configure guild-related form fields for event settings."""
        if "guild" not in self.params["features"]:
            return

        self.set_section("guild", _("Guilds"))

        max_number_label = _("Maximum number")
        max_number_help_text = _("Maximum number of guilds players can create (0 = no limit).")
        self.add_configs("guild_max_number", ConfigType.INT, max_number_label, max_number_help_text)

        max_members_label = _("Maximum members")
        max_members_help_text = _("Maximum number of accepted members per guild (0 = no limit).")
        self.add_configs("guild_max_members", ConfigType.INT, max_members_label, max_members_help_text)

    def set_config_custom(self) -> None:
        """Configure character customization form fields for event settings."""
        if "custom_character" not in self.params["features"]:
            return

        self.set_section("custom_character", _("Character customisation"))

        character_name_label = _("Name")
        character_name_help_text = _(
            "If enabled, allows participants to customise the names of their characters.",
        )
        self.add_configs("custom_character_name", ConfigType.BOOL, character_name_label, character_name_help_text)

        character_profile_label = _("Profile")
        character_profile_help_text = _(
            "If enabled, allows participants to customise their characters' profile picture.",
        )
        self.add_configs(
            "custom_character_profile",
            ConfigType.BOOL,
            character_profile_label,
            character_profile_help_text,
        )

        character_pronoun_label = _("Pronoun")
        character_pronoun_help_text = _(
            "If enabled, allows participants to customise their characters' pronouns.",
        )
        self.add_configs(
            "custom_character_pronoun",
            ConfigType.BOOL,
            character_pronoun_label,
            character_pronoun_help_text,
        )

        character_song_label = _("Song")
        character_song_help_text = _("If enabled allows participants to indicate the song of their characters.")
        self.add_configs("custom_character_song", ConfigType.BOOL, character_song_label, character_song_help_text)

        character_private_label = _("Private")
        character_private_help_text = _(
            "If enabled allows participants to enter private information on their characters, visible only to them and the staff.",
        )
        self.add_configs(
            "custom_character_private",
            ConfigType.BOOL,
            character_private_label,
            character_private_help_text,
        )

        character_public_label = _("Public")
        character_public_help_text = _(
            "If enabled allows participants to enter public information on their characters, visible to all.",
        )
        self.add_configs(
            "custom_character_public",
            ConfigType.BOOL,
            character_public_label,
            character_public_help_text,
        )

    def set_config_casting(self) -> None:
        """Configure casting-related form fields for event settings.

        Sets up casting preferences, assignments, and display options
        when the casting feature is enabled.
        """
        if "casting" in self.params["features"]:
            self.set_section("casting", _("Casting"))

            label = _("Minimum preferences")
            help_text = _("Minimum number of preferences.")
            self.add_configs("casting_min", ConfigType.INT, label, help_text)

            label = _("Maximum preferences")
            help_text = _("Maximum number of preferences.")
            self.add_configs("casting_max", ConfigType.INT, label, help_text)

            label = _("Additional Preferences")
            help_text = _("Additional preferences, for random assignment when no solution is found (default 0).")
            self.add_configs("casting_add", ConfigType.INT, label, help_text)

            label = _("Field for exclusions")
            help_text = _(
                "If enabled, it adds a field in which the participant can indicate which elements they wish to avoid altogether.",
            )
            self.add_configs("casting_avoid", ConfigType.BOOL, label, help_text)

            label = _("Assignments")
            help_text = _("Number of characters to be assigned (default 1).")
            self.add_configs("casting_characters", ConfigType.INT, label, help_text)

            label = _("Mirror")
            help_text = _("Allows you to set a character as a 'mirror' of another character to hide its true nature.")
            self.add_configs("casting_mirror", ConfigType.BOOL, label, help_text)

            label = _("Show statistics")
            help_text = _("If enabled, participants will be able to view for each character the preference statistics.")
            self.add_configs("casting_show_pref", ConfigType.BOOL, label, help_text)

            label = _("Show history")
            help_text = _("If enabled, shows participants the histories of preferences entered.")
            self.add_configs("casting_history", ConfigType.BOOL, label, help_text)

            label = _("Organizer edit")
            help_text = _("If enabled, organizers can edit the preferences of participants from the casting page.")
            self.add_configs("casting_orga_edit", ConfigType.BOOL, label, help_text)

            label = _("Registration priority")
            help_text = _(
                "A measure of how much to favor earlier registrants (0=default disabled, 1=normal, 10=strong).",
            )
            self.add_configs("casting_reg_priority", ConfigType.INT, label, help_text)

            label = _("Payment priority")
            help_text = _(
                "A measure of how much to favor participants who completed full payment earlier (0=default disabled, 1=normal, 10=strong).",
            )
            self.add_configs("casting_pay_priority", ConfigType.INT, label, help_text)

    def set_config_easyverein(self) -> None:
        """Configure the EasyVerein booking project of the payments of the event."""
        if "easyverein" not in self.params["features"]:
            return

        self.set_section("easyverein", _("EasyVerein"))
        self.add_configs(
            "easyverein_project",
            ConfigType.CHAR,
            _("Booking project"),
            _(
                "Short name of the EasyVerein project: the payments of the registrations, also the bookings "
                "without amount of cancellations, are assigned to it in EasyVerein, unless they already have one"
            ),
        )

    def set_config_accounting(self) -> None:
        """Configure event-specific accounting settings.

        Sets up payment alerts, financial notifications, and event-level
        payment configurations for event management. This method configures
        three main feature areas: payment settings, token/credit controls,
        and bring-a-friend discount system.

        The method checks for specific features in self.params["features"]
        and adds corresponding configuration sections with their respective
        settings.
        """
        # Configure payment-related settings if payment feature is enabled
        if "payment" in self.params["features"]:
            self.set_section("payment", _("Payments"))

            # Payment alert configuration - days before deadline to notify users
            payment_alert_label = _("Payment reminder")
            payment_alert_help_text = _(
                "Given a payment deadline, indicates the number of days under which it notifies "
                "the participant to proceed with the payment. Default 30.",
            )
            self.add_configs("payment_alert", ConfigType.INT, payment_alert_label, payment_alert_help_text)

            # Custom payment reason configuration with dynamic field substitution
            payment_reason_label = _("Payment reference")
            payment_reason_help_text = _(
                "If present, it indicates the reason for the payment that the participant must put on the payments they make.",
            )
            payment_reason_help_text += (
                " "
                + _("You can use the following fields; they will be filled in automatically:")
                + " {player_name}, {question_name}."
            )
            self.add_configs("payment_custom_reason", ConfigType.CHAR, payment_reason_label, payment_reason_help_text)

            # Custom IBAN used for wire transfers of this event, overriding the organisation one
            custom_iban_label = _("Custom IBAN")
            custom_iban_help_text = _(
                "If present, indicates the IBAN shown to participants for wire transfers of this event, "
                "instead of the one set in the organisation's payment details.",
            )
            self.add_configs("payment_custom_iban", ConfigType.CHAR, custom_iban_label, custom_iban_help_text)

            # Option to disable provisional registrations - auto-confirm all registrations
            disable_provisional_label = _("Disable provisional registrations")
            disable_provisional_help_text = _(
                "If enabled, all registrations are confirmed even if no payment has been received.",
            )
            self.add_configs(
                "payment_no_provisional",
                ConfigType.BOOL,
                disable_provisional_label,
                disable_provisional_help_text,
            )

            # Option to apply installments only to the ticket price, with extras added to the first one
            if "reg_installments" in self.params["features"]:
                extras_first_label = _("Installments on ticket price only")
                extras_first_help_text = _(
                    "If enabled, the fixed installments apply only to the ticket price; the voluntary donation and "
                    "the price of the options chosen in the registration form are added to the first installment.",
                )
                self.add_configs(
                    "payment_extras_first_installment",
                    ConfigType.BOOL,
                    extras_first_label,
                    extras_first_help_text,
                )

        if "tokens" in self.params["features"]:
            self.set_section("tokens", _("Tokens"))

            # Token disabling option for this specific event
            disable_tokens_label = _("Disable Tokens")
            disable_tokens_help_text = _("If enabled, no tokens will be used in the entries of this event.")
            self.add_configs("tokens_disable", ConfigType.BOOL, disable_tokens_label, disable_tokens_help_text)

        if "credits" in self.params["features"]:
            self.set_section("credits", _("Credits"))

            # Credit disabling option for this specific event
            disable_credits_label = _("Disable credits")
            disable_credits_help_text = _("If enabled, no credits will be used in the entries for this event.")
            self.add_configs(
                "credits_disable",
                ConfigType.BOOL,
                disable_credits_label,
                disable_credits_help_text,
            )

        # Configure bring-a-friend referral discount system
        if "bring_friend" in self.params["features"]:
            self.set_section("bring_friend", _("Bring a friend"))

            # Discount amount for the referring participant
            referrer_discount_label = _("Referrer Reward Discount")
            referrer_discount_help_text = _(
                "Discount awarded to an existing participant when a friend signs up using their code."
            )
            self.add_configs(
                "bring_friend_discount_to",
                ConfigType.INT,
                referrer_discount_label,
                referrer_discount_help_text,
            )

            # Discount amount for the referred friend
            referred_discount_label = _("Referred Friend Discount")
            referred_discount_help_text = _("Discount amount applied to a new user signing up with a referral code.")
            self.add_configs(
                "bring_friend_discount_from",
                ConfigType.INT,
                referred_discount_label,
                referred_discount_help_text,
            )

        # Base of the percentage discounts
        if "discount" in self.params["features"]:
            self.set_section("discount", _("Discounts"))
            percentage_options_label = _("Percentage discounts on options")
            percentage_options_help_text = _(
                "If checked, the percentage discounts apply to the ticket and to the paid options of the registration "
                "form; otherwise to the ticket only"
            )
            self.add_configs(
                "discount_percentage_options",
                ConfigType.BOOL,
                percentage_options_label,
                percentage_options_help_text,
            )


class OrgaAppearanceForm(BaseModelCssForm):
    """Form for customizing event appearance and styling."""

    page_title = _("Event Appearance")

    page_info = _("Customize the visual appearance of the event")

    load_js: ClassVar[list] = ["appearance-colors"]

    class Meta:
        model = Event
        fields = (
            "cover",
            "carousel_img",
            "carousel_text",
            "font",
            "background",
            "pri_rgb",
            "sec_rgb",
            "ter_rgb",
        )

        widgets: ClassVar[dict] = {"carousel_text": WritingTinyMCE()}

    theme = forms.ChoiceField(
        choices=[("", "---"), *AppearanceTheme.choices],
        initial="",
        required=False,
        label=_("Theme"),
        help_text=THEME_HELP_TEXT,
    )

    event_css = forms.CharField(
        widget=Textarea(attrs={"rows": 15}),
        required=False,
        help_text=_("These CSS commands will be carried over to all pages in your Association space"),
        validators=[validate_css],
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with conditional field handling based on carousel feature."""
        super().__init__(*args, **kwargs)

        self.prevent_canc = True

        # Configure visible links for event CSS
        self.show_link = ["id_event_css"]

        # Remove carousel fields if feature is disabled
        dl = []
        if "carousel" not in self.params["features"]:
            dl.append("carousel_text")
            dl.append("carousel_img")
        else:
            self.show_link.append("id_carousel_text")

        # Delete unused fields from form
        for m in dl:
            self.delete_field(m)

        # Load current theme: from event config if editing, else from association config (new event default)
        current_theme = None
        if self.instance.pk and is_event_config_set(self.instance.id, "theme"):
            current_theme = get_event_config(self.instance.id, "theme")

        if not current_theme:
            assoc_id = self.params.get("association_id")
            current_theme = get_association_config(assoc_id, "theme") if assoc_id else AppearanceTheme.NEBULA
        self.initial["theme"] = current_theme
        self.order_fields(["theme"] + [f for f in self.fields if f != "theme"])

    def save(self, commit: bool = True) -> Event:  # noqa: FBT001, FBT002, ARG002
        """Save the form and generate a unique CSS code for the skin."""
        # Generate unique 32-character identifier for CSS code
        self.instance.css_code = generate_id(32)
        instance = super().save()

        # Save associated CSS file
        self.save_css(instance)

        # Persist theme configuration
        save_all_element_configs(instance, {"theme": self.cleaned_data.get("theme", AppearanceTheme.NEBULA)})
        reset_event_configs(instance.id)
        return instance

    @staticmethod
    def get_input_css() -> str:
        """Get the CSS input field name."""
        return "event_css"

    @staticmethod
    def get_css_path(event_instance: Event) -> str:
        """Generate CSS file path for event styling."""
        return f"css/{event_instance.association.slug}_{event_instance.slug}_{event_instance.css_code}.css"


class OrgaEventTextForm(BaseModelForm):
    """Form for managing event-specific text content and messages."""

    page_title = _("Event Texts")

    page_info = _("Manage custom text entries used across different sections of this event")

    class Meta:
        abstract = True
        model = EventText
        exclude = ("number",)

        widgets: ClassVar[dict] = {"text": WritingTinyMCE()}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize event text form with feature-based field filtering.

        Filters available text types based on activated features and
        event configuration, setting appropriate choices and help texts.

        Args:
            *args: Variable positional arguments
            **kwargs: Variable keyword arguments including event and features

        """
        super().__init__(*args, **kwargs)
        ch = EventTextType.choices
        delete_choice = []

        if "character" not in self.params["features"]:
            delete_choice.append(EventTextType.INTRO)

        if not get_event_config(self.params["event"].id, "user_character_approval", context=self.params):
            delete_choice.extend(
                [EventTextType.CHARACTER_PROPOSED, EventTextType.CHARACTER_APPROVED, EventTextType.CHARACTER_REVIEW],
            )

        if not get_event_config(self.params["event"].id, "registration_approval_process", context=self.params):
            delete_choice.extend(
                [
                    EventTextType.REGISTRATION_APPROVAL,
                    EventTextType.REGISTRATION_REQUEST_APPROVED,
                    EventTextType.REGISTRATION_REQUEST_DECLINED,
                ],
            )

        for tp in delete_choice:
            ch = remove_choice(ch, tp)
        self.fields["typ"].choices = ch

        help_texts = {
            EventTextType.INTRO: _("Text shown at the start of all character sheets"),
            EventTextType.TOC: _("Terms and conditions of signup, shown in a page linked in the registration form"),
            EventTextType.REGISTER: _("Added to the registration page, before the form"),
            EventTextType.SEARCH: _("Added at the top of the search page of characters"),
            EventTextType.PAYMENTS: _(
                "Added at the top of the event payment pages",
            ),
            EventTextType.SIGNUP: _("Added at the bottom of mail confirming signup to participants"),
            EventTextType.ASSIGNMENT: _("Added at the bottom of mail notifying participants of character assignment"),
            EventTextType.CHARACTER_PROPOSED: _(
                "Content of mail notifying participants of their character in proposed status",
            ),
            EventTextType.CHARACTER_APPROVED: _(
                "Content of mail notifying participants of their character in approved status",
            ),
            EventTextType.CHARACTER_REVIEW: _(
                "Content of mail notifying participants of their character in review status",
            ),
            EventTextType.REGISTRATION_APPROVAL: _(
                "Shown on the signup request page and added to the request-received confirmation mail",
            ),
            EventTextType.REGISTRATION_REQUEST_APPROVED: _(
                "Added at the bottom of mail notifying participants that their signup request was approved",
            ),
            EventTextType.REGISTRATION_REQUEST_DECLINED: _(
                "Added at the bottom of mail notifying participants that their signup request was declined",
            ),
        }
        help_text = []
        for choice_typ, text in help_texts.items():
            if choice_typ in delete_choice:
                continue
            help_text.append(f"<b>{choice_typ.label}</b>: {text}")
        self.fields["typ"].help_text = " - ".join(help_text)

    def clean(self) -> dict:
        """Validate event text uniqueness by type and language.

        Ensures only one default text exists per type and prevents duplicate
        language-type combinations for the same event.

        Returns:
            Cleaned form data after validation.

        Raises:
            ValidationError: If default or language-type combination already exists.

        """
        cleaned_data = super().clean()

        # Extract form field values
        default = cleaned_data.get("default")
        typ = cleaned_data.get("typ")
        language = cleaned_data.get("language")

        # Validate default text uniqueness per type
        if default:
            res = EventText.objects.filter(event_id=self.params["event"].id, default=True, typ=typ)
            # Ensure the existing default is not the current instance being edited
            first = res.first()
            if first and first.pk != self.instance.pk:
                self.add_error("default", "There is already a language set as default!")

        # Validate language-type combination uniqueness
        res = EventText.objects.filter(event_id=self.params["event"].id, language=language, typ=typ)
        # Ensure the existing combination is not the current instance being edited
        first = res.first()
        if first and first.pk != self.instance.pk:
            self.add_error("language", "There is already a language of this type!")

        return cleaned_data


class OrgaEventRoleForm(BaseModelForm):
    """Form for managing event access roles and permissions."""

    page_title = _("Roles")

    page_info = _("Manage organizer roles and assign permissions to staff members for this event")

    class Meta:
        model = EventRole
        fields = ("name", "members", "event")
        widgets: ClassVar[dict] = {"members": AssociationMemberS2WidgetMulti}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure members widget with association context."""
        super().__init__(*args, **kwargs)
        # Configure members widget with association ID from params
        self.configure_field_association("members", self.params["association_id"])
        # Prepare permission-based role selection for event permissions
        prepare_permissions_role(self, EventPermission)
        self.fields["members"].help_text = (
            _("If you don't find a user, save the role and then invite them by clicking on this symbol:")
            + " <i class='fas fa-envelope'></i>"
        )

    def save(self, commit: bool = True) -> EventRole:  # noqa: FBT001, FBT002, ARG002
        """Save form instance and update role permissions."""
        instance: EventRole = super().save()
        save_permissions_role(instance, self)
        # Member added directly to the role: drop any pending invite sent to them for this role
        member_emails = [email.lower() for email in instance.members.values_list("email", flat=True)]
        for invite in RoleInvite.objects.filter(event_role=instance, redeemed_by__isnull=True):
            if invite.email.lower() in member_emails:
                invite.delete()
        return instance


_BUTTON_ICON_CHOICES = [
    ("", "- no icon -"),
    ("fa-solid fa-star", "Star"),
    ("fa-solid fa-globe", "Globe"),
    ("fa-solid fa-map", "Map"),
    ("fa-solid fa-map-location-dot", "Map with pin"),
    ("fa-solid fa-book", "Book"),
    ("fa-solid fa-book-open", "Book open"),
    ("fa-solid fa-scroll", "Scroll"),
    ("fa-solid fa-newspaper", "Newspaper"),
    ("fa-solid fa-users", "Users"),
    ("fa-solid fa-people-group", "People group"),
    ("fa-solid fa-calendar-days", "Calendar"),
    ("fa-solid fa-clock", "Clock"),
    ("fa-solid fa-ticket", "Ticket"),
    ("fa-solid fa-gift", "Gift"),
    ("fa-solid fa-trophy", "Trophy"),
    ("fa-solid fa-medal", "Medal"),
    ("fa-solid fa-crown", "Crown"),
    ("fa-solid fa-flag", "Flag"),
    ("fa-solid fa-shield-halved", "Shield"),
    ("fa-solid fa-camera", "Camera"),
    ("fa-solid fa-images", "Images"),
    ("fa-solid fa-music", "Music"),
    ("fa-solid fa-fire", "Fire"),
    ("fa-solid fa-bolt", "Bolt"),
    ("fa-solid fa-heart", "Heart"),
    ("fa-solid fa-dice", "Dice"),
    ("fa-solid fa-masks-theater", "Theater masks"),
    ("fa-solid fa-hammer", "Hammer"),
    ("fa-solid fa-link", "Link"),
    ("fa-solid fa-circle-info", "Info"),
    ("fa-solid fa-circle-question", "Question"),
    ("fa-solid fa-comment", "Comment"),
    ("fa-solid fa-envelope", "Envelope"),
]


class OrgaEventButtonForm(BaseModelForm):
    """Form for editing event navigation buttons."""

    page_title = _("Event Navigation")

    page_info = _("Manage custom navigation buttons displayed to participants for this event")

    icon = forms.ChoiceField(choices=_BUTTON_ICON_CHOICES, required=False, label=_("Icon"))

    class Meta:
        model = EventButton
        exclude = ("number",)


class OrgaRunForm(ConfigForm):
    """Form for managing event sessions/runs with dates and configuration."""

    page_title = _("Session")

    class Meta:
        model = Run
        exclude = ("balance", "number", "plan", "paid")

        widgets: ClassVar[dict] = {
            "start": DatePickerInput,
            "end": DatePickerInput,
            "registration_open": DateTimePickerInput,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize RunForm with event-specific configuration and field setup.

        Args:
            *args: Variable length argument list passed to parent form
            **kwargs: Arbitrary keyword arguments passed to parent form

        """
        super().__init__(*args, **kwargs)

        self.main_class = ""

        if "start" in self.fields:
            self.fields["start"].required = True
        if "end" in self.fields:
            self.fields["end"].required = True

        if "exe" not in self.params:
            self.prevent_canc = True

        dl = []

        if not self.params.get("is_creation", False) and (not self.instance.pk or not self.instance.event_id):
            event_field = forms.ChoiceField(
                required=True,
                choices=[
                    (el.id, el.name)
                    for el in Event.objects.filter(association_id=self.params["association_id"], template=False)
                ],
            )
            self.fields = {"event": event_field} | self.fields
            self.fields["event"].widget = EventS2Widget()
            self.configure_field_association("event", self.params["association_id"])
            self.fields["event"].help_text = _("Select the event of this new session")
            self.fields["event"].to_field_name = None
            self.choose_event = True
            self.page_info = _("Create a new session for an existing event")
        else:
            self.page_info = _("Edit the dates, status, and registration settings for this event session")
            self.delete_field("event")

        self.configure_development()

        # Configure registration_status field
        if "registration_status" in self.fields:
            if self.params.get("first_event"):
                self.fields["registration_status"].widget = forms.HiddenInput()
                self.initial["registration_status"] = RegistrationStatus.OPEN
                dl.extend(["registration_open", "register_link"])
            else:
                self._configure_registration_status()

        # Handle registration_secret visibility
        if not self.instance.pk or not self.instance.event or "registration_secret" not in self.params["features"]:
            dl.append("registration_secret")

        for s in dl:
            self.delete_field(s)

        self.show_sections = True

    def configure_development(self) -> None:
        """Configure development field with dynamic choices and help text."""
        if "development" not in self.fields:
            return

        if self.params.get("first_event"):
            self.fields["development"].widget = forms.HiddenInput()
            self.initial["development"] = DevelopStatus.SHOW
            return

        if not self.instance.pk or not self.instance.start or not self.instance.end:
            self.fields["development"].choices = [
                (choice.value, choice.label)
                for choice in DevelopStatus
                if choice not in [DevelopStatus.CANC, DevelopStatus.DONE]
            ]
        status_text = {
            DevelopStatus.START: _(
                "The event is in preparation: hidden from the homepage and calendar, "
                "only staff and already registered participants can access it"
            ),
            DevelopStatus.SHOW: _("The event is published: listed in the homepage and calendar, visible to all users"),
            DevelopStatus.DONE: _("The event has taken place: archived among past events, registrations are frozen"),
            DevelopStatus.CANC: _("The event will not take place: hidden from users and excluded from accounting"),
        }
        development_choices = list(self.fields["development"].choices)
        self.fields["development"].widget = DescriptionRadioSelect(
            attrs={"class": "my-radio-class"},
            descriptions={str(value): str(status_text[DevelopStatus(value)]) for value, _label in development_choices},
            collapse_unselected=self._collapse_unselected,
        )
        self.fields["development"].choices = development_choices

    def _configure_registration_status(self) -> None:
        """Configure registration_status field with dynamic choices and help text."""
        # Build choices - PRE only available if pre_register feature is active globally
        choices = [
            (RegistrationStatus.CLOSED.value, RegistrationStatus.CLOSED.label),
            (RegistrationStatus.OPEN.value, RegistrationStatus.OPEN.label),
        ]

        # Add PRE only if pre_register feature is active
        if "pre_register" in self.params.get("features", []):
            choices.append((RegistrationStatus.PRE.value, RegistrationStatus.PRE.label))

        choices.extend(
            [
                (RegistrationStatus.EXTERNAL.value, RegistrationStatus.EXTERNAL.label),
                (RegistrationStatus.FUTURE.value, RegistrationStatus.FUTURE.label),
                (RegistrationStatus.CLOSING.value, RegistrationStatus.CLOSING.label),
            ]
        )

        # Describe each status inline below its option
        status_help = {
            RegistrationStatus.CLOSED: _(
                "Participants cannot sign up: the event page shows that registrations are closed"
            ),
            RegistrationStatus.OPEN: _("Participants can sign up right away through the registration form"),
            RegistrationStatus.PRE: _(
                "Participants cannot sign up yet, but can pre-register to show their interest "
                "and be notified when registrations open"
            ),
            RegistrationStatus.EXTERNAL: _(
                "Registrations are managed on another site: participants are redirected to the external link set below"
            ),
            RegistrationStatus.FUTURE: _(
                "Registrations stay closed until the date and time set below, then open automatically"
            ),
            RegistrationStatus.CLOSING: _(
                "Registrations are open until the date and time set below, then close automatically"
            ),
        }

        # Registrations are always open at the "date and time" set in the registration_open field:
        # for FUTURE it marks the opening, for CLOSING it marks the closing.

        # Add data attributes for JavaScript conditional display
        self.fields["registration_status"].widget = DescriptionRadioSelect(
            attrs={"class": "my-radio-class", "data-conditional-controller": "registration_status"},
            descriptions={str(value): str(status_help[RegistrationStatus(value)]) for value, _label in choices},
            collapse_unselected=self._collapse_unselected,
        )
        self.fields["registration_status"].choices = choices
        if "registration_open" in self.fields:
            self.fields["registration_open"].widget.attrs["data-conditional-show"] = (
                f"{RegistrationStatus.FUTURE.value},{RegistrationStatus.CLOSING.value}"
            )
            self.fields["registration_open"].custom_class = "hide"
            self.fields["registration_open"].custom_style = "display: none"
        if "register_link" in self.fields:
            self.fields["register_link"].widget.attrs["data-conditional-show"] = RegistrationStatus.EXTERNAL.value
            self.fields["register_link"].custom_class = "hide"
            self.fields["register_link"].custom_style = "display: none"

    def set_configs(self) -> None:
        """Configure event-specific form fields and sections.

        Sets up various event features and their configuration options
        based on enabled features for character management.
        """
        if "character" not in self.params["features"] or "event" not in self.params:
            return

        if not get_event_config(self.params["event"].id, "writing_field_visibility", context=self.params):
            return

        help_text = _(
            "Selected fields will be displayed as follows: public fields visible to all participants, private fields visible only to assigned participants.",
        )

        writing_elements = _get_writing_elements()
        feature_mapping = _get_writing_mapping()

        basic_types = BaseQuestionType.get_basic_types()
        basic_types.add(WritingQuestionType.COMPUTED)
        self.set_section("visibility", _("Visibility"))
        for writing_element_key, writing_element_label, writing_element_type in writing_elements:
            if (
                writing_element_key in ["plot", "prologue"]
                or feature_mapping.get(writing_element_key) not in self.params["features"]
            ):
                continue
            questions = [
                q
                for q in get_cached_writing_questions(self.params["event"].id, writing_element_type)
                if q["visibility"] != QuestionVisibility.HIDDEN
            ]
            field_choices = []
            for question_field in questions:
                question_type = question_field["typ"]
                if question_type in basic_types:
                    question_type = str(question_field["uuid"])

                field_choices.append((question_type, question_field["name"]))

            self.add_configs(
                f"show_{writing_element_key}",
                ConfigType.MULTI_BOOL,
                writing_element_label,
                help_text,
                extra_data=field_choices,
            )

        writing_elements = []

        additional_elements_display = {
            "plot": _("Plots"),
            "char_refs": _("Referenced Characters"),
            "speedlarp": _("Speedlarp"),
            "prologue": _("Prologues"),
            "workshop": _("Workshop"),
            "print_pdf": "PDF",
        }

        additional_choices = [("relationships", _("Relationships"))]
        for element_key, element_display_name in additional_elements_display.items():
            if self.instance.pk and element_key in self.params["features"]:
                additional_choices.append((element_key, element_display_name))
        help_text = _("Selected elements will be shown to participants.")
        self.add_configs(
            "show_addit",
            ConfigType.MULTI_BOOL,
            _("Elements"),
            help_text,
            extra_data=additional_choices,
        )

        self.set_section("visibility", _("Visibility"))
        for writing_element_key, writing_element_label in writing_elements:
            self.add_configs(
                f"show_{writing_element_key}",
                ConfigType.BOOL,
                writing_element_label,
                writing_element_label,
            )

    def clean_registration_secret(self) -> str:
        """Validate that registration_secret only contains URL slug-safe characters."""
        value = self.cleaned_data.get("registration_secret", "")
        if value and not re.match(r"^[-a-zA-Z0-9_]+$", value):
            raise ValidationError(
                _("The secret code may only contain letters (a-z, A-Z), digits, hyphens and underscores.")
            )
        return value

    def clean(self) -> dict[str, Any]:
        """Validate that end date is defined and not before start date.

        Returns:
            Cleaned form data.

        Raises:
            ValidationError: If end/start dates are missing or end is before start.

        """
        cleaned_data = super().clean()

        # Validate end date is present
        end = cleaned_data.get("end")
        if "end" in self.fields and not end:
            raise ValidationError({"end": _("You need to define the end date!")})

        # Validate start date is present
        start = cleaned_data.get("start")
        if "start" in self.fields and not start:
            raise ValidationError({"start": _("You need to define the start date!")})

        # Ensure end date is not before start date
        if start and end and end < start:
            raise ValidationError({"end": _("End date cannot be before start date!")})

        # Validate registration status requirements
        registration_status = cleaned_data.get("registration_status")

        if registration_status == RegistrationStatus.EXTERNAL:
            register_link = cleaned_data.get("register_link")
            if not register_link:
                raise ValidationError({"register_link": _("Value required!")})

        if registration_status == RegistrationStatus.FUTURE:
            registration_open = cleaned_data.get("registration_open")
            if not registration_open:
                raise ValidationError({"registration_open": _("Value required!")})

        if registration_status == RegistrationStatus.CLOSING:
            registration_open = cleaned_data.get("registration_open")
            if not registration_open:
                raise ValidationError({"registration_open": _("Value required!")})

        return cleaned_data


class OrgaProgressStepForm(BaseModelForm):
    """Form for managing event progression steps."""

    page_title = _("Progression")

    page_info = _("Manage the progression steps shown to participants during this event")

    class Meta:
        model = ProgressStep
        exclude = ("number", "order")


# Configs automatically applied when a feature is activated via QuickSetupForm
_FEATURE_IMPLIED_CONFIGS: dict[str, dict] = {
    "user_character": {"user_character_max": 1, "user_character_approval": "True"},
    "experience": {"exp_user": "True"},
}

# Event templates: (slug, label, description, feature_slugs)
_EVENT_TEMPLATES = [
    (
        "campaign",
        _("Campaign"),
        _("Multi-event story with player-created characters, experience points, and a persistent world."),
        ["character", "user_character", "experience", "campaign"],
    ),
    (
        "oneshot",
        _("One-shot"),
        _(
            "Single event focusing on narrative, characters written by staff and assigned via casting algorithm, with factions and plots."
        ),
        ["character", "casting", "faction", "plot", "handout"],
    ),
    (
        "manual",
        _("Manual configuration"),
        _("Choose individual features yourself"),
        [],
    ),
]


class ExeEventForm(OrgaEventForm):
    """Extended event form for executors with template support."""

    page_title = _("Events")

    class Meta(OrgaEventForm.Meta):
        fields = (*OrgaEventForm.Meta.fields, "cover")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize ExeEventForm with template event selection and cover upload on creation."""
        super().__init__(*args, **kwargs)

        # Cover upload is offered only on creation; later edits go through appearance
        if self.instance.pk:
            self.delete_field("cover")

        if not self.instance.pk:
            if "template" in self.params["features"]:
                qs = Event.objects.filter(association_id=self.params["association_id"], template=True)
                self.fields["template_event"] = forms.ModelChoiceField(
                    required=False,
                    queryset=qs,
                    label=_("Template"),
                    help_text=_(
                        "You can indicate a template event from which functionality and configurations will be copied",
                    ),
                    widget=TemplateS2Widget(),
                )

                self.configure_field_association("template_event", self.params["association_id"])

                if qs.count() == 1:
                    self.initial["template_event"] = qs.first()
            elif self.params.get("skin_id") == 1:
                template_descriptions = {slug: (label, desc) for slug, label, desc, _f in _EVENT_TEMPLATES if slug}
                template_choices = [(slug, label) for slug, label, _d, _f in _EVENT_TEMPLATES]
                self.fields["event_template"] = forms.ChoiceField(
                    choices=template_choices,
                    label=_("Template"),
                    required=False,
                    widget=DescriptionRadioSelect(
                        attrs={"class": "my-radio-class"},
                        descriptions={slug: str(desc) for slug, (_label, desc) in template_descriptions.items()},
                        collapse_unselected=self._collapse_unselected,
                    ),
                )

        if "parent" in self.fields and ("template_event" in self.fields or "event_template" in self.fields):
            self.campaign_hide_template = True

    def save(self, commit: bool = True) -> Event:  # noqa: FBT001, FBT002, ARG002
        """Save event with optional template copying.

        Args:
            commit: Whether to commit changes to database.

        Returns:
            Saved event instance.

        """
        instance: Event = super().save(commit=False)

        # Copy template event data if template feature enabled and event is new
        if "template" in self.params["features"] and not self.instance.pk and self.cleaned_data.get("template_event"):
            event = self.cleaned_data["template_event"]
            event_id = event.id

            # Save instance first to get pk for M2M and FK relations
            instance.save()

            # Copy features and configurations from template
            instance.features.add(*event.features.all())
            copy_class(instance.id, event_id, EventConfig, source_ids=get_copied_config_ids(event_id))
            copy_class(instance.id, event_id, EventRole)

        instance.save()

        # Apply built-in event template if selected (only when custom template feature is not active)
        selected_template = self.cleaned_data.get("event_template", "")
        if selected_template:
            template_entry = next((t for t in _EVENT_TEMPLATES if t[0] == selected_template), None)
            if template_entry:
                template_features = template_entry[3]
                feat_ids = dict(Feature.objects.filter(slug__in=template_features).values_list("slug", "id"))
                for feat_slug in template_features:
                    if feat_slug in feat_ids:
                        instance.features.add(feat_ids[feat_slug])

                # For campaign template, also activate the campaign feature for the association
                if selected_template == "campaign":
                    campaign_feat = Feature.objects.filter(slug="campaign").first()
                    if campaign_feat:
                        association = Association.objects.get(pk=self.params["association_id"])
                        association.features.add(campaign_feat)
                        association_id = self.params["association_id"]
                        transaction.on_commit(lambda: reset_association_features(association_id))

                for feat_slug in template_features:
                    for config_name, config_value in _FEATURE_IMPLIED_CONFIGS.get(feat_slug, {}).items():
                        save_single_config(instance, config_name, config_value)

                # Re-save so post_save default setup runs with the template features applied
                instance.save()

        return instance


class ExeTemplateForm(FeatureForm):
    """Form for creating and managing event templates."""

    page_title = _("Event Template")

    page_info = _("Manage event templates used as the basis for new events, including their roles and configuration")

    class Meta:
        model = Event
        fields: ClassVar[list] = ["name"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the instance and configure the feature system."""
        # Initialize parent class and feature system
        super().__init__(*args, **kwargs)
        self._init_features(is_association=False)

    def save(self, commit: bool = True) -> Event:  # noqa: FBT001, FBT002, ARG002
        """Save the form instance, setting template and association defaults.

        Args:
            commit: Whether to save the instance to the database.

        Returns:
            The saved Event instance.

        """
        instance: Event = super().save(commit=False)

        # Ensure template flag is set
        if not instance.template:
            instance.template = True

        # Set association from params if not already set
        if not instance.association_id:
            instance.association_id = self.params["association_id"]

        # Save instance before processing features
        if not instance.pk:
            instance.save()

        self._save_features(instance)

        return instance


class ExeTemplateRolesForm(OrgaEventRoleForm):
    """Form for managing template event roles with optional members."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize template roles form with optional member requirement."""
        super().__init__(*args, **kwargs)
        self.fields["members"].required = False


class OrgaQuickSetupForm(QuickSetupForm):
    """Form for quick setup of essential event settings."""

    page_title = _("Quick Setup")

    page_info = _("Quickly enable or disable key features for this event using a simplified checklist")

    class Meta:
        model = Event
        fields: ClassVar[list] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize OrgaQuickSetupForm with event feature configuration.

        Args:
            *args: Variable length argument list passed to parent
            **kwargs: Arbitrary keyword arguments passed to parent

        """
        super().__init__(*args, **kwargs)

        is_skin_full = self.instance.association.skin_id == 1

        self.setup = {}

        if is_skin_full:
            self.setup.update(
                {
                    "character": (
                        True,
                        _("Characters"),
                        _("Do you want to manage characters assigned to registered participants?"),
                    ),
                    "casting": (
                        True,
                        _("Casting algorithm"),
                        _("Do you want to assign characters using a casting algorithm?"),
                    ),
                    "user_character": (
                        True,
                        _("Character creation"),
                        _("Do you want to allow participants to create their own characters?"),
                    ),
                    "experience": (
                        True,
                        _("Experience points"),
                        _("Do you want to manage character progression through abilities?"),
                    ),
                },
            )

        self.setup.update(
            {
                "registration_secret": (
                    True,
                    _("Early registration link"),
                    _("Do you want to enable a secret registration link for early sign-ups?"),
                ),
                "reg_installments": (
                    True,
                    _("Payment installments"),
                    _("Do you want to split the registration fee into fixed payment installments?"),
                ),
                "reg_quotas": (
                    True,
                    _("Payment quotas"),
                    _("Do you want to split the registration fee into dynamic payment installments?"),
                ),
                "pay_what_you_want": (
                    True,
                    _("Voluntary donation"),
                    _("Do you want to allow users to add a voluntary donation to their registration fee?"),
                ),
            },
        )

        active_features = get_event_features(self.instance.pk)
        self.init_fields(active_features)

    def save(self, commit: bool = True) -> Event:  # noqa: FBT001, FBT002
        """Save form, applying manual checkbox choices.

        Args:
            commit: Whether to save to the database. Defaults to True.

        Returns:
            The saved Event instance.

        """
        instance = super().save(commit=commit)
        activated = [key for key, (is_feat, _l, _h) in self.setup.items() if is_feat and self.cleaned_data.get(key)]
        self._apply_implied_configs(activated)
        return instance

    def _apply_implied_configs(self, activated_feature_slugs: list) -> None:
        """Apply configs implied by specific features being activated."""
        for feat_slug in activated_feature_slugs:
            for config_name, config_value in _FEATURE_IMPLIED_CONFIGS.get(feat_slug, {}).items():
                save_single_config(self.instance, config_name, config_value)


class OrgaRunDatesForm(OrgaRunForm):
    """Form for quick editing of run dates in modal."""

    class Meta(OrgaRunForm.Meta):
        model = Run
        fields = ("start", "end")
        widgets: ClassVar[dict] = {
            "start": DatePickerInput,
            "end": DatePickerInput,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize dates form with minimal fields."""
        super().__init__(*args, **kwargs)
        self.show_sections = False
        self.main_class = ""

    def set_configs(self) -> None:
        """Override to disable config sections for quick edit form."""


class OrgaRunDevelopmentForm(OrgaRunForm):
    """Form for quick editing of run development status in modal."""

    class Meta(OrgaRunForm.Meta):
        model = Run
        fields = ("development",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize development status form with minimal fields."""
        super().__init__(*args, **kwargs)
        self.show_sections = False
        self.main_class = ""

    def set_configs(self) -> None:
        """Override to disable config sections for quick edit form."""


class OrgaRunRegistrationForm(OrgaRunForm):
    """Form for quick editing of run registration status in modal."""

    class Meta(OrgaRunForm.Meta):
        model = Run
        fields = ("registration_status", "registration_open", "register_link")
        widgets: ClassVar[dict] = {
            "registration_open": DateTimePickerInput,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize registration status form with minimal fields."""
        super().__init__(*args, **kwargs)
        self.show_sections = False
        self.main_class = ""

    def set_configs(self) -> None:
        """Override to disable config sections for quick edit form."""


class OrgaPreferencesForm(ExePreferencesForm):
    """Form for setting event organizer preferences and field visibility."""

    def set_configs(self) -> None:
        """Configure organizer preference settings and field display options.

        Sets up default field visibility options for registration and character forms.
        """
        super().set_configs()

        basic_question_types = BaseQuestionType.get_basic_types()
        event_id = self.params["event"].id

        self.set_section("open", _("Default fields"))

        help_text = _("Select which fields should open automatically when the list is displayed")

        self._add_reg_configs(event_id, help_text)

        # Add writings fields
        writing_elements = _get_writing_elements()
        for writing_element in writing_elements:
            self.add_writing_configs(basic_question_types, event_id, help_text, writing_element)

    def _add_reg_configs(self, event_id: int, help_text: str) -> None:
        """Add registration-related configuration fields to the form.

        Configures form fields for registration management including accounting,
        email settings, chronology, and various registration feature options.
        Also adds dynamic fields based on user permissions and available registration
        fields for the specific event.

        Args:
            event_id: The ID of the event to configure registration for
            help_text: Help text to display for the configuration section

        Returns:
            None

        """
        # Check if user has permission to manage registrations for this event
        if not has_event_permission(
            self.params["request"],
            self.params,
            self.params["event"].slug,
            "orga_registrations",
        ):
            return

        # Initialize list for additional configuration fields
        extra_config_fields = []

        # Define standard registration feature fields with their identifiers and labels
        feature_fields = [
            ("", "#load_accounting", _("Accounting")),
            ("", "email", _("Email")),
            ("", "date", _("Chronology")),
            ("additional_tickets", "additionals", _("Additional tickets")),
            ("gift", "gift", _("Gift")),
            ("membership", "membership", _("Member")),
            ("faction", "factions", _("Factions")),
            ("custom_character", "custom", _("Customisations")),
            ("reg_surcharges", "sur", _("Surcharge")),
            ("discount", "disc", _("Discounts")),
        ]

        # Add feature-based fields to the extra configuration options
        self.add_feature_extra(extra_config_fields, feature_fields)

        # Retrieve dynamic registration fields for current user and event
        registration_fields = _get_registration_fields(self.params, self.params["member"])
        field_name_max_length = 20

        # Add dynamic fields with truncated names if they exist
        if registration_fields:
            extra_config_fields.extend(
                [
                    (
                        f".lq_{field_uuid}",
                        registration_field["name"]
                        if len(registration_field["name"]) <= field_name_max_length
                        else registration_field["name"][: field_name_max_length - 5] + " [...]",
                    )
                    for field_uuid, registration_field in registration_fields.items()
                ],
            )

        # Create the final configuration with all collected fields
        self.add_configs(
            f"open_registration_{event_id}",
            ConfigType.MULTI_BOOL,
            _("Registrations"),
            help_text,
            extra_data=extra_config_fields,
        )

    def add_writing_configs(self, basics: set, event_id: int, help_text: str, writing_section: tuple) -> None:
        """Add writing-related configuration fields to the event form.

        This method adds configuration fields for writing elements (characters, factions,
        plots, etc.) to the event configuration form based on available features and
        permissions.

        Args:
            basics: Basic configuration settings dictionary
            event_id: Unique identifier for the event
            help_text: Descriptive text to help users understand the configuration
            writing_section: Writing section configuration tuple containing (section_name, display_name)

        Returns:
            None: Method modifies the form in place

        """
        # Get the writing feature mapping and check if feature is available
        feature_mapping = _get_writing_mapping()
        if feature_mapping.get(writing_section[0]) not in self.params["features"]:
            return

        # Check user permissions for this writing section
        if not has_event_permission(
            self.params["request"],
            self.params,
            self.params["event"].slug,
            f"orga_{writing_section[0]}s",
        ):
            return

        # Extract field configurations and prepare extra options
        applicable = QuestionApplicable.get_applicable(writing_section[0])
        section_fields = get_cached_writing_questions(self.params["event"].id, applicable)
        extra_config_options = []

        # Compile basic field configurations
        self._compile_configs(basics, extra_config_options, section_fields)

        # Add character-specific configuration options
        if writing_section[0] == "character":
            self.character_configs(extra_config_options)

        # Add characters field for faction and plot sections
        elif writing_section[0] in ["faction", "guild", "plot"]:
            extra_config_options.append(("characters", _("Characters")))

        # Add traits field for quest and trait sections
        elif writing_section[0] in ["quest", "trait"]:
            extra_config_options.append(("traits", _("Traits")))

        # Add stats field for all writing sections
        extra_config_options.append(("stats", "Stats"))

        # Add the compiled configuration to the form
        self.add_configs(
            f"open_{writing_section[0]}_{event_id}",
            ConfigType.MULTI_BOOL,
            writing_section[1],
            help_text,
            extra_data=extra_config_options,
        )

    def character_configs(self, extra_config_options: list) -> None:
        """Add configs relative to characters."""
        # Add player field if character limit is set
        if get_event_config(self.params["event"].id, "user_character_max", context=self.params):
            extra_config_options.append(("player", _("Player")))

        # Add status field if character approval is enabled
        if get_event_config(self.params["event"].id, "user_character_approval", context=self.params):
            extra_config_options.append(("status", _("Status")))

        # Define character feature fields with their config keys and labels
        feature_fields = [
            ("experience", "experience", _("XP")),
            ("plot", "plots", _("Plots")),
            ("relationships", "relationships", _("Relationships")),
            ("speedlarp", "speedlarp", _("Speedlarp")),
            ("prologue", "prologues", _("Prologue")),
        ]

        # Add faction field if faction feature is enabled
        if "faction" in self.params["features"]:
            questions = get_cached_writing_questions(self.params["event"].id, QuestionApplicable.CHARACTER)
            try:
                faction_question = next(q for q in questions if q["typ"] == WritingQuestionType.FACTIONS)
            except StopIteration:
                raise WritingQuestion.DoesNotExist from None
            feature_fields.insert(0, ("faction", f"q_{faction_question['uuid']}", _("Factions")))

        self.add_feature_extra(extra_config_options, feature_fields)

    @staticmethod
    def _compile_configs(basic_question_types: set, compiled_options: list, field_definitions: list) -> None:
        """Compile configuration options from field definitions."""
        for field in field_definitions:
            if field["typ"] == "name":
                continue

            toggle_key = f".lq_{field['uuid']}" if field["typ"] in basic_question_types else f"q_{field['uuid']}"

            compiled_options.append((toggle_key, field["name"]))

    def add_feature_extra(self, extra_fields: list, feature_field_definitions: list) -> None:
        """Add feature-specific extra fields to configuration.

        Args:
            extra_fields: List to append extra field configurations
            feature_field_definitions: List of feature field tuples (feature, field_id, label)

        """
        for feature_field_definition in feature_field_definitions:
            feature = feature_field_definition[0]
            field_id = feature_field_definition[1]
            field_label = feature_field_definition[2]

            if feature and feature not in self.params["features"]:
                continue
            extra_fields.append((field_id, field_label))


def validate_coordinate(value: str, limit: int) -> None:
    """Validate that a string is a decimal coordinate number within the limit, in absolute value."""
    if not value:
        return
    try:
        coordinate = float(value)
    except ValueError as err:
        raise ValidationError(_("Enter a valid number")) from err
    # Negated to also reject nan
    if not abs(coordinate) <= limit:
        raise ValidationError(_("Enter a valid number"))


def validate_latitude(value: str) -> None:
    """Validate a latitude value."""
    validate_coordinate(value, MAX_LATITUDE)


def validate_longitude(value: str) -> None:
    """Validate a longitude value."""
    validate_coordinate(value, MAX_LONGITUDE)


class OrgaPromotionForm(ConfigForm):
    """Form for configuring promotion metadata for an event."""

    page_title = _("Promotion")

    page_info = _(
        "Fill in the public metadata used to promote this event externally, including language, type, setting, location, and style"
    )

    show_sections = True

    load_js: ClassVar[list] = ["leaflet-picker"]

    class Meta:
        model = Event
        fields = ()

    def set_configs(self) -> None:
        """Configure publication metadata fields."""
        self.set_section("info", _("General information"))

        self.add_configs(
            "pub_language",
            ConfigType.MULTI_BOOL,
            _("Languages"),
            _("Language(s) the event is held in"),
            PromotionLanguage.choices,
        )

        self.add_configs(
            "pub_event_type",
            ConfigType.CHOICE,
            _("Event type"),
            _("Category of the event"),
            [("", "---"), *list(PromotionEventType.choices)],
        )

        self.add_configs(
            "pub_setting",
            ConfigType.MULTI_BOOL,
            pgettext("event", "Setting"),
            _("Choose the setting for the event"),
            PromotionSetting.choices,
        )

        self.add_configs(
            "pub_mood",
            ConfigType.MULTI_BOOL,
            pgettext("event", "Style"),
            _("Choose the style for the event"),
            PromotionMood.choices,
        )

        self.add_configs("pub_place", ConfigType.CHAR, _("City / Place"), _("City or place of the event"))
        self.add_configs("pub_country", ConfigType.CHAR, _("Country"), _("Country of the event"))
        self.add_configs(
            "pub_accommodation",
            ConfigType.CHOICE,
            _("Accommodation"),
            _("Type of accommodation included"),
            [("", "---"), *list(PromotionAccommodation.choices)],
        )
        self.add_configs(
            "pub_accommodation_type",
            ConfigType.MULTI_BOOL,
            _("Accommodation details"),
            _("Type(s) of accommodation available"),
            PromotionAccommodationType.choices,
        )
        self.add_configs(
            "pub_meals",
            ConfigType.MULTI_BOOL,
            _("Meals"),
            _("Meals included in the event"),
            PromotionMeals.choices,
        )

        self.add_configs(
            "pub_lat",
            ConfigType.CHAR,
            _("Latitude"),
            _("Latitude coordinate of the event location"),
            [validate_latitude],
        )
        self.add_configs(
            "pub_lon",
            ConfigType.CHAR,
            _("Longitude"),
            _("Longitude coordinate of the event location"),
            [validate_longitude],
        )
