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
import os
import re
from collections import OrderedDict
from typing import TYPE_CHECKING, Any, ClassVar

import pycountry
from dateutil.relativedelta import relativedelta
from django import forms
from django.conf import settings as conf_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm, SetPasswordForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db.models import Max, Q
from django.forms import Textarea
from django.template import loader
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _
from django_recaptcha.fields import ReCaptchaField
from django_registration.forms import RegistrationFormUniqueEmail

from larpmanager.cache.config import get_association_config
from larpmanager.forms.base import BaseAccForm, BaseForm, BaseModelForm, FormMixin
from larpmanager.forms.utils import (
    AssociationMemberS2Widget,
    AssociationMemberS2WidgetMulti,
    DatePickerInput,
    NonceReCaptchaV3,
    get_members_queryset,
)
from larpmanager.models.accounting import AccountingItemMembership
from larpmanager.models.association import Association, MemberFieldType
from larpmanager.models.member import (
    Badge,
    GenderChoices,
    Member,
    MemberFlagDef,
    Membership,
    MembershipStatus,
    NewsletterChoices,
    VolunteerRegistry,
    get_legal_genders,
    get_legal_genders_map,
)
from larpmanager.utils.core.common import get_recaptcha_secrets
from larpmanager.utils.core.validators import FileTypeValidator
from larpmanager.utils.larpmanager.tasks import my_send_mail
from larpmanager.utils.services.easyverein.member import get_easyverein_managed_fields, is_easyverein_linked
from larpmanager.utils.users.member import NOTHING_TO_REPORT_FIELDS, is_uninformative_answer
from larpmanager.utils.users.shared_fields import SHARED_PROFILE_FIELDS

if TYPE_CHECKING:
    from collections.abc import Generator
    from datetime import date

    from larpmanager.models.base import BaseModel

logger = logging.getLogger(__name__)


