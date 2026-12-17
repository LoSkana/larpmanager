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
from pathlib import Path
from typing import Any, ClassVar

from django.conf import settings as conf_settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.db.models.constraints import UniqueConstraint
from django.http import Http404
from django.utils import timezone, translation
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _, pgettext_lazy
from imagekit.models import ImageSpecField
from phonenumber_field.modelfields import PhoneNumberField
from pilkit.processors import ResizeToFill

from larpmanager.cache.config import get_element_config
from larpmanager.models.association import Association
from larpmanager.models.base import BaseModel, MediaTokenMixin, OrderMixin, UuidMixin
from larpmanager.models.utils import UploadToPathAndRename, download_d, show_thumb
from larpmanager.utils.core.codes import countries
from larpmanager.utils.core.language import installation_language, supported_language
from larpmanager.utils.users.municipalities import get_province_for_birth_place

logger = logging.getLogger(__name__)

ITALIAN_PROVINCE_CODE_LENGTH = 2

SENSITIVE_DISCLAIMER = _(
    "It will only be used for internal bureaucratic purposes, and will NEVER be displayed to other participants."
)


class GenderChoices(models.TextChoices):
    """Choices for GenderChoices."""

    MALE = "m", _("Male")
    FEMALE = "f", _("Female")
    DIVERSE = "d", _("Diverse")
    INTER = "i", pgettext_lazy("legal gender", "Inter")
    OPEN = "u", pgettext_lazy("legal gender", "Open")
    UNSPECIFIED = "x", _("No gender entry")


# Legal genders a country registers on official documents, by lowercase ISO 3166 code:
# Austria (decree of the interior ministry, 2020): diverse, inter, open or no entry besides male and female;
# Germany (Personenstandsgesetz, § 22 (3)): diverse or no entry besides male and female;
# Italy and Switzerland: only male and female
LEGAL_GENDERS_BY_COUNTRY = {
    "at": [
        GenderChoices.MALE,
        GenderChoices.FEMALE,
        GenderChoices.DIVERSE,
        GenderChoices.INTER,
        GenderChoices.OPEN,
        GenderChoices.UNSPECIFIED,
    ],
    "ch": [GenderChoices.MALE, GenderChoices.FEMALE],
    "de": [GenderChoices.MALE, GenderChoices.FEMALE, GenderChoices.DIVERSE, GenderChoices.UNSPECIFIED],
    "it": [GenderChoices.MALE, GenderChoices.FEMALE],
}

# Legal genders of the countries not listed above
DEFAULT_LEGAL_GENDERS = [GenderChoices.MALE, GenderChoices.FEMALE]


def get_legal_genders(nationality: str | None) -> list[GenderChoices]:
    """Return the legal genders registered on the official documents of a country (ISO 3166 code, any case)."""
    return LEGAL_GENDERS_BY_COUNTRY.get((nationality or "").lower(), DEFAULT_LEGAL_GENDERS)


def get_legal_genders_map() -> dict[str, list[str]]:
    """Return the legal gender values of each listed country, and of the others under the empty key."""
    genders_map = {
        country: [str(gender) for gender in genders] for country, genders in LEGAL_GENDERS_BY_COUNTRY.items()
    }
    genders_map[""] = [str(gender) for gender in DEFAULT_LEGAL_GENDERS]
    return genders_map


class FirstAidChoices(models.TextChoices):
    """Choices for FirstAidChoices."""

    YES = "y", _("Yes")
    NO = "n", _("No")


class NewsletterChoices(models.TextChoices):
    """Choices for NewsletterChoices."""

    ALL = "a", _("Yes, keep me posted!")
    ONLY = "o", _("Only really important communications")
    NO = "n", _("No, I don't want updates")


class DocumentChoices(models.TextChoices):
    """Choices for DocumentChoices."""

    IDENT = "i", _("ID Card")
    PATEN = "p", _("Driver's License")
    PASS = "s", _("Passport")


def default_member_language() -> str:
    """Return the navigation language of new members: the active request language, else the installation one."""
    return supported_language(translation.get_language()) or installation_language()


