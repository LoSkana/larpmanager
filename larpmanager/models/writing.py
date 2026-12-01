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

import inspect
import re
from typing import Any, ClassVar

from colorfield.fields import ColorField
from django.db import models
from django.db.models import Q, QuerySet
from django.db.models.constraints import UniqueConstraint
from django.utils.translation import gettext_lazy as _
from imagekit.models import ImageSpecField
from pilkit.processors import ResizeToFit
from tinymce.models import HTMLField

from larpmanager.cache.basic import _get_event_parent_id
from larpmanager.cache.config import get_element_config, get_event_config
from larpmanager.cache.feature import get_event_features
from larpmanager.cache.media import (
    get_character_filepath,
    get_character_media_filepath,
    get_faction_filepath,
    get_faction_media_filepath,
    get_handout_media_filepath,
)
from larpmanager.models.base import BaseModel, MediaTokenMixin, OrderMixin, UuidMixin
from larpmanager.models.event import BaseConceptModel, Event, ProgressStep, Run
from larpmanager.models.member import Member
from larpmanager.models.utils import UploadToPathAndRename, download, my_uuid, my_uuid_short, show_thumb


def get_event_class_parent(event_id: int, model_class: type[BaseModel] | str, *, context: dict | None = None) -> int:
    """Get the event id to use for inheriting elements of a specific model class.

    Determines whether to use the parent event's id or the current event's id
    based on inheritance settings and model class type.
    """
    if inspect.isclass(model_class) and issubclass(model_class, BaseModel):
        model_class = model_class.__name__.lower()

    inheritable_elements = [
        "character",
        "faction",
        "abilityexp",
        "deliveryexp",
        "abilitytypeexp",
        "ruleexp",
        "abilitytemplateexp",
        "modifierexp",
        "criterionexp",
        "callexp",
        "exclusiveexp",
        "systemexp",
        "systemexppooltypeci",
        "writingquestion",
        "writingoption",
        "relationshiptag",
    ]

    if model_class in inheritable_elements:
        parent_id = _get_event_parent_id(event_id, context)
        if parent_id and not get_event_config(event_id, f"campaign_{model_class}_indep", context=context):
            return parent_id

    return event_id


def get_event_elements(event_id: int, element_model_class: type[BaseModel], *, context: dict | None = None) -> QuerySet:
    """Get ordered elements of specified type for the event, following inheritance rules."""
    parent_id = get_event_class_parent(event_id, element_model_class, context=context)
    queryset = element_model_class.objects.filter(event_id=parent_id)
    if hasattr(element_model_class, "number"):
        queryset = queryset.order_by("number")
    return queryset


class Writing(MediaTokenMixin, UuidMixin, OrderMixin, BaseConceptModel):
    """Represents Writing model."""

    progress = models.ForeignKey(
        ProgressStep,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text=_("Progress status"),
    )

    assigned = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text=_("Assigned staff member"),
    )

    teaser = HTMLField(
        max_length=100000,
        blank=True,
        verbose_name=_("Presentation"),
        help_text=_("Presentation visible to all participants, when 'show presentation' is checked"),
    )

    text = HTMLField(
        max_length=100000,
        blank=True,
        help_text=_("Text visible only by the assigned participant, when 'show text' is checked"),
    )

    temp = models.BooleanField(default=False)

    hide = models.BooleanField(default=False)

    class Meta:
        abstract = True

    def show_red(self) -> dict[str, Any]:
        """Return a dictionary representation for red display."""
        js = {}
        for s in ["number", "name", "uuid"]:
            self.upd_js_attr(js, s)
        return js

    def show(self, run: Run | None = None) -> dict[str, Any]:  # noqa: ARG002
        """Generate a display dictionary with basic writing information and teaser."""
        # Get base dictionary with id, number, and name fields
        js = self.show_red()

        # Add teaser field to the display dictionary
        self.upd_js_attr(js, "teaser")

        return js

    def show_complete(self) -> dict:
        """Get complete JSON representation with updated text attribute."""
        js = self.show()
        self.upd_js_attr(js, "text")
        return js

    @classmethod
    def get_example_csv(cls, enabled_features: dict[str, int]) -> list[list[str]]:
        """Generate example CSV structure for writing element imports.

        Args:
            enabled_features: Dict of enabled feature names to include in the CSV template.

        Returns:
            List of CSV rows: first row contains headers, second row contains example data.

        """
        # Initialize base CSV structure with mandatory columns
        csv_rows = [
            ["number", "name", "presentation", "text"],
            [
                "put a number, from 1 onward",
                "the name",
                "a public presentation",
                "a private text (Please avoid quotes of any kind!)",
            ],
        ]

        # Define optional feature columns with their descriptions
        optional_feature_columns = [
            ("title", "short text, the title of the element"),
            ("mirror", "number, the number of the element mirroring"),
            ("cover", "url of the element cover"),
            ("hide", "single character, t (true), f (false)"),
        ]

        # Add enabled feature columns to the CSV structure
        for feature_column_name, feature_description in optional_feature_columns:
            if feature_column_name in enabled_features:
                # Append feature column to header row
                csv_rows[0].append(feature_column_name)
                # Append description to example data row
                csv_rows[1].append(feature_description)

        return csv_rows


