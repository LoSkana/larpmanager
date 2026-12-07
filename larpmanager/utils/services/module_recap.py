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
"""Recap page of the sidebar modules that group unrelated pages, with one card for each page."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from django.http import Http404
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from larpmanager.models.access import AssociationPermission, EventPermission
from larpmanager.models.member import VolunteerRegistry
from larpmanager.models.miscellanea import (
    Log,
    Milestone,
    MilestoneStatus,
    Problem,
    ProblemSeverity,
    ProblemStatus,
    UrlShortner,
    Util,
    WorkshopModule,
    WorkshopOption,
    WorkshopQuestion,
)
from larpmanager.models.writing import SpeedLarp
from larpmanager.utils.services.bulk import RECOVERABLE_MODELS, recoverable_scope

if TYPE_CHECKING:
    from collections.abc import Callable

RECENT_LOG_DAYS = 7


def _log_status(logs: object) -> str:
    """Describe the recent activity of a log queryset."""
    last = logs.order_by("-created").values_list("created", flat=True).first()
    if not last:
        return _("No changes recorded")
    recent = logs.filter(created__gte=timezone.now() - timedelta(days=RECENT_LOG_DAYS)).count()
    return _("%(count)s changes in the last %(days)s days, last on %(date)s") % {
        "count": recent,
        "days": RECENT_LOG_DAYS,
        "date": date_format(timezone.localtime(last), "SHORT_DATE_FORMAT"),
    }


def _orga_log_status(context: dict) -> str:
    """Activity of the event log."""
    return _log_status(Log.objects.filter(run=context["run"]))


def _exe_log_status(context: dict) -> str:
    """Activity of the organization log."""
    return _log_status(Log.objects.filter(association_id=context["association_id"]))


def _speedlarps_status(context: dict) -> str:
    """Number of speed larp scenes."""
    return _("Scenes: %(count)s") % {"count": SpeedLarp.objects.filter(event_id=context["event"].id).count()}


def _milestones_status(context: dict) -> str:
    """Open and overdue milestones, with the next deadline."""
    milestones = Milestone.objects.filter(event_id=context["event"].id).exclude(status=MilestoneStatus.COMPLETED)
    today = timezone.localdate()
    status = _("Open: %(open)s, overdue: %(overdue)s") % {
        "open": milestones.count(),
        "overdue": milestones.filter(deadline__lt=today).count(),
    }
    next_deadline = (
        milestones.filter(deadline__gte=today).order_by("deadline").values_list("deadline", flat=True).first()
    )
    if next_deadline:
        status += " - " + _("next deadline %(date)s") % {"date": date_format(next_deadline, "SHORT_DATE_FORMAT")}
    return status


def _utils_status(context: dict) -> str:
    """Number of uploaded files."""
    return _("Files: %(count)s") % {"count": Util.objects.filter(event_id=context["event"].id).count()}


def _problems_status(context: dict) -> str:
    """Unresolved problems, and how many are urgent."""
    problems = Problem.objects.filter(event_id=context["event"].id).exclude(status=ProblemStatus.CLOSED)
    return _("Open: %(open)s, urgent: %(urgent)s") % {
        "open": problems.count(),
        "urgent": problems.filter(severity=ProblemSeverity.RED).count(),
    }


def _workshops_status(context: dict) -> str:
    """Number of workshop modules."""
    return _("Modules: %(count)s") % {"count": WorkshopModule.objects.filter(event_id=context["event"].id).count()}


def _workshop_questions_status(context: dict) -> str:
    """Number of workshop questions."""
    return _("Questions: %(count)s") % {"count": WorkshopQuestion.objects.filter(event_id=context["event"].id).count()}


def _workshop_options_status(context: dict) -> str:
    """Number of workshop answers."""
    return _("Answers: %(count)s") % {"count": WorkshopOption.objects.filter(event_id=context["event"].id).count()}


def _trash_status(context: dict) -> str:
    """Number of deleted objects that can be restored."""
    association_id = context["association_id"]
    total = sum(
        model_class.all_objects.filter(deleted__isnull=False, **recoverable_scope(model_class, association_id)).count()
        for model_class in RECOVERABLE_MODELS.values()
    )
    return _("Restorable elements: %(count)s") % {"count": total}


def _urlshortner_status(context: dict) -> str:
    """Number of short links."""
    return _("Short links: %(count)s") % {
        "count": UrlShortner.objects.filter(association_id=context["association_id"]).count()
    }


def _volunteers_status(context: dict) -> str:
    """Number of volunteers currently active."""
    today = timezone.localdate()
    active = (
        VolunteerRegistry.objects.filter(association_id=context["association_id"])
        .exclude(start__gt=today)
        .exclude(end__lt=today)
        .count()
    )
    return _("Active volunteers: %(count)s") % {"count": active}


RECAP_STATUS: dict[str, Callable[[dict], str]] = {
    "orga_log": _orga_log_status,
    "orga_speedlarps": _speedlarps_status,
    "orga_milestones": _milestones_status,
    "orga_utils": _utils_status,
    "orga_problems": _problems_status,
    "orga_workshops": _workshops_status,
    "orga_workshop_modules": _workshops_status,
    "orga_workshop_questions": _workshop_questions_status,
    "orga_workshop_options": _workshop_options_status,
    "exe_log": _exe_log_status,
    "exe_trash": _trash_status,
    "exe_urlshortner": _urlshortner_status,
    "exe_volunteer_registry": _volunteers_status,
}


def set_module_recap(context: dict, scope: str, module_slug: str) -> None:
    """Put in context the recap of a sidebar recap module, or raise 404 if it has no visible page.

    Each card has the page, its feature description (only on the first page of each feature, unless the
    feature is a placeholder), the feature tutorial and a status line computed from the page data.
    """
    module = next(
        (module for module in context.get(f"{scope}_modules", []) if module["slug"] == module_slug and module["recap"]),
        None,
    )
    if not module:
        raise Http404

    permission_model = EventPermission if scope == "event" else AssociationPermission
    features = {
        permission.slug: permission.feature
        for permission in permission_model.objects.filter(
            slug__in=[child["slug"] for child in module["children"]]
        ).select_related("feature")
    }

    cards = []
    described_features = set()
    for permission in module["children"]:
        feature = features.get(permission["slug"])
        feature_descr = ""
        if feature and not feature.placeholder and feature.slug not in described_features:
            described_features.add(feature.slug)
            feature_descr = feature.descr
        status_function = RECAP_STATUS.get(permission["slug"])
        cards.append(
            {
                "permission": permission,
                "feature_descr": feature_descr,
                "tutorial": feature.tutorial if feature else "",
                "status": status_function(context) if status_function else "",
            }
        )

    context["recap_module"] = module
    context["recap_cards"] = cards
    context["sidebar_active_module"] = module_slug
    module["open"] = True