class Member(MediaTokenMixin, UuidMixin, BaseModel):
    """Represents Member model."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="member")

    email = models.CharField(max_length=200, editable=False)

    search = models.CharField(max_length=200, editable=False)

    language = models.CharField(
        max_length=3,
        choices=conf_settings.LANGUAGES,
        default=default_member_language,
        null=True,
        verbose_name=_("Navigation language"),
        help_text=_("Preferred navigation language"),
    )

    profile = models.ImageField(
        max_length=500,
        upload_to=UploadToPathAndRename("member/"),
        verbose_name=_("Portrait"),
        help_text=_(
            "Upload your portrait photo. It will be shown to other participants to help recognize "
            "you in the event. Choose a photo that you would put in an official document (in which "
            "you are alone, centered on your face)",
        ),
        blank=True,
        null=True,
    )

    profile_thumb = ImageSpecField(
        source="profile",
        processors=[ResizeToFill(500, 500)],
        format="JPEG",
        options={"quality": 90},
    )

    name = models.CharField(
        max_length=100,
        verbose_name=_("Name"),
        help_text=_("Your first name as you prefer to be called"),
    )

    surname = models.CharField(
        max_length=100,
        verbose_name=_("Surname"),
        help_text=_("Your last name or family name"),
    )

    nickname = models.CharField(
        max_length=100,
        verbose_name=_("Alias"),
        help_text=_(
            "If you prefer that your real name and surname not be publicly visible, please "
            "indicate an alias that will be displayed instead. Note: If you register for an "
            "event, your real first and last name will be shown to other participants, and to the "
            "organisers.",
        ),
        blank=True,
    )

    pronoun = models.CharField(
        max_length=20,
        verbose_name=_("Pronouns"),
        help_text=_("Enter the pronouns you want others to use when referring to you"),
        blank=True,
        null=True,
    )

    nationality = models.CharField(
        max_length=2,
        choices=countries,
        blank=True,
        null=True,
        verbose_name=_("Nationality"),
        help_text=_("Enter the country of which you are a citizen"),
    )

    phone_contact = PhoneNumberField(
        unique=True,
        verbose_name=_("Phone contact"),
        help_text=_("Remember to put the prefix at the beginning!"),
        blank=True,
        null=True,
    )

    social_contact = models.CharField(
        max_length=150,
        verbose_name=_("Contact"),
        help_text=_(
            "Enter a way for other participants to contact you. It can be an email address, a social profile, or anything else you choose. It will be made public to other participants.",
        ),
        blank=True,
        null=True,
    )

    first_aid = models.CharField(
        max_length=1,
        choices=FirstAidChoices.choices,
        default=FirstAidChoices.NO,
        verbose_name=_("First aid"),
        help_text=_(
            "Are you a doctor, a nurse, or a licensed rescuer? We can ask you to intervene in "
            "case accidents occur during the event?",
        ),
        null=True,
    )

    birth_date = models.DateField(
        verbose_name=_("Birth date"),
        help_text=_("Your date of birth"),
        blank=True,
        null=True,
    )

    birth_place = models.CharField(
        max_length=150,
        verbose_name=_("Birth place"),
        help_text=_("City where you were born (full name)"),
        blank=True,
        null=True,
    )

    birth_province = models.CharField(
        max_length=150,
        verbose_name=_("Birth province"),
        help_text=_("Province where you were born (code)"),
        blank=True,
        null=True,
    )

    fiscal_code = models.CharField(
        max_length=16,
        verbose_name=_("Fiscal code"),
        blank=True,
        null=True,
        help_text=_("If you are an Italian citizen, indicate your tax code; otherwise leave blank"),
    )

    document_type = models.CharField(
        max_length=1,
        choices=DocumentChoices.choices,
        default=DocumentChoices.IDENT,
        verbose_name=_("Document type"),
        null=True,
        help_text=_("Enter the type of identification document issued by the country where you live."),
    )

    document = models.CharField(
        max_length=16,
        verbose_name=_("Document number"),
        blank=True,
        null=True,
        help_text=_("Enter the number or code of the identification document indicated above"),
    )

    document_issued = models.DateField(
        verbose_name=_("Date of issue of the document"),
        help_text=_("The date when your identification document was issued"),
        blank=True,
        null=True,
    )

    document_expiration = models.DateField(
        blank=True,
        null=True,
        verbose_name=_("Date of expiration of the document"),
        help_text=_(
            "Leave blank if the document has no expiration date. Please check that it does not expire before the event you want to sign up for.",
        ),
    )

    residence_address = models.CharField(
        max_length=500,
        verbose_name=_("Residence address"),
        help_text=_("Your full residential address including street, city, and country"),
        blank=True,
        null=True,
    )

    accessibility = models.CharField(
        max_length=500,
        null=True,
        blank=True,
        verbose_name=_("Accessibility"),
        help_text=_("Fill in this field if you have accessibility needs"),
    )

    diet = models.CharField(
        max_length=500,
        null=True,
        blank=True,
        verbose_name=_("Diet"),
        help_text=_(
            "Fill in this field if you follow a personal diet for reasons of choice(e.g. "
            "vegetarian, vegan) or health (celiac disease, allergies). Leave empty if you do "
            "not have things to report!",
        ),
    )

    safety = models.CharField(
        max_length=500,
        null=True,
        blank=True,
        verbose_name=_("Safety"),
        help_text=_(
            "Fill in this field if there is something you think is important that the "
            "organizers know about you. It's up to you to decide what to share with us. This "
            "information will be treated as strictly confidential: only a restricted part of "
            "the organizers will have access to the answers, and will not be transmitted in "
            "any form. This information may concern: physical health problems, epilepsy, "
            "mental health problems (e.g. neurosis, bipolar disorder, anxiety disorder, "
            "various phobias), trigger topics ('lines and veils', we can't promise that you "
            "won't run into them in the event, but we'll make sure they're not part of your "
            "main quests). Leave empty if you do not have things to report!",
        ),
    )

    newsletter = models.CharField(
        max_length=1,
        choices=NewsletterChoices.choices,
        default=NewsletterChoices.ALL,
        verbose_name=_("Newsletter"),
        help_text=_("Would you like to receive updates about our upcoming events?"),
        null=True,
    )

    presentation = models.CharField(
        max_length=500,
        verbose_name=_("Presentation"),
        help_text=_("If you are a candidate for the Board, please write an introduction here!"),
        null=True,
        blank=True,
    )

    legal_name = models.CharField(
        max_length=100,
        verbose_name=_("Legal name"),
        blank=True,
        null=True,
        help_text=_(
            "If the first name shown on your documents is different from the one you prefer to use, then write "
            "it here; otherwise leave this field empty.",
        )
        + " "
        + SENSITIVE_DISCLAIMER,
    )

    gender = models.CharField(
        max_length=1,
        choices=GenderChoices.choices,
        default=None,
        verbose_name=_("Legal Gender"),
        null=True,
        help_text=_("Enter your legal gender as it appears on official documents.") + " " + SENSITIVE_DISCLAIMER,
    )

    # If the member is delegated, this field will hold the parent member account
    parent = models.ForeignKey("self", on_delete=models.CASCADE, null=True, blank=True, related_name="delegated")

    class Meta:
        ordering: ClassVar[list] = ["surname", "name"]
        indexes: ClassVar[list] = [
            # Performance index from migration 0137
            models.Index(
                fields=["email"],
                name="member_email_idx",
            ),
        ]

    def clean(self) -> None:
        """Check birth province is a valid Italian province code, consistent with birth place."""
        if self.nationality != "IT" or not self.birth_province:
            return

        if len(self.birth_province) > ITALIAN_PROVINCE_CODE_LENGTH:
            raise ValidationError({"birth_province": _("Italian birth province must be a 2-letter code")})

        if self.birth_place:
            expected_province = get_province_for_birth_place(self.birth_place)
            if expected_province and expected_province != self.birth_province.upper():
                raise ValidationError(
                    {
                        "birth_province": _("Birth province does not match birth place (expected %(exp)s)")
                        % {"exp": expected_province}
                    }
                )

    def __str__(self) -> str:
        """Return string representation."""
        if self.nickname:
            name = self.display_real()
            nick = self.nickname
            if slugify(nick) != slugify(name):
                name += f" - {nick}"
            return name
        if self.name or self.surname:
            return self.display_real()
        return str(self.user)

    def display_member(self, context: dict | None = None) -> str:
        """Return a user-friendly display name for the member.

        Returns the member's display name in order of preference:
        nickname > real name > email > primary key.

        Args:
            context: If is organizer, we should show the full name.

        Returns:
            str: The display name for the member.

        """
        # If organizer, return full show
        if context and context.get("is_organizer"):
            return str(self)

        # Use nickname if available
        if self.nickname:
            return str(self.nickname)

        # Fall back to real name (first/last name combination)
        if self.name or self.surname:
            return self.display_real()

        # Use email as last resort before ID
        if self.email:
            return self.email

        # Final fallback to primary key
        return str(self.pk)

    def display_real(self) -> str:
        """Return full real name as 'name surname'."""
        return f"{self.name} {self.surname}"

    def display_profile(self) -> str:
        """Return the URL of the profile thumbnail image."""
        # noinspection PyUnresolvedReferences
        return self.profile_thumb.url

    def get_card_number(self) -> int:
        """Return the member's card number."""
        # noinspection PyUnresolvedReferences
        return self.id

    def show_nick(self) -> str:
        """Return nickname if present, otherwise the string representation."""
        if self.nickname:
            return self.nickname
        return str(self)

    def get_member_filepath(self) -> str:
        """Get the file path for member PDF storage."""
        # Build base PDF members directory path
        member_pdf_directory = str(Path(conf_settings.MEDIA_ROOT) / "pdf/members" / f"{self.id}-{self.media_token}")
        # Ensure directory exists
        Path(member_pdf_directory).mkdir(mode=0o770, parents=True, exist_ok=True)
        return member_pdf_directory

    def get_request_filepath(self) -> Any:
        """Return the full file path for member request PDF."""
        return str(Path(self.get_member_filepath()) / "request.pdf")

    def join(self, association_id: int) -> None:
        """Join an association if not already a member."""
        membership = get_user_membership(self, association_id)
        if membership.status == MembershipStatus.EMPTY:
            membership.status = MembershipStatus.JOINED
            membership.save()

    def get_residence(self) -> str:
        """Return formatted residence address string or empty string if no address."""
        if not self.residence_address:
            return ""

        # Split address components by pipe delimiter
        # noinspection PyUnresolvedReferences
        address_components = self.residence_address.split("|")

        expected_parts = 6
        if len(address_components) < expected_parts:
            # Return raw address if format is unexpected
            return self.residence_address

        # Format: street number, city (province), country_code (country)
        return f"{address_components[4]} {address_components[5]}, {address_components[2]} ({address_components[3]}), {address_components[1].replace('IT-', '')} ({address_components[0]})"

    def get_config(self, name: str, *, bypass_cache: bool = False) -> Any:
        """Get configuration value for this member."""
        return get_element_config(self, name, bypass_cache=bypass_cache)