class CharacterStatus(models.TextChoices):
    """Represents CharacterStatus model."""

    CREATION = "c", _("Creation")
    PROPOSED = "s", _("Proposed")
    REVIEW = "r", _("Revision")
    APPROVED = "a", _("Approved")


class Character(Writing):
    """Represents Character model."""

    title = models.CharField(
        max_length=100,
        blank=True,
        help_text=_("Enter the title of the character - it will be shown along with the name"),
    )

    mirror = models.OneToOneField(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="mirror_inv",
        help_text=_(
            "Whether the character is a mirror (i.e., whether this pg shows the true secret face of another character)",
        ),
    )

    characters = models.ManyToManyField(
        "self",
        related_name="characters_inv",
        through="Relationship",
        symmetrical=False,
        blank=True,
    )

    hide = models.BooleanField(default=False)

    locked = models.BooleanField(default=False)

    cover = models.ImageField(
        max_length=500,
        upload_to=UploadToPathAndRename("character/cover/"),
        verbose_name=_("Character cover"),
        help_text=_("Cover photo fo the character"),
        null=True,
        blank=True,
    )

    thumb = ImageSpecField(
        source="cover",
        processors=[ResizeToFit(500, 500)],
        format="JPEG",
        options={"quality": 90},
    )

    player = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text=_("Player"),
        related_name="characters_player",
    )

    status = models.CharField(
        max_length=1,
        choices=CharacterStatus.choices,
        default=CharacterStatus.CREATION,
        verbose_name=_("Status"),
    )

    access_token = models.CharField(
        max_length=12,
        unique=True,
        default=my_uuid_short,
        db_index=True,
        verbose_name=_("External access code"),
        help_text=_(
            "Allows external access to this character through a secret URL "
            "(change the code if it has been shared with the wrong people)",
        ),
    )

    def __str__(self) -> str:
        """Return string representation."""
        return self.name

    def get_config(self, name: str, *, bypass_cache: bool = False) -> Any:
        """Get configuration value for this character."""
        return get_element_config(self, name, bypass_cache=bypass_cache)

    @property
    def is_active(self) -> bool:
        """Check if character is active (not marked as inactive in CharacterConfig)."""
        is_inactive = self.get_config("inactive")
        return not (is_inactive == "True" or is_inactive is True)

    def show(self, run: Run | None = None) -> Any:
        """Generate display dictionary with character information and media URLs.

        Creates a comprehensive dictionary containing character details, player info,
        factions, cover images, mirror characters, and approval status.
        """
        js = super().show(run)

        for s in ["title"]:
            self.upd_js_attr(js, s)

        if self.player:
            # noinspection PyUnresolvedReferences
            js["owner_uuid"] = self.player.uuid
            # noinspection PyUnresolvedReferences
            js["owner"] = self.player.display_member()

        js["show"] = js["name"]
        if js.get("title"):
            js["show"] += " - " + js["title"]

        if self.cover:
            # noinspection PyUnresolvedReferences
            js["cover"] = self.cover.url
            # noinspection PyUnresolvedReferences
            js["thumb"] = self.thumb.url

        if self.mirror:
            # noinspection PyUnresolvedReferences
            js["mirror"] = self.mirror.show_red()

        js["hide"] = self.hide
        if get_event_config(self.event_id, "user_character_approval") and self.status != CharacterStatus.APPROVED:
            js["hide"] = True

        js["locked"] = self.locked

        if run:
            self.show_factions(run.event_id, js)
            self.show_guilds(run.event_id, js)

        return js

    def show_guilds(self, event_id: int, js: dict) -> None:
        """Add guild information to the JavaScript data structure.

        Populates the 'guilds' list in the js dictionary with numbers of guilds
        the character belongs to, restricted to accepted memberships.

        Args:
            event_id: Event ID object to get guilds from.
            js: Dictionary to populate with guild data.

        """
        js["guilds"] = []

        if "guild" not in get_event_features(event_id):
            return

        guild_event = get_event_class_parent(event_id, "guild")

        # noinspection PyUnresolvedReferences
        query = self.guild_memberships.filter(
            status=GuildMembershipStatus.ACCEPTED, guild__event=guild_event, guild__deleted__isnull=True
        ).select_related("guild")
        for membership in query.order_by("guild__order"):
            js["guilds"].append(membership.guild.number)

    def show_factions(self, event_id: int, js: dict) -> None:
        """Add faction information to the JavaScript data structure.

        Populates the 'factions' list in the js dictionary with faction objects
        containing UUID and number from the event. If no primary faction is found,
        adds a default faction object. Also sets thumbnail URL if primary faction has cover image.

        Args:
            event_id: Event ID object to get factions from.
            js: Dictionary to populate with faction data.

        """
        js["factions"] = []

        if "faction" not in get_event_features(event_id):
            js["factions"].append(0)
            return

        # Determine which event to use for faction lookup
        faction_event_id = get_event_class_parent(event_id, "faction")

        # Track if we find a primary faction
        has_primary_faction = False

        # Process all public factions for this event
        # noinspection PyUnresolvedReferences
        query = self.factions_list.filter(event_id=faction_event_id).exclude(typ=FactionType.SECRET)
        for faction in query.order_by("order"):
            # Check if this is a primary faction
            if faction.typ == FactionType.PRIM:
                has_primary_faction = True

            # Add faction object with uuid and number
            js["factions"].append(faction.number)

            # Propagate faction-level hide and locked flags to character
            if faction.hide:
                js["hide"] = True
            if faction.locked:
                js["locked"] = True

        # Add default faction if no primary found
        if not has_primary_faction:
            js["factions"].append(0)

    @staticmethod
    def get_character_filepath(run: Run) -> str:
        """Get the directory path for storing character files for a given run."""
        return get_character_filepath(run.id)

    def get_media_filepath(self, run: Run, descr: str) -> str:
        """Get the base path to this character's PDF files."""
        return get_character_media_filepath(run.id, self.number, self.media_token, descr)

    def get_sheet_filepath(self, run: Run) -> str:
        """Get the path to this character's PDF sheet file."""
        return self.get_media_filepath(run, "full")

    def get_sheet_friendly_filepath(self, run: Run) -> str:
        """Return filepath for the light PDF version of the character sheet."""
        return self.get_media_filepath(run, "light")

    def get_relationships_filepath(self, run: Run) -> str:
        """Return filepath for the relationships PDF."""
        return self.get_media_filepath(run, "rels")

    def show_thumb(self) -> Any:
        """Return HTML for displaying character thumbnail image if available."""
        if self.thumb:
            # noinspection PyUnresolvedReferences
            return show_thumb(200, self.thumb.url)
        return None

    def relationships(self) -> Any:
        """Return queryset of relationships where this character is the source."""
        return Relationship.objects.filter(source_id=self.pk)

    def get_plot_characters(self, event_id: int | None = None) -> Any:
        """Return queryset of plot-character relations for this character.

        Plots are not inherited in campaigns: when an event ID is given, only relations
        towards plots of that event are returned.
        """
        queryset = PlotCharacterRel.objects.filter(character_id=self.pk).select_related("plot")
        if event_id:
            queryset = queryset.filter(plot__event=get_event_class_parent(event_id, "plot"))
        return queryset.order_by("order")

    def get_total_pool_balances(self) -> list[dict[str, Any]]:
        """Return the running total of each pool type across all owned inventories.

        Only sums balances for pool types that are actually displayed on at least one
        of the character's inventories (i.e. respects each inventory's InventoryType/
        label restrictions), so the total always matches what adding up the visible
        inventory cards by hand would give. A stray balance sitting on an inventory
        that no longer shows that pool type is intentionally not counted.
        """
        totals: dict[int, dict[str, Any]] = {}
        for inventory in self.inventory.all():
            for entry in inventory.get_pool_balances():
                pool_type = entry["type"]
                total = totals.setdefault(pool_type.id, {"type": pool_type, "amount": 0})
                total["amount"] += entry["balance"].amount
        return sorted(totals.values(), key=lambda t: t["type"].number)

    @classmethod
    def get_example_csv(cls, enabled_features: dict[str, int]) -> list[list[str]]:
        """Extend Writing CSV example with player assignment column."""
        # Get base CSV structure from parent Writing class
        csv_rows = Writing.get_example_csv(enabled_features)

        # Add player assignment column header and description
        csv_rows[0].extend(["player"])
        csv_rows[1].extend(["optional - the email of the player to whom you want to assign this character"])

        return csv_rows

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_character_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_character_without_optional",
            ),
        ]
        indexes: ClassVar[list] = [
            models.Index(fields=["number", "event"]),
            models.Index(fields=["event", "status"], condition=Q(deleted__isnull=True), name="char_evt_stat_act"),
            models.Index(fields=["player", "event"], condition=Q(deleted__isnull=True), name="char_plyr_evt_act"),
            models.Index(fields=["event", "hide"], condition=Q(deleted__isnull=True), name="char_evt_hide_act"),
            models.Index(fields=["mirror"]),
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="char_evt_act"),
        ]


