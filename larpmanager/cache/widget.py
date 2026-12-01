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

from datetime import date, timedelta
from typing import Any

from django.conf import settings as conf_settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Max, Subquery
from django.http import Http404
from django.utils import timezone
from django.utils.translation import gettext as _
from django_otp.plugins.otp_totp.models import TOTPDevice

from larpmanager.accounting.balance import (
    association_accounting_summary,
    get_run_accounting,
)
from larpmanager.cache.basic import (
    _get_event_parent_id,
    get_event_association_id,
    get_event_basic_cache,
    get_run_association_id,
)
from larpmanager.cache.config import get_association_config
from larpmanager.cache.registration_counts import get_registration_counts
from larpmanager.cache.run import get_event_run_ids
from larpmanager.models.access import AssociationRole, EventRole
from larpmanager.models.accounting import (
    AccountingItemExpense,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
    RefundRequest,
    RefundStatus,
)
from larpmanager.models.association import Association
from larpmanager.models.casting import Casting, Quest, QuestType
from larpmanager.models.event import DevelopStatus, Event, ProgressStep, RegistrationStatus, Run
from larpmanager.models.experience import AbilityTypeExp, DeliveryExp
from larpmanager.models.form import (
    BaseQuestionType,
    RegistrationQuestion,
    RegistrationQuestionApplicable,
    WritingQuestion,
)
from larpmanager.models.member import LogOperationType, Member, Membership, MembershipStatus
from larpmanager.models.miscellanea import HelpQuestion, Log, Milestone, MilestoneStatus
from larpmanager.models.registration import (
    Registration,
    RegistrationCharacterRel,
    RegistrationInstallment,
    RegistrationQuota,
    RegistrationTicket,
)
from larpmanager.models.writing import Character, CharacterStatus, get_event_elements
from larpmanager.utils.core.common import format_datetime, get_coming_runs, get_event_features
from larpmanager.utils.publication.ildb import (
    ILDB_CONFIG_KEY,
    ILDB_EXPIRE_CONFIG,
    ILDB_RUN_CONFIG,
    ILDB_TEAM_CONFIG_KEY,
)
from larpmanager.utils.publication.radar import RADAR_RUN_CONFIG, get_publishable_runs, is_radar_enabled
from larpmanager.utils.registrations.availability import registration_available
from larpmanager.utils.users.deadlines import check_run_deadlines


def _compute_registration_status_code(run: Run) -> tuple[str, Any]:
    """Compute registration status code for a run.

    Returns:
        tuple: (status_code, additional_value)
    """
    features = get_event_features(run.event_id)
    status = run.registration_status

    # Handle simple status mappings
    simple_status_map = {
        RegistrationStatus.EXTERNAL: ("external", run.register_link),
        RegistrationStatus.PRE: ("preregister", None),
        RegistrationStatus.CLOSED: ("closed", None),
    }
    if status in simple_status_map:
        return simple_status_map[status]

    # Handle future/closing status with opening time check
    if status in (RegistrationStatus.FUTURE, RegistrationStatus.CLOSING):
        if not run.registration_open:
            return "not_set", None
        current_datetime = timezone.now()
        if status == RegistrationStatus.FUTURE and run.registration_open > current_datetime:
            return "future", run.registration_open
        if status == RegistrationStatus.CLOSING and run.registration_open <= current_datetime:
            return "closed", None

    # Check registration availability for OPEN, FUTURE with past opening time, or CLOSING before closing time
    run_status = {}
    registration_available(run, features, run_status)

    for status_type in ["primary", "filler", "waiting"]:
        if status_type in run_status:
            return status_type, run_status.get("count")

    return "closed", None


