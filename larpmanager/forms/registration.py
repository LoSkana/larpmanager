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

import json
from typing import TYPE_CHECKING, Any, ClassVar

from django import forms
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.utils.translation import gettext_lazy as _

from larpmanager.accounting.registration import get_date_surcharge
from larpmanager.cache.config import get_association_config, get_event_config, save_single_config
from larpmanager.cache.feature import get_event_features
from larpmanager.cache.question import get_cached_registration_questions, skip_registration_question
from larpmanager.cache.registration_counts import get_registration_counts
from larpmanager.cache.registration_lookup import (
    get_registration_tickets,
    get_registration_tickets_by_tier,
    get_ticket_form_text,
)
from larpmanager.forms.base import (
    BaseForm,
    BaseModelForm,
    BaseRegistrationForm,
    MinLengthQuestionFormMixin,
    get_question_key,
)
from larpmanager.forms.utils import (
    AllowedS2WidgetMulti,
    AssociationMemberS2Widget,
    DatePickerInput,
    FactionS2WidgetMulti,
    RegistrationSectionS2Widget,
    RunRegS2Widget,
    S2WidgetMulti,
    TicketS2WidgetMulti,
    TransferTargetRunS2Widget,
    WritingTinyMCE,
)
from larpmanager.forms.widgets import DescriptionRadioSelect
from larpmanager.models.casting import AssignmentTrait, Trait
from larpmanager.models.event import Event, Run
from larpmanager.models.form import (
    BaseQuestionType,
    QuestionStatus,
    RegistrationOption,
    RegistrationQuestion,
    RegistrationQuestionApplicable,
    RegistrationQuestionType,
)
from larpmanager.models.member import MembershipStatus
from larpmanager.models.registration import (
    Registration,
    RegistrationCharacterRel,
    RegistrationInstallment,
    RegistrationQuota,
    RegistrationSection,
    RegistrationSurcharge,
    RegistrationTicket,
    TicketTier,
)
from larpmanager.models.utils import decimal_to_str
from larpmanager.models.writing import Character, Faction, get_event_elements
from larpmanager.utils.core.common import get_time_diff_today
from larpmanager.utils.registrations.capacity import (
    HeldSpots,
    get_counts_without,
    get_exceeded_spots,
    get_remaining_ticket_spots,
    get_saved_held_spots,
)
from larpmanager.utils.registrations.characters import get_character_full_options, get_character_full_options_warning
from larpmanager.utils.registrations.signals import get_reduced_available_count
from larpmanager.utils.services.mattermost import parse_channels, ticket_channels_config

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from larpmanager.models.base import BaseModel


