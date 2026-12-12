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
from typing import Any, ClassVar

from django import forms
from django.utils.translation import gettext_lazy as _

from larpmanager.cache.config import get_event_config
from larpmanager.forms.base import BaseForm, BaseModelForm
from larpmanager.forms.utils import (
    AbilityS2WidgetMulti,
    AbilityTemplateS2WidgetMulti,
    AbilityTypePxS2Widget,
    CharacterDualListWidget,
    ComputedFieldS2Widget,
    EventWritingOptionS2WidgetMulti,
    FactionS2WidgetMulti,
    QuantityFieldS2Widget,
    SystemExpS2Widget,
    WritingTinyMCE,
)
from larpmanager.models.experience import (
    AbilityExp,
    AbilityTemplateExp,
    AbilityTypeExp,
    CallExp,
    CriterionExp,
    DeliveryExp,
    ExclusiveExp,
    ModifierExp,
    Operation,
    RuleExp,
    SystemExp,
)
from larpmanager.models.writing import get_event_elements


class OrgaSystemExpForm(BaseModelForm):
    """Form for OrgaSystemPx."""

    page_title = _("Experience System")

    page_info = _("Manage the experience point systems available for this event")

    class Meta:
        model = SystemExp
        exclude = ("number",)


class ExpBaseForm(BaseModelForm):
    """Form for PxBase."""

    class Meta:
        abstract = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the instance with variable arguments."""
        super().__init__(*args, **kwargs)

    def save(self, commit: bool = True) -> Any:  # noqa: FBT001, FBT002
        """Save instance, applying the default system when field is hidden."""
        instance = super().save(commit=False)
        if hasattr(instance, "_default_system") and not instance.system_id:
            instance.system = instance._default_system  # noqa: SLF001
        if commit:
            instance.save()
            self.save_m2m()
            self.save_select2_m2m(instance)
        return instance


class OrgaDeliveryExpForm(ExpBaseForm):
    """Form for OrgaDeliveryExp."""

    page_title = _("Award")

    page_info = _("Manage experience points awarded to characters")

    class Meta:
        model = DeliveryExp
        exclude = ("number",)

        widgets: ClassVar[dict] = {"characters": CharacterDualListWidget, "system": SystemExpS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with event configuration."""
        super().__init__(*args, **kwargs)

        event = self.params.get("event")
        systems = list(get_event_elements(event.id, SystemExp, context=self.params)) if event else []
        if len(systems) == 1:
            self.delete_field("system")
            self.instance._default_system = systems[0]  # noqa: SLF001
        elif "system" in self.fields:
            self.configure_field_event("system", event)


class OrgaAbilityTemplateExpForm(BaseModelForm):
    """Form for OrgaAbilityTemplatePx."""

    page_title = _("Ability Template")

    page_info = _("Define reusable ability templates that can be assigned to individual abilities")

    class Meta:
        model = AbilityTemplateExp
        exclude = ("number",)

        widgets: ClassVar[dict] = {"descr": WritingTinyMCE()}