def _compute_registration_status(run: Run) -> str:
    """Compute human-readable registration status for a run.

    Returns:
        str: Localized status message
    """
    status_code, opening_datetime = _compute_registration_status_code(run)

    status_messages = {
        "external": _("Registrations on external link"),
        "preregister": _("Pre-registration active"),
        "not_set": _("Registrations opening not set"),
        "primary": _("Registrations open"),
        "filler": _("Reserve registrations"),
        "waiting": _("Waiting list registrations"),
        "closed": _("Registration closed"),
    }

    if status_code == "future":
        if opening_datetime:
            formatted_opening_date = timezone.localtime(opening_datetime).strftime(format_datetime)
            return _("Registrations opening on: %(date)s") % {"date": formatted_opening_date}
        return _("Registrations opening not set")

    return status_messages.get(status_code, _("Registration closed"))


def _compute_registration_counts(run: Run) -> dict:
    """Compute registration counts: total, per-ticket and per-tier breakdown."""
    counts = get_registration_counts(run.id, run.event_id)

    total = counts.get("count_reg", 0)
    if not total:
        return {}

    tier_labels = [
        ("count_player", _("Player")),
        ("count_wait", _("Waiting")),
        ("count_staff", _("Staff")),
        ("count_fill", _("Reserve")),
        ("count_seller", _("Seller")),
        ("count_audience", _("Audience")),
        ("count_lottery", _("Lottery")),
        ("count_npc", _("NPC")),
        ("count_collaborator", _("Collaborator")),
    ]

    active_tiers = [(label, counts[key]) for key, label in tier_labels if counts.get(key)]

    result = {_("Tot"): total}
    if len(active_tiers) > 1:
        result |= dict(active_tiers)

    return result


def _init_deadline_widget_cache(run: Run) -> dict:
    """Compute deadline data for widget cache."""
    deadline_results = check_run_deadlines([run])
    if not deadline_results:
        return {}

    deadline_data = deadline_results[0]

    # Extract the counts
    counts = {}
    for category in [
        "pay",
        "pay_del",
        "casting",
        "memb",
        "memb_del",
        "fee",
        "fee_del",
        "profile",
        "profile_del",
        "char",
        "char_confirm",
        "debrief",
    ]:
        if category in deadline_data:
            counts[category] = len(deadline_data[category])

    return counts


def _init_user_character_widget_cache(run: Run) -> dict:
    """Compute character counts by status for widget cache."""
    # Count characters for each status
    counts = {}

    # Get all characters for this run
    characters = get_event_elements(run.event_id, Character)

    # Count by status in a single grouped query
    status_counts = dict(characters.values_list("status").annotate(cnt=Count("id")).values_list("status", "cnt"))
    counts["creation"] = status_counts.get(CharacterStatus.CREATION, 0)
    counts["proposed"] = status_counts.get(CharacterStatus.PROPOSED, 0)
    counts["review"] = status_counts.get(CharacterStatus.REVIEW, 0)
    counts["approved"] = status_counts.get(CharacterStatus.APPROVED, 0)

    return counts


def _init_progress_widget_cache(run: Run) -> dict:
    """Compute character counts by progress step for widget cache."""
    characters = get_event_elements(run.event_id, Character)
    steps = ProgressStep.objects.filter(event_id=run.event_id, deleted=None).order_by("order")

    # Single grouped query
    counts_by_progress = dict(
        characters.values_list("progress").annotate(cnt=Count("id")).values_list("progress", "cnt")
    )

    step_counts = []
    for step in steps:
        count = counts_by_progress.get(step.id, 0)
        if count:
            step_counts.append({"name": step.name, "count": count})

    result = {}
    if step_counts:
        result["steps"] = step_counts

    no_step_count = counts_by_progress.get(None, 0)
    if no_step_count:
        result["no_step"] = no_step_count

    return result


