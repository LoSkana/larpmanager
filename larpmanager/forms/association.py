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

import uuid
from collections.abc import Collection
from typing import Any, ClassVar

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import transaction
from django.db.models import QuerySet
from django.forms import Textarea
from django.utils.translation import gettext_lazy as _, pgettext

from larpmanager.cache.config import get_association_config, reset_association_configs, save_all_element_configs
from larpmanager.cache.feature import get_association_features, reset_association_features
from larpmanager.cache.links import reset_event_links
from larpmanager.forms.base import THEME_HELP_TEXT, AppearanceTheme, BaseModelCssForm, BaseModelForm
from larpmanager.forms.config import ConfigForm, ConfigType
from larpmanager.forms.feature import FeatureForm, QuickSetupForm
from larpmanager.forms.utils import (
    AssociationMemberS2WidgetMulti,
    SlugFormMixin,
    SlugInput,
    WritingTinyMCE,
    prepare_permissions_role,
    remove_choice,
    save_permissions_role,
    validate_css,
)
from larpmanager.models.access import AssociationPermission, AssociationRole, RoleInvite
from larpmanager.models.association import (
    Association,
    AssociationSkin,
    AssociationText,
    AssociationTextType,
    AssociationTranslation,
)
from larpmanager.models.member import Member
from larpmanager.utils.larpmanager.versions import VERSIONS
from larpmanager.utils.publication.radar import is_radar_available
from larpmanager.utils.services.easyverein.client import (
    EASYVEREIN_OIDC_CLIENT_CONFIG,
    EASYVEREIN_OIDC_SECRET_CONFIG,
    EASYVEREIN_ORGS_CONFIG,
    EASYVEREIN_SECRET_CONFIGS,
    EASYVEREIN_TOKEN_CONFIG,
    encrypt_easyverein_token,
)
from larpmanager.utils.services.mattermost import (
    MATTERMOST_TOKEN_CONFIG,
    encrypt_mattermost_token,
    validate_mattermost_url,
)

RESERVED_SUBDOMAINS = frozenset({"admin", "api", "ftp", "mail", "smtp", "staging", "www"})
NAME_WITHOUT_ALPHANUMERIC_ERROR = _("The name must contain letters or numbers")


class ExeAssociationForm(BaseModelForm):
    """Form for editing main association settings.

    Allows executives to modify core association properties
    while protecting critical fields like slug and features.
    """

    page_title = _("Settings")

    page_info = _("Edit the core settings for your organization")

    class Meta:
        model = Association
        exclude = (
            "features",
            "background",
            "font",
            "pri_rgb",
            "sec_rgb",
            "ter_rgb",
            "payment_methods",
            "promoter",
            "gdpr_contract",
            "optional_fields",
            "mandatory_fields",
            "review_done",
            "images_shared",
            "plan",
            "skin",
            "lite_mode",
            "maintainers",
            "demo_type",
        )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the form instance with custom field modifications.

        Args:
            *args: Variable length argument list passed to parent class.
            **kwargs: Arbitrary keyword arguments passed to parent class.

        """
        # Initialize parent class with all provided arguments
        super().__init__(*args, **kwargs)

        # Set flag to prevent cancellation operations
        self.prevent_canc = True

        # Remove specified fields from the form's field collection
        for field_name in ["slug"]:
            self.delete_field(field_name)


class ExeAssociationTextForm(BaseModelForm):
    """Form for managing association text content.

    Handles custom text snippets used throughout the
    association's interface and communications.
    """

    page_title = _("Texts")

    page_info = _("Manage custom text blocks displayed on pages and in emails")

    class Meta:
        abstract = True
        model = AssociationText
        exclude = ("number",)

        widgets: ClassVar[dict] = {"text": WritingTinyMCE()}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize AssociationTextForm with feature-based field configuration.

        Configures text type choices based on activated features, removing
        options for disabled features like membership, reminders, and legal notices.
        Adds detailed help text for each text type explaining its usage context.

        Args:
            *args: Positional arguments passed to parent form class
            **kwargs: Keyword arguments including 'params' dict with features list

        Side effects:
            - Modifies typ field choices based on enabled features
            - Adds comprehensive help text to typ field

        """
        super().__init__(*args, **kwargs)
        ch = AssociationTextType.choices
        delete_choice = [AssociationTextType.PRIVACY]

        if "legal_notice" not in self.params.get("features"):
            delete_choice.append(AssociationTextType.LEGAL)

        if "membership" not in self.params.get("features"):
            delete_choice.extend([AssociationTextType.MEMBERSHIP, AssociationTextType.STATUTE])

        if "remind" not in self.params.get("features"):
            delete_choice.extend(
                [
                    AssociationTextType.REMINDER_MEMBERSHIP,
                    AssociationTextType.REMINDER_MEMBERSHIP_FEE,
                    AssociationTextType.REMINDER_PAY,
                    AssociationTextType.REMINDER_PROFILE,
                ],
            )
        elif "membership" not in self.params.get("features"):
            delete_choice.extend([AssociationTextType.REMINDER_MEMBERSHIP, AssociationTextType.REMINDER_MEMBERSHIP_FEE])
        else:
            delete_choice.extend([AssociationTextType.REMINDER_PROFILE])

        for tp in delete_choice:
            ch = remove_choice(ch, tp)

        self.fields["typ"].choices = ch

        help_texts = {
            AssociationTextType.PROFILE: _("Added at the top of the user profile page"),
            AssociationTextType.HOME: _("Added at the top of the main calendar page"),
            AssociationTextType.SIGNUP: _("Added at the bottom of all emails confirming signups to participants"),
            AssociationTextType.MEMBERSHIP: _("Content of the membership request filled with user data"),
            AssociationTextType.STATUTE: _("Added to the membership page as the paragraph for statute info"),
            AssociationTextType.LEGAL: _("Content of legal notice page linked at the bottom of all pages"),
            AssociationTextType.FOOTER: _("Added to the bottom of all pages"),
            AssociationTextType.TOC: _(
                "Terms and conditions of signup, shown in a page linked in the registration form",
            ),
            AssociationTextType.SIGNATURE: _("Added to the bottom of all mails sent"),
            AssociationTextType.PRIVACY: _("Content of privacy page linked at the bottom of all pages"),
            AssociationTextType.PAYMENTS: _("Added at the top of the user payments page"),
            AssociationTextType.LOGIN: _("Added at the top of the login page"),
            AssociationTextType.ACCOUNT_SIGNUP: _("Added at the top of the account sign up page"),
            AssociationTextType.REMINDER_MEMBERSHIP: _(
                "Content of mail reminding participants to fill their membership request.",
            ),
            AssociationTextType.REMINDER_MEMBERSHIP_FEE: _(
                "Content of mail reminding participants to pay the membership fee.",
            ),
            AssociationTextType.REMINDER_PAY: _("Content of mail reminding participants to pay their signup fee"),
            AssociationTextType.REMINDER_PROFILE: _("Content of mail reminding participants to fill their profile"),
        }
        help_text = []
        for choice_typ, text in help_texts.items():
            if choice_typ in delete_choice:
                continue
            help_text.append(f"<b>{choice_typ.label}</b>: {text}")
        self.fields["typ"].help_text = " - ".join(help_text)

    def clean(self) -> dict:
        """Validate association text form to prevent duplicates and enforce default rules.

        Validates that:
        - Only one default text exists per type within an association
        - Only one text exists per language-type combination within an association

        Returns:
            dict: The cleaned form data after validation

        Raises:
            ValidationError: If a duplicate default text or language-type combination
                           already exists for this association

        """
        cleaned_data = super().clean()

        # Extract form fields for validation
        default = cleaned_data.get("default")
        typ = cleaned_data.get("typ")
        language = cleaned_data.get("language")

        # Check for duplicate default text of the same type
        if default:
            res = AssociationText.objects.filter(
                association_id=self.params.get("association_id"), default=True, typ=typ
            )
            # Ensure we're not comparing against the current instance
            first = res.first()
            if first and first.pk != self.instance.pk:
                self.add_error("default", "There is already a language set as default!")

        # Check for duplicate language-type combination
        res = AssociationText.objects.filter(
            association_id=self.params.get("association_id"), language=language, typ=typ
        )
        first = res.first()
        # Ensure we're not comparing against the current instance
        if first and first.pk != self.instance.pk:
            self.add_error("language", "There is already a language of this type!")

        return cleaned_data