class CharacterConfig(BaseModel):
    """Django app configuration for Character."""

    name = models.CharField(max_length=150)

    value = models.CharField(max_length=5000)

    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name="configs")

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.character} {self.name}"

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["character", "name"]),
        ]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["character", "name", "deleted"],
                name="unique_character_config_with_optional",
            ),
            UniqueConstraint(
                fields=["character", "name"],
                condition=Q(deleted=None),
                name="unique_character_config_without_optional",
            ),
        ]


class Plot(Writing):
    """Represents Plot model."""

    characters = models.ManyToManyField(Character, related_name="plots", through="PlotCharacterRel", blank=True)

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["number", "event"]),
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="plot_evt_act"),
        ]
        constraints: ClassVar[list] = [
            UniqueConstraint(fields=["event", "number", "deleted"], name="unique_plot_with_optional"),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_plot_without_optional",
            ),
        ]

    def __str__(self) -> str:
        """Return string representation."""
        return self.name

    def get_plot_characters(self) -> Any:
        """Return queryset of plot-character relations for this plot."""
        return (
            PlotCharacterRel.objects.filter(plot_id=self.pk).select_related("character").order_by("character__number")
        )


class PlotCharacterRel(OrderMixin, BaseModel):
    """Represents PlotCharacterRel model."""

    plot = models.ForeignKey(Plot, on_delete=models.CASCADE)

    character = models.ForeignKey(Character, on_delete=models.CASCADE)

    text = models.TextField(max_length=5000, null=True)

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.plot} - {self.character}"

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["plot", "character", "deleted"],
                name="unique_plot_character_rel_with_optional",
            ),
            UniqueConstraint(
                fields=["plot", "character"],
                condition=Q(deleted=None),
                name="unique_plot_character_rel_without_optional",
            ),
        ]