def _init_casting_widget_cache(run: Run) -> dict:
    """Compute casting statistics for widget cache."""
    counts = {}

    # Get all characters for this run
    characters = get_event_elements(run.event_id, Character)
    all_character_ids = set(characters.values_list("id", flat=True))

    # Precompute list of assigned character IDs via RegistrationCharacterRel
    assigned_character_ids = set(
        RegistrationCharacterRel.objects.filter(registration__run=run).values_list("character_id", flat=True)
    )

    # Count assigned and unassigned characters
    counts["assigned"] = len(assigned_character_ids)
    counts["unassigned"] = len(all_character_ids - assigned_character_ids)

    # Get members with active casting preferences but no assigned character
    members_with_casting = set(
        Casting.objects.filter(run=run, active=True).values_list("member_id", flat=True).distinct()
    )

    # Get members who already have a character assigned in this run
    members_with_character = set(
        RegistrationCharacterRel.objects.filter(registration__run=run)
        .values_list("registration__member_id", flat=True)
        .distinct()
    )

    # Players waiting = those with preferences but no assigned character
    waiting_members = members_with_casting - members_with_character
    counts["waiting"] = len(waiting_members)

    return counts


def _init_orga_accounting_widget_cache(run: Run) -> dict:
    """Compute accounting statistics for widget cache."""
    summary, _accounting_data = get_run_accounting(run, {})
    summary["has_data"] = any(summary.values())
    return summary


def _init_exe_accounting_widget_cache(association_id: int) -> dict:
    """Compute association accounting statistics for widget cache (current year)."""
    context = {"association_id": association_id}

    # Get accounting data summary
    association_accounting_summary(context)
    data = {}
    for key in ["global_sum", "bank_sum"]:
        data[key] = context.get(key, 0)
    return data


def _init_exe_deadline_widget_cache(association_id: int) -> dict:
    """Compute association deadline statistics for widget cache (aggregates all upcoming runs)."""
    # Get all upcoming runs for the association
    runs = get_coming_runs(association_id, future=True, include_hidden=True)

    # Initialize aggregated counts
    total_counts = {}

    # Iterate through all runs and aggregate deadline counts
    for run in runs:
        run_counts = _init_deadline_widget_cache(run)
        for category, count in run_counts.items():
            total_counts[category] = total_counts.get(category, 0) + count

    return total_counts


def _init_orga_log_widget_cache(run: Run) -> dict:
    """Compute log statistics and recent logs for event dashboard."""
    base_query = Log.objects.filter(run_id=run.id)

    # Count logs by operation type in a single grouped query
    counts_by_type = dict(
        base_query.values_list("operation_type").annotate(cnt=Count("id")).values_list("operation_type", "cnt")
    )
    operation_counts = {
        op_type: {"label": op_label, "count": counts_by_type[op_type]}
        for op_type, op_label in LogOperationType.choices
        if counts_by_type.get(op_type, 0) > 0
    }

    # Get recent logs (last 5)
    recent_logs = base_query.select_related("member").order_by("-created")[:5]

    return {
        "operation_counts": operation_counts,
        "recent_logs": list(recent_logs),
        "total_count": sum(counts_by_type.values()),
    }


def _init_exe_log_widget_cache(association_id: int) -> dict:
    """Compute log statistics and recent logs for organization dashboard."""
    base_query = Log.objects.filter(association_id=association_id)

    # Count logs by operation type in a single grouped query
    counts_by_type = dict(
        base_query.values_list("operation_type").annotate(cnt=Count("id")).values_list("operation_type", "cnt")
    )
    operation_counts = {
        op_type: {"label": op_label, "count": counts_by_type[op_type]}
        for op_type, op_label in LogOperationType.choices
        if counts_by_type.get(op_type, 0) > 0
    }

    # Get recent logs (last 5)
    recent_logs = base_query.select_related("member", "run__event").order_by("-created")[:5]

    return {
        "operation_counts": operation_counts,
        "recent_logs": list(recent_logs),
        "total_count": sum(counts_by_type.values()),
    }


def _is_demo_association(association_id: int) -> bool:
    """Return True if the association is a demo instance (skips OTP checks)."""
    return Association.objects.filter(id=association_id, demo_type__isnull=False).exists()