class ExeAssociationTranslationForm(BaseModelForm):
    """Django form for creating and editing association-specific translation overrides.

    This form provides the interface for organization administrators to create custom
    translations that override the default Django i18n strings. It allows specifying:
    - The original text (msgid) to override
    - The custom translation (msgstr)
    - The target language
    - Optional context for disambiguation
    - Active/inactive status

    The form is used in the executive (exe) dashboard for managing organization-wide
    translation customizations. The number field is excluded as it's auto-managed.
    """

    page_title = _("Translations")

    page_info = _("Manage custom translation overrides that replace default interface strings for this organization")

    class Meta:
        abstract = True
        model = AssociationTranslation
        exclude = ("number",)


class ExeAssociationRoleForm(BaseModelForm):
    """Form for managing association roles and permissions.

    Allows configuration of role-based access control
    including member assignment and permission management.
    """

    page_title = _("Roles")

    page_info = _("Manage organization roles, assign members, and configure the permissions granted to each role")

    class Meta:
        model = AssociationRole
        fields = ("name", "members", "association")
        widgets: ClassVar[dict] = {"members": AssociationMemberS2WidgetMulti}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure member widget with association context."""
        super().__init__(*args, **kwargs)
        # Configure member widget with association context
        self.configure_field_association("members", self.params.get("association_id"))
        # Prepare role-based permissions for association
        prepare_permissions_role(self, AssociationPermission)
        self.fields["members"].help_text = (
            _("If you don't find a user, save the role and then invite them by clicking this symbol:")
            + " <i class='fas fa-envelope'></i>"
        )

    def save(self, commit: bool = True) -> AssociationRole:  # noqa: FBT001, FBT002
        """Save form instance and update related role permissions."""
        instance = super().save(commit=commit)
        save_permissions_role(instance, self)
        # Member added directly to the role: drop any pending invite sent to them for this role
        member_emails = [email.lower() for email in instance.members.values_list("email", flat=True)]
        for invite in RoleInvite.objects.filter(association_role=instance, redeemed_by__isnull=True):
            if invite.email.lower() in member_emails:
                invite.delete()
        return instance


class ExeAppearanceForm(BaseModelCssForm):
    """Form for ExeAppearance."""

    page_title = _("Appearance")

    page_info = _("Customize the visual appearance of your organization by selecting a theme, colors, font, background")

    load_js: ClassVar[list] = ["appearance-colors"]

    class Meta:
        model = Association
        fields = ("font", "background", "pri_rgb", "sec_rgb", "ter_rgb")

    theme = forms.ChoiceField(
        choices=[("", "---"), *AppearanceTheme.choices],
        initial="",
        required=False,
        label=_("Theme"),
        help_text=THEME_HELP_TEXT,
    )

    association_css = forms.CharField(
        widget=Textarea(attrs={"rows": 15}),
        required=False,
        help_text=_(
            "Freely insert CSS commands, they will be reported in all pages  in the space of "
            "your Organization. In this way you can customize freely the appearance.",
        ),
        validators=[validate_css],
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with cancel prevention and CSS link visibility."""
        super().__init__(*args, **kwargs)
        self.prevent_canc = True
        self.show_link = ["id_association_css"]
        if self.instance.pk:
            self.initial["theme"] = self.instance.get_config("theme")
        self.order_fields(["theme"] + [f for f in self.fields if f != "theme"])

    def save(self, commit: bool = True) -> Association:  # noqa: FBT001, FBT002
        """Save form and persist theme configuration."""
        instance = super().save(commit=commit)
        save_all_element_configs(instance, {"theme": self.cleaned_data.get("theme", AppearanceTheme.NEBULA)})
        reset_association_configs(instance.id)
        return instance

    @staticmethod
    def get_css_path(instance: Association) -> str:
        """Return CSS file path for instance."""
        return f"css/{instance.slug}_{instance.css_code}.css"

    @staticmethod
    def get_input_css() -> str:
        """Return CSS class for association input fields."""
        return "association_css"