class FactionType(models.TextChoices):
    """Represents FactionType model."""

    PRIM = "s", _("Primary")
    TRASV = "t", _("Transversal")
    SECRET = "g", _("Secret")


class Faction(Writing):
    """Represents Faction model."""

    typ = models.CharField(max_length=1, choices=FactionType.choices, default=FactionType.PRIM, verbose_name=_("Type"))

    cover = models.ImageField(
        max_length=500,
        upload_to=UploadToPathAndRename("faction/cover/"),
        verbose_name=_("Faction cover"),
        help_text=_("Faction logo"),
        null=True,
        blank=True,
    )

    thumb = ImageSpecField(
        source="cover",
        processors=[ResizeToFit(500, 500)],
        format="JPEG",
        options={"quality": 90},
    )

    characters = models.ManyToManyField(Character, related_name="factions_list", blank=True)

    selectable = models.BooleanField(
        default=False,
        help_text=_("Whether the faction can be selected by participants"),
    )

    locked = models.BooleanField(default=False)

    color = ColorField(
        verbose_name=_("Color"),
        null=True,
        blank=True,
    )

    @staticmethod
    def get_faction_filepath(run: Run) -> str:
        """Get the directory path for storing faction PDF files for a specific run."""
        return get_faction_filepath(run.id)

    def get_sheet_filepath(self, run: Run) -> str:
        """Get the complete file path for this faction's PDF sheet."""
        return get_faction_media_filepath(run.id, self.number, self.media_token)

    def show_red(self) -> dict:
        """Update JavaScript response with 'typ' and 'teaser' attributes."""
        js = super().show_red()

        # Update JS attributes for typ, teaser and color fields
        for s in ["typ", "teaser", "color"]:
            self.upd_js_attr(js, s)

        if self.cover:
            # noinspection PyUnresolvedReferences
            js["cover"] = self.cover.url
            # noinspection PyUnresolvedReferences
            js["thumb"] = self.thumb.url

        return js

    def __str__(self) -> str:
        """Return string representation."""
        return self.name

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["number", "event", "order"]),
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="fac_evt_act"),
        ]