def _members_without_otp(members: list[Member]) -> list[str]:
    """Return display names of members whose user has no confirmed OTP (TOTP) device."""
    if not members:
        return []

    user_ids = [member.user_id for member in members]
    confirmed_user_ids = set(
        TOTPDevice.objects.filter(user_id__in=user_ids, confirmed=True).values_list("user_id", flat=True)
    )
    return [str(member) for member in members if member.user_id not in confirmed_user_ids]


def _init_exe_actions_cache(association_id: int) -> dict:
    """Compute all action counts for executive dashboard."""
    data = {}

    # Ongoing runs (in START or SHOW status) - save all data needed by template
    ongoing_runs = (
        Run.objects.filter(
            event__association_id=association_id,
            development__in=[DevelopStatus.START, DevelopStatus.SHOW],
        )
        .select_related("event", "event__parent")
        .order_by("end")
    )

    ongoing_runs_data = []
    parent_names: dict[int, str] = {}
    event_cache_context: dict = {}
    for run in ongoing_runs:
        parent_id = _get_event_parent_id(run.event_id, event_cache_context)
        if parent_id and parent_id not in parent_names:
            parent_names[parent_id] = get_event_basic_cache(parent_id, context=event_cache_context)["name"]
        run_data = {
            "slug": run.get_slug,
            "name": str(run),
            "pretty_dates": run.pretty_dates,
            "parent": parent_names.get(parent_id),
            "development_display": run.get_development_display(),
            "registration_status": _compute_registration_status(run),
            "registration_counts": _compute_registration_counts(run),
        }
        ongoing_runs_data.append(run_data)

    data["ongoing_runs"] = ongoing_runs_data

    # Past runs to conclude
    runs_to_conclude = Run.objects.filter(
        event__association_id=association_id,
        development__in=[DevelopStatus.START, DevelopStatus.SHOW],
        end__lt=timezone.localdate(),
    )
    count = runs_to_conclude.count()
    if count > 0:
        data["past_runs"] = {"count": count, "runs": list(runs_to_conclude.values_list("search", flat=True))}

    # Pending expenses
    pending_expenses_count = AccountingItemExpense.objects.filter(
        run__event__association_id=association_id,
        is_approved=False,
    ).count()
    if pending_expenses_count > 0:
        data["pending_expenses"] = {"count": pending_expenses_count}

    # Pending invoice approvals split by type
    invoice_type_keys = {
        PaymentType.REGISTRATION: "pending_invoices_registration",
        PaymentType.DONATE: "pending_invoices_donation",
        PaymentType.COLLECTION: "pending_invoices_collection",
        PaymentType.MEMBERSHIP: "pending_invoices_membership",
    }
    invoice_counts_by_type = dict(
        PaymentInvoice.objects.filter(
            association_id=association_id,
            status=PaymentStatus.SUBMITTED,
            typ__in=invoice_type_keys,
        )
        .values_list("typ")
        .annotate(count=Count("id"))
    )
    for typ, key in invoice_type_keys.items():
        count = invoice_counts_by_type.get(typ, 0)
        if count > 0:
            data[key] = {"count": count}

    # Pending refunds
    pending_refunds_count = RefundRequest.objects.filter(
        association_id=association_id,
        status=RefundStatus.REQUEST,
    ).count()
    if pending_refunds_count > 0:
        data["pending_refunds"] = {"count": pending_refunds_count}

    # Pending members
    pending_members_count = Membership.objects.filter(
        association_id=association_id,
        status=MembershipStatus.SUBMITTED,
    ).count()
    if pending_members_count > 0:
        data["pending_members"] = {"count": pending_members_count}

    # Open help questions (last 90 days, most recent per member, user-originated and not closed)
    base_queryset = HelpQuestion.objects.filter(
        association_id=association_id, created__gte=timezone.now() - timedelta(days=90)
    )
    latest_created_per_member = (
        base_queryset.values("member_id").annotate(latest_created=Max("created")).values("latest_created")
    )
    open_questions_count = base_queryset.filter(
        created__in=Subquery(latest_created_per_member), is_user=True, closed=False
    ).count()
    if open_questions_count > 0:
        data["open_help_questions"] = {"count": open_questions_count}

    data.update(_get_ildb_actions_data(association_id))

    data.update(_get_radar_actions_data(association_id))

    data.update(_get_exe_otp_actions_data(association_id))

    return data