class ExeFeatureForm(FeatureForm):
    """Form for ExeFeature."""

    page_title = _("Features")

    page_info = _("Enable or disable features for your organization and all its events")

    load_js: ClassVar[list] = ["feature-search"]

    class Meta:
        model = Association
        fields: ClassVar[list] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the form and its features configuration."""
        super().__init__(*args, **kwargs)
        self._init_features(is_association=True)

    def save(self, commit: bool = True) -> Association:  # noqa: FBT001, FBT002, ARG002
        """Save form and reset association features cache."""
        # Save form without committing to database yet
        instance = super().save(commit=False)

        # Update related features and reset cache
        self._save_features(instance)
        reset_association_features(instance.id)

        return instance


class ExeConfigForm(ConfigForm):
    """Form for ExeConfig."""

    page_title = _("Configuration")

    page_info = _("Fine-tune the behavior of each activated feature by adjusting its configuration options")

    section_replace = True

    load_js: ClassVar[list] = ["config-search"]

    istr: ClassVar[list] = []

    class Meta:
        model = Association
        fields = ()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and prevent cancellation."""
        # Initialize parent class and prevent cancellation
        super().__init__(*args, **kwargs)
        self.prevent_canc = True

        # The access token is never shown back: an empty field keeps the stored one
        if MATTERMOST_TOKEN_CONFIG in self.fields:
            self.fields[MATTERMOST_TOKEN_CONFIG].widget = forms.PasswordInput(
                render_value=False, attrs={"autocomplete": "new-password"}
            )
            self.fields[MATTERMOST_TOKEN_CONFIG].initial = ""
            self.initial[MATTERMOST_TOKEN_CONFIG] = ""

        # The EasyVerein token and login secret are stored encrypted and never shown back
        for key in EASYVEREIN_SECRET_CONFIGS:
            if key in self.fields:
                self.fields[key].widget = forms.PasswordInput(render_value=False)
                self.fields[key].initial = ""
                self.initial.pop(key, None)

    def save(self, commit: bool = True) -> Association:  # noqa: FBT001, FBT002
        """Save the configuration, updating the published sessions if the options of the EasyVerein calendar change."""
        # Imported here: the EasyVerein services import the PDF utilities, which import the forms
        from larpmanager.utils.services.easyverein.calendar import (  # noqa: PLC0415
            CALENDAR_CONFIGS,
            queue_association_calendar,
        )

        association_id = self.instance.id
        previous = [get_association_config(association_id, name) for name in CALENDAR_CONFIGS]
        instance = super().save(commit=commit)
        if previous != [get_association_config(association_id, name) for name in CALENDAR_CONFIGS]:
            transaction.on_commit(lambda: queue_association_calendar(association_id))
        return instance

    def _get_custom_field(self, field_definition: dict, result_dict: dict) -> None:
        """Store integration tokens encrypted, keeping the existing value if left empty."""
        key = field_definition["key"]
        if key not in (MATTERMOST_TOKEN_CONFIG, *EASYVEREIN_SECRET_CONFIGS):
            super()._get_custom_field(field_definition, result_dict)
            return

        token = (self.cleaned_data.get(key) or "").strip()
        if token:
            encrypt = encrypt_mattermost_token if key == MATTERMOST_TOKEN_CONFIG else encrypt_easyverein_token
            result_dict[key] = encrypt(self.instance.id, token)
            if key == EASYVEREIN_TOKEN_CONFIG:
                # A new token may belong to another EasyVerein organization: ask it again
                result_dict[EASYVEREIN_ORGS_CONFIG] = ""

    def set_configs(self) -> None:
        """Configure association-level settings."""
        # 1. Appearance
        self.set_config_interface()

        # 2. Accounting
        self.set_config_accounting_1()
        self.set_config_accounting_2()

        # 3. Member
        self.set_config_members()
        self.set_config_membership()

        # 4. Miscellanea
        self.set_config_receipts()
        self.set_config_einvoice()
        self.set_config_others()

        # 5. Email and communications
        self.set_config_email()
        self.set_config_integration()
        self.set_config_mattermost()
        self.set_config_easyverein()
        self.set_config_publisher()

    def set_config_interface(self) -> None:
        """Configure interface and calendar display settings."""
        self.set_section("interface", _("Interface"))

        past_events_label = _("Hide past events")
        past_events_help_text = _("If selected, the link to past events is not shown.")
        self.add_configs("calendar_hide_past_events", ConfigType.BOOL, past_events_label, past_events_help_text)

        if self.params.get("skin_id") == 1:
            field_label = _("Characters shortcut")
            field_help_text = _("If selected, the sidebar shows a link to view all of a user's characters.")
            self.add_configs("user_characters_shortcut", ConfigType.BOOL, field_label, field_help_text)

        field_label = _("Registrations shortcut")
        field_help_text = _("If selected, the sidebar shows a link to view all of a user's registrations.")
        self.add_configs("user_registrations_shortcut", ConfigType.BOOL, field_label, field_help_text)

        website_label = _("Website")
        website_help_text = _("If selected, the website is shown for each event.")
        self.add_configs("calendar_website", ConfigType.BOOL, website_label, website_help_text)

        location_label = _("Where")
        location_help_text = _("If selected, the location is shown for each event.")
        self.add_configs("calendar_where", ConfigType.BOOL, location_label, location_help_text)

        authors_label = _("Authors")
        authors_help_text = _("If selected, the list of authors is shown for each event.")
        self.add_configs("calendar_authors", ConfigType.BOOL, authors_label, authors_help_text)

        genre_label = pgettext("event", "Genre")
        genre_help_text = pgettext("event", "If selected, the genre is shown for each event.")
        self.add_configs("calendar_genre", ConfigType.BOOL, genre_label, genre_help_text)

        tagline_label = _("Tagline")
        tagline_help_text = _("If selected, the tagline is shown for each event.")
        self.add_configs("calendar_tagline", ConfigType.BOOL, tagline_label, tagline_help_text)

        delete_label = _("Bulk delete")
        delete_help_text = _(
            "If enabled, allows items to be deleted in bulk. WARNING: deleted items might not be fully recoverable."
        )
        self.add_configs("allow_bulk_delete", ConfigType.BOOL, delete_label, delete_help_text)

    def set_config_email(self) -> None:
        """Configure email notification preferences and mail server settings."""
        self.set_section("email", _("Email notifications"))

        # Configure digest notifications carbon copy setting (only if main_mail exists)
        if self.instance.main_mail:
            digest_label = _("Notifications digest")
            digest_help_text = _(
                "If enabled, receive a single daily summary email instead of immediate notifications for registrations, payments, and invoice approvals."
            )
            self.add_configs("mail_exe_digest", ConfigType.BOOL, digest_label, digest_help_text)

            carbon_copy_label = _("Carbon copy")
            carbon_copy_help_text = _(
                "If enabled, sends a copy of every email sent to participants to the main email address."
            )
            self.add_configs("mail_cc", ConfigType.BOOL, carbon_copy_label, carbon_copy_help_text)

        mail_interval_label = _("Interval sending")
        mail_interval_help_text = _("In seconds, amount of time between each sent email (default: 3, minimum: 1).")
        self.add_configs("mail_interval", ConfigType.INT, mail_interval_label, mail_interval_help_text)

        # Configure new signup notification toggle
        new_signup_label = _("New signup")
        new_signup_help_text = _("If selected, send an email notification to organizers for new signups.")
        self.add_configs("mail_signup_new", ConfigType.BOOL, new_signup_label, new_signup_help_text)

        # Configure signup update notification setting
        signup_update_label = _("Signup update")
        signup_update_help_text = _("If selected, send an email notification to organizers for updated signups.")
        self.add_configs("mail_signup_update", ConfigType.BOOL, signup_update_label, signup_update_help_text)

        # Configure signup cancellation notification option
        signup_cancellation_label = _("Signup cancellation")
        signup_cancellation_help_text = _(
            "If selected, send organizers a notification email when a registration is cancelled.",
        )
        self.add_configs("mail_signup_del", ConfigType.BOOL, signup_cancellation_label, signup_cancellation_help_text)

        # Configure payment notification toggle
        payment_received_label = _("Payments received")
        payment_received_help_text = _("If selected, send organizers an email for each payment received.")
        self.add_configs("mail_payment", ConfigType.BOOL, payment_received_label, payment_received_help_text)

        # Configure payment approval reminder toggle
        payment_reminder_label = _("Payments to approve reminders")
        payment_reminder_help_text = _(
            "If selected, send a reminder email to organizers for payments still awaiting approval."
        )
        self.add_configs("mail_payment_reminder", ConfigType.BOOL, payment_reminder_label, payment_reminder_help_text)

        if "custom_mail" in self.params["features"]:
            self.set_section("custom_mail_server", _("Customised mail server"))
            empty_help_text = ""

            use_tls_label = "TLD"
            self.add_configs("mail_server_use_tls", ConfigType.BOOL, use_tls_label, empty_help_text)

            host_address_label = "Host Address"
            self.add_configs("mail_server_host", ConfigType.CHAR, host_address_label, empty_help_text)

            port_label = "Port"
            self.add_configs("mail_server_port", ConfigType.INT, port_label, empty_help_text)

            username_label = "Username"
            self.add_configs("mail_server_host_user", ConfigType.CHAR, username_label, empty_help_text)

            password_label = "Password"  # noqa: S105
            self.add_configs("mail_server_host_password", ConfigType.CHAR, password_label, empty_help_text)

    def set_config_others(self) -> None:
        """Configure miscellaneous association settings."""
        # Configure pre-registration preferences
        if "pre_register" in self.params["features"]:
            self.set_section("pre_reg", _("Pre-registration"))
            preferences_label = _("Enable preferences")
            preferences_help_text = _("If enabled, participants give a preference value when adding pre-registrations.")
            self.add_configs("pre_reg_preferences", ConfigType.BOOL, preferences_label, preferences_help_text)

        # Configure easter egg feature (centauri)
        if "centauri" in self.params["features"]:
            self.set_section("centauri", _("Easter egg"))

            # Probability and badge settings
            probability_label = _("Probability")
            probability_help_text = _("Probability of showing the special page (out of thousands).")
            self.add_configs("centauri_prob", ConfigType.INT, probability_label, probability_help_text)

            badge_label = _("Badge")
            badge_help_text = _("Name of badge to be awarded.")
            self.add_configs("centauri_badge", ConfigType.CHAR, badge_label, badge_help_text)

            # Content configuration
            description_label = _("Description")
            description_help_text = _("Description to be shown on the special page.")
            self.add_configs("centauri_descr", ConfigType.CHAR, description_label, description_help_text)

            page_label = _("Page")
            page_help_text = _("Contents of the special page.")
            self.add_configs("centauri_content", ConfigType.HTML, page_label, page_help_text)

        # Configure campaign-specific settings
        if "campaign" in self.params["features"]:
            self.set_section("campaign", _("Campaign"))

            move_registration_label = _("Allow registration transfers")
            move_registration_help_text = _("Allow registration switching between events.")
            self.add_configs("campaign_switch", ConfigType.BOOL, move_registration_label, move_registration_help_text)

        # Configure warehouse management options
        if "warehouse" in self.params["features"]:
            self.set_section("warehouse", _("Warehouse"))

            quantity_label = _("Quantity")
            quantity_help_text = _("If selected, add a field to track item quantities.")
            self.add_configs("warehouse_quantity", ConfigType.BOOL, quantity_label, quantity_help_text)

    def set_config_members(self) -> None:
        """Configure member-related form fields and sections in association settings.

        Sets up various user management options like event history visibility,
        membership fees, deadlines, voting, and reminder features for the association
        configuration form based on enabled features.

        Side effects:
            Modifies form fields in-place by adding configuration sections and fields
            for users, deadlines, membership, voting, and reminders
        """
        # Configure user profile and history display settings
        self.set_section("users", _("Users"))

        field_label = _("Event history")
        field_help_text = _("If enabled, a user's public page shows a list of all events they have attended.")
        self.add_configs("player_larp_history", ConfigType.BOOL, field_label, field_help_text)

        field_label = _("User flags")
        field_help_text = _(
            "If enabled, allows defining custom status flags for users and shows "
            "them to organizers handling registrations and payments."
        )
        self.add_configs("member_flags_active", ConfigType.BOOL, field_label, field_help_text)

        # Configure deadline management if feature is enabled
        if "deadlines" in self.params["features"]:
            self.set_section("deadlines", _("Deadline"))

            # Tolerance period before automatic cancellation
            field_label = _("Tolerance")
            field_help_text = _(
                "Number of days past the deadline beyond which registrations are marked to be cancelled (default 30 days).",
            )
            self.add_configs("deadline_tolerance", ConfigType.INT, field_label, field_help_text)

            # Reminder email frequency
            field_label = _("Frequency")
            field_help_text = _("Sets how often reminder emails are sent, in days (if not set, no emails are sent).")
            self.add_configs("deadline_days", ConfigType.INT, field_label, field_help_text)

        # Configure voting system if feature is enabled
        if "vote" in self.params["features"]:
            self.set_section("vote", _("Voting"))

            # Toggle voting availability
            field_label = _("Active")
            field_help_text = _("If selected, members can vote.")
            self.add_configs("vote_open", ConfigType.BOOL, field_label, field_help_text)

            # List of candidates for election
            field_label = _("Candidates")
            field_help_text = _("Candidates at the polls.")
            self.add_configs("vote_candidates", ConfigType.MEMBERS, field_label, field_help_text, self.instance.id)

            # Voting constraints: minimum and maximum votes per member
            field_label = _("Minimum votes")
            field_help_text = _("Minimum number of votes.")
            self.add_configs("vote_min", ConfigType.INT, field_label, field_help_text)

            field_label = _("Maximum votes")
            field_help_text = _("Maximum number of votes.")
            self.add_configs("vote_max", ConfigType.INT, field_label, field_help_text)

        # Configure reminder email system if feature is enabled
        if "remind" in self.params["features"]:
            self.set_section("remind", _("Reminder"))

            # Frequency of automated reminder emails
            field_label = _("Frequency")
            field_help_text = _("Sets how often reminder emails are sent, in days (default: 5).")
            self.add_configs("remind_days", ConfigType.INT, field_label, field_help_text)

            # Holiday scheduling for reminder emails
            field_label = _("Public Holidays")
            field_help_text = _("If enabled, the system will send reminders on holidays.")
            self.add_configs("remind_holidays", ConfigType.BOOL, field_label, field_help_text)

    def set_config_membership(self) -> None:
        """Configure membership fee fields in association settings."""
        if "membership" not in self.params["features"]:
            return

        self.set_section("membership", _("Members"))

        field_label = _("Age")
        field_help_text = _("Minimum age of members (leave empty for no limit).")
        self.add_configs("membership_age", ConfigType.INT, field_label, field_help_text)

        field_label = _("Annual fee")
        field_help_text = _("Annual fee required of members, starting from the beginning of the membership year.")
        self.add_configs("membership_fee", ConfigType.INT, field_label, field_help_text)

        field_label = _("Start day")
        field_help_text = _("Day of the year from which the membership year begins, in DD-MM format.")
        day_validator = RegexValidator(
            regex=r"^(0[1-9]|[12][0-9]|3[01])-(0[1-9]|1[0-2])$",
            message=_("Enter a valid date in DD-MM format") + " (e.g., 01-01, 15-06, 31-12).",
        )
        self.add_configs("membership_day", ConfigType.CHAR, field_label, field_help_text, [day_validator])

        field_label = _("Standalone Payment Window")
        field_help_text = _(
            "Number of months at the start of the year during which members may pay the annual fee "
            "without an active event registration."
        )
        self.add_configs("membership_grazing", ConfigType.INT, field_label, field_help_text)

    def set_config_accounting_1(self) -> None:
        """Configure accounting-related form fields for association settings."""
        # Configure payment gateway settings and fee options
        if "payment" in self.params["features"]:
            self.set_section("payment", _("Payments"))

            # Payment fee configuration - who pays gateway fees
            label_charge_fees_to_participant = _("Charge transaction fees to participant")
            help_text_charge_fees_to_participant = _(
                "If enabled, the system will automatically add payment gateway fees to the ticket price, so the participant covers them instead of the organization.",
            )
            self.add_configs(
                "payment_fees_user",
                ConfigType.BOOL,
                label_charge_fees_to_participant,
                help_text_charge_fees_to_participant,
            )

            # Payment amount modification controls
            label_disable_amount_change = _("Disable amount change")
            help_text_disable_amount_change = _(
                "If enabled, participants cannot change the payment amount for their registrations.",
            )
            self.add_configs(
                "payment_hide_amount",
                ConfigType.BOOL,
                label_disable_amount_change,
                help_text_disable_amount_change,
            )

            # Unique payment identification system
            label_unique_payment_code = _("Unique code")
            help_text_unique_payment_code = _(
                "If enabled, adds a unique code to each payment to help identify it.",
            )
            self.add_configs(
                "payment_special_code",
                ConfigType.BOOL,
                label_unique_payment_code,
                help_text_unique_payment_code,
            )

            # Manual payment receipt requirement
            label_require_payment_receipt = _("Require receipt for manual payments")
            help_text_require_payment_receipt = _(
                "If selected, participants must provide a receipt or invoice for manual payments.",
            )
            self.add_configs(
                "payment_require_receipt",
                ConfigType.BOOL,
                label_require_payment_receipt,
                help_text_require_payment_receipt,
            )

        # Configure VAT calculation settings for different cost components
        if "vat" in self.params["features"]:
            self.set_section("vat", _("VAT"))

            # VAT percentage for base ticket cost
            label_vat_on_ticket = _("Ticket")
            help_text_vat_on_ticket = _("Percentage of VAT to be calculated on the ticket cost alone.")
            self.add_configs("vat_ticket", ConfigType.INT, label_vat_on_ticket, help_text_vat_on_ticket)

            # VAT percentage for additional registration options
            label_vat_on_options = _("Options")
            help_text_vat_on_options = _(
                "Percentage of VAT to be calculated on the sum of the costs of the registration options.",
            )
            self.add_configs("vat_options", ConfigType.INT, label_vat_on_options, help_text_vat_on_options)

    def set_config_accounting_2(self) -> None:
        """Configure accounting-related form fields for association settings."""
        # Configure token system naming and display
        if "tokens" in self.params["features"]:
            self.set_section("tokens", _("Tokens"))

            # Customizable token display name
            label_token_display_name = _("Token name")
            help_text_token_display_name = _("Name to be displayed for tokens.")
            self.add_configs(
                "tokens_name",
                ConfigType.CHAR,
                label_token_display_name,
                help_text_token_display_name,
            )

        # Configure credit system naming and display
        if "credits" in self.params["features"]:
            self.set_section("credits", _("Credits"))

            # Customizable credit display name
            label_credit_display_name = _("Credits name")
            help_text_credit_display_name = _("Name to be displayed for credits.")
            self.add_configs(
                "credits_name",
                ConfigType.CHAR,
                label_credit_display_name,
                help_text_credit_display_name,
            )

            # Make credits readonly in events
            label_credit_readonly_event = _("Lock events")
            help_text_credit_readonly_event = _(
                "If enabled, prevents credits from being created or changed in the event panel."
            )
            self.add_configs(
                "credit_readonly_event",
                ConfigType.BOOL,
                label_credit_readonly_event,
                help_text_credit_readonly_event,
            )

        # Configure preselected refund percentage for cancelled registrations
        if "tokens" in self.params["features"] or "credits" in self.params["features"]:
            self.set_section("cancellation_refund", _("Cancellations"))
            perc_choices = [("", "---")] + [(str(perc), f"{perc} %") for perc in range(0, 101, 10)]
            self.add_configs(
                "cancellation_refund_perc",
                ConfigType.CHOICE,
                _("Refund percentage"),
                _(
                    "Percentage of the registration fee refunded, preselected when issuing a refund "
                    "for a cancelled registration."
                ),
                perc_choices,
            )

            # Preselected refund method, only meaningful when both tokens and credits are active
            if "tokens" in self.params["features"] and "credits" in self.params["features"]:
                method_choices = [("", "---"), ("t", _("Only tokens")), ("c", _("Both tokens and credits"))]
                self.add_configs(
                    "cancellation_refund_method",
                    ConfigType.CHOICE,
                    _("Return as"),
                    _("Refund method preselected when issuing a refund for a cancelled registration."),
                    method_choices,
                )

        # Configure treasury management and appointee selection
        if "treasurer" in self.params["features"]:
            self.set_section("treasurer", _("Treasury"))
            label_treasury_appointees = _("Appointees")
            help_text_treasury_appointees = _("Treasury appointees.")
            self.add_configs(
                "treasurer_appointees",
                ConfigType.MEMBERS,
                label_treasury_appointees,
                help_text_treasury_appointees,
                self.instance.id,
            )

        # Configure organization infrastructure fee calculation
        if "organization_tax" in self.params["features"]:
            self.set_section("organization_tax", _("Organizational fee"))
            label_organization_fee_percentage = _("Percentage")
            help_text_organization_fee_percentage = _(
                "Percentage of takings calculated as a fee for association infrastructure (in "
                "whole numbers from 0 to 100).",
            )
            self.add_configs(
                "organization_tax_perc",
                ConfigType.INT,
                label_organization_fee_percentage,
                help_text_organization_fee_percentage,
            )

        # Configure expense approval workflow settings
        if "expense" in self.params["features"]:
            self.set_section("expense", _("Expenses"))
            label_disable_event_approval = _("Disable event-level approval")
            help_text_disable_event_approval = _(
                "When enabled, expense approvals can only be managed from the organization dashboard."
            )
            self.add_configs(
                "expense_disable_orga",
                ConfigType.BOOL,
                label_disable_event_approval,
                help_text_disable_event_approval,
            )

    def set_config_publisher(self) -> None:
        """Configure external publications for associations."""
        if "publisher" not in self.params["features"]:
            return

        self.set_section("publication", _("Promotion"))

        self.add_configs(
            "publication_crew",
            ConfigType.BOOL,
            _("Publish staff"),
            _("If selected, publish staff members."),
        )
        self.add_configs(
            "publication_cast",
            ConfigType.BOOL,
            _("Publish players"),
            _("If selected, publish registered players."),
        )

        field_label = "ILDB - API key"
        field_help_text = _("Authentication token (mark all permissions).")
        self.add_configs("ildb_api_key", ConfigType.CHAR, field_label, field_help_text)

        field_label = "ILDB - Team ID"
        field_help_text = _("Your team ID.")
        self.add_configs("ildb_team_id", ConfigType.CHAR, field_label, field_help_text)

        if is_radar_available(self.instance.id):
            self.add_configs(
                "radar_enabled",
                ConfigType.BOOL,
                "LARP Radar",
                _(
                    "If selected, visible upcoming events with description and coordinates are published on "
                    "LARP Radar, sharing the event data and the organization main email."
                ),
            )

    def set_config_integration(self) -> None:
        """Configure app integration redirect settings for associations."""
        if "app_integration" not in self.params["features"]:
            return

        self.set_section("app_integration", _("App Integration"))

        field_label = _("Button text")
        field_help_text = _("Label shown on the topbar button to access the external application.")
        self.add_configs("app_integration_button_text", ConfigType.CHAR, field_label, field_help_text)

        field_label = _("Redirect URL")
        field_help_text = _("URL of the external application where the user will be redirected.")
        self.add_configs("app_integration_redirect_url", ConfigType.CHAR, field_label, field_help_text)

        field_label = _("Shared secret")
        field_help_text = _(
            "Secret key used to sign the JWT token for SSO authentication with the external application.",
        )
        self.add_configs("app_integration_secret", ConfigType.CHAR, field_label, field_help_text)

        field_label = _("Algorithm")
        field_help_text = _("Signing algorithm for the JWT token (default: HS256).")
        self.add_configs("app_integration_algorithm", ConfigType.CHAR, field_label, field_help_text)

    def set_config_mattermost(self) -> None:
        """Configure the Mattermost server and access token."""
        if "mattermost" not in self.params["features"]:
            return

        self.set_section("mattermost", "Mattermost")

        field_label = _("Server")
        field_help_text = _("Address of the Mattermost server, for example https://chat.example.org")
        self.add_configs(
            "mattermost_url", ConfigType.CHAR, field_label, field_help_text, extra_data=[validate_mattermost_url]
        )

        field_label = _("Access token")
        field_help_text = _(
            "Personal access token of a Mattermost account allowed to add users to teams and channels "
            "and to invite by email. It is stored encrypted; leave empty to keep the current one."
        )
        self.add_configs(MATTERMOST_TOKEN_CONFIG, ConfigType.CHAR, field_label, field_help_text)

    def set_config_easyverein(self) -> None:
        """Configure the connection to the EasyVerein API and the member groups."""
        if "easyverein" not in self.params["features"]:
            return

        self.set_section("easyverein", _("EasyVerein"))

        self.add_configs(
            "easyverein_api_version",
            ConfigType.CHAR,
            _("API version"),
            _("Version of the EasyVerein API to use") + " (v2.0)",
        )

        self.add_configs(
            EASYVEREIN_TOKEN_CONFIG,
            ConfigType.CHAR,
            _("API token"),
            _(
                "Token generated in the EasyVerein API settings. It is stored encrypted, leave empty to keep the "
                "current one"
            ),
        )

        self.add_configs(
            EASYVEREIN_OIDC_CLIENT_CONFIG,
            ConfigType.CHAR,
            _("Login client id"),
            _(
                "Client id of the OAuth2 application created in EasyVerein for the login with EasyVerein. Its "
                "redirect URL is the main domain of the installation followed by "
                "/accounts/oidc/easyverein/login/callback/"
            ),
        )

        self.add_configs(
            EASYVEREIN_OIDC_SECRET_CONFIG,
            ConfigType.CHAR,
            _("Login client secret"),
            _(
                "Client secret of the OAuth2 application created in EasyVerein for the login. It is stored "
                "encrypted, leave empty to keep the current one"
            ),
        )

        self.add_configs(
            "easyverein_member_groups",
            ConfigType.CHAR,
            _("Association member groups"),
            _(
                "Names of the EasyVerein member groups of association members, separated by commas. If empty, "
                "every linked member who has not resigned is an association member"
            ),
        )

        self.add_configs(
            "easyverein_department_groups",
            ConfigType.CHAR,
            _("Department groups"),
            _("Names of the EasyVerein member groups of this department, separated by commas"),
        )

        self.add_configs(
            "easyverein_invoices",
            ConfigType.BOOL,
            _("Invoices"),
            _(
                "If checked, each registration gets an invoice in EasyVerein, and the payments reconciled there "
                "are booked on the registration. Do not activate payment methods in LarpManager"
            ),
        )

        self.add_configs(
            "easyverein_invoice_prefix",
            ConfigType.CHAR,
            _("Invoice number prefix"),
            _("Prefix of the invoice numbers, unique for each organization") + " (LM-)",
        )

        self.add_configs(
            "easyverein_billing_account",
            ConfigType.CHAR,
            _("Billing account"),
            _("Number of the EasyVerein billing account of the invoice items (e.g. 43010)"),
        )

        sphere_choices = [
            ("", _("Collective item")),
            ("1", _("Non-profit area")),
            ("2", _("Asset management")),
            ("3", _("Purpose operation")),
            ("4", _("Commercial business operation")),
        ]
        self.add_configs(
            "easyverein_sphere",
            ConfigType.CHOICE,
            _("Sphere"),
            _("SKR42 tax sphere of the invoice items"),
            sphere_choices,
        )

        self.add_configs(
            "easyverein_bank_account",
            ConfigType.CHAR,
            _("Bank account"),
            _("IBAN, name or id of the EasyVerein bank account shown on the invoices"),
        )

        self.add_configs(
            "easyverein_payment_info",
            ConfigType.HTML,
            _("Payment instructions"),
            _(
                "Instructions shown to participants to pay their invoice: {number} is replaced by the invoice "
                "number, {amount} by the amount to pay, {iban}, {bic} and {account_holder} by the bank account "
                "and {epc_qr} by the QR code (GiroCode) for banking apps"
            ),
        )

        self.add_configs(
            "easyverein_calendar_id",
            ConfigType.CHAR,
            _("Calendar"),
            _(
                "Name, short name or identifier of the EasyVerein calendar of the department. If set, the "
                "visible sessions are published there, and updated or removed when they change"
            ),
        )

        self.add_configs(
            "easyverein_calendar_public",
            ConfigType.BOOL,
            _("Public calendar events"),
            _("If checked, the calendar events are visible to people outside the association"),
        )

    def set_config_receipts(self) -> None:
        """Configure APS non-fiscal receipt header fields."""
        if "receipts" not in self.params["features"]:
            return

        self.set_section("receipts", _("Receipts"))

        self.add_configs(
            "receipt_legal_name",
            ConfigType.CHAR,
            _("Full name"),
            _("Name as will appear on the receipt header."),
        )

        self.add_configs(
            "receipt_sede_legale",
            ConfigType.CHAR,
            _("Legal address"),
            _("Full address of the association."),
        )

        self.add_configs(
            "receipt_codice_fiscale",
            ConfigType.CHAR,
            _("Fiscal code"),
            _("Tax identification code of the association."),
        )

        self.add_configs(
            "receipt_runts",
            ConfigType.CHAR,
            _("RUNTS registration"),
            _("Registration info") + ", e.g. 'Iscritta al RUNTS sez. APS'.",
        )

    def set_config_einvoice(self) -> None:
        """Configure electronic invoice settings for associations."""
        if "e-invoice" not in self.params["features"]:
            return

        self.set_section("einvoice", _("Electronic invoice"))

        # Basic company information fields
        field_label = "Denominazione"
        field_help_text = ""
        self.add_configs("einvoice_denominazione", ConfigType.CHAR, field_label, field_help_text)

        field_label = "Id codice"
        field_help_text = ""
        self.add_configs("einvoice_idcodice", ConfigType.CHAR, field_label, field_help_text)

        field_label = "Partita Iva"
        field_help_text = ""
        self.add_configs("einvoice_partitaiva", ConfigType.CHAR, field_label, field_help_text)

        # Tax regime and VAT configuration
        field_label = "Regime Fiscale"
        field_help_text = "RF19: forfettario, RF01: ordinario, RF05: agevolato, RF07: commerciale"
        self.add_configs("einvoice_regimefiscale", ConfigType.CHAR, field_label, field_help_text)

        field_label = "Aliquota Iva"
        field_help_text = "Se assente, indicare 0"
        self.add_configs("einvoice_aliquotaiva", ConfigType.CHAR, field_label, field_help_text)

        field_label = "Natura"
        field_help_text = "Indicare solo se rata 0"
        self.add_configs("einvoice_natura", ConfigType.CHAR, field_label, field_help_text)

        # Company address information
        field_label = "Indirizzo"
        field_help_text = ""
        self.add_configs("einvoice_indirizzo", ConfigType.CHAR, field_label, field_help_text)

        field_label = "Numero civico"
        field_help_text = ""
        self.add_configs("einvoice_numerocivico", ConfigType.CHAR, field_label, field_help_text)

        field_label = "CAP"
        field_help_text = ""
        self.add_configs("einvoice_cap", ConfigType.CHAR, field_label, field_help_text)

        # Geographic location fields
        field_label = _("Municipality")
        field_help_text = ""
        self.add_configs("einvoice_comune", ConfigType.CHAR, field_label, field_help_text)

        field_label = _("Province")
        field_help_text = "Due lettere maiuscole"
        self.add_configs("einvoice_provincia", ConfigType.CHAR, field_label, field_help_text)

        field_label = _("Nation")
        field_help_text = "Due lettere maiuscole"
        self.add_configs("einvoice_nazione", ConfigType.CHAR, field_label, field_help_text)

        # Electronic invoice routing configuration
        field_label = "Codice Destinatario"
        field_help_text = "Codice canala intermediario"
        self.add_configs("einvoice_codicedestinatario", ConfigType.CHAR, field_label, field_help_text)