class RegistrationForm(BaseRegistrationForm):
    """Form for handling event registration with tickets, quotas, and questions."""

    class Meta:
        model = Registration
        fields = ("ticket",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize registration form with tickets, questions, and event-specific options.

        Sets up form fields for event registration including ticket selection,
        quota management, payment options, and registration questions.

        Args:
            *args: Variable length argument list passed to parent constructor.
            **kwargs: Arbitrary keyword arguments passed to parent constructor.
                Expected to contain 'params' with 'run' key containing Run instance
                and 'event' key containing Event instance (accessed via run.event).

        Raises:
            KeyError: If 'params' or 'run' key is missing from kwargs.

        Note:
            The form handles waiting list placement, quota management, payment
            processing, and dynamic question generation based on event configuration.

        """
        # Call parent constructor with all provided arguments
        super().__init__(*args, **kwargs)

        # Initialize core form state variables for tracking form data
        # These store form configuration and user selections
        self.questions = []
        self.tickets_map = {}
        self.profiles = {}
        self.section_descriptions = {}
        self.ticket = None

        # Extract run and event objects from parameters for form configuration
        # These provide context for all subsequent form setup operations
        run = self.params.get("run")
        event = run.event
        self.event = event
        self.run_status = self.params.get("run_status", {})

        # Get current registration counts for quota calculations and availability checks
        # This data determines ticket availability and waiting list status
        registration_counts = get_registration_counts(run.id, run.event_id)

        # Initialize ticket selection field and retrieve help text for user guidance
        # Creates the primary ticket selection interface with availability info
        ticket_help = self.init_ticket(event, registration_counts, run)

        # Determine if registration should be placed in waiting list based on instance or run status
        # Checks existing registration status or current run capacity
        self.waiting_check = (
            self.instance and self.instance.ticket and self.instance.ticket.tier == TicketTier.WAITING
        ) or (not self.instance and "waiting" in self.run_status)

        # Initialize quota management system and additional registration options
        # Sets up capacity limits and optional registration features
        self.init_quotas(event, run)
        self.init_additionals()

        # Setup payment-related form fields including pricing and surcharges
        # Configures payment options and calculates total costs
        self.init_pay_what()
        self.init_surcharge(event)

        # Add dynamic registration questions based on event configuration and requirements
        # Creates custom form fields for event-specific data collection
        self.init_questions(event, registration_counts)

        # Setup friend referral system functionality for social registration features
        # Enables users to invite friends during registration process
        self.init_bring_friend()

        # Append additional help text to ticket selection field for complete user guidance
        # Combines base help text with dynamic availability information
        self.fields["ticket"].help_text += ticket_help

    def sel_ticket_map(self, ticket: Any) -> None:
        """Check if given the selected ticket, we need to not require questions reserved to other tickets."""
        if "reg_que_tickets" not in self.params.get("features"):
            return

        # Browsers do not submit a read only ticket: use the one kept by the form
        if self.fields["ticket"].disabled:
            ticket = str(self.initial.get("ticket") or "")

        for question in self.questions:
            key = get_question_key(question)
            if key not in self.fields:
                continue
            tm = [str(i) for i in question.get("tickets_map", []) if i is not None]
            if tm and ticket not in tm:
                self.fields[key].required = False

    def init_additionals(self) -> None:
        """Initialize additional tickets field if feature is enabled."""
        # Skip if additional tickets feature is not enabled
        if "additional_tickets" not in self.params.get("features"):
            return

        # Get max_length from cached registration questions
        max_tickets = 5
        for q in get_cached_registration_questions(self.params.get("run").event_id):
            if q["typ"] == RegistrationQuestionType.ADDITIONAL and q["max_length"] > 0:
                max_tickets = q["max_length"]
                break

        # Create choice field with ticket quantity options (0 to max_tickets)
        self.fields["additionals"] = forms.ChoiceField(
            required=False,
            choices=[(i, str(i)) for i in range(max_tickets + 1)],
        )

        # Set initial value from instance if available
        if self.instance:
            self.initial["additionals"] = self.instance.additionals

    def init_bring_friend(self) -> None:
        """Initialize bring-a-friend code field for discounts."""
        if "bring_friend" not in self.params.get("features"):
            return

        if self.instance.pk and self.instance.modified > 0:
            return

        help_text_message = _(
            "Enter the 'bring a friend' code provided by a registered participant "
            "to receive a %(amount)d discount on your registration fee",
        )
        self.fields["bring_friend"] = forms.CharField(
            required=False,
            max_length=100,
            label=_("Code 'Bring a friend'"),
            help_text=help_text_message % {"amount": int(self.params.get("bring_friend_discount_from") or 0)},
        )

    def init_questions(self, event: Event, registration_counts: dict[str, Any]) -> None:
        """Initialize registration questions and ticket mapping.

        On the waiting list, only questions mapped to a waiting ticket are shown.
        """
        self.tickets_map = {}
        if self.waiting_check:
            self._mark_waiting_ticket_final(event.id)
        if self.waiting_check and "reg_que_tickets" not in self.params["features"]:
            return
        self._init_registration_question(self.instance, event.id)
        if self.waiting_check:
            waiting_uuids = {
                str(ticket["uuid"]) for ticket in get_registration_tickets_by_tier(event.id, TicketTier.WAITING)
            }
            self.questions = [
                question
                for question in self.questions
                if waiting_uuids & {str(uuid) for uuid in question.get("tickets_map", []) if uuid is not None}
            ]
        for question in self.questions:
            self.init_question(question, registration_counts)
        self.tickets_map = json.dumps(self.tickets_map)

    def _mark_waiting_ticket_final(self, event_id: int) -> None:
        """Warn a waiting participant that the ticket taken when leaving the waiting list cannot be changed.

        The ticket question is not shown on the waiting list, while the ticket can still be chosen.
        """
        if any(
            question["typ"] == RegistrationQuestionType.TICKET
            and question["status"] in (QuestionStatus.DISABLED, QuestionStatus.LOCKED)
            for question in get_cached_registration_questions(event_id)
        ):
            self._mark_final_choice("ticket")

    def _mark_final_choice(self, field_key: str) -> None:
        """Skip the warning when only waiting tickets are offered, as they can be changed later."""
        if field_key == "ticket":
            event_id = self.params["run"].event_id
            waiting_uuids = {
                str(ticket["uuid"]) for ticket in get_registration_tickets_by_tier(event_id, TicketTier.WAITING)
            }
            if all(value in waiting_uuids for value, _label in self.fields["ticket"].choices):
                return
        super()._mark_final_choice(field_key)

    def init_question(self, question: Any, registration_counts: Any) -> None:
        """Initialize a single registration question field.

        Args:
            question: Registration question dict (from cache)
            registration_counts: Registration count data

        """
        if skip_registration_question(question, self.instance, self.params["features"]):
            return

        k = self._init_field(question, registration_counts=registration_counts, is_organizer=False)
        if not k:
            return

        if question.get("profile_thumb_url"):
            self.profiles["id_" + k] = question["profile_thumb_url"]

        if question.get("section_name"):
            self.sections["id_" + k] = question["section_name"]
            if question.get("section_description"):
                self.section_descriptions[question["section_name"]] = question["section_description"]

        if "reg_que_tickets" in self.params["features"]:
            tm = [str(i) for i in question.get("tickets_map", []) if i is not None]
            if tm:
                self.tickets_map[k] = tm

    def init_surcharge(self, event: Event) -> None:
        """Initialize date-based surcharge field if applicable."""
        # date surcharge
        surcharge = get_date_surcharge(self.instance, event.id)
        if surcharge == 0:
            return
        ch = [(0, f"{surcharge}{self.params['currency_symbol']}")]
        self.fields["surcharge"] = forms.ChoiceField(required=True, choices=ch)

    def init_pay_what(self) -> None:
        """Initialize pay-what-you-want donation field for non-waiting runs."""
        # Skip if pay-what-you-want feature is not enabled
        if "pay_what_you_want" not in self.params["features"]:
            return

        # Skip for waiting runs
        if "waiting" in self.run_status:
            return

        # Create the pay-what-you-want field with validation (0-1000 range)
        self.fields["pay_what"] = forms.IntegerField(min_value=0, max_value=1000, required=False)

        # Set initial value from existing instance or default to 0
        if self.instance.pk and self.instance.pay_what:
            self.initial["pay_what"] = int(self.instance.pay_what)
        else:
            self.initial["pay_what"] = 0

    def init_quotas(self, event: Event, run: Run) -> None:
        """Initialize payment quotas field based on event configuration.

        Creates quota choices from available RegistrationQuota objects for the event,
        considering time constraints and current instance state. Sets up the quotas
        form field with appropriate choices and widget configuration.

        Args:
            event: Event instance containing quota configurations.
            run: Run instance with status and end date information.

        """
        quota_choices = []

        # Check if quota feature is enabled and run is not in waiting status
        if "reg_quotas" in self.params["features"] and "waiting" not in self.run_status:
            # Define labels for different quota options (1-5 quotas)
            quota_labels = [
                _("One"),
                _("Two"),
                _("Three"),
                _("Four"),
                _("Five"),
            ]

            # Calculate days difference between today and run end date
            days_until_run_end = get_time_diff_today(run.end)

            # Process each available quota option for the event
            for registration_quota in RegistrationQuota.objects.filter(event=event).order_by("quotas"):
                # Include quota if sufficient time remains or if it's the current instance quota
                if days_until_run_end > registration_quota.days_available or (
                    self.instance and registration_quota.quotas == self.instance.quotas
                ):
                    # Ensure quotas value is within valid range (1-5)
                    quota_index = int(registration_quota.quotas) - 1
                    if 0 <= quota_index < len(quota_labels):
                        label = quota_labels[quota_index]

                        # Add surcharge information to label if applicable
                        if registration_quota.surcharge > 0:
                            label += f" ({registration_quota.surcharge}{self.params['currency_symbol']})"
                        quota_choices.append((registration_quota.quotas, label))

        # Set default quota option if no valid quotas were found
        if not quota_choices:
            quota_choices.append((1, _("Default")))

        # Create the quotas form field with available choices
        self.fields["quotas"] = forms.ChoiceField(required=True, choices=quota_choices)

        # If only one option available, remove field and store value
        if len(quota_choices) == 1:
            self._single_quota = quota_choices[0][0]
            self.delete_field("quotas")
        # Set initial value for existing instances with quota data
        elif self.instance.pk and self.instance.quotas:
            self.initial["quotas"] = self.instance.quotas

    def init_ticket(self, event: Event, registration_counts: dict, run: Run) -> str:
        """Initialize ticket selection field with available options.

        Args:
            event: Event instance to get tickets for
            registration_counts: Dictionary containing registration count data
            run: Run instance associated with the event

        Returns:
            HTML string containing formatted ticket descriptions for help text

        """
        # Get available tickets based on event, registration counts and run
        available_tickets = self.get_available_tickets(event, registration_counts, run)

        # Build ticket choices and collect descriptions
        ticket_choices = []
        ticket_descriptions = {}
        ticket_metadata = {}
        ticket_help_html = ""

        # Process each available ticket to create form choices and descriptions
        for ticket in available_tickets:
            # Generate formatted ticket name with pricing information
            currency_symbol = self.params.get("currency_symbol")
            ticket_display_name = get_ticket_form_text(ticket, currency_symbol)
            ticket_uuid = str(ticket.get("uuid"))
            ticket_choices.append((ticket_uuid, ticket_display_name))

            # Build card metadata for this ticket
            price_text = None
            if ticket.get("price") and ticket["price"] > 0:
                price_text = f"{decimal_to_str(ticket['price'])}{currency_symbol or ''}"
            ticket_metadata[ticket_uuid] = {
                "name": ticket["name"],
                "price": price_text,
                "available": ticket.get("available"),
            }

            if ticket.get("description"):
                ticket_descriptions[ticket_uuid] = ticket.get("description")
                if not self._use_inline_widgets_v20:
                    ticket_help_html += f"<p><b>{ticket.get('name')}</b>: {ticket.get('description')}</p>"

        # Create the ticket selection field; use radio buttons with inline descriptions for v20+
        ticket_field_kwargs: dict = {"required": True, "choices": ticket_choices}
        if self._use_inline_widgets_v20:
            ticket_field_kwargs["widget"] = DescriptionRadioSelect(
                attrs={"class": "my-radio-class"},
                descriptions=ticket_descriptions,
                metadata=ticket_metadata,
                collapse_unselected=self._collapse_unselected,
                collapse_min=self._collapse_min,
            )
        self.fields["ticket"] = forms.ChoiceField(**ticket_field_kwargs)

        # Set initial ticket value from existing instance or parameters
        if self.instance and self.instance.ticket:
            self.initial["ticket"] = str(self.instance.ticket.uuid)
        elif self.params.get("ticket"):
            self.initial["ticket"] = self.params["ticket"]

        # If only one ticket available, auto-select it, without replacing the one of the registration
        if len(ticket_choices) == 1 and not self.instance.ticket_id:
            self.initial["ticket"] = ticket_choices[0][0]

        return ticket_help_html

    def has_ticket(self, ticket_tier: Any) -> Any:
        """Check if registration has ticket of specified tier."""
        return self.instance.pk and self.instance.ticket and self.instance.ticket.tier == ticket_tier

    def has_ticket_primary(self) -> Any:
        """Check if registration has a primary (non-waiting/filler) ticket."""
        excluded_ticket_tiers = [TicketTier.WAITING, TicketTier.FILLER]
        return self.instance.pk and self.instance.ticket and self.instance.ticket.tier not in excluded_ticket_tiers

    def check_ticket_visibility(self, registration_ticket: dict) -> bool:
        """Check if ticket should be visible to current user."""
        # Handle both dict and object formats
        if registration_ticket.get("visible"):
            return True
        if "ticket" in self.params and self.params["ticket"] == str(registration_ticket.get("uuid")):
            return True
        return bool(self.instance.pk and self.instance.ticket_id == registration_ticket["id"])

    def get_available_tickets(
        self,
        event: Event,
        registration_counts: dict,
        run: Run,
    ) -> list[dict]:
        """Get list of available tickets for registration.

        Returns tickets available for the current user based on their status,
        event configuration, and registration limits.

        Args:
            event: Event instance to get tickets for
            registration_counts: Dictionary containing registration count data by ticket type
            run: Run instance associated with the event

        Returns:
            List of dict with ticktes info

        """
        # Check if user has staff or NPC tickets - these take priority
        for tier in [TicketTier.STAFF, TicketTier.NPC]:
            # If the user is registered as a staff, show those options
            if self.has_ticket(tier):
                return [t for t in get_registration_tickets(event.id) if t["tier"] == tier]

        # Prevent new registrations if inscriptions are closed
        if not self.instance.pk and "closed" in self.run_status:
            return []

        # Build list of available player tickets
        available_tickets = []
        queried_tickets = get_registration_tickets(event.id)

        # Filter to giftable tickets only if this is a gift registration, always keeping its own ticket
        if self.gift:
            queried_tickets = [
                t for t in queried_tickets if t.get("giftable", False) or t["id"] == self.instance.ticket_id
            ]

        # Evaluate each ticket for availability based on various constraints
        for ticket in queried_tickets:
            # Skip tickets not visible to current user
            if not self.check_ticket_visibility(ticket):
                continue

            # Skip tickets based on type restrictions
            if self.skip_ticket_type(event, run, ticket):
                continue

            # Skip tickets that have reached maximum capacity
            if self.skip_ticket_max(registration_counts, ticket):
                continue

            # Skip reduced-price tickets based on run configuration
            if self.skip_ticket_reduced(run, ticket):
                continue

            available_tickets.append(ticket)

        return available_tickets

    def skip_ticket_reduced(self, run: Run, ticket: RegistrationTicket | dict) -> bool:
        """Check if reduced ticket should be skipped due to availability."""
        # Handle both dict and object formats
        if isinstance(ticket, dict):
            tier = ticket.get("tier")
            ticket_id = ticket["id"]
            matches_instance = self.instance and self.instance.ticket_id == ticket_id
        else:
            tier = ticket.tier
            matches_instance = self.instance and ticket == self.instance.ticket

        # if this reduced, check count
        if tier == TicketTier.REDUCED and not matches_instance:
            available = get_reduced_available_count(run)
            if isinstance(ticket, dict):
                ticket["available"] = available
            else:
                ticket.available = available
            if available <= 0:
                return True
        return False

    def skip_ticket_max(self, registration_counts: Any, ticket: Any) -> bool:
        """Check if ticket should be skipped due to maximum limit reached."""
        # Handle both dict and object formats
        if isinstance(ticket, dict):
            max_available = ticket.get("max_available", 0)
            ticket_id = ticket["id"]
            # Check if ticket matches instance ticket
            matches_instance = self.instance and self.instance.ticket_id == ticket_id
        else:
            max_available = ticket.max_available
            ticket_id = ticket.id
            matches_instance = self.instance and ticket == self.instance.ticket

        # If the option has a maximum roof, check has not been reached
        if max_available > 0 and not matches_instance:
            available = get_remaining_ticket_spots(ticket_id, max_available, registration_counts)
            # Store available count in ticket dict
            if isinstance(ticket, dict):
                ticket["available"] = available
            else:
                ticket.available = available
            if available <= 0:
                return True
        return False

    def skip_ticket_type(self, event: Event, run: Run, ticket: RegistrationTicket | dict) -> bool:
        """Determine if a ticket type should be skipped for the current member.

        This method checks various conditions to determine whether a specific ticket
        type should be hidden from the registration form for the current member.

        Args:
            event: Event instance containing the registration
            run: Run instance for the specific event occurrence
            ticket: RegistrationTicket instance or dict to evaluate for visibility

        Returns:
            True if the ticket should be skipped (hidden), False if it should be shown

        Note:
            The logic considers ticket selection state, player history, run status,
            and member's existing registrations to determine ticket visibility.

        """
        # Handle both dict and object formats
        if isinstance(ticket, dict):
            ticket_id = ticket["id"]
            ticket_uuid = ticket.get("uuid")
            ticket_tier = ticket.get("tier")
        else:
            ticket_id = ticket.id
            ticket_uuid = ticket.uuid
            ticket_tier = ticket.tier

        # The registration's own ticket is always kept
        if self.instance.pk and self.instance.ticket_id == ticket_id:
            return False

        # If this ticket is already selected in current registration flow, don't skip it
        if "ticket" in self.params and self.params["ticket"] == str(ticket_uuid):
            return False

        # Hide new player tickets if member has previous non-waiting/staff/npc registrations
        if ticket_tier == TicketTier.NEW_PLAYER:
            return self._has_past_registrations(run)

        # Show waiting tickets only if run allows waiting or member already has waiting ticket
        if ticket_tier == TicketTier.WAITING:
            return "waiting" not in self.run_status and not self.has_ticket(TicketTier.WAITING)

        # Show filler tickets only if run supports filler (or primary, with filler_always) or member has filler ticket
        if ticket_tier == TicketTier.FILLER:
            allowed_status = {"filler"}
            if get_event_config(event.id, "filler_always", context=self.params):
                allowed_status.add("primary")
            return not (allowed_status & set(self.run_status)) and not self.has_ticket(TicketTier.FILLER)

        # Show primary tickets only if run supports primary registration or member has primary ticket
        return "primary" not in self.run_status and not self.has_ticket_primary()

    def _has_past_registrations(self, run: Run) -> bool:
        """Check if member has active registrations to other runs, excluding waiting/staff/npc tickets."""
        return (
            Registration.objects.filter(cancellation_date__isnull=True, member=self.params["member"])
            .exclude(ticket__tier__in=[TicketTier.WAITING, TicketTier.STAFF, TicketTier.NPC])
            .exclude(run=run)
            .exists()
        )

    def clean(self) -> dict:
        """Validate form data and check for valid friend codes."""
        # Get cleaned data from parent class
        form_data = super().clean()
        run = self.params["run"]

        # Check if bring_friend feature is enabled and field exists in form data
        if "bring_friend" in self.params["features"] and "bring_friend" in form_data:
            cod = form_data["bring_friend"]

            # Validate friend code if provided
            if cod:
                try:
                    # Look for registration with matching special code in same event
                    Registration.objects.get(uuid=cod, run__event_id=run.event_id)
                except ObjectDoesNotExist:
                    # Add error if friend code not found
                    self.add_error("bring_friend", "I'm sorry, this friend code was not found")

        self._validate_capacity(form_data)

        return form_data

    def _validate_capacity(self, form_data: dict) -> None:
        """Check that the ticket and its additional tickets fit in the remaining spots."""
        run = self.params["run"]
        ticket = form_data.get("ticket")
        if not ticket:
            return

        # Forms without the additional tickets field leave those of the registration unchanged
        additionals = int(form_data.get("additionals", self.instance.additionals) or 0)
        held = get_saved_held_spots(self.instance.pk) if self.instance.pk else HeldSpots()
        others = get_counts_without(get_registration_counts(run.id, run.event_id), held)

        exceeded = get_exceeded_spots(run, ticket, 1 + additionals, held, others)
        if exceeded is not None:
            message = _("Option no longer available")
            if exceeded:
                message = _(" Hurry: only %(num)d tickets available.") % {"num": exceeded}
            self.add_error("additionals" if additionals and "additionals" in form_data else "ticket", message.strip())

    def save(self, commit: bool = True) -> BaseModel:  # noqa: FBT001, FBT002
        """Save form instance with custom field handling."""
        # Handle single quota
        if hasattr(self, "_single_quota"):
            self.instance.quota = self._single_quota

        # Call parent save method to get the instance
        return super(forms.ModelForm, self).save(commit=commit)


class RegistrationGiftForm(RegistrationForm):
    """Form for RegistrationGift."""

    gift = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and filter fields based on giftable questions."""
        super().__init__(*args, **kwargs)

        # Build list of fields to keep: base fields plus giftable questions
        keep = ["run", "ticket"]
        keep.extend([get_question_key(question) for question in self.questions if question.get("giftable", False)])

        # Remove fields not in keep list and update mandatory tracking
        list_del = [s for s in self.fields if s not in keep]
        for field in list_del:
            self.delete_field(field)
            key = f"id_{field}"
            if key in self.mandatory:
                self.mandatory.remove(key)

        self._has_mandatory = len(self.mandatory) > 0


class SingleApplicableRegistrationForm(BaseRegistrationForm):
    """General base for player-facing forms with the questions of a single applicable form, managed separately."""

    # The type of registration questions to handle
    applicable: RegistrationQuestionApplicable

    class Meta:
        model = Registration
        fields = ()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with the applicable-scoped questions for the current event."""
        super().__init__(*args, **kwargs)

        self.questions = []
        self.sections = {}
        self.section_descriptions = {}
        self.profiles = {}

        event_id = self.params["run"].event_id
        self._init_registration_question(self.instance, event_id)
        for question in self.questions:
            self._init_applicable_field(question)

    def _init_questions(self, event_id: int) -> None:
        """Load only the questions matching this form's applicable value."""
        self.questions = get_cached_registration_questions(event_id, applicable=self.applicable)

    def _init_applicable_field(self, question: dict) -> None:
        """Initialize a single question field (mirrors RegistrationForm.init_question)."""
        if skip_registration_question(question, self.instance, self.params["features"]):
            return

        field_key = self._init_field(question, registration_counts=None, is_organizer=False)
        if not field_key:
            return

        if question.get("profile_thumb_url"):
            self.profiles["id_" + field_key] = question["profile_thumb_url"]

        if question.get("section_name"):
            self.sections["id_" + field_key] = question["section_name"]
            if question.get("section_description"):
                self.section_descriptions[question["section_name"]] = question["section_description"]

    def save(self, commit: bool = True) -> Registration:  # noqa: FBT001, FBT002, ARG002
        """Save answers/choices for the applicable-scoped questions onto the bound registration."""
        self.save_registration_questions(self.instance, is_organizer=False)
        return self.instance


class MatchmakerForm(SingleApplicableRegistrationForm):
    """Player-facing form for the matchmaker questions (e.g. "what would you like to play")."""

    applicable = RegistrationQuestionApplicable.MATCHMAKER


class DebriefForm(SingleApplicableRegistrationForm):
    """Player-facing form for the debrief questions (post-event feedback from participants)."""

    applicable = RegistrationQuestionApplicable.DEBRIEF


class RequestApprovalForm(SingleApplicableRegistrationForm):
    """Player-facing form for a signup approval request.

    Creates a pending Registration (no ticket, awaiting organizer approval) and saves answers
    for questions with applicable=RegistrationQuestionApplicable.REQUEST, plus a fixed
    confirmation checkbox.
    """

    applicable = RegistrationQuestionApplicable.REQUEST

    confirm = forms.BooleanField(
        required=True,
        label=_("Request signup"),
        help_text=_("Your signup will not be confirmed until an organizer approves this request."),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with the request questions, keeping the confirmation checkbox first."""
        super().__init__(*args, **kwargs)
        self.fields = {"confirm": self.fields.pop("confirm"), **self.fields}
        self.mandatory.insert(0, "id_confirm")

    def save(self, commit: bool = True) -> Registration:  # noqa: FBT001, FBT002
        """Save the pending registration and its request-question answers."""
        self.instance.pending = True
        if commit:
            self.instance.save()
        return super().save(commit=commit)


class SignupRequestAssignForm(BaseForm):
    """Organizer form to choose the runs where a signup request is approved."""

    runs = forms.MultipleChoiceField(
        widget=forms.CheckboxSelectMultiple(attrs={"class": "reg-checkbox-class"}),
        error_messages={"required": _("Select at least one event")},
    )

    def __init__(self, *args: Any, choices: list[tuple[str, str]], **kwargs: Any) -> None:
        """Initialize form with the uuid and name of the runs to choose from."""
        super().__init__(*args, **kwargs)
        self.fields["runs"].choices = choices


class OrgaRegistrationForm(BaseRegistrationForm):
    """Form for OrgaRegistration."""

    page_info = _("Manage all registrations, character assignments, tickets, options and accounting status.")

    page_title = _("Registrations")

    class Meta:
        model = Registration

        exclude = (
            "search",
            "modified",
            "refunded",
            "cancellation_date",
            "surcharge",
            "characters",
            "num_payments",
            "alert",
            "deadline",
            "redeem_code",
            "tot_payed",
            "tot_iscr",
            "quota",
            "payment_date",
        )

        widgets: ClassVar[dict] = {"member": AssociationMemberS2Widget}

    def get_automatic_field(self) -> set[str]:
        """Get automatic field names, excluding 'run' from parent's set."""
        # Get automatic fields from parent class
        automatic_fields = super().get_automatic_field()

        # Remove 'run' field (determined during initialization)
        automatic_fields.remove("run")

        return automatic_fields

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize registration form with run and event specific configuration.

        Args:
            *args: Variable length argument list passed to parent form.
            **kwargs: Arbitrary keyword arguments passed to parent form.

        """
        super().__init__(*args, **kwargs)

        # Warnings for characters assigned over the spots of their options, filled on save
        self.full_options_warnings: list[str] = []

        # Extract run and event from params
        self.run = self.params["run"]
        self.event_id = self.params["run"].event_id

        # Configure member widget with association
        self.configure_field_association("member", self.params["association_id"])

        self.allow_run_choice()

        # Define form sections for field organization
        registration_section = _("Registration")
        char_section = _("Character")
        main_section = _("Main")

        # Assign registration fields to registration section
        self.sections["id_member"] = registration_section
        self.sections["id_run"] = registration_section

        # Initialize registration-related fields
        self.init_quotas(registration_section)

        self.init_ticket(registration_section)

        self.init_additionals(registration_section)

        self.init_pay_what(registration_section)

        # Initialize character fields if feature is enabled
        if "character" in self.params["features"]:
            self.init_character(char_section)

        # Initialize organization-specific fields and clean up unused ones
        keys = self.init_orga_fields(main_section)
        all_fields = set(self.fields.keys()) - {field.replace("id_", "") for field in self.sections}
        for lbl in all_fields - set(keys):
            self.delete_field(lbl)

        # Control section visibility based on feature flag
        if "reg_que_sections" not in self.params["features"]:
            self.show_sections = True

    def init_additionals(self, registration_section: Any) -> None:
        """Initialize additional tickets section if feature is enabled."""
        # Check if additional tickets feature is available
        if "additional_tickets" not in self.params["features"]:
            return

        # Get max_length from cached registration questions (avoids a DB query)
        max_tickets = 5
        for q in get_cached_registration_questions(self.params["run"].event_id):
            if q["typ"] == RegistrationQuestionType.ADDITIONAL and q["max_length"] > 0:
                max_tickets = q["max_length"]
                break

        # Update field choices if the field exists
        if "additionals" in self.fields:
            self.fields["additionals"].widget.choices = [(i, str(i)) for i in range(max_tickets + 1)]

        # Register the additional tickets section
        self.sections["id_additionals"] = registration_section

    def init_pay_what(self, registration_section: int) -> None:
        """Initialize pay-what-you-want donation field configuration."""
        # Skip initialization if pay-what-you-want feature is not enabled
        if "pay_what_you_want" not in self.params["features"]:
            # Remove field from form to prevent NULL constraint violations
            self.delete_field("pay_what")
            return

        # Register section and configure field label/help text from event config
        self.sections["id_pay_what"] = registration_section

        # Ensure field is not required and has proper initial value
        self.fields["pay_what"].required = False
        if not self.initial.get("pay_what"):
            self.initial["pay_what"] = 0

        self.fields["pay_what"].label = get_event_config(
            self.params["run"].event_id,
            "pay_what_you_want_label",
            context=self.params,
        )
        self.fields["pay_what"].help_text = get_event_config(
            self.params["run"].event_id,
            "pay_what_you_want_descr",
            context=self.params,
        )

    def init_ticket(self, registration_section: Any) -> None:
        """Initialize ticket field choices and set default if only one ticket available."""
        # Fetch and format ticket choices ordered by price (highest first)
        tickets = sorted(get_registration_tickets(self.params["run"].event_id), key=lambda t: t["price"], reverse=True)
        currency_symbol = self.params.get("currency_symbol", "")

        orga_ticket_kwargs: dict = {
            "required": self.fields["ticket"].required,
            "label": self.fields["ticket"].label,
            "help_text": self.fields["ticket"].help_text,
            "choices": [(str(ticket["uuid"]), get_ticket_form_text(ticket, currency_symbol)) for ticket in tickets],
        }
        if self._use_inline_widgets_v20:
            orga_descriptions = {}
            orga_metadata = {}
            for ticket in tickets:
                ticket_uuid = str(ticket["uuid"])
                if ticket.get("description"):
                    orga_descriptions[ticket_uuid] = ticket["description"]
                price_text = None
                if ticket.get("price") and ticket["price"] > 0:
                    price_text = f"{decimal_to_str(ticket['price'])}{currency_symbol}"
                orga_metadata[ticket_uuid] = {
                    "name": ticket["name"],
                    "price": price_text,
                    "available": ticket.get("available"),
                }
            orga_ticket_kwargs["widget"] = DescriptionRadioSelect(
                attrs={"class": "my-radio-class"},
                descriptions=orga_descriptions,
                metadata=orga_metadata,
                collapse_unselected=self._collapse_unselected,
                collapse_min=self._collapse_min,
            )
        self.fields["ticket"] = forms.ChoiceField(**orga_ticket_kwargs)

        # Set initial value if editing existing instance
        if self.instance.pk and self.instance.ticket:
            self.initial["ticket"] = self.instance.ticket.uuid

        # If only one ticket exists, remove field and store ticket
        if len(tickets) == 1:
            ticket = tickets[0]
            self.delete_field("ticket")
            self._single_ticket = ticket
        else:
            # Only add to sections if field wasn't deleted
            self.sections["id_ticket"] = registration_section

    def init_quotas(self, registration_section: int) -> None:
        """Initialize quota selection field for payment installments.

        Args:
            registration_section: Section identifier for form organization.

        """
        # Skip if quota feature is not enabled
        if "reg_quotas" not in self.params["features"]:
            return

        # Define available payment installment options
        quota_choices = [(1, "Pagamento unico"), (2, "Due quote"), (3, "Tre quote")]

        # Create and configure quota choice field
        self.fields["quotas"] = forms.ChoiceField(
            required=True,
            choices=quota_choices,
            label=_("Quotas"),
            help_text=_("The number of payments to split the fee."),
        )

        # Set initial value and section assignment
        self.initial["quotas"] = self.instance.quotas
        self.sections["id_quotas"] = registration_section

    def init_character(self, char_section: str) -> None:
        """Initialize character fields in registration form editing."""
        if "orga_characters" not in self.params or not self.params["orga_characters"]:
            return

        mine = set()
        if self.instance.pk:
            self.initial["characters_new"] = self.get_init_multi_character()
            mine.update(list(self.initial["characters_new"]))
        taken_characters = set(
            RegistrationCharacterRel.objects.filter(registration__run_id=self.params["run"].id).values_list(
                "character_id",
                flat=True,
            ),
        )
        taken_characters = taken_characters - mine
        self.fields["characters_new"] = forms.ModelMultipleChoiceField(
            label=_("Characters"),
            queryset=get_event_elements(self.params["run"].event_id, Character, context=self.params).exclude(
                pk__in=taken_characters
            ),
            widget=S2WidgetMulti(search_fields=["name__icontains", "number__icontains"]),
            required=False,
        )
        self.sections["id_characters_new"] = char_section

        self._init_quest_traits(char_section)

    def _init_quest_traits(self, char_section: str) -> None:
        """Initialize manual questbuilder assignment in orga registration form editing."""
        if "questbuilder" not in self.params["features"]:
            return

        # Get traits already assigned to other members
        already_assigned_trait_ids = set()
        member_assignments = {}
        current_member_id = None

        # If editing existing registration, get assignments for this member
        if self.instance and self.instance.pk and hasattr(self.instance, "member") and self.instance.member_id:
            current_member_id = self.instance.member_id

        # Get all assignments for this run
        all_assignments = AssignmentTrait.objects.filter(run=self.params["run"]).select_related("trait")

        for assignment in all_assignments:
            if current_member_id and assignment.member_id == current_member_id:
                # Track this member's assignments by quest type number
                member_assignments[assignment.typ] = assignment.trait.uuid
            else:
                # Track traits assigned to other members
                already_assigned_trait_ids.add(assignment.trait_id)

        # Get available traits (excluding those assigned to others)
        available = (
            Trait.objects.filter(event_id=self.event_id)
            .exclude(id__in=already_assigned_trait_ids)
            .select_related("quest")
        )

        for qt in self.params["quest_types"].values():
            self._init_traits(available, char_section, member_assignments, qt)

    def _init_traits(self, available: QuerySet, char_section: str, member_assignments: dict, quest_type: dict) -> None:
        """Init fields for manual trait assignment in orga registration form editing."""
        qt_uuid = f"qt_{quest_type['uuid']}"
        qt_number = quest_type["number"]
        key = "id_" + qt_uuid
        self.sections[key] = char_section
        choices = [("0", _("--- NOT ASSIGNED ---"))]
        for quest in self.params["quests"].values():
            if quest.get("typ") != qt_number:
                continue
            for trait in available:
                if trait.quest.uuid != quest["uuid"]:
                    continue
                choices.append((trait.uuid, f"Q{quest['number']} {quest['name']} - {trait}"))

        # Set initial value if this member has an assigned trait for this quest type
        if qt_number in member_assignments:
            self.initial[qt_uuid] = member_assignments[qt_number]

        self.fields[qt_uuid] = forms.ChoiceField(required=True, choices=choices, label=quest_type["name"])

    def clean_member(self) -> Any:
        """Validate member field to prevent duplicate registrations."""
        data = self.cleaned_data["member"]

        for registration in Registration.objects.filter(
            member=data,
            run=self.params["run"],
            cancellation_date__isnull=True,
            redeem_code__isnull=True,
        ):
            if registration.pk != self.instance.pk:
                msg = "User already has a registration for this event!"
                raise ValidationError(msg)

        return data

    def get_init_multi_character(self) -> list[int]:
        """Get initial character IDs for multi-character registration."""
        character_registrations = RegistrationCharacterRel.objects.filter(registration__id=self.instance.pk)
        return character_registrations.values_list("character_id", flat=True)

    def _save_multi(self, field: str, instance: Registration) -> None:
        """Save multi-character relationships for registration.

        Args:
            field: Field name being saved
            instance: Registration instance

        """
        if field != "characters_new":
            return super()._save_multi(field, instance)

        # Get current and new character sets
        old = set(self.get_init_multi_character())
        new_characters = {character.pk: character for character in self.cleaned_data["characters_new"]}
        new = set(new_characters)

        # Remove characters no longer selected
        for ch in old - new:
            RegistrationCharacterRel.objects.filter(character_id=ch, registration_id=instance.pk).delete()

        # Add newly selected characters, warning about those exceeding the spots of their options
        for ch in new - old:
            RegistrationCharacterRel.objects.create(character_id=ch, registration_id=instance.pk)
            full_options = get_character_full_options(instance.run_id, ch)
            if full_options:
                self.full_options_warnings.append(get_character_full_options_warning(new_characters[ch], full_options))
        return None

    def clean_characters_new(self) -> Any:
        """Validate that new character assignments don't conflict with existing registrations.

        Returns:
            QuerySet: Cleaned character data if validation passes

        Raises:
            ValidationError: If character is already assigned to another player for this event

        """
        data = self.cleaned_data["characters_new"]
        character_ids = list(data.values_list("pk", flat=True))

        # Batch fetch all assigned characters
        assigned_qs = RegistrationCharacterRel.objects.filter(
            character_id__in=character_ids,
            registration__run=self.params["run"],
            registration__cancellation_date__isnull=True,
        ).select_related("character", "registration__member")

        if self.instance.pk:
            assigned_qs = assigned_qs.exclude(registration__id=self.instance.pk)

        # Create dict of assigned characters for fast lookup
        assigned_chars = {relation.character_id: relation for relation in assigned_qs}

        # Check each character against batch-fetched assignments
        for ch_id in character_ids:
            if ch_id in assigned_chars:
                relation = assigned_chars[ch_id]
                msg = f"Character '{relation.character}' already assigned to the player '{relation.registration.member}' for this event!"
                raise ValidationError(msg)

        return data

    def clean(self) -> dict:
        """Validate run switch doesn't create a duplicate active registration."""
        form_data = super().clean()
        target_run = form_data.get("run")
        member = form_data.get("member")

        if target_run and member and target_run != self.params["run"]:
            qs = Registration.objects.filter(
                run=target_run,
                member=member,
                cancellation_date__isnull=True,
                redeem_code__isnull=True,
            )
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                msg = _("User already has a registration for this event!")
                raise ValidationError(msg)

        return form_data

    def save(self, commit: bool = True) -> BaseModel:  # noqa: FBT001, FBT002
        """Save form instance with custom field handling."""
        # Handle auto ticket
        if hasattr(self, "_single_ticket"):
            self.instance.ticket_id = self._single_ticket["id"]

        # Let the save signals add their warnings, shown to the organizer
        self.instance._full_options_warnings = self.full_options_warnings  # noqa: SLF001

        # Call parent save method to get the instance
        return super(BaseRegistrationForm, self).save(commit=commit)


class RegistrationCharacterRelForm(BaseModelForm):
    """Form for RegistrationCharacterRel."""

    class Meta:
        model = RegistrationCharacterRel
        exclude = ("registration", "character")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with dynamic field configuration based on event settings.

        Removes custom character fields that are disabled in event config and sets
        default custom_name from character instance if not already provided.
        """
        super().__init__(*args, **kwargs)

        # List of fields to delete, starting with profile
        dl = ["profile"]

        # Check event config for each custom character field and mark for deletion if disabled
        dl.extend(
            [
                s
                for s in ["name", "pronoun", "song", "public", "private"]
                if not get_event_config(self.params["event"].id, "custom_character_" + s, context=self.params)
            ]
        )

        # Set default custom_name from character if not already in initial data
        if "custom_name" not in self.initial or not self.initial["custom_name"]:
            self.initial["custom_name"] = self.instance.character.name

        # Remove all fields marked for deletion
        for m in dl:
            self.delete_field("custom_" + m)


class OrgaRegistrationTicketForm(BaseModelForm):
    """Form for OrgaRegistrationTicket."""

    page_info = _("Configure ticket types, pricing, and tiers for participants.")

    page_title = _("Tickets")

    class Meta:
        model = RegistrationTicket
        fields = "__all__"
        exclude = ("number", "order")
        widgets: ClassVar[dict] = {
            "description": forms.Textarea(attrs={"rows": 3, "cols": 40}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with tier choices and conditional field removal based on features."""
        super().__init__(*args, **kwargs)

        # Configure tier field based on available tiers for the event
        tiers = self.get_tier_available(self.params["run"].event, self.params)
        if len(tiers) > 1:
            self.fields["tier"].choices = tiers
            self._init_tier_help_text(tiers)
        else:
            self.delete_field("tier")

        # Remove casting priority field if casting feature is disabled
        if "casting" not in self.params["features"]:
            self.delete_field("casting_priority")

        # Remove giftable field if gift feature is disabled
        if "gift" not in self.params["features"]:
            self.delete_field("giftable")

        # Remove sold count field if the event does not show sold tickets
        if not get_event_config(self.params["event"].id, "ticket_sold", context=self.params):
            self.delete_field("show_sold")

        if "mattermost" in self.params["features"]:
            self._init_mattermost_channels()

    def _init_mattermost_channels(self) -> None:
        """Add the list of Mattermost channels joined by participants with this ticket."""
        self.fields["mattermost_channels"] = forms.CharField(
            label=_("Mattermost channels"),
            help_text=_(
                "Names of the channels (as in their address) of the event team that participants with this "
                "ticket join, separated by commas"
            ),
            required=False,
        )
        if self.instance.pk:
            self.initial["mattermost_channels"] = get_event_config(
                self.params["event"].id,
                ticket_channels_config(self.instance.uuid),
                context=self.params,
            )

    def save(self, commit: bool = True) -> RegistrationTicket:  # noqa: FBT001, FBT002
        """Save the ticket and its Mattermost channels."""
        instance = super().save(commit=commit)
        if "mattermost_channels" in self.fields and instance.pk:
            channels = ", ".join(parse_channels(self.cleaned_data.get("mattermost_channels")))
            save_single_config(self.params["event"], ticket_channels_config(instance.uuid), channels)
        return instance

    def _init_tier_help_text(self, tiers: list[tuple[str, str]]) -> None:
        """Describe each available ticket tier in the tier field help text."""
        help_texts = {
            TicketTier.STANDARD: _("Regular participant ticket"),
            TicketTier.NEW_PLAYER: _(
                "Reserved to users who have never participated in an event of the organization before"
            ),
            TicketTier.LOTTERY: _(
                "Unlimited free ticket, a random draw later converts a number of them into regular tickets"
            ),
            TicketTier.WAITING: _(
                "Available only when the primary tickets are sold out, participants can be moved up when spots free up"
            ),
            TicketTier.FILLER: _(
                "For participants willing to replace last-minute dropouts, with a separate capacity limit"
            ),
            TicketTier.REDUCED: _("Discounted ticket, its availability depends on the number of patron tickets sold"),
            TicketTier.PATRON: _("Higher-priced ticket, each one sold makes reduced tickets available"),
            TicketTier.STAFF: _(
                "For the organizing staff, not counted as participant and excluded from surcharges and "
                "character reminders"
            ),
            TicketTier.NPC: _(
                "For non-player characters, not counted as participant and excluded from surcharges and "
                "character reminders"
            ),
            TicketTier.COLLABORATOR: _("For collaborators of the event, counted separately from participants"),
            TicketTier.SELLER: _("For sellers present at the event, counted separately from participants"),
            TicketTier.AUDIENCE: _(
                "For spectators attending the event, counted separately from participants and exempt from "
                "the membership fee"
            ),
        }

        self.fields["tier"].help_text = "<br />".join(
            f"<b>{label}</b>: {help_texts[value]}" for value, label in tiers if value in help_texts
        )

    @staticmethod
    def get_tier_available(event: Event, context: dict) -> list[tuple[str, str]]:
        """Get available ticket tiers based on event features and configuration.

        Filters ticket tiers by checking if required features are enabled for the event
        and if necessary configuration options are set. Returns only tiers that meet
        all requirements.

        Args:
            event: Event instance to check tier availability for. Must have
                  get_config method and id attribute.
            context: Dict with context information

        Returns:
            List of available ticket tier tuples in format (value, label).
            Each tuple represents a selectable ticket tier option.
        """
        available_tiers = []

        # Map ticket tiers to their required feature flags
        ticket_features = {
            TicketTier.LOTTERY: "lottery",
            TicketTier.WAITING: "waiting",
            TicketTier.FILLER: "filler",
            TicketTier.PATRON: "reduced",
            TicketTier.REDUCED: "reduced",
            TicketTier.NEW_PLAYER: "new_player",
        }

        # Map ticket tiers to their required configuration keys
        ticket_configs = {
            TicketTier.STAFF: "staff",
            TicketTier.NPC: "npc",
            TicketTier.COLLABORATOR: "collaborator",
            TicketTier.SELLER: "seller",
            TicketTier.AUDIENCE: "audience",
        }

        # Get enabled features for this event
        event_features = get_event_features(event.id)

        # Iterate through all possible ticket tier choices
        for tier_choice in TicketTier.choices:
            (tier_value, _tier_label) = tier_choice

            # Skip ticket tiers that require features not enabled for this event
            if tier_value in ticket_features and ticket_features[tier_value] not in event_features:
                continue

            # Skip ticket tiers that require configuration options not set
            if tier_value in ticket_configs and not get_event_config(
                event.id, f"ticket_{ticket_configs[tier_value]}", context=context
            ):
                continue

            # Add tier to available options if all checks pass
            available_tiers.append(tier_choice)

        return available_tiers


class OrgaRegistrationSectionForm(BaseModelForm):
    """Form for OrgaRegistrationSection."""

    page_info = _("Organize the questions of the form into named sections to group related fields together")

    page_title = _("Form section")

    class Meta:
        model = RegistrationSection
        exclude: ClassVar[list] = ["order", "applicable"]

        widgets: ClassVar[dict] = {"description": WritingTinyMCE()}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the form, binding a new section to the form it is created in."""
        super().__init__(*args, **kwargs)
        if not self.instance.pk and "registration_typ" in self.params:
            self.instance.applicable = self.params["registration_typ"]


class OrgaRegistrationQuestionForm(MinLengthQuestionFormMixin, BaseModelForm):
    """Form for OrgaRegistrationQuestion."""

    page_info = _("Manage the custom questions participants must answer when registering for this event")

    page_title = _("Registration form")

    class Meta:
        model = RegistrationQuestion
        exclude: ClassVar[list] = ["order", "applicable"]

        widgets: ClassVar[dict] = {
            "factions": FactionS2WidgetMulti,
            "tickets": TicketS2WidgetMulti,
            "allowed": AllowedS2WidgetMulti,
            "section": RegistrationSectionS2Widget,
            "description": forms.Textarea(attrs={"rows": 3, "cols": 40}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize RegistrationQuestionForm with event-specific question configuration.

        Args:
            *args: Variable length argument list passed to parent form
            **kwargs: Arbitrary keyword arguments passed to parent form

        """
        super().__init__(*args, **kwargs)

        self.configure_field_event("factions", self.params["event"])

        self.init_min_length()

        # The unit price is only asked for quantity questions of the standard registration form, and so
        # the reduction of the prices by percentage discounts
        if self._get_applicable() != RegistrationQuestionApplicable.REGISTRATION:
            self.delete_field("price")
            self.delete_field("percentage_discounts")
        elif "price" in self.fields:
            self.fields["price"].required = False

        self._init_type()

        if self.instance.pk and self.instance.typ and len(self.instance.typ) > 1:
            self.delete_field("tickets")
            self.delete_field("factions")
            if self.instance.typ == RegistrationQuestionType.TICKET:
                # The ticket can be read only (chosen at registration, then not changeable), but never hidden
                self.fields["status"].choices = [
                    choice for choice in self.fields["status"].choices if choice[0] != QuestionStatus.HIDDEN
                ]
            else:
                self.delete_field("status")

        self._init_feature_fields()

    def _init_feature_fields(self) -> None:
        """Configure fields based on active features, removing unavailable ones."""
        features = self.params["features"]
        event = self.params["event"]

        # Sections are offered among the ones of the question's own form
        if "reg_que_sections" not in features:
            self.delete_field("section")
        else:
            self.fields["section"].widget.set_applicable(self._get_applicable())
            self.configure_field_event("section", event)
            self.fields["section"].empty_label = _("--- Empty")
            self.fields["section"].to_field_name = "uuid"
            if self.instance and self.instance.pk and self.instance.section:
                self.initial["section"] = self.instance.section.uuid

        if "reg_que_allowed" not in features:
            self.delete_field("allowed")
        else:
            self.configure_field_event("allowed", event)

        if "reg_que_tickets" not in features:
            self.delete_field("tickets")
        elif "tickets" in self.fields:
            self.configure_field_event("tickets", event)

        if "reg_que_faction" not in features:
            self.delete_field("factions")
        elif "factions" in self.fields:
            self.fields["factions"].choices = [
                (m.id, str(m))
                for m in get_event_elements(self.params["run"].event_id, Faction, context=self.params).order_by(
                    "number"
                )
            ]

        if "gift" not in features:
            self.delete_field("giftable")

        if "discount" not in features:
            self.delete_field("percentage_discounts")

        self._init_status_help()

    def _init_status_help(self) -> None:
        """Set descriptive help text on the status field listing each choice."""
        if "status" not in self.fields:
            return

        visible_choices = {v for v, _ in self.fields["status"].choices}
        help_texts = {
            QuestionStatus.OPTIONAL: _("The question is shown, and can be filled by the player"),
            QuestionStatus.MANDATORY: _("The question needs to be filled by the player"),
            QuestionStatus.DISABLED: _("The question is shown read only, the player cannot change it"),
            QuestionStatus.LOCKED: _(
                "The question can be filled while it has no answer, then the player cannot change it"
            ),
            QuestionStatus.HIDDEN: _("The question is not shown to the player"),
        }
        self.fields["status"].help_text = ", ".join(
            f"<b>{choice.label}</b>: {text}" for choice, text in help_texts.items() if choice.value in visible_choices
        )

    def clean_price(self) -> Any:
        """Treat blank unit price as 0, and reset it for questions not of quantity type."""
        value = self.cleaned_data.get("price")
        if value is None or self.cleaned_data.get("typ", self.instance.typ) != BaseQuestionType.QUANTITY:
            return 0
        return value

    def _get_applicable(self) -> str:
        """Return the form the question belongs to: its own if saved, else the form it is created in."""
        if self.instance.pk:
            return self.instance.applicable
        return self.params.get("registration_typ", RegistrationQuestionApplicable.REGISTRATION)

    def _init_type(self) -> None:
        """Initialize registration question type field choices.

        Filters question types based on existing usage and prevents duplicates.
        """
        registration_typ = self.params.get("registration_typ", RegistrationQuestionApplicable.REGISTRATION)

        # Add type of registration question to the available types, scoped to the current form
        # (the special reserved types below only make sense for the standard registration form)
        registration_questions = get_cached_registration_questions(self.params["event"].id, applicable=registration_typ)
        already_used_types = list({question["typ"] for question in registration_questions})

        if self.instance.pk and self.instance.typ:
            if self.instance.typ in already_used_types:
                already_used_types.remove(self.instance.typ)
            # prevent cancellation if one of the default types
            self.prevent_canc = len(self.instance.typ) > 1

        available_choices = [
            choice
            for choice in RegistrationQuestionType.choices
            if self._is_type_choice_available(choice, registration_typ, already_used_types)
        ]
        self.fields["typ"].choices = available_choices

    def _is_type_choice_available(
        self, choice: tuple[str, str], registration_typ: str, already_used_types: list[str]
    ) -> bool:
        """Return whether a RegistrationQuestionType choice should be offered in the type dropdown."""
        # faction preference is reserved for the matchmaker form only, and only once
        if choice[0] == RegistrationQuestionType.FACTION_PREFERENCE:
            return registration_typ == RegistrationQuestionApplicable.MATCHMAKER and choice[0] not in already_used_types

        # if it is related to a feature
        if len(choice[0]) > 1:
            # reserved system types (ticket, pwyw, quotas, ...) only apply to the standard registration form
            if registration_typ != RegistrationQuestionApplicable.REGISTRATION:
                return False

            # check it is not already present
            if choice[0] in already_used_types:
                return False

            # check the feature is active
            if choice[0] != "ticket" and choice[0] not in self.params["features"]:
                return False

        return True

    def save(self, commit: bool = True) -> RegistrationQuestion:  # noqa: FBT001, FBT002
        """Save the instance, enforcing OPTIONAL status and clearing M2M for system types."""
        instance = super().save(commit=False)
        if not instance.pk and "registration_typ" in self.params:
            instance.applicable = self.params["registration_typ"]
        if len(instance.typ) > 1 and instance.typ != RegistrationQuestionType.TICKET:
            instance.status = QuestionStatus.OPTIONAL
        if commit:
            instance.save()
            self.save_select2_m2m(instance)
            if len(instance.typ) > 1:
                instance.tickets.clear()
                instance.factions.clear()
        return instance


class OrgaRegistrationOptionForm(BaseModelForm):
    """Form for OrgaRegistrationOption."""

    page_info = _("Manage the selectable options available for a registration form question")

    page_title = _("Registration options")

    class Meta:
        model = RegistrationOption
        exclude: ClassVar[list] = ["order", "question"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and set question field from params if provided."""
        super().__init__(*args, **kwargs)
        for field in ("price", "max_available"):
            if field in self.fields:
                self.fields[field].required = False

        # Price only makes sense for the standard registration form
        question = self.params.get("question")
        if question and question.applicable != RegistrationQuestionApplicable.REGISTRATION:
            self.delete_field("price")
        if question and (
            question.applicable != RegistrationQuestionApplicable.REGISTRATION
            or question.typ not in (BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE)
        ):
            self.delete_field("default")

        # Ranking options are ordered, not selected: no price nor availability limit
        if question and question.typ == RegistrationQuestionType.RANKING:
            self.delete_field("price")
            self.delete_field("max_available")

    def clean_price(self) -> Any:
        """Treat blank price as 0."""
        value = self.cleaned_data.get("price")
        return value if value is not None else 0

    def clean_default(self) -> bool:
        """Keep the defaults within the question's selection limit."""
        value = self.cleaned_data["default"]
        question = self.params.get("question")
        if value and question:
            others = RegistrationOption.objects.filter(question=question, default=True).exclude(pk=self.instance.pk)
            if question.typ == BaseQuestionType.SINGLE and others.exists():
                raise ValidationError(_("Only one option can be the default for a single choice question"))
            if (
                question.typ == BaseQuestionType.MULTIPLE
                and question.max_length
                and others.count() >= question.max_length
            ):
                raise ValidationError(_("The number of defaults cannot exceed the maximum number of selections"))
        return value

    def clean_max_available(self) -> int:
        """Treat blank max_available as 0."""
        value = self.cleaned_data.get("max_available")
        return value if value is not None else 0

    def save(self, commit: bool = True) -> RegistrationOption:  # noqa: FBT001, FBT002
        """Save the form instance, setting question for new instances."""
        if not self.instance.pk and "question" in self.params:
            self.instance.question = self.params["question"]

        return super().save(commit=commit)


class OrgaRegistrationQuotaForm(BaseModelForm):
    """Form for OrgaRegistrationQuota."""

    page_info = _(
        "Set up installment quota plans that divide ticket prices into equal portions for participants to pay over time"
    )

    page_title = _("Dynamic rates")

    class Meta:
        model = RegistrationQuota
        exclude = ("number",)

    def clean_surcharge(self) -> int:
        """Validate that surcharge is not negative."""
        surcharge = self.cleaned_data.get("surcharge")
        if surcharge is not None and surcharge < 0:
            raise ValidationError(_("Surcharge cannot be negative"))
        return surcharge

    def clean_days_available(self) -> int:
        """Validate that days_available is not negative."""
        days_available = self.cleaned_data.get("days_available")
        if days_available is not None and days_available < 0:
            raise ValidationError(_("Days available cannot be negative"))
        return days_available

    def clean_quotas(self) -> int:
        """Validate that the number is unique for quotas of this event."""
        quotas = self.cleaned_data.get("quotas")
        event = self.cleaned_data.get("event") or (self.instance.event if self.instance.pk else None)

        if not event or not quotas:
            return quotas

        # Check if another quota with this number already exists for this event
        existing_quota = RegistrationQuota.objects.filter(event=event, quotas=quotas)

        # Exclude current instance if we're editing
        if self.instance.pk:
            existing_quota = existing_quota.exclude(pk=self.instance.pk)

        if existing_quota.exists():
            msg = _("A quota with %(quotas)d payments already exists for this event") % {"quotas": quotas}
            raise ValidationError(msg)

        return quotas


class OrgaRegistrationInstallmentForm(BaseModelForm):
    """Form for OrgaRegistrationInstallment."""

    page_info = _(
        "Define installment schedules that split ticket costs into multiple payment deadlines for participants"
    )

    page_title = _("Fixed instalments")

    class Meta:
        model = RegistrationInstallment
        exclude = ("number",)

        widgets: ClassVar[dict] = {
            "date_deadline": DatePickerInput,
            "tickets": TicketS2WidgetMulti,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure event-specific ticket widget."""
        super().__init__(*args, **kwargs)
        self.configure_field_event("tickets", self.params["event"])

    def clean_order(self) -> int:
        """Validate that the order is unique for installments of this event."""
        order = self.cleaned_data.get("order")
        if order is None:
            return order

        return order

    def clean(self) -> dict[str, any]:
        """Validate that only one deadline type (date or days) is specified and tickets are selected."""
        cleaned_data = super().clean()

        # Check if both deadline types are specified
        date_deadline = cleaned_data.get("date_deadline")
        days_deadline = cleaned_data.get("days_deadline")
        if days_deadline and date_deadline:
            self.add_error(
                "days_deadline",
                "Choose only one deadline for this installment, either by date or number of days!",
            )

        # Check if tickets are selected (tickets is a QuerySet from the form)
        tickets = cleaned_data.get("tickets")
        if not tickets or (hasattr(tickets, "count") and tickets.count() == 0):
            self.add_error(
                "tickets",
                _("You must select at least one ticket for this installment"),
            )
            # If no tickets, we can't check for conflicts, so return early
            return cleaned_data

        # Check for duplicate order with common tickets
        order = cleaned_data.get("order")
        event = cleaned_data.get("event") or (self.instance.event if self.instance.pk else None)

        if event and order is not None and tickets:
            # Get all installments with the same order for this event
            existing_installments = RegistrationInstallment.objects.filter(event=event, order=order).prefetch_related(
                "tickets"
            )

            # Exclude current instance if we're editing
            if self.instance.pk:
                existing_installments = existing_installments.exclude(pk=self.instance.pk)

            # Get the IDs of tickets we're trying to assign
            ticket_ids = set(tickets.values_list("id", flat=True))

            # Check each existing installment for common tickets
            for existing in existing_installments:
                existing_ticket_ids = set(existing.tickets.values_list("id", flat=True))
                common_tickets = ticket_ids & existing_ticket_ids

                if common_tickets:
                    # Get the names of common tickets for error message
                    all_tickets = get_registration_tickets(self.params["event"].id)
                    common_ticket_objs = [t for t in all_tickets if t["id"] in common_tickets]
                    ticket_names = ", ".join([t["name"] for t in common_ticket_objs])

                    self.add_error(
                        "order",
                        _(
                            "An installment with order %(order)d already exists with the following common ticket(s): %(tickets)s"
                        )
                        % {"order": order, "tickets": ticket_names},
                    )
                    break  # Only report the first conflict found

        return cleaned_data


class OrgaRegistrationSurchargeForm(BaseModelForm):
    """Form for OrgaRegistrationSurcharge."""

    page_info = _("Configure date-based surcharges that add extra fees to registrations after a specified deadline")

    page_title = _("Surcharge")

    class Meta:
        model = RegistrationSurcharge
        exclude = ("number",)

        widgets: ClassVar[dict] = {"date": DatePickerInput}


class PreRegistrationForm(BaseForm):
    """Form for PreRegistration."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize PreRegistrationForm with context-based field configuration.

        Args:
            *args: Variable length argument list passed to parent
            **kwargs: Arbitrary keyword arguments including 'context' context data

        """
        self.context = kwargs.pop("context")
        super().__init__(*args, **kwargs)

        self.pre_reg = 1 + len(self.context["already"])

        cho = [("", "----")] + [(c.uuid, c.name) for c in self.context["choices"]]
        self.fields["new_event"] = forms.ChoiceField(
            required=False,
            choices=cho,
            label=_("Event"),
            help_text=_("Select the event you wish to pre-register for"),
        )

        existing = [al.pref for al in self.context["already"]]
        max_existing = max(existing) if existing else 1
        prefs = [r for r in range(1, max_existing + 4) if r not in existing]
        cho_pref = [(r, r) for r in prefs]

        # Check if preference editing is disabled via config
        if self.context.get("event") and get_association_config(
            self.context["event"].association_id,
            "pre_reg_preferences",
            context=self.context,
        ):
            self.fields["new_pref"] = forms.ChoiceField(
                required=False,
                choices=cho_pref,
                label=_("Preference"),
                help_text=_("The order of preference of your pre-registration (1 is the maximum)"),
            )
            self.initial["new_pref"] = min(prefs)
        else:
            # Store default, don't create field
            self._default_new_pref = min(prefs)

        self.fields["new_info"] = forms.CharField(
            required=False,
            max_length=255,
            label=_("General information"),
            help_text=_("Is there anything else you would like to tell us?"),
        )

        membership = self.context.get("membership")
        if not membership or membership.status == MembershipStatus.EMPTY:
            self.fields["share"] = forms.BooleanField(
                required=True,
                label=_("Authorisation"),
                help_text=_(
                    "Do you consent to the sharing of your personal data in accordance with the GDPR and our "
                    "Privacy Policy",
                )
                + "?",
            )


class RegistrationTransferForm(BaseForm):
    """Form for selecting registration and target for transfer."""

    registration_id = forms.ModelChoiceField(
        queryset=Registration.objects.none(),
        label=_("Registration"),
        required=True,
        help_text=_("Select the registration you want to transfer"),
        widget=RunRegS2Widget(),
    )

    target_run_id = forms.ModelChoiceField(
        queryset=Run.objects.none(),
        label=_("Event"),
        required=False,
        help_text=_("Select the new event"),
        widget=TransferTargetRunS2Widget(),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with context data."""
        self.context = kwargs.pop("context")
        super().__init__(*args, **kwargs)

        self.configure_field_run("registration_id", self.context["run"])
        self.configure_field_event("target_run_id", self.context["event"])