def _get_exe_otp_actions_data(association_id: int) -> dict:
    """Return OTP-missing entries for association executives and event organizers."""
    result = {}

    if _is_demo_association(association_id):
        return result

    executive_roles = AssociationRole.objects.filter(association_id=association_id).prefetch_related("members")
    executives_by_id = {member.id: member for role in executive_roles for member in role.members.all()}
    executives = list(executives_by_id.values())
    missing_executives = _members_without_otp(executives)
    if missing_executives:
        result["otp_missing_executives"] = {"count": len(missing_executives), "names": missing_executives}

    one_month_ago = timezone.localdate() - timedelta(days=30)
    organizer_roles = (
        EventRole.objects.filter(event__association_id=association_id, number=1, event__runs__end__gte=one_month_ago)
        .distinct()
        .prefetch_related("members")
    )
    organizers_by_id = {member.id: member for role in organizer_roles for member in role.members.all()}
    missing_organizers = _members_without_otp(list(organizers_by_id.values()))
    if missing_organizers:
        result["otp_missing_event_organizers"] = {"count": len(missing_organizers), "names": missing_organizers}

    return result


def _get_ildb_actions_data(association_id: int) -> dict:
    """Return ILDB-related action entries for the executive dashboard widget."""
    result = {}
    unpublished = _get_ildb_unpublished_runs(association_id)
    if unpublished:
        result["ildb_unpublished_runs"] = {"count": len(unpublished), "runs": unpublished}
    if _is_ildb_token_expired(association_id):
        result["ildb_token_expired"] = True
    return result


def _is_ildb_token_expired(association_id: int) -> bool:
    """Return True if the stored ILDB token expiry date has passed."""
    expire_val = get_association_config(association_id, ILDB_EXPIRE_CONFIG)
    if not expire_val:
        return False
    try:
        return date.fromisoformat(expire_val) < timezone.localdate()
    except ValueError:
        return False


def _get_ildb_unpublished_runs(association_id: int) -> list[str]:
    """Return search names of runs not yet published to ILDB."""
    api_key = get_association_config(association_id, ILDB_CONFIG_KEY)
    team_id = get_association_config(association_id, ILDB_TEAM_CONFIG_KEY)
    if not api_key or not team_id:
        return []
    one_month_ago = timezone.localdate() - timedelta(days=30)
    candidate_runs = Run.objects.filter(event__association_id=association_id, end__gte=one_month_ago).order_by("end")
    unpublished = []
    for run in candidate_runs:
        stored = run.get_config(ILDB_RUN_CONFIG)
        if not stored or stored in ("True", "False"):
            unpublished.append(run.search)
    return unpublished


def _get_radar_actions_data(association_id: int) -> dict:
    """Return the visible upcoming runs not yet published on LARP Radar."""
    if not is_radar_enabled(association_id):
        return {}
    candidate_runs = get_publishable_runs(association_id).order_by("end")
    unpublished = [run.search for run in candidate_runs if not run.get_config(RADAR_RUN_CONFIG)]
    return {"radar_unpublished_runs": {"count": len(unpublished), "runs": unpublished}} if unpublished else {}