class MemberConfig(BaseModel):
    """Django app configuration for Member."""

    name = models.CharField(max_length=150)

    value = models.TextField()

    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="configs")

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.member} {self.name}"

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["member", "name"]),
        ]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["member", "name", "deleted"],
                name="unique_member_config_with_optional",
            ),
            UniqueConstraint(
                fields=["member", "name"],
                condition=Q(deleted=None),
                name="unique_member_config_without_optional",
            ),
        ]


class MembershipStatus(models.TextChoices):
    """Represents MembershipStatus model."""

    EMPTY = "e", _("Inactive") + " (E)"
    JOINED = "j", _("Inactive") + " (J)"
    UPLOADED = "u", _("Inactive") + " (U)"
    SUBMITTED = "s", _("Review")
    ACCEPTED = "a", _("Accepted")
    REWOKED = "r", _("Removed")


class Membership(BaseModel):
    """Represents Membership model."""

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name=_("Member"),
        help_text=_("The member associated with this membership"),
    )

    association = models.ForeignKey(
        Association,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name=_("Association"),
        help_text=_("The organization this membership belongs to"),
    )

    compiled = models.BooleanField(
        default=False,
        verbose_name=_("Profile completed"),
        help_text=_("Whether the member has completed their profile information"),
    )

    credit = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Credit balance"),
        help_text=_("Available credit balance for event payments and purchases"),
    )

    tokens = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Token balance"),
        help_text=_("Available token balance for event registrations and activities"),
    )

    status = models.CharField(
        max_length=1,
        choices=MembershipStatus.choices,
        default=MembershipStatus.EMPTY,
        db_index=True,
        verbose_name=_("Membership status"),
        help_text=_("Current status of the membership application and approval process"),
    )

    request = models.FileField(
        upload_to=UploadToPathAndRename("request/"),
        null=True,
        blank=True,
        verbose_name=_("Membership request"),
        help_text=_("Upload the signed membership application form (PDF or image)"),
    )

    document = models.FileField(
        upload_to=UploadToPathAndRename("document/"),
        null=True,
        blank=True,
        verbose_name=_("Identity document"),
        help_text=_("Upload a photo or scan of your identity document (PDF or image)"),
    )

    card_number = models.IntegerField(
        null=True,
        blank=True,
        verbose_name=_("Membership card number"),
        help_text=_("Unique membership card number assigned by the organization"),
    )

    date = models.DateField(
        blank=True,
        null=True,
        verbose_name=_("Membership approval date"),
        help_text=_("Date when the membership was officially approved by the organization"),
    )

    password_reset = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name=_("Password reset token"),
        help_text=_("Temporary token used for password reset process"),
    )

    newsletter = models.CharField(
        max_length=1,
        choices=NewsletterChoices.choices,
        default=NewsletterChoices.ALL,
        verbose_name=_("Newsletter preferences"),
        help_text=_("Choose how often you want to receive updates about events and activities"),
    )

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(
                fields=["association", "member"],
                condition=Q(deleted__isnull=True),
                name="memb_association_mem_act",
            ),
            models.Index(
                fields=["association", "status"],
                condition=Q(deleted__isnull=True),
                name="memb_association_stat_act",
            ),
            models.Index(
                fields=["association", "status", "member"],
                condition=Q(deleted__isnull=True),
                name="memb_assoc_stat_mem_act",
            ),
        ]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["member", "association", "deleted"],
                name="unique_membership_number_with_optional",
            ),
            UniqueConstraint(
                fields=["member", "association"],
                condition=Q(deleted=None),
                name="unique_membership_number_without_optional",
            ),
            # Card numbers are an official per-association identifier
            UniqueConstraint(
                fields=["association", "card_number"],
                condition=Q(card_number__isnull=False, deleted=None),
                name="unique_membership_card_number",
            ),
        ]

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.member} - {self.association}"

    def get_request_filepath(self) -> Any:
        """Get request file path from download URL."""
        try:
            # noinspection PyUnresolvedReferences
            return download_d(self.request.url)
        except (ValueError, AttributeError) as exception:
            logger.debug("Request file not available for membership %s: %s", self.id, exception)
            return ""

    def get_document_filepath(self) -> Any:
        """Get document file path from download URL."""
        try:
            # noinspection PyUnresolvedReferences
            return download_d(self.document.url)
        except (ValueError, AttributeError) as error:
            logger.debug("Document file not available for membership %s: %s", self.id, error)
            return ""