class GuildRole(models.TextChoices):
    """Represents GuildRole model."""

    ADMIN = "a", _("Admin")
    MEMBER = "m", _("Member")


class GuildMembershipStatus(models.TextChoices):
    """Represents GuildMembershipStatus model."""

    INVITED = "i", _("Invited")
    ACCEPTED = "a", _("Accepted")


class Guild(Writing):
    """Represents Guild model."""

    cover = models.ImageField(
        max_length=500,
        upload_to=UploadToPathAndRename("guild/cover/"),
        verbose_name=_("Guild cover"),
        help_text=_("Guild logo"),
        null=True,
        blank=True,
    )

    thumb = ImageSpecField(
        source="cover",
        processors=[ResizeToFit(500, 500)],
        format="JPEG",
        options={"quality": 90},
    )

    characters = models.ManyToManyField(Character, through="GuildMembership", related_name="guilds_list", blank=True)

    color = ColorField(
        verbose_name=_("Color"),
        null=True,
        blank=True,
    )

    secret = models.BooleanField(
        default=False,
        verbose_name=_("Secret"),
        help_text=_("If checked, the guild is not shown in the guild list or the gallery: only its members see it"),
    )

    def show_red(self) -> dict:
        """Update JavaScript response with 'teaser' and cover attributes."""
        js = super().show_red()

        for s in ["teaser", "color", "secret"]:
            self.upd_js_attr(js, s)

        if self.cover:
            # noinspection PyUnresolvedReferences
            js["cover"] = self.cover.url
            # noinspection PyUnresolvedReferences
            js["thumb"] = self.thumb.url

        return js

    def __str__(self) -> str:
        """Return string representation."""
        return self.name

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["number", "event", "order"]),
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="gui_evt_act"),
        ]


class GuildMembership(models.Model):
    """Represents GuildMembership model."""

    guild = models.ForeignKey(Guild, on_delete=models.CASCADE, related_name="memberships")

    character = models.ForeignKey(Character, on_delete=models.CASCADE, related_name="guild_memberships")

    role = models.CharField(max_length=1, choices=GuildRole.choices, default=GuildRole.MEMBER, verbose_name=_("Role"))

    status = models.CharField(
        max_length=1,
        choices=GuildMembershipStatus.choices,
        default=GuildMembershipStatus.INVITED,
        verbose_name=_("Status"),
    )

    created = models.DateTimeField(auto_now_add=True)

    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(fields=["guild", "character"], name="unique_guild_character"),
        ]

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.character} - {self.guild} ({self.get_role_display()}, {self.get_status_display()})"


class PrologueType(Writing):
    """Represents PrologueType model."""

    def __str__(self) -> str:
        """Return string representation."""
        return self.name

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["number", "event"]),
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="ptype_evt_act"),
        ]


class Prologue(Writing):
    """Represents Prologue model."""

    typ = models.ForeignKey(PrologueType, on_delete=models.CASCADE, null=True, related_name="prologues")

    characters = models.ManyToManyField(Character, related_name="prologues_list", blank=True)

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["number", "event"]),
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="prol_evt_act"),
        ]
        ordering = ("event", "number", "typ")
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "typ", "deleted"],
                name="unique_prologue_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number", "typ"],
                condition=Q(deleted=None),
                name="unique_prologue_without_optional",
            ),
        ]

    def __str__(self) -> str:
        """Return string representation."""
        return f"P{self.number} {self.name} ({self.typ})"


class HandoutTemplate(UuidMixin, BaseModel):
    """Represents HandoutTemplate model."""

    number = models.IntegerField()

    name = models.CharField(max_length=150)

    css = models.TextField(blank=True, null=True)

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="handout_templates")

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(fields=["event", "number", "deleted"], name="unique_ht_with_optional"),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_ht_without_optional",
            ),
        ]

    def __str__(self) -> str:
        """Return string representation."""
        return f"HT{self.number} {self.name}"

    def download_template(self) -> str:
        """Download the template file."""
        # noinspection PyUnresolvedReferences
        return download(self.template.path)