def _init_orga_actions_cache(run: Run) -> dict:
    """Compute all action counts for event organizer dashboard."""
    data = {}
    context: dict = {}

    # Pending expenses (for orga level)
    pending_expenses_count = AccountingItemExpense.objects.filter(run=run, is_approved=False).count()
    if pending_expenses_count > 0:
        data["pending_expenses"] = {"count": pending_expenses_count}

    # Pending registration invoice approvals
    pending_payments_count = PaymentInvoice.objects.filter(
        registration__run=run,
        status=PaymentStatus.SUBMITTED,
        typ=PaymentType.REGISTRATION,
    ).count()
    if pending_payments_count > 0:
        data["pending_invoices_registration"] = {"count": pending_payments_count}

    # Pending signup requests awaiting approval
    pending_requests_count = Registration.objects.filter(run=run, pending=True).count()
    if pending_requests_count > 0:
        data["pending_registration_requests"] = {"count": pending_requests_count}

    # Registration questions without options
    registration_questions_without_options = list(
        get_event_elements(run.event_id, RegistrationQuestion, context=context)
        .filter(applicable=RegistrationQuestionApplicable.REGISTRATION)
        .filter(typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE])
        .annotate(quest_count=Count("options"))
        .filter(quest_count=0)
    )
    if registration_questions_without_options:
        data["registration_questions_incomplete"] = {
            "count": len(registration_questions_without_options),
            "names": [q.name for q in registration_questions_without_options],
        }

    # Writing questions without options
    writing_questions_without_options = list(
        get_event_elements(run.event_id, WritingQuestion, context=context)
        .filter(typ__in=[BaseQuestionType.SINGLE, BaseQuestionType.MULTIPLE])
        .annotate(quest_count=Count("options"))
        .filter(quest_count=0)
    )
    if writing_questions_without_options:
        data["writing_questions_incomplete"] = {
            "count": len(writing_questions_without_options),
            "names": [q.name for q in writing_questions_without_options],
        }

    # Installments with both deadlines
    installments_with_both_deadlines = get_event_elements(
        run.event_id, RegistrationInstallment, context=context
    ).filter(date_deadline__isnull=False, days_deadline__isnull=False)
    if installments_with_both_deadlines.exists():
        data["installments_both_deadlines"] = {
            "count": installments_with_both_deadlines.count(),
            "names": [str(i) for i in installments_with_both_deadlines],
        }

    # Tickets missing final installment
    tickets_missing_final_installment = get_event_elements(run.event_id, RegistrationTicket, context=context).exclude(
        installments__amount=0
    )
    if tickets_missing_final_installment.exists():
        data["tickets_missing_final_installment"] = {
            "count": tickets_missing_final_installment.count(),
            "names": [t.name for t in tickets_missing_final_installment],
        }

    _init_orga_actions_writing(data, run, context)

    # Registration quotas existence check
    data["has_registration_quotas"] = get_event_elements(run.event_id, RegistrationQuota, context=context).exists()

    # Registration installments existence check
    data["has_registration_installments"] = get_event_elements(
        run.event_id, RegistrationInstallment, context=context
    ).exists()

    # Open help questions (last 90 days, most recent per member, user-originated and not closed)
    base_queryset = HelpQuestion.objects.filter(
        association_id=get_run_association_id(run.id), run=run, created__gte=timezone.now() - timedelta(days=90)
    )
    latest_created_per_member = (
        base_queryset.values("member_id").annotate(latest_created=Max("created")).values("latest_created")
    )
    open_questions_count = base_queryset.filter(
        created__in=Subquery(latest_created_per_member), is_user=True, closed=False
    ).count()
    if open_questions_count > 0:
        data["open_help_questions"] = {"count": open_questions_count}

    data.update(_get_orga_otp_actions_data(run))

    return data


def _get_orga_otp_actions_data(run: Run) -> dict:
    """Return OTP-missing entries for event organizers of the given run."""
    result = {}

    if _is_demo_association(get_run_association_id(run.id)):
        return result

    organizer_role = EventRole.objects.filter(event_id=run.event_id, number=1).first()
    organizers = list(organizer_role.members.all()) if organizer_role else []
    missing_organizers = _members_without_otp(organizers)
    if missing_organizers:
        result["otp_missing_organizers"] = {"count": len(missing_organizers), "names": missing_organizers}

    return result