class OrgaAbilityExpForm(ExpBaseForm):
    """Form for OrgaAbilityExp."""

    page_title = _("Ability")

    page_info = _("Manage the abilities participants can purchase with experience points for this event")

    load_js: ClassVar[list] = ["ability-visible-characters"]

    class Meta:
        model = AbilityExp
        exclude = ("number",)

        widgets: ClassVar[dict] = {
            "descr": WritingTinyMCE(),
            "system": SystemExpS2Widget,
            "typ": AbilityTypePxS2Widget,
            "characters": CharacterDualListWidget,
            "visible_characters": CharacterDualListWidget,
            "prerequisites": AbilityS2WidgetMulti,
            "requirements": EventWritingOptionS2WidgetMulti,
            "template": AbilityTemplateS2WidgetMulti,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with event-specific ability configuration."""
        super().__init__(*args, **kwargs)

        event = self.params.get("event")

        # Handle system field visibility
        systems = list(get_event_elements(event.id, SystemExp, context=self.params)) if event else []
        if len(systems) == 1:
            self.delete_field("system")
            self.instance._default_system = systems[0]  # noqa: SLF001
        elif "system" in self.fields:
            self.configure_field_event("system", event)

        # Configure event-specific widgets
        for field_name in [
            "typ",
            "characters",
            "visible_characters",
            "prerequisites",
            "requirements",
            "template",
            "dependents",
        ]:
            if field_name in self.fields and hasattr(self.fields[field_name].widget, "set_event"):
                self.configure_field_event(field_name, event)

        exp_user = get_event_config(event.id, "exp_user", context=self.params)
        exp_templates = get_event_config(event.id, "exp_templates", context=self.params)

        # Remove template field if exp_templates is disabled
        if not exp_templates:
            self.delete_field("template")

        # Remove user-experience fields if exp_user is disabled
        if not exp_user:
            self.delete_field("visible")
            self.delete_field("visible_characters")

        # Creation only is meaningful only for participants creating characters under the review process
        creation_review = "user_character" in self.params.get("features", {}) and get_event_config(
            event.id, "user_character_approval", context=self.params
        )
        if not exp_user or not creation_review:
            self.delete_field("creation_only")

    def clean(self) -> dict:
        """Validate that the ability is not listed as its own prerequisite."""
        cleaned_data = super().clean()
        prerequisites = cleaned_data.get("prerequisites")
        if prerequisites and self.instance and self.instance.pk and self.instance in prerequisites:
            self.add_error("prerequisites", _("An ability cannot be a prerequisite of itself."))
        return cleaned_data


class OrgaAbilityTypeExpForm(BaseModelForm):
    """Form for OrgaAbilityTypePx."""

    page_title = _("Ability type")

    page_info = _("Organize purchasable abilities into categories by managing ability types")

    class Meta:
        model = AbilityTypeExp
        exclude = ("number",)


class OrgaCallExpForm(BaseModelForm):
    """Form for OrgaCallExp."""

    page_title = _("Call")

    page_info = _(
        "Manage the game calls; participants see the calls written in uppercase in the description of their abilities"
    )

    class Meta:
        model = CallExp
        exclude = ("number",)

        widgets: ClassVar[dict] = {"descr": WritingTinyMCE()}


class OrgaExclusiveExpForm(BaseModelForm):
    """Form for OrgaExclusiveExp."""

    page_title = _("Exclusive group")

    page_info = _(
        "Manage the groups of abilities of which a character can obtain only a maximum number; "
        "staff can always assign any ability"
    )

    class Meta:
        model = ExclusiveExp
        exclude = ("number", "order")
        widgets: ClassVar[dict] = {"abilities": AbilityS2WidgetMulti}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure event-related fields."""
        super().__init__(*args, **kwargs)
        self.configure_field_event("abilities", self.params.get("event"))

    def clean(self) -> dict:
        """Validate that the maximum is lower than the number of abilities in the group."""
        cleaned_data = super().clean()
        abilities = cleaned_data.get("abilities")
        max_count = cleaned_data.get("max_count")
        if abilities is None or max_count is None:
            return cleaned_data

        min_abilities = 2
        if len(abilities) < min_abilities:
            self.add_error("abilities", _("Select at least two abilities."))
        elif max_count >= len(abilities):
            self.add_error("max_count", _("The maximum must be lower than the number of abilities in the group."))
        return cleaned_data


class OrgaRuleExpForm(BaseModelForm):
    """Form for OrgaRuleExp."""

    page_title = _("Rule")

    page_info = _("Define rules that determine how abilities modify computed character fields")

    class Meta:
        model = RuleExp
        exclude = ("number", "order")
        widgets: ClassVar[dict] = {
            "abilities": AbilityS2WidgetMulti,
            "field": ComputedFieldS2Widget,
            "per_unit": QuantityFieldS2Widget,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form, configure fields for abilities and writing questions."""
        super().__init__(*args, **kwargs)
        self.delete_field("name")

        for field in ["abilities", "field", "per_unit"]:
            # Configure abilities widget with event context
            self.configure_field_event(field, self.params.get("event"))


class OrgaModifierExpForm(BaseModelForm):
    """Form for OrgaModifierExp."""

    page_title = _("Rule")

    page_info = _("Configure cost modifiers that adjust ability prices based on prerequisites or character fields")

    class Meta:
        model = ModifierExp
        exclude = ("number", "order")
        widgets: ClassVar[dict] = {
            "abilities": AbilityS2WidgetMulti,
            "prerequisites": AbilityS2WidgetMulti,
            "requirements": EventWritingOptionS2WidgetMulti,
            "factions": FactionS2WidgetMulti,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure event-related fields."""
        super().__init__(*args, **kwargs)
        self.delete_field("name")

        # Configure event-specific widgets
        for field in ["abilities", "prerequisites", "requirements", "factions"]:
            self.configure_field_event(field, self.params.get("event"))


class OrgaCriterionExpForm(ExpBaseForm):
    """Form for OrgaCriterionExp."""

    page_title = _("Criterion")

    page_info = _(
        "Define criteria that conditionally modify experience point totals based on prerequisites or character options"
    )

    class Meta:
        model = CriterionExp
        exclude = ("number", "order")
        widgets: ClassVar[dict] = {
            "system": SystemExpS2Widget,
            "prerequisites": AbilityS2WidgetMulti,
            "requirements": EventWritingOptionS2WidgetMulti,
            "factions": FactionS2WidgetMulti,
            "per_unit": QuantityFieldS2Widget,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure event-related fields."""
        super().__init__(*args, **kwargs)
        self.delete_field("name")

        event = self.params.get("event")
        systems = list(get_event_elements(event.id, SystemExp, context=self.params)) if event else []
        if len(systems) == 1:
            self.delete_field("system")
            self.instance._default_system = systems[0]  # noqa: SLF001
        elif "system" in self.fields:
            self.configure_field_event("system", event)

        for field in ["prerequisites", "requirements", "factions", "per_unit"]:
            self.configure_field_event(field, event)

    def clean(self) -> dict:
        """Validate that DIVISION criteria have a non-zero amount."""
        cleaned = super().clean()
        if cleaned.get("operation") == Operation.DIVISION and "amount" in cleaned and not cleaned["amount"]:
            self.add_error("amount", _("Amount must be non-zero for division criteria"))
        return cleaned


class SelectNewAbility(BaseForm):
    """Represents SelectNewAbility model."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with dynamic choice field from context."""
        # Extract context parameters from kwargs
        context = self.params = kwargs.pop("context")
        super().__init__(*args, **kwargs)

        # Add selection field with choices from context
        self.fields["sel"] = forms.ChoiceField(choices=context["list"])