class MyAuthForm(AuthenticationForm):
    """Custom authentication form with styled fields."""

    class Meta:
        model = User
        fields: ClassVar[list] = ["username", "password"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the form with custom widget configurations.

        Configures username and password fields with Bootstrap styling,
        removes labels, and sets appropriate input attributes for a clean
        inline form appearance.

        Args:
            *args: Variable length argument list passed to parent class.
            **kwargs: Arbitrary keyword arguments passed to parent class.

        """
        super().__init__(*args, **kwargs)

        # Configure username field with Bootstrap styling and email placeholder
        self.fields["username"].widget = forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("email"), "maxlength": 70},
        )
        # Remove label to create clean inline form appearance
        self.fields["username"].label = False

        # Configure password field with Bootstrap styling and secure input
        self.fields["password"].widget = forms.PasswordInput(
            attrs={"class": "form-control", "placeholder": _("password"), "maxlength": 70},
        )
        # Remove label for consistent styling with username field
        self.fields["password"].label = False


class MyRegistrationFormUniqueEmail(FormMixin, RegistrationFormUniqueEmail):
    """Custom registration form with unique email validation and GDPR compliance."""

    # noinspection PyUnresolvedReferences, PyProtectedMember
    def __init__(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """Initialize registration form with custom field configuration.

        Configures form fields for user registration including language selection,
        email validation, password fields, user details, newsletter preferences,
        GDPR consent, and reCAPTCHA when not in debug mode.

        Args:
            *args: Variable length argument list passed to parent class.
            **kwargs: Arbitrary keyword arguments. 'request' is extracted and stored
                if present, remaining kwargs passed to parent.

        """
        # Extract request object and initialize parent form
        self.request = kwargs.pop("request", None)
        super(RegistrationFormUniqueEmail, self).__init__(*args, **kwargs)

        # Remove username field - value will be generated from email in clean_username()
        del self.fields["username"]

        # Configure language selection field
        self.fields["lang"] = forms.ChoiceField(
            required=True,
            choices=conf_settings.LANGUAGES,
            label=Member._meta.get_field("language").verbose_name,  # noqa: SLF001  # Django model metadata
            help_text=Member._meta.get_field("language").help_text,  # noqa: SLF001  # Django model metadata
            initial=translation.get_language(),
        )

        # Set maximum length for email and password fields
        self.fields["email"].widget.attrs["maxlength"] = 70

        self.fields["password1"].widget.attrs["maxlength"] = 70

        # Add name and surname fields from Member model metadata
        self.fields["name"] = forms.CharField(
            required=True,
            label=Member._meta.get_field("name").verbose_name,  # noqa: SLF001  # Django model metadata
            help_text=Member._meta.get_field("name").help_text,  # noqa: SLF001  # Django model metadata
        )

        self.fields["surname"] = forms.CharField(
            required=True,
            label=Member._meta.get_field("surname").verbose_name,  # noqa: SLF001  # Django model metadata
            help_text=Member._meta.get_field("surname").help_text,  # noqa: SLF001  # Django model metadata
        )

        # Configure newsletter subscription preferences
        self.fields["newsletter"] = forms.ChoiceField(
            required=True,
            choices=NewsletterChoices.choices,
            label=Member._meta.get_field("newsletter").verbose_name,  # noqa: SLF001  # Django model metadata
            help_text=Member._meta.get_field("newsletter").help_text,  # noqa: SLF001  # Django model metadata
            initial=NewsletterChoices.ALL,
        )

        # Add GDPR consent checkbox
        self.fields["share"] = forms.BooleanField(
            required=True,
            label=_("Authorisation"),
            help_text=_(
                "Do you consent to the sharing of your personal data in accordance with the GDPR and our Privacy Policy",
            )
            + "?",
        )

        # Add reCAPTCHA field in production environments
        if not conf_settings.DEBUG and not os.getenv("PYTEST_CURRENT_TEST"):
            public, private = get_recaptcha_secrets(self.request)
            if public and private:
                self.fields["captcha"] = ReCaptchaField(
                    widget=NonceReCaptchaV3(request=self.request),
                    label="Captcha",
                    public_key=public,
                    private_key=private,
                )

        # Reorder fields to place language selection first
        new_order = ["lang"] + [key for key in self.fields if key != "lang"]
        self.fields = OrderedDict((key, self.fields[key]) for key in new_order)

    def clean_email(self) -> str:
        """Validate that the email is not already used by an existing user."""
        email = self.cleaned_data.get("email")
        if not email:
            return email

        # Check if a user already exists with this email (as username or as email,
        # e.g. an account created via SSO where username != email)
        if User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
            raise ValidationError(
                _("A user with this email address already exists. Please use a different email or try logging in."),
            )

        return email

    def save(self, commit: bool = True) -> User:  # noqa: FBT001, FBT002
        """Save user and update associated member profile with form data."""
        # Create user instance from parent form
        user = super(RegistrationFormUniqueEmail, self).save(commit=False)

        # Force username = email
        user.username = user.email

        if commit:
            user.save()

            user.member.newsletter = self.cleaned_data["newsletter"]
            user.member.language = self.cleaned_data["lang"]
            user.member.name = self.cleaned_data["name"]
            user.member.surname = self.cleaned_data["surname"]
            user.member.save()

        return user


class MyPasswordResetConfirmForm(SetPasswordForm):
    """Custom password reset confirmation form with field limits."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with password field constraints."""
        super().__init__(*args, **kwargs)
        # Limit password field to 70 characters
        self.fields["new_password1"].widget.attrs["maxlength"] = 70


class MyPasswordResetForm(PasswordResetForm):
    """Custom password reset form with association-specific handling."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with email field constraints."""
        super().__init__(*args, **kwargs)
        self.fields["email"].widget.attrs["maxlength"] = 70

    def get_users(self, email: str) -> Generator:
        """Return active users matching the given email (case-insensitive)."""
        # noinspection PyProtectedMember
        active_users = get_user_model()._default_manager.filter(email__iexact=email, is_active=True)  # noqa: SLF001  # Django model manager
        return (u for u in active_users)

    def send_mail(
        self,
        subject_template_name: str,
        email_template_name: str,
        context: dict,
        from_email: str,  # noqa: ARG002
        to_email: str,
        html_email_template_name: str | None = None,  # noqa: ARG002
    ) -> None:
        """Send a django.core.mail.EmailMultiAlternatives to `to_email`.

        Args:
            subject_template_name: Template name for email subject
            email_template_name: Template name for email body
            context: Context dictionary for template rendering
            from_email: Sender email address
            to_email: Recipient email address
            html_email_template_name: Optional HTML template name

        Returns:
            None

        """
        # Render email subject from template and remove newlines
        subject = loader.render_to_string(subject_template_name, context)
        # Email subject *must not* contain newlines
        subject = "".join(subject.splitlines())

        # Render email body from template
        body = loader.render_to_string(email_template_name, context)

        # Log password reset attempt for debugging
        logger.debug("Password reset context: domain=%s, uid=%s", context.get("domain"), context.get("uid"))

        # The link grants access to the account: only its owner may read it
        my_send_mail(subject, body, to_email, sensitive=True)


class AvatarForm(BaseForm):
    """Form for uploading user avatar images."""

    image = forms.ImageField(label="Select an image", required=False)


class LanguageForm(BaseForm):
    """Form for selecting user interface language."""

    language = forms.ChoiceField(
        choices=conf_settings.LANGUAGES,
        label=_("Select a language"),
        widget=forms.Select(attrs={"class": "form-control"}),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with current language pre-selected."""
        current_lang = kwargs.pop("current_language")
        super().__init__(*args, **kwargs)
        self.fields["language"].initial = current_lang


# noinspection PyUnresolvedReferences
COUNTRY_CHOICES = sorted([(country.alpha_2, country.name) for country in pycountry.countries], key=lambda x: x[1])

# noinspection PyUnresolvedReferences
FULL_PROVINCE_CHOICES = sorted(
    [(province.code, province.name, province.country_code) for province in pycountry.subdivisions],
    key=lambda x: x[1],
)

PROVINCE_CHOICES = [("", "----")] + [(province[0], province[1]) for province in FULL_PROVINCE_CHOICES]

country_subdivisions_map = {}
for province in FULL_PROVINCE_CHOICES:
    if province[2] == "IT" and re.match(r"^IT-\d{2}", province[0]):
        continue
    if province[2] not in country_subdivisions_map:
        country_subdivisions_map[province[2]] = []
    country_subdivisions_map[province[2]].append([province[0], province[1]])


MEMBERSHIP_CHOICES = (
    ("e", _("Absent")),
    ("j", _("Nothing")),
    ("s", _("Submitted")),
    ("a", _("Accepted")),
    ("p", _("Quota")),
)


class ResidenceWidget(forms.MultiWidget):
    """Represents ResidenceWidget model."""

    template_name = "forms/widgets/residence_widget.html"

    def __init__(self, attrs: dict[str, Any] | None = None) -> None:
        """Initialize the multi-widget with country, province, city, postal code, street, and house number fields."""
        # Common attributes for all text input widgets
        attr_common = {"class": "form-control"}

        # Define all address component widgets
        widgets = [
            forms.Select(choices=COUNTRY_CHOICES),
            forms.Select(choices=PROVINCE_CHOICES),
            forms.TextInput(attrs={**attr_common, "placeholder": _("Municipality")}),
            forms.TextInput(attrs={**attr_common, "placeholder": _("Postal code")}),
            forms.TextInput(attrs={**attr_common, "placeholder": _("Street")}),
            forms.TextInput(attrs={**attr_common, "placeholder": _("House number")}),
        ]

        super().__init__(widgets, attrs)

    def decompress(self, value: str | None) -> list[str | None]:
        """Split value by '|' or return list of 6 None values."""
        if value:
            return value.split("|")
        return [None] * 6


def validate_no_pipe(value: str) -> None:
    """Validate that the value does not contain pipe characters."""
    if "|" in value:
        raise forms.ValidationError(_("Value not allowed:") + " |")


class ResidenceField(forms.MultiValueField):
    """Represents ResidenceField model."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the field with residence-specific subfields and widget."""
        # Define subfields for country, province, city, postal code, address, and civic number
        fields = [
            forms.ChoiceField(choices=COUNTRY_CHOICES),
            forms.ChoiceField(choices=PROVINCE_CHOICES, required=False),
            forms.CharField(validators=[validate_no_pipe]),
            forms.CharField(max_length=7, validators=[validate_no_pipe]),
            forms.CharField(max_length=30, validators=[validate_no_pipe]),
            forms.CharField(max_length=10, validators=[validate_no_pipe]),
        ]

        # Initialize custom widget for residence input
        widget = ResidenceWidget(attrs=None)
        super().__init__(*args, fields=fields, widget=widget, **kwargs)

    def compress(self, values_list: list[str | None]) -> str:
        """Join list values into pipe-separated string, replacing None with empty string."""
        if not values_list:
            return ""
        # Replace None values with empty strings
        sanitized_values = [value if value is not None else "" for value in values_list]
        return "|".join(sanitized_values)

    def clean(self, value: list | None) -> str:
        """Clean and validate field values, handling empty values appropriately.

        Args:
            value: List of field values to clean, or None if empty.

        Returns:
            Compressed list of cleaned field values.

        Raises:
            forms.ValidationError: If any field validation fails.

        """
        # Handle empty/None input by creating default values for all fields
        if not value:
            return self.compress([None] * len(self.fields))

        cleaned_data = []
        # Process each field value individually
        for i, field in enumerate(self.fields):
            # Special handling for second field (index 1) - allow empty strings
            if i == 1 and (value[i] in (None, "")):
                cleaned_data.append("")
            else:
                # Apply field-specific validation and cleaning
                cleaned_data.append(field.clean(value[i]))

        # Compress cleaned data into final format
        return self.compress(cleaned_data)


class BaseProfileForm(BaseModelForm):
    """Form for BaseProfile."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize base profile form with field filtering based on association settings.

        Args:
            *args: Positional arguments passed to parent
            **kwargs: Keyword arguments passed to parent

        """
        super().__init__(*args, **kwargs)

        # Cache frequently accessed request data
        self.allowed = self.params.get("members_fields")

        # Use cached association data
        association = Association.objects.get(pk=self.params.get("association_id"))

        # Pre-split and cache field sets
        self.mandatory = set(association.mandatory_fields.split(","))
        self.optional = set(association.optional_fields.split(","))

        # Field filtering
        always_allowed = {"name", "surname", "language"}
        fields_to_delete = [f for f in self.fields if f not in self.allowed and f not in always_allowed]

        # Batch delete fields
        for f in fields_to_delete:
            self.delete_field(f)

        # Handle residence address field if needed
        if "residence_address" in self.allowed:
            self.fields["residence_address"] = ResidenceField(label=_("Residence address"))
            self.fields["residence_address"].required = "residence_address" in self.mandatory

            if self.instance.pk and self.instance.residence_address:
                residence_data = self.instance.residence_address
                self.initial["residence_address"] = residence_data

                # Safe split with error handling
                try:
                    aux = residence_data.split("|")
                    self.initial_nation = aux[0] if len(aux) > 0 else ""
                    self.initial_province = aux[1] if len(aux) > 1 else ""
                except (IndexError, AttributeError):
                    self.initial_nation = ""
                    self.initial_province = ""

            # Only assign if needed (avoid unnecessary memory allocation)
            self.country_subdivisions_map = country_subdivisions_map

        self._lock_easyverein_fields()
        if "gender" in self.fields:
            self._init_legal_gender(association)

    def _init_legal_gender(self, association: Association) -> None:
        """Offer the legal genders of the member's nationality, or of the organization's country when it is missing.

        The value already saved is always kept, so that changing nationality does not lose it.
        """
        fallback_country = association.nationality or ""
        if self.is_bound and "nationality" in self.fields and not self.fields["nationality"].disabled:
            nationality = self.data.get(self.add_prefix("nationality"))
        else:
            nationality = self.instance.nationality
        allowed = {str(gender) for gender in get_legal_genders(nationality or fallback_country)}

        saved = self.instance.gender if self.instance.pk else None
        self.fields["gender"].choices = [
            (value, label)
            for value, label in self.fields["gender"].choices
            if not value or value in allowed or value == saved
        ]

        # Used by the profile page to update the choices when the member changes nationality
        self.legal_genders = {
            "countries": get_legal_genders_map(),
            "labels": {value: str(label) for value, label in GenderChoices.choices},
            "fallback": fallback_country.lower(),
            "saved": saved or "",
        }

    def _lock_easyverein_fields(self) -> None:
        """Make read-only the fields whose value comes from EasyVerein, for linked members."""
        if "easyverein" not in self.params.get("features", {}) or not self.instance.pk:
            return
        if not is_easyverein_linked(self.instance.pk):
            return

        for field_name in get_easyverein_managed_fields(self.instance.pk):
            value = getattr(self.instance, field_name, None)
            if field_name not in self.fields or not value:
                continue
            field = self.fields[field_name]
            field.disabled = True
            field.help_text = _("Managed in EasyVerein")
            # Disabled fields are cleaned from their initial value, the address field expects its parts
            if field_name == "residence_address":
                self.initial[field_name] = value.split("|")


class ProfileForm(BaseProfileForm):
    """Form for Profile."""

    class Meta:
        model = Member
        fields = (
            "name",
            "surname",
            "nickname",
            "pronoun",
            "social_contact",
            "first_aid",
            "diet",
            "safety",
            "accessibility",
            "newsletter",
            "presentation",
            "birth_date",
            "birth_place",
            "birth_province",
            "nationality",
            "document_type",
            "document",
            "document_issued",
            "document_expiration",
            "fiscal_code",
            "phone_contact",
            "legal_name",
            "gender",
        )

        widgets: ClassVar[dict] = {
            "diet": Textarea(attrs={"rows": 5}),
            "safety": Textarea(attrs={"rows": 5}),
            "accessibility": Textarea(attrs={"rows": 5}),
            "presentation": Textarea(attrs={"rows": 5}),
            "birth_date": DatePickerInput,
            "document_issued": DatePickerInput,
            "document_expiration": DatePickerInput,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize member form with dynamic field validation and configuration.

        Sets mandatory fields, handles voting candidates, and adds required
        data sharing consent field based on membership status.

        Args:
            *args: Variable positional arguments
            **kwargs: Variable keyword arguments including request context

        """
        super().__init__(*args, **kwargs)

        self._mark_mandatory_fields()

        # Handle presentation field for voting candidates
        if "presentation" in self.fields:
            vote_cands = get_association_config(
                self.params.get("association_id"), "vote_candidates", context=self.params
            ).split(",")
            if not self.instance.pk or str(self.instance.pk) not in vote_cands:
                self.delete_field("presentation")

        # Set default values
        self.initial.setdefault("phone_contact", "+XX")
        self.initial.setdefault("birth_date", "00/00/0000")

        # Ask consent until the profile is compiled, and again when the organization collects other fields
        membership = self.params.get("membership") if self.instance.pk else None
        compiled = bool(membership and membership.compiled)
        added = set(self.get_shared_fields()) - set(membership.shared_fields.split(",")) if compiled else set()
        if not compiled or added:
            self.fields["share"] = forms.BooleanField(
                required=True,
                label=_("Authorisation"),
                help_text=_(
                    "Do you consent to the sharing of your personal data in accordance with the GDPR and our Privacy Policy",
                )
                + "?",
            )
            if added:
                labels = ", ".join(str(self.fields[name].label) for name in self.fields if name in added)
                self.fields["share"].help_text += " " + _("Data requested since your last confirmation: %(fields)s") % {
                    "fields": labels
                }

    def get_shared_fields(self) -> list[str]:
        """Return the names of the fields shared with the organization by confirming this form."""
        return [field_name for field_name in SHARED_PROFILE_FIELDS if field_name in self.fields]

    def _mark_mandatory_fields(self) -> None:
        """Set mandatory fields as required, and add the mandatory marker to their labels (name and surname always)."""
        mandatory_asterisk = " (*)"
        for field_name, field in self.fields.items():
            if field_name in self.mandatory:
                field.required = True
            elif field_name not in ("name", "surname"):
                continue
            field.label = _(field.label) + mandatory_asterisk

    def clean_phone_contact(self) -> Any:
        """Validate phone uniqueness with a helpful recovery message."""
        data = self.cleaned_data.get("phone_contact")
        if not data:
            return data

        duplicates = Member.objects.filter(phone_contact=data)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise ValidationError(
                _(
                    "Looks like an account already exists with this phone number! "
                    "You can recover your account from the login page, "
                    "or contact support if you need assistance."
                )
            )

        return data

    def clean_birth_date(self) -> date:
        """Optimized birth date validation with cached association data."""
        data = self.cleaned_data["birth_date"]
        logger.debug("Validating birth date: %s", data)

        # Use cached association
        association_id = self.params["association_id"]

        # Use cached features
        features = self.params["features"]

        if "membership" in features:
            min_age = get_association_config(association_id, "membership_age", context=self.params)
            if min_age:
                try:
                    min_age = int(min_age)
                    logger.debug("Checking minimum age %s against birth date %s", min_age, data)
                    age_diff = relativedelta(timezone.localdate(), data).years
                    if age_diff < min_age:
                        raise ValidationError(_("Minimum age: %(number)d") % {"number": min_age})
                except (ValueError, TypeError) as e:
                    logger.warning("Invalid membership_age config: %s, error: %s", min_age, e)

        return data

    def clean(self) -> dict[str, Any]:
        """Validate profile photo requirements, and blank placeholder answers in nothing-to-report fields."""
        cleaned_data = super().clean()

        for field_name in NOTHING_TO_REPORT_FIELDS:
            if field_name in cleaned_data and is_uninformative_answer(cleaned_data[field_name]):
                cleaned_data[field_name] = None

        # Check if profile photo is both allowed and mandatory, then validate presence
        if "profile" in self.allowed and "profile" in self.mandatory and not self.instance.profile:
            self.add_error(None, _("Please upload your profile photo!"))

        return cleaned_data

    def save(self, commit: bool = True) -> BaseModel:  # noqa: FBT001, FBT002
        """Save form instance with residence address if provided."""
        instance = super().save(commit=False)

        # Update residence address if present in cleaned data
        if "residence_address" in self.cleaned_data:
            instance.residence_address = self.cleaned_data["residence_address"]

        if commit:
            instance.save()
        return instance


class MembershipRequestForm(forms.ModelForm):
    """Form for MembershipRequest."""

    class Meta:
        model = Membership
        fields = ("request", "document")

    request = forms.FileField(
        label=_("Request signed"),
        help_text=_("Upload a scan of your signed application (image or PDF document)."),
        validators=[FileTypeValidator(allowed_types=["image/*", "application/pdf"])],
    )

    document = forms.FileField(
        label=_("Photo of an ID"),
        help_text=_("Upload a photo of the identity document listed in the request (image or PDF)."),
        validators=[FileTypeValidator(allowed_types=["image/*", "application/pdf"])],
    )


class MembershipConfirmForm(BaseForm):
    """Form for MembershipConfirm."""

    confirm_1 = forms.BooleanField(required=True, initial=False)
    confirm_2 = forms.BooleanField(required=True, initial=False)
    confirm_3 = forms.BooleanField(required=True, initial=False)
    confirm_4 = forms.BooleanField(required=True, initial=False)


class MembershipResponseForm(BaseForm):
    """Form for MembershipResponse."""

    is_approved = forms.BooleanField(required=False, initial=True)
    response = forms.CharField(
        required=False,
        max_length=1000,
        help_text=_(
            "Optional text to be included in the email sent to the participant to notify them of the approval decision",
        ),
    )


class ExeVolunteerRegistryForm(BaseModelForm):
    """Form for ExeVolunteerRegistry."""

    page_title = _("Volunteer data")

    page_info = _(
        "Manage the volunteer registry: view, add, and edit volunteer records, and print an official PDF copy"
    )

    class Meta:
        model = VolunteerRegistry
        exclude: ClassVar[list] = []

        widgets: ClassVar[dict] = {
            "member": AssociationMemberS2Widget,
            "start": DatePickerInput,
            "end": DatePickerInput,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure member widget with association ID."""
        super().__init__(*args, **kwargs)
        self.configure_field_association("member", self.params["association_id"])

    def clean_member(self) -> Member:
        """Validate member is not already registered as volunteer for this association."""
        member = self.cleaned_data["member"]

        # Check for existing volunteer entries for this member and association
        lst = VolunteerRegistry.objects.filter(member=member, association_id=self.params["association_id"])
        if lst.count() > 1:
            msg = "Volunteer entry already existing!"
            raise ValidationError(msg)

        return member


class MembershipForm(BaseAccForm):
    """Form for Membership."""

    amount = forms.DecimalField(min_value=0.01, max_value=1000, decimal_places=2)


class ExeMembershipForm(BaseModelForm):
    """Form for ExeMembership."""

    page_info = _(
        "Manage association memberships: review applicants, approve or reject requests, and track renewal status for the current year"
    )

    load_templates: ClassVar[list] = ["membership"]

    class Meta:
        model = Membership
        fields = (
            "status",
            "request",
            "document",
            "card_number",
            "date",
            "newsletter",
        )


class ExeMembershipFeeForm(BaseForm):
    """Form for ExeMembershipFee."""

    page_info = _("Upload a membership-fee receipt to confirm payment for the current year.")

    page_title = _("Upload membership fee")

    member = forms.ModelChoiceField(
        label=_("Member"),
        queryset=Member.objects.none(),
        required=True,
        widget=AssociationMemberS2Widget,
    )

    invoice = forms.FileField(
        validators=[FileTypeValidator(allowed_types=["image/*", "application/pdf"])],
        label=_("Receipt"),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with association context and configure member/payment fields.

        Args:
            *args: Positional arguments passed to parent form class.
            **kwargs: Keyword arguments including 'context' dict with association context.

        """
        # Extract association context and initialize parent form
        self.params = kwargs.pop("context", {})
        super().__init__(*args, **kwargs)
        association_id = self.params.get("association_id", None)

        # Configure member field widget and queryset for the association
        self.configure_field_association("member", association_id)
        self.fields["member"].queryset = get_members_queryset(association_id)

        # Build payment method choices from association's available methods
        association = Association.objects.get(pk=association_id)
        choices = [(method.id, method.name) for method in association.payment_methods.all()]
        self.fields["method"] = forms.ChoiceField(
            required=True,
            choices=choices,
            label=_("Method"),
        )

    def clean_member(self) -> Member:
        """Validate that the member doesn't already have a membership fee for the current year."""
        member = self.cleaned_data["member"]
        if not member:
            return member
        year = timezone.localdate().year
        association_id = self.params.get("association_id")

        # Check if membership fee already exists for this association and year
        if AccountingItemMembership.objects.filter(member=member, year=year, association_id=association_id).exists():
            self.add_error("member", _("Membership fee already existing for this user and for this year."))

        return member


class ExeMembershipDocumentForm(BaseForm):
    """Form for ExeMembershipDocument."""

    page_info = (
        _("Upload membership documents to complete a member's approval")
        + " - "
        + _("The member must have already confirmed their consent to share personal data with your organization.")
    )

    page_title = _("Upload membership document")

    member = forms.ModelChoiceField(
        label=_("Member"),
        queryset=Member.objects.none(),
        required=False,
        widget=AssociationMemberS2Widget,
    )

    request = forms.FileField(
        validators=[FileTypeValidator(allowed_types=["image/*", "application/pdf"])],
        label=_("Membership request"),
    )

    document = forms.FileField(
        validators=[FileTypeValidator(allowed_types=["image/*", "application/pdf"])],
        label=_("ID document photo"),
        required=False,
    )

    card_number = forms.IntegerField(label=_("Membership ID number"))

    date = forms.DateField(widget=DatePickerInput(), label=_("Date of membership approval"))

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with association context and set member field constraints.

        Configures member widget and queryset for the specified association,
        and auto-increments card number based on existing memberships.
        """
        # Extract association context and initialize parent form
        self.params = kwargs.pop("context", {})
        super().__init__(*args, **kwargs)
        self.association_id = self.params.get("association_id", None)

        # Configure member field with association-specific queryset and widget
        self.configure_field_association("member", self.association_id)
        self.fields["member"].queryset = get_members_queryset(self.association_id)

        # Calculate next available card number for the association
        number = Membership.objects.filter(association_id=self.association_id).aggregate(Max("card_number"))[
            "card_number__max"
        ]
        if not number:
            number = 1
        else:
            number += 1
        self.initial["card_number"] = number

    def clean_member(self) -> Member:
        """Validate that the member can join the organization.

        Raises:
            ValidationError: If member already has an active membership.

        """
        member = self.cleaned_data["member"]
        membership = Membership.objects.get(member=member, association_id=self.association_id)

        # Check if membership status allows joining
        if membership.status not in [MembershipStatus.EMPTY, MembershipStatus.JOINED, MembershipStatus.UPLOADED]:
            self.add_error("member", _("User is already a member"))

        return member

    def clean_card_number(self) -> str:
        """Validate that card number is unique within the association."""
        card_number = self.cleaned_data["card_number"]

        # Check if another member already has this card number in the same association
        if Membership.objects.filter(association_id=self.params["association_id"], card_number=card_number).exists():
            self.add_error("card_number", _("There is already a member with this number"))

        return card_number


class ExeBadgeForm(BaseModelForm):
    """Form for ExeBadge."""

    page_info = _(
        "Manage association badges: view, create, edit, and track how many members each badge has been assigned to"
    )

    page_title = _("Badge")

    class Meta:
        model = Badge
        exclude = ("number",)

        widgets: ClassVar[dict] = {
            "members": AssociationMemberS2WidgetMulti,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure member widget with association context."""
        super().__init__(*args, **kwargs)
        self.configure_field_association("members", self.params["association_id"])


class ExeMemberFlagDefForm(BaseModelForm):
    """Form for ExeMemberFlagDef."""

    page_title = _("User flag")

    page_info = _("Manage status flags, editable from the user flags summary page")

    class Meta:
        model = MemberFlagDef
        exclude = ()


class ExeProfileForm(BaseModelForm):
    """Form for ExeProfile."""

    page_title = _("Profile")

    page_info = _(
        "Configure which personal data fields are collected during registration, setting each field as mandatory, optional, or absent. The data of a field added later is visible only after each participant confirms their profile again"
    )

    class Meta:
        model = Association
        fields = ()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize member field configuration form.

        Args:
            *args: Positional arguments passed to parent
            **kwargs: Keyword arguments passed to parent

        """
        super().__init__(*args, **kwargs)
        self.prevent_canc = True

        mandatory = set(self.instance.mandatory_fields.split(","))
        optional = set(self.instance.optional_fields.split(","))

        # MEMBERS INFO
        fields = self.get_members_fields()
        for slug, name, help_text in fields:
            if slug == "uuid":
                continue

            if slug in mandatory:
                init = MemberFieldType.MANDATORY
            elif slug in optional:
                init = MemberFieldType.OPTIONAL
            else:
                init = MemberFieldType.ABSENT

            self.fields[slug] = forms.ChoiceField(
                required=True,
                choices=MemberFieldType.choices,
                label=name,
                help_text=help_text,
            )

            self.initial[slug] = init

        if self.instance.nationality != "it":
            self.delete_field("fiscal_code")

    @staticmethod
    def get_members_fields() -> list[tuple[str, str, str]]:
        """Get available member fields for form configuration.

        Retrieves all fields from the Member model, excluding system fields and
        sensitive data fields that should not be configurable in forms.

        Returns:
            list[tuple[str, str, str]]: List of tuples containing field information
                in the format (field_name, verbose_name, help_text)

        """
        # Define fields to exclude from configuration options
        # These are system fields or sensitive data that shouldn't be user-configurable
        excluded_field_names = [
            "id",
            "deleted",
            "created",
            "updated",
            "user",
            "search",
            "name",
            "email",
            "surname",
            "deleted_by_cascade",
            "language",
            "newsletter",
            "parent",
            "media_token",
        ]

        available_fields: list[tuple[str, str, str]] = []

        # Iterate through all fields in the Member model
        # noinspection PyUnresolvedReferences,PyProtectedMember
        for field in Member._meta.get_fields():  # noqa: SLF001  # Django model metadata
            # Filter only fields that belong to the Member model
            if not str(field).startswith("larpmanager.Member."):
                continue

            # Skip fields that are in the exclusion list
            if field.name in excluded_field_names:
                continue

            # Add field information as tuple (name, verbose_name, help_text)
            available_fields.append((field.name, field.verbose_name, field.help_text))

        return available_fields

    def save(self, commit: bool = True) -> Member:  # noqa: FBT001, FBT002
        """Save form data and update member field configurations.

        Args:
            commit: Whether to save the instance to database

        Returns:
            The saved form instance

        """
        instance: Member = super().save(commit=commit)

        mandatory = []
        optional = []

        fields = self.get_members_fields()
        for slug, _verbose_name, _help_text in fields:
            if slug not in self.cleaned_data:
                continue
            value = self.cleaned_data[slug]
            if value == MemberFieldType.MANDATORY:
                mandatory.append(slug)
            elif value == MemberFieldType.OPTIONAL:
                optional.append(slug)

        instance.mandatory_fields = ",".join(mandatory)
        instance.optional_fields = ",".join(optional)

        instance.save()

        return instance


class OTPVerifyForm(forms.Form):
    """Single-field form for OTP verification on the login second step."""

    token = forms.CharField(
        max_length=6,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "000000", "autocomplete": "one-time-code"},
        ),
        label=False,
    )


class OTPConfirmForm(forms.Form):
    """Form for confirming a new TOTP device during profile setup, asking the password to users who know it."""

    password = forms.CharField(
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "current-password"}),
        label=_("Password"),
    )

    token = forms.CharField(
        max_length=6,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "000000", "autocomplete": "one-time-code"},
        ),
        label=_("6-digit code from your authenticator app"),
    )

    def __init__(self, *args: Any, ask_password: bool, **kwargs: Any) -> None:
        """Drop the password field if it is not to be asked."""
        super().__init__(*args, **kwargs)
        if not ask_password:
            del self.fields["password"]