def _init_orga_actions_writing(data: dict, run: Run, context: dict) -> None:
    """Compute writing action counts for event organizer dashboard."""
    # Character existence check
    data["has_characters"] = get_event_elements(run.event_id, Character, context=context).exists()

    # Pending character approvals
    proposed_characters_count = (
        get_event_elements(run.event_id, Character, context=context).filter(status=CharacterStatus.PROPOSED).count()
    )
    if proposed_characters_count > 0:
        data["proposed_characters"] = {"count": proposed_characters_count}

    # Quest types existence check
    data["has_quest_types"] = get_event_elements(run.event_id, QuestType, context=context).exists()

    # Quest types without quests
    unused_quest_types = list(
        get_event_elements(run.event_id, QuestType, context=context)
        .annotate(quest_count=Count("quests"))
        .filter(quest_count=0)
    )
    if unused_quest_types:
        data["quest_types_without_quests"] = {
            "count": len(unused_quest_types),
            "names": [qt.name for qt in unused_quest_types],
        }

    # Quests without traits
    unused_quests = list(
        get_event_elements(run.event_id, Quest, context=context)
        .annotate(trait_count=Count("traits"))
        .filter(trait_count=0)
    )
    if unused_quests:
        data["quests_without_traits"] = {"count": len(unused_quests), "names": [q.name for q in unused_quests]}

    # Ability types existence check
    data["has_ability_types"] = get_event_elements(run.event_id, AbilityTypeExp, context=context).exists()

    # Ability types without abilities
    ability_types_without_abilities = list(
        get_event_elements(run.event_id, AbilityTypeExp, context=context)
        .annotate(ability_count=Count("abilities"))
        .filter(ability_count=0)
    )
    if ability_types_without_abilities:
        data["ability_types_without_abilities"] = {
            "count": len(ability_types_without_abilities),
            "names": [at.name for at in ability_types_without_abilities],
        }

    # Delivery EXP existence check
    data["has_delivery_px"] = get_event_elements(run.event_id, DeliveryExp, context=context).exists()


def _init_milestones_widget_cache(run: Run) -> dict:
    """Compute 5 most urgent non-completed milestones for widget cache."""
    today = timezone.localdate()
    milestones = (
        Milestone.objects.filter(event_id=run.event_id)
        .exclude(status=MilestoneStatus.COMPLETED)
        .select_related("assigned")
        .order_by("deadline")[:5]
    )
    result = []
    for m in milestones:
        days_remaining = (m.deadline - today).days if m.deadline else None
        result.append(
            {
                "name": m.name,
                "status": m.get_status_display(),
                "days_remaining": days_remaining,
                "assigned": str(m.assigned) if m.assigned else "",
            }
        )
    return {"milestones": result} if result else {}


# Widget list for run-level widgets
orga_widget_list = {
    "actions": _init_orga_actions_cache,
    "deadlines": _init_deadline_widget_cache,
    "user_character": _init_user_character_widget_cache,
    "progress": _init_progress_widget_cache,
    "casting": _init_casting_widget_cache,
    "accounting": _init_orga_accounting_widget_cache,
    "logs": _init_orga_log_widget_cache,
    "milestones": _init_milestones_widget_cache,
}

# Widget list for association-level widgets
exe_widget_list = {
    "actions": _init_exe_actions_cache,
    "accounting": _init_exe_accounting_widget_cache,
    "deadlines": _init_exe_deadline_widget_cache,
    "logs": _init_exe_log_widget_cache,
}


def get_widget_cache_key(entity_type: str, entity_id: int, widget_name: str) -> str:
    """Generate cache key for widget data."""
    return f"widget_cache_{entity_type}_{entity_id}_{widget_name}"