class HandoutTemplateConfig(BaseModel):
    """Django app configuration for HandoutTemplate."""

    name = models.CharField(max_length=150)

    value = models.TextField()

    handout_template = models.ForeignKey(HandoutTemplate, on_delete=models.CASCADE, related_name="configs")

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.handout_template} {self.name}"

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["handout_template", "name"]),
        ]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["handout_template", "name", "deleted"],
                name="unique_handout_template_config_with_optional",
            ),
            UniqueConstraint(
                fields=["handout_template", "name"],
                condition=Q(deleted=None),
                name="unique_handout_template_config_without_optional",
            ),
        ]


class Handout(Writing):
    """Represents Handout model."""

    template = models.ForeignKey(HandoutTemplate, on_delete=models.CASCADE, related_name="handouts", null=True)

    cod = models.SlugField(max_length=32, unique=True, default=my_uuid, db_index=True)

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["number", "event"]),
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="hand_evt_act"),
        ]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_handout_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_handout_without_optional",
            ),
        ]

    def __str__(self) -> str:
        """Return string representation."""
        return f"H{self.number} {self.name}"

    def get_filepath(self) -> str:
        """Build the file path for this handout's PDF within the event's media directory."""
        return get_handout_media_filepath(self.event_id, self.number, self.media_token)


class TextVersionChoices(models.TextChoices):
    """Choices for TextVersionChoices."""

    PLOT = "p", "Plot"
    CHARACTER = "c", "Character"
    FACTION = "h", "Faction"
    GUILD = "u", "Guild"
    QUEST = "q", "Quest"
    TRAIT = "t", "Trait"
    ARTICLE = "a", "Article"
    HANDOUT = "o", "Handout"
    PROLOGUE = "g", "Prologue"
    QUEST_TYPE = "e", "QuestType"
    SPEEDLARP = "s", "SpeedLarp"
    PLOT_CHARACTER = "r", "PlotCharacter"
    RELATIONSHIP = "l", "Relationship"


class TextVersion(UuidMixin, BaseModel):
    """Represents TextVersion model."""

    tp = models.CharField(max_length=1, choices=TextVersionChoices.choices)

    eid = models.IntegerField()

    version = models.IntegerField()

    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="text_versions", null=True)

    text = HTMLField(blank=True)

    dl = models.BooleanField(default=False)

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.tp} {self.eid} {self.version}"


class SpeedLarp(Writing):
    """Represents SpeedLarp model."""

    typ = models.IntegerField()

    station = models.IntegerField()

    characters = models.ManyToManyField(Character, related_name="speedlarps_list", blank=True)

    def show_red(self) -> dict:
        """Override parent method to include additional type and station data."""
        # Call parent method to get base JSON data
        js = super().show_red()

        # Add type-specific fields
        js["typ"] = self.typ
        js["station"] = self.station

        return js

    def __str__(self) -> str:
        """Return string representation."""
        return f"S{self.number} {self.name} ({self.typ} - {self.station})"

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["number", "event"]),
            models.Index(fields=["event"], condition=Q(deleted__isnull=True), name="speed_evt_act"),
        ]


def replace_char_names(text: str, chars: dict[str, str]) -> str:
    """Replace character names in text with formatted references.

    Args:
        text: The input text to process
        chars: Dictionary mapping character names to their replacements

    Returns:
        The processed text with character names replaced, or empty string if input is falsy

    """
    # Return empty string if input is falsy
    if not text:
        return ""

    # First pass: temporarily replace all existing @<number> references with placeholders
    # to protect them from being modified
    placeholder_map = {}
    placeholder_counter = 0

    def create_placeholder(match: re.Match[str]) -> str:
        """Create unique placeholder for character reference and store original match."""
        nonlocal placeholder_counter
        placeholder = f"___CHAR_REF_{placeholder_counter}___"
        placeholder_map[placeholder] = match.group(0)
        placeholder_counter += 1
        return placeholder

    # Protect existing character references (@ followed by digits)
    text = re.sub(r"@\d+", create_placeholder, text)

    # Iterate through each character name in the dictionary
    for character_name, character_id in chars.items():
        minimum_name_length = 2

        # Skip names that are too short (less than 2 characters)
        if len(character_name) < minimum_name_length:
            continue

        # Replace character name with formatted reference if found in text
        if character_name in text:
            character_reference = f"@{character_id}"
            # Escape special regex characters in character_name
            escaped_name = re.escape(character_name)
            # Use word boundaries to match only complete words
            pattern = rf"\b{escaped_name}\b"
            text = re.sub(pattern, character_reference, text)

    # Restore all protected character references
    for placeholder, original in placeholder_map.items():
        text = text.replace(placeholder, original)

    return text