class FirstAssociationForm(SlugFormMixin, BaseModelForm):
    """Form for creating a new association during initial setup.

    Simplified form for first-time association creation
    with essential fields only.
    """

    class Meta:
        model = Association
        fields = ("name", "profile", "slug", "payment_currency", "timezone")
        widgets: ClassVar[dict] = {
            "slug": SlugInput,
        }

    # Identifies a rendering of the form, to recognize a repeated submit
    join_token = forms.UUIDField(required=False, initial=uuid.uuid4, widget=forms.HiddenInput)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form, adding the message shown when the browser rejects the name."""
        super().__init__(*args, **kwargs)

        self.fields["name"].widget.attrs["data-invalid-message"] = NAME_WITHOUT_ALPHANUMERIC_ERROR

    def clean_name(self) -> str:
        """Reject names without any letter or number."""
        data: str = self.cleaned_data["name"]

        if not any(character.isalnum() for character in data):
            raise ValidationError(NAME_WITHOUT_ALPHANUMERIC_ERROR)

        return data

    def slug_scope(self) -> QuerySet:
        """Return the associations among which the slug must be unique."""
        return Association.objects.all()

    def reserved_slugs(self) -> Collection[str]:
        """Return the technical subdomains and the main domains labels, as the domain root would load them."""
        main_domains = AssociationSkin.objects.values_list("domain", flat=True)
        return RESERVED_SUBDOMAINS | {domain.split(".")[0] for domain in main_domains}


class ExeQuickSetupForm(QuickSetupForm):
    """Form for ExeQuickSetup."""

    page_title = _("Quick Setup")

    page_info = _("Select which common features to activate for your organization to get started quickly")

    class Meta:
        model = Association
        fields: ClassVar[list] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize association setup form with feature configuration options.

        Sets up available features and configuration options based on
        association settings and skin preferences.

        Args:
            *args: Variable positional arguments
            **kwargs: Variable keyword arguments

        """
        super().__init__(*args, **kwargs)
        self.setup = {}

        if self.instance.skin_id == 1:
            self.setup.update(
                {
                    "campaign": (
                        True,
                        _("Campaign"),
                        _("Do you want to manage campaigns, a series of events that share the same characters?"),
                    ),
                },
            )

        self.setup.update(
            {
                "publisher": (
                    True,
                    _("Promotion"),
                    _("Do you want to make your upcoming events visible to external sites through a public API?"),
                ),
                "payment": (True, _("Payments"), _("Do you want to accept payments processed through the system?")),
                "payment_fees_user": (
                    False,
                    _("Transaction fees"),
                    _(
                        "Do you want to add payment gateway fees to the ticket price so the user pays them instead of the organization?",
                    ),
                ),
                "membership": (
                    True,
                    _("Membership"),
                    _("Do you want users to join events only after an approval process?"),
                ),
                "deadlines": (
                    True,
                    _("Deadlines"),
                    _("Do you want a dashboard to track and manage deadlines missed by registered users?"),
                ),
                "remind": (
                    True,
                    _("Reminders"),
                    _(
                        "Do you want to enable automatic email reminders for registered users who miss a deadline?",
                    ),
                ),
                "help": (True, _("Help"), _("Do you want to manage user help requests directly through the platform?")),
                "donate": (True, _("Donations"), _("Do you want to allow users to make voluntary donations?")),
            },
        )

        self.init_fields(get_association_features(self.instance.pk))