class VolunteerRegistry(UuidMixin, BaseModel):
    """Represents VolunteerRegistry model."""

    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="volunteer")

    association = models.ForeignKey(Association, on_delete=models.CASCADE, related_name="volunteers")

    start = models.DateField(null=True)

    end = models.DateField(blank=True, null=True)

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["member", "association", "deleted"],
                name="unique_volunteer_registry_with_optional",
            ),
            UniqueConstraint(
                fields=["member", "association"],
                condition=Q(deleted=None),
                name="unique_volunteer_registry_without_optional",
            ),
        ]


class MemberFlagDef(UuidMixin, OrderMixin, BaseModel):
    """Definition of a status flag that can be set on members of an association (e.g. carded, dues paid)."""

    association = models.ForeignKey(Association, on_delete=models.CASCADE, related_name="member_flag_defs")

    name = models.CharField(max_length=100, verbose_name=_("Name"), help_text=_("Short name shown as column header"))

    descr = models.CharField(
        max_length=500,
        blank=True,
        verbose_name=_("Description"),
        help_text=_("Shown as a tooltip on the column header"),
    )

    annual = models.BooleanField(
        default=False,
        verbose_name=_("Annual"),
        help_text=_("If enabled, the flag resets every calendar year instead of staying permanent"),
    )

    def clean(self) -> None:
        """Forbid changing `annual` after creation, since it would orphan already-stored config values."""
        if self.pk:
            previous_annual = MemberFlagDef.objects.filter(pk=self.pk).values_list("annual", flat=True).first()
            if previous_annual is not None and previous_annual != self.annual:
                raise ValidationError(
                    {"annual": _("Cannot be changed after creation; delete this flag and create a new one instead.")}
                )

    def config_name(self) -> str:
        """Return the MemberConfig name for this flag in the current calendar year, scoped to the association."""
        name = f"flag_{self.association_id}_{self.uuid}"
        if self.annual:
            return f"{name}_{timezone.localdate().year}"
        return name

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.name} ({self.association})"

    class Meta:
        ordering: ClassVar[list] = ["order"]