def replace_chars_element(element: Any, character_names: dict[str, str]) -> None:
    """Replace character names in element text and teaser attributes."""
    if hasattr(element, "text"):
        element.text = replace_char_names(element.text, character_names)
    if hasattr(element, "teaser"):
        element.teaser = replace_char_names(element.teaser, character_names)


def replace_character_names(instance: Any) -> None:
    """Replace character names in writing content with character numbers.

    This function substitutes character names with their corresponding numbers
    in writing content when the event has character substitution enabled.
    It processes the main instance and related plot character relationships.

    Args:
        instance: Writing model instance to process for character substitution.
                 Can be Character, Plot, or other writing-related model instances.

    Returns:
        None: Function performs in-place modifications and saves related objects.

    Note:
        Only processes instances that have a primary key, belong to an event,
        and where the event has writing_substitute configuration enabled.

    """
    # Early return if instance hasn't been saved to database yet
    if not instance.pk:
        return

    # Early return if event doesn't have character substitution enabled
    if not get_event_config(instance.event_id, "writing_substitute"):
        return

    # Build character name to number mapping for replacement
    character_name_to_number_mapping = {}
    for character in get_event_elements(instance.event_id, Character):
        character_name_to_number_mapping[character.name] = character.number

    # Sort names by length (longest first) to avoid partial replacements
    character_names = list(character_name_to_number_mapping.keys())
    character_names.sort(key=len, reverse=True)

    # Perform character name replacement on the main instance
    replace_chars_element(instance, character_name_to_number_mapping)

    # Handle Character instance: process related plot character relationships
    if isinstance(instance, Character):
        for plot_character_relationship in PlotCharacterRel.objects.filter(character=instance):
            replace_chars_element(plot_character_relationship, character_name_to_number_mapping)
            plot_character_relationship.save()

    # Handle Plot instance: process related plot character relationships
    if isinstance(instance, Plot):
        for plot_character_relationship in PlotCharacterRel.objects.filter(plot=instance):
            replace_chars_element(plot_character_relationship, character_name_to_number_mapping)
            plot_character_relationship.save()


class RelationshipTag(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents a reusable label applied to relationships between characters."""

    symmetric = models.BooleanField(
        default=True,
        verbose_name=_("Symmetric"),
        help_text=_(
            "If checked, applying this tag to a relationship also applies it to the other "
            "character's relationship back towards this one",
        ),
    )

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_RelationshipTag_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_RelationshipTag_without_optional",
            ),
        ]


class Relationship(BaseModel):
    """Represents Relationship model."""

    source = models.ForeignKey(Character, related_name="source", on_delete=models.CASCADE)

    target = models.ForeignKey(Character, related_name="target", on_delete=models.CASCADE)

    text = HTMLField(blank=True)

    auto = models.BooleanField(default=False)

    tags = models.ManyToManyField(RelationshipTag, related_name="relationships", blank=True)

    @property
    def event(self) -> Any:
        """Return the event of the source character, for character name substitution."""
        return self.source.event

    @property
    def event_id(self) -> Any:
        """Return the event id of the source character, for character name substitution."""
        return self.source.event_id

    def __str__(self) -> str:
        """Return string representation."""
        return f"{self.source} {self.target}"

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["source", "target", "deleted"],
                name="unique_relationship_with_optional",
            ),
            UniqueConstraint(
                fields=["source", "target"],
                condition=Q(deleted=None),
                name="unique_relationship_without_optional",
            ),
        ]
        indexes: ClassVar[list] = [
            models.Index(fields=["source"], condition=Q(deleted__isnull=True), name="rel_src_act"),
            models.Index(fields=["target"], condition=Q(deleted__isnull=True), name="rel_tgt_act"),
            models.Index(fields=["source", "target"], condition=Q(deleted__isnull=True), name="rel_src_tgt_act"),
        ]
