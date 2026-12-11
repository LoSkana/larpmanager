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

from typing import ClassVar

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q, UniqueConstraint
from django.utils.translation import gettext_lazy as _
from tinymce.models import HTMLField

from larpmanager.models.base import OrderMixin, UuidMixin
from larpmanager.models.event import BaseConceptModel
from larpmanager.models.form import WritingOption, WritingQuestion
from larpmanager.models.writing import Character, Faction


class SystemExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents a named experience system for an event."""

    hidden = models.BooleanField(default=False, verbose_name=_("Hidden"))

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_system_px_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_system_px_without_optional",
            ),
        ]


class AbilityTemplateExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents AbilityTemplateExp model."""

    name = models.CharField(max_length=150)
    descr = HTMLField(max_length=5000, blank=True, null=True, verbose_name=_("Description"))

    def __str__(self) -> str:
        """Return string representation of AbilityTemplateExp."""
        return self.name

    def get_full_name(self) -> str:
        """Returns full name."""
        return self.name


class AbilityTypeExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents AbilityTypeExp model."""

    name = models.CharField(max_length=150, blank=True)

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_ability_type_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_ability_type_without_optional",
            ),
        ]


class AbilityExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents AbilityExp model."""

    system = models.ForeignKey(
        SystemExp,
        on_delete=models.CASCADE,
        related_name="abilities",
        verbose_name=_("System"),
    )

    typ = models.ForeignKey(
        AbilityTypeExp,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="abilities",
        verbose_name=_("Type"),
    )

    template = models.ForeignKey(
        AbilityTemplateExp,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="abilities",
        verbose_name=_("Template"),
        help_text=_("Optional template associated with this ability."),
    )

    cost = models.IntegerField(
        default=0,
        help_text=_("Only abilities with a cost of exactly 0 are assigned automatically (negative costs are not)"),
    )

    descr = HTMLField(max_length=5000, blank=True, null=True, verbose_name=_("Description"))

    visible = models.BooleanField(
        default=True,
        help_text=_("Enter whether the ability is visible to users, and can be freely purchased"),
    )

    visible_characters = models.ManyToManyField(
        Character,
        related_name="exp_ability_visible",
        blank=True,
        verbose_name=_("Visible to"),
        help_text=_("If the ability is not visible, these characters can still see and purchase it"),
    )

    creation_only = models.BooleanField(
        default=False,
        verbose_name=_("Creation only"),
        help_text=_("If checked, participants can obtain this ability only while their character is not yet approved"),
    )

    prerequisites = models.ManyToManyField(
        "self",
        related_name="exp_ability_unlock",
        blank=True,
        symmetrical=False,
        verbose_name=_("Pre-requisites"),
        help_text=_("The prerequisite abilities, which must be possessed before one can acquire this"),
    )

    requirements = models.ManyToManyField(
        WritingOption,
        related_name="abilities",
        blank=True,
        verbose_name=_("Requirements"),
        help_text=_("The character options, which must be selected to make the ability available"),
    )

    characters = models.ManyToManyField(Character, related_name="exp_ability_list", blank=True)

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_ability_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_ability_without_optional",
            ),
        ]

    def display(self) -> str:
        """Return formatted display string with name and cost."""
        return f"{self.name} ({self.cost})"

    @property
    def get_description(self) -> str:
        """Returns description of ability."""
        return self.template.descr if self.template else self.descr


class DeliveryExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents DeliveryExp model."""

    system = models.ForeignKey(
        SystemExp,
        on_delete=models.CASCADE,
        related_name="deliveries",
        verbose_name=_("System"),
    )

    amount = models.IntegerField()

    characters = models.ManyToManyField(Character, related_name="exp_delivery_list", blank=True)

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_delivery_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_delivery_without_optional",
            ),
        ]

    def display(self) -> str:
        """Return formatted display string with name and amount."""
        return f"{self.name} ({self.amount})"


class Operation(models.TextChoices):
    """Represents Operation model."""

    ADDITION = "ADD", _("Addition")
    SUBTRACTION = "SUB", _("Subtraction")
    MULTIPLICATION = "MUL", _("Multiplication")
    DIVISION = "DIV", _("Division")


class RuleExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents RuleExp model."""

    abilities = models.ManyToManyField(
        AbilityExp,
        related_name="rules",
        blank=True,
        help_text=_(
            "The rule will be applied only once if the character has any of the abilities. If no abilities are chosen, it applies to all characters.",
        ),
    )

    field = models.ForeignKey(
        WritingQuestion,
        on_delete=models.CASCADE,
        help_text=_("The character field of computed type that will be updated"),
    )

    operation = models.CharField(
        max_length=3,
        choices=Operation.choices,
        default=Operation.ADDITION,
    )

    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    per_unit = models.ForeignKey(
        WritingQuestion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rules_per_unit",
        verbose_name=_("Per unit of"),
        help_text=_(
            "Optional - Character field of quantity type: the amount is applied once for each unit entered in it"
        ),
    )


class ModifierExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents ModifierExp model."""

    abilities = models.ManyToManyField(AbilityExp, related_name="modifiers_abilities", blank=True)

    cost = models.IntegerField(
        default=0,
        help_text=_("Only abilities with a cost of exactly 0 are assigned automatically (negative costs are not)"),
    )

    prerequisites = models.ManyToManyField(
        AbilityExp,
        related_name="modifiers_prerequisites",
        blank=True,
        verbose_name=_("Pre-requisites"),
        help_text=_(
            "If you select one (or more) character abilities, this modifier applies only to characters with all of them"
        ),
    )

    requirements = models.ManyToManyField(
        WritingOption,
        related_name="modifiers_requirements",
        blank=True,
        verbose_name=_("Requirements"),
        help_text=_(
            "If you select one (or more) character options, this modifier applies only to characters with all of them"
        ),
    )

    factions = models.ManyToManyField(
        Faction,
        related_name="modifiers_exp",
        blank=True,
        verbose_name=_("Faction list"),
        help_text=_(
            "If you select one (or more) factions, this modifier applies only to characters belonging to all of them"
        ),
    )

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_modifier_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_modifier_without_optional",
            ),
        ]

    def display(self) -> str:
        """Return display name with cost."""
        return f"{self.name} ({self.cost})"


class CriterionExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Applies a conditional operation to an experience system's total based on character prerequisites and requirements."""

    system = models.ForeignKey(
        SystemExp,
        on_delete=models.CASCADE,
        related_name="criterions",
        verbose_name=_("System"),
    )

    operation = models.CharField(
        max_length=3,
        choices=Operation.choices,
        default=Operation.ADDITION,
    )

    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    per_unit = models.ForeignKey(
        WritingQuestion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="criterions_per_unit",
        verbose_name=_("Per unit of"),
        help_text=_(
            "Optional - Character field of quantity type: the amount is multiplied by the number entered in it "
            "(e.g. experience points per convention day)"
        ),
    )

    prerequisites = models.ManyToManyField(
        AbilityExp,
        related_name="criterion_prerequisites",
        blank=True,
        verbose_name=_("Pre-requisites"),
        help_text=_(
            "If you select one (or more) abilities, this criterion applies only to characters with all of them"
        ),
    )

    requirements = models.ManyToManyField(
        WritingOption,
        related_name="criterion_requirements",
        blank=True,
        verbose_name=_("Requirements"),
        help_text=_(
            "If you select one (or more) character options, this criterion applies only to characters with all of them"
        ),
    )

    factions = models.ManyToManyField(
        Faction,
        related_name="criterions_exp",
        blank=True,
        verbose_name=_("Faction list"),
        help_text=_(
            "If you select one (or more) factions, this criterion applies only to characters belonging to all of them"
        ),
    )

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_criterion_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_criterion_without_optional",
            ),
        ]


class CallExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Represents a game call that participants must remember, shown when referenced by their abilities."""

    descr = HTMLField(max_length=5000, blank=True, null=True, verbose_name=_("Description"))

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_call_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_call_without_optional",
            ),
        ]


class ExclusiveExp(UuidMixin, OrderMixin, BaseConceptModel):
    """Group of abilities of which a character can obtain only a limited number."""

    abilities = models.ManyToManyField(
        AbilityExp,
        related_name="exclusives",
        blank=True,
        verbose_name=_("Abilities"),
        help_text=_("The abilities belonging to this exclusive group"),
    )

    max_count = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        verbose_name=_("Maximum"),
        help_text=_("Maximum number of abilities of this group a character can obtain"),
    )

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["number", "event"])]
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_exclusive_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_exclusive_without_optional",
            ),
        ]

    def display(self) -> str:
        """Return display name with maximum."""
        return f"{self.name} ({self.max_count})"