class Badge(UuidMixin, BaseModel):
    """Represents Badge model."""

    name = models.CharField(max_length=100, verbose_name=_("Name"), help_text=_("Short name"))

    name_eng = models.CharField(
        max_length=100,
        verbose_name=_("Name - international"),
        help_text=_("Short name - international"),
    )

    descr = models.CharField(max_length=500, verbose_name=_("Description"), help_text=_("Extended description"))

    descr_eng = models.CharField(
        max_length=500,
        verbose_name=_("Description - international"),
        help_text=_("Extended description - international"),
    )

    number = models.IntegerField(default=1)

    cod = models.CharField(
        max_length=30,
        verbose_name=_("Code"),
        help_text=_("Unique code for internal use - not visible. Indicate a string without spaces or strange symbols"),
    )

    img = models.ImageField(upload_to=UploadToPathAndRename("badge/"), blank=False)

    img_thumb = ImageSpecField(
        source="img",
        processors=[ResizeToFill(200, 200)],
        format="JPEG",
        options={"quality": 90},
    )

    members = models.ManyToManyField(Member, related_name="badges", blank=True)

    association = models.ForeignKey(Association, on_delete=models.CASCADE)

    def __str__(self) -> str:
        """Return string representation of the badge."""
        return self.name

    def thumb(self) -> str:
        """Return HTML for thumbnail image if available, otherwise empty string."""
        if self.img_thumb:
            # noinspection PyUnresolvedReferences
            return show_thumb(100, self.img_thumb.url)
        return ""

    def show(self) -> dict:
        """Return a dictionary representation for display purposes."""
        # noinspection PyUnresolvedReferences
        js = {"uuid": str(self.uuid), "number": self.number}

        # Add localized name and description attributes
        for s in ["name", "descr"]:
            self.upd_js_attr(js, s)

        # Add thumbnail image URL if available
        if self.img:
            # noinspection PyUnresolvedReferences
            js["img_url"] = self.img_thumb.url
        return js