class ExePreferencesForm(ConfigForm):
    """Form for ExePreferences."""

    page_title = _("Personal preferences")

    page_info = _(
        "Set your personal theme, notification digest mode, and interface version; "
        "these settings override the organization defaults for your account only"
    )

    load_js: ClassVar[list] = ["appearance-colors"]

    class Meta:
        model = Member
        fields = ()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with default settings."""
        super().__init__(*args, **kwargs)

        # Configure form behavior flags
        self.prevent_canc = True
        self.show_sections = True

    def set_configs(self) -> None:
        """Add interface configuration options to the form."""
        # Define interface configuration section
        self.set_section("interface", _("Interface"))

        self.add_configs(
            "sidebar_recent",
            ConfigType.BOOL,
            _("Recent pages"),
            _("If enabled, the pages you use most are also shown at the top of the sidebar."),
        )

        theme_choices = [("", "---")] + [
            (value, label) for value, label in AppearanceTheme.choices if value != AppearanceTheme.HALO
        ]
        self.add_configs(
            "member_theme",
            ConfigType.CHOICE,
            _("Theme"),
            _("Personal theme preference, overrides the event and organization theme."),
            theme_choices,
        )

        # Add organizer digest mode toggle option
        digest_mode_label = _("Notifications digest")
        digest_mode_help_text = _(
            "If enabled, receive a single daily summary email instead of immediate notifications for registrations, payments, and invoice approvals."
        )
        self.add_configs(
            "mail_orga_digest",
            ConfigType.BOOL,
            digest_mode_label,
            digest_mode_help_text,
        )

        assoc_version = self.params.get("assoc_version", 0)
        latest = self.params.get("latest_available_version", 0)
        if assoc_version < latest:
            version_choices = [("", "---")] + [
                (str(v["number"]), f"{v['number']} - {v['description']}")
                for v in VERSIONS
                if v["available"] and v["number"] >= assoc_version
            ]
            self.add_configs(
                "interface_version",
                ConfigType.CHOICE,
                _("Interface version"),
                _("Personal interface version preference, overrides the organization setting"),
                version_choices,
            )

    def save(self, commit: bool = True) -> Any:  # noqa: FBT001, FBT002
        """Save preferences and invalidate event links cache for real-time theme update."""
        instance = super().save(commit=commit)
        association_id = self.params.get("association_id")
        if association_id:
            reset_event_links(instance.id, association_id)
        return instance