def get_widget_cache(
    entity: Run | int, entity_type: str, entity_id: int, widget_list: dict, widget_name: str = ""
) -> dict:
    """Get widget data from cache or compute if not cached.

    Args:
        entity: Object on which to recover widget (either Run, or
        entity_type: Type of entity ('run' or 'association')
        entity_id: ID of the entity
        widget_list: List of available widgets
        widget_name: Name of the widget to retrieve

    Returns:
        dict: Widget data

    Raises:
        Http404: If widget is not found
    """
    cached_data_function = widget_list.get(widget_name)
    if not cached_data_function:
        msg = f"widget {widget_name} not found in widget list"
        raise Http404(msg)

    cache_key = get_widget_cache_key(entity_type, entity_id, widget_name)
    cached_data = cache.get(cache_key)

    # If not in cache, update and get fresh data
    if cached_data is None:
        cached_data = cached_data_function(entity)
        # Cache the result with 1-day timeout
        cache.set(cache_key, cached_data, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)

    return cached_data


def get_orga_widget_cache(run: Run, widget_name: str) -> dict:
    """Get deadline widget data from cache or compute if not cached."""
    return get_widget_cache(run, "run", run.id, orga_widget_list, widget_name)


def get_exe_widget_cache(association_id: int, widget_name: str) -> dict:
    """Get deadline widget data from cache or compute if not cached."""
    if _is_ildb_token_expired(association_id):
        cache.delete(get_widget_cache_key("association", association_id, widget_name))
    return get_widget_cache(association_id, "association", association_id, exe_widget_list, widget_name)


def clear_widget_cache(run_id: int) -> None:
    """Clear cached widget data for a run."""
    for widget_name in orga_widget_list:
        cache_key = get_widget_cache_key("run", run_id, widget_name)
        cache.delete(cache_key)


def clear_widget_cache_association(association_id: int) -> None:
    """Clear cached widget data for an association."""
    for widget_name in exe_widget_list:
        cache_key = get_widget_cache_key("association", association_id, widget_name)
        cache.delete(cache_key)


def clear_widget_cache_for_runs(run_ids: list[int]) -> None:
    """Clear widget cache for multiple runs."""
    for run_id in run_ids:
        clear_widget_cache(run_id)


def clear_widget_cache_for_event(event_id: int) -> None:
    """Clear widget cache for all runs in an event."""
    clear_widget_cache_for_runs(get_event_run_ids(event_id))


def clear_widget_cache_for_association(association_id: int) -> None:
    """Clear widget cache for all runs in an association and association-level widgets."""
    # Clear run-level widgets
    event_ids = Event.objects.filter(association_id=association_id).values_list("id", flat=True)
    run_ids = Run.objects.filter(event_id__in=event_ids).values_list("id", flat=True)
    clear_widget_cache_for_runs(list(run_ids))

    # Clear association-level widgets
    clear_widget_cache_association(association_id)


def on_association_pre_save_timezone_reset_widgets(instance: Association) -> None:
    """Clear widget caches of the association runs after commit when its timezone changes."""
    if not instance.pk:
        return
    previous_timezone = Association.objects.filter(pk=instance.pk).values_list("timezone", flat=True).first()
    if previous_timezone is not None and previous_timezone != instance.timezone:
        association_id = instance.pk
        transaction.on_commit(lambda: clear_widget_cache_for_association(association_id))


def reset_widgets(instance: Any) -> None:
    """Reset widget cache data for related elements."""
    run_id = getattr(instance, "run_id", None)
    if run_id:
        clear_widget_cache(run_id)
        clear_widget_cache_association(get_run_association_id(run_id))

    event_id = getattr(instance, "event_id", None)
    if event_id:
        clear_widget_cache_for_event(event_id)
        clear_widget_cache_association(get_event_association_id(event_id))

    association_id = getattr(instance, "association_id", None)
    if association_id:
        clear_widget_cache_association(association_id)