class LogOperationType(models.TextChoices):
    """Log operation types."""

    NEW = "new", _("New")
    UPDATE = "update", _("Update")
    DELETE = "delete", _("Delete")
    BULK = "bulk", _("Bulk operation")
    UPLOAD = "upload", _("Upload")
    RESTORE = "restore", _("Restore")


class Vote(BaseModel):
    """Represents Vote model."""

    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="votes_given")

    association = models.ForeignKey(Association, on_delete=models.CASCADE, related_name="votes")

    year = models.IntegerField()

    number = models.IntegerField()

    candidate = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="votes_received")

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["member", "association", "year", "number", "deleted"],
                name="unique_vote_number_with_optional",
            ),
            UniqueConstraint(
                fields=["member", "association", "year", "number"],
                condition=Q(deleted=None),
                name="unique_vote_number_without_optional",
            ),
        ]

    def __str__(self) -> str:
        """Return string representation."""
        return f"V{self.number} {self.member} ({self.association} - {self.year})"


def get_user_membership(user: Member, association: Association | int) -> Membership:
    """Get or create a membership for a user in an association.

    This function first checks if the user already has a cached membership
    attribute. If not, it retrieves or creates a membership record for the
    user in the specified association.

    Args:
        user: The member object for whom to get the membership
        association: Either an Association instance or an association ID (int)

    Returns:
        The membership object for the user in the association

    Raises:
        Http404: If the association ID is invalid or not found

    """
    # Check if user already has a cached membership attribute
    if hasattr(user, "membership"):
        return user.membership

    # Extract association ID from either Association object or integer
    # noinspection PyUnresolvedReferences
    association_id = association.id if isinstance(association, Association) else association

    # Validate that we have a valid association ID
    if not association_id:
        msg = "Association not found"
        raise Http404(msg)

    # Get existing membership or create a new one for this user/association pair
    membership, _ = Membership.objects.get_or_create(member=user, association_id=association_id)

    # Cache the membership on the user object for future access
    user.membership = membership
    return membership


class NotificationType(models.TextChoices):
    """Notification types for email sent to organizers and association executives."""

    # Event-level notifications (sent to event organizers)
    REGISTRATION_NEW = "registration_new", _("New Registration")
    REGISTRATION_UPDATE = "registration_update", _("Updated Registration")
    REGISTRATION_CANCEL = "registration_cancel", _("Cancelled Registration")
    REGISTRATION_REQUEST_NEW = "registration_request_new", _("New Signup Request")
    PAYMENT_MONEY = "payment_money", _("Money Payment")
    PAYMENT_CREDIT = "payment_credit", _("Credit Payment")
    PAYMENT_TOKEN = "payment_token", _("Token Payment")
    INVOICE_APPROVAL = "invoice_approval", _("Invoice Awaiting Approval")
    CHARACTER_OPTION_FULL = "character_option_full", _("Character Option Full")

    # Association-level notifications (sent to association executives)
    HELP_QUESTION = "help_question", _("Help Question")
    PASSWORD_REMINDER = "password_reminder", _("Password Reminder")
    REFUND_REQUEST = "refund_request", _("Refund Request")
    INVOICE_APPROVAL_EXE = "invoice_approval_exe", _("Invoice Approval (Executive)")


class NotificationQueue(BaseModel):
    """Queue for batching organizer and executive notifications into daily summaries.

    Supports both event-level notifications (for event organizers) and association-level
    notifications (for association executives). Event-level notifications require a run,
    while association-level notifications require an association.

    If member is None, the notification will be sent to the association's main_mail address.
    """

    run = models.ForeignKey("Run", on_delete=models.CASCADE, null=True, blank=True)
    association = models.ForeignKey("Association", on_delete=models.CASCADE, null=True, blank=True)
    member = models.ForeignKey(Member, on_delete=models.CASCADE, null=True, blank=True)
    notification_type = models.CharField(max_length=30, choices=NotificationType.choices)
    object_id = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    sent = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        """String representation for notification in queue."""
        member_str = self.member or "main_mail"
        if self.run:
            return f"{self.run.search} - {member_str} - {self.get_notification_type_display()}"
        return f"{self.association.name} - {member_str} - {self.get_notification_type_display()}"
