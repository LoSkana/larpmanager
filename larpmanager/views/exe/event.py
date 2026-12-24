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

from typing import TYPE_CHECKING

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse

from larpmanager.cache.config import get_association_config, save_single_config
from larpmanager.cache.feature import get_event_features
from larpmanager.cache.links import reset_event_links
from larpmanager.forms.event import (
    ExeTemplateRolesForm,
    OrgaConfigForm,
)
from larpmanager.models.access import EventRole
from larpmanager.models.association import Association
from larpmanager.models.event import (
    Event,
    RegistrationStatus,
    Run,
)
from larpmanager.utils.auth.permission import is_association_admin
from larpmanager.utils.core.checks import check_association_context
from larpmanager.utils.core.common import get_coming_runs, get_event_template, get_object_uuid
from larpmanager.utils.core.exceptions import UserPermissionError
from larpmanager.utils.edit.backend import backend_get
from larpmanager.utils.edit.exe import ExeAction, exe_delete, exe_edit, exe_form, exe_new
from larpmanager.utils.larpmanager.tasks import delete_run_task, is_last_run
from larpmanager.utils.registrations.phase import get_registration_phase, get_registration_phase_label
from larpmanager.utils.users.deadlines import check_run_deadlines
from larpmanager.views.manage import _get_registration_counts
from larpmanager.views.orga.event import full_event_edit
from larpmanager.views.orga.registration import get_pre_registration


@login_required
def exe_events(request: HttpRequest) -> HttpResponse:
    """Display events for the current association with registration status and counts."""
    # Check permissions and get association context
    context = check_association_context(request, "exe_events")

    # Get all runs for the association, ordered by end date
    context["list"] = (
        Run.objects.filter(event__association_id=context["association_id"]).select_related("event").order_by("end")
    )

    # Add registration status and counts to each run
    for run in context["list"]:
        run.registration_status = get_registration_phase_label(*get_registration_phase(run))
        run.registration_counts = _get_registration_counts(run)

    context["can_delete"] = is_association_admin(context)

    return render(request, "larpmanager/exe/events.html", context)


@login_required
def exe_events_new(request: HttpRequest) -> HttpResponse:
    """Create a new event."""
    # Check user has executive events permission for the association
    context = check_association_context(request, "exe_events")

    # Prepare for creation
    context["exe"] = True
    context["creation"] = True

    # First event of the association: hide status fields, default to visible with open registrations
    context["first_event"] = not Event.objects.filter(association_id=context["association_id"]).exists()

    # Define callback for post-creation operations
    def on_created(created_event: Event) -> None:
        """Post-creation callback for setting up organizer role and sticky message."""
        # Automatically add requesting user as event organizer
        (er, _created) = EventRole.objects.get_or_create(event=created_event, number=1)
        if not er.name:
            er.name = "Organizer"
        er.members.add(context["member"])
        er.save()

        # Refresh cached event links for user navigation, once the event is visible to other requests
        transaction.on_commit(lambda: reset_event_links(context["member"].id, context["association_id"]))

        # Set intro_driver to "first_event" if this is the first event for the association
        # (reuses the pre-creation check from context)
        if context["first_event"]:
            association = Association.objects.get(pk=context["association_id"])
            save_single_config(association, "intro_driver", "first_event")

    # Use unified full_event_edit
    context["add_another"] = False
    return full_event_edit(
        context,
        request,
        None,
        None,
        is_executive=True,
        on_created_callback=on_created,
    )


@login_required
def exe_events_edit(request: HttpRequest, event_uuid: str) -> HttpResponse:
    """Edit an event."""
    # Check user has executive events permission for the association
    context = check_association_context(request, "exe_events")

    # Retrieve the run object for editing
    backend_get(context, Run, event_uuid, "event")

    # Use unified full_event_edit
    context["add_another"] = False
    context["exe"] = True
    return full_event_edit(
        context,
        request,
        context["el"].event,
        context["el"],
        is_executive=True,
    )


@login_required
def exe_runs_new(request: HttpRequest) -> HttpResponse:
    """Create a new organization-wide run with event field."""
    return exe_new(request, ExeAction.EVENTS)


@login_required
def exe_runs_edit(request: HttpRequest, run_uuid: str) -> HttpResponse:
    """Edit organization-wide run with event field."""
    return exe_edit(request, ExeAction.EVENTS, run_uuid)


@login_required
def exe_templates(request: HttpRequest) -> HttpResponse:
    """View for managing event templates in the organization.

    Displays a list of template events with their associated roles,
    creating default organizer role if none exist.
    """
    # Check user permissions for template management
    context = check_association_context(request, "exe_templates")

    # Get all template events for the organization, ordered by last update
    context["list"] = Event.objects.filter(association_id=context["association_id"], template=True).order_by("-updated")

    # Ensure each template has at least one role (organizer by default)
    for el in context["list"]:
        el.roles = EventRole.objects.filter(event=el).order_by("number")
        if not el.roles:
            el.roles = [EventRole.objects.create(event=el, number=1, name="Organizer")]

    return render(request, "larpmanager/exe/templates.html", context)


@login_required
def exe_templates_new(request: HttpRequest) -> HttpResponse:
    """Create a new executive template."""
    return exe_new(request, ExeAction.TEMPLATES)


@login_required
def exe_templates_edit(request: HttpRequest, template_uuid: str) -> HttpResponse:
    """Edit an existing executive template."""
    return exe_edit(request, ExeAction.TEMPLATES, template_uuid)


@login_required
def exe_templates_delete(request: HttpRequest, template_uuid: str) -> HttpResponse:
    """Delete template."""
    return exe_delete(request, ExeAction.TEMPLATES, template_uuid)


@login_required
def exe_templates_config(request: HttpRequest, template_uuid: str) -> HttpResponse:
    """Configure templates for organization events."""
    # Check user permissions and get event template
    add_ctx = check_association_context(request, "exe_templates")
    get_event_template(add_ctx, template_uuid)

    # Update context with event features and configuration
    add_ctx["features"].update(get_event_features(add_ctx["event"].id))
    add_ctx["add_another"] = False

    return exe_form(request, add_ctx, "exe_templates", {}, OrgaConfigForm, template_uuid)


@login_required
def exe_templates_roles_new(request: HttpRequest, template_uuid: str) -> HttpResponse:
    """Edit or create template roles for an event."""
    add_ctx = check_association_context(request, "exe_templates")
    get_event_template(add_ctx, template_uuid)
    return exe_form(request, add_ctx, "exe_templates", {}, ExeTemplateRolesForm)


@login_required
def exe_templates_roles_edit(request: HttpRequest, template_uuid: str, role_uuid: str | None) -> HttpResponse:
    """Edit or create template roles for an event."""
    add_ctx = check_association_context(request, "exe_templates")
    get_event_template(add_ctx, template_uuid)
    # The role must belong to the template
    get_object_uuid(EventRole, role_uuid, event=add_ctx["event"])
    return exe_form(request, add_ctx, "exe_templates", {}, ExeTemplateRolesForm, role_uuid)


@login_required
def exe_pre_registrations(request: HttpRequest) -> HttpResponse:
    """Display pre-registration statistics for all association events.

    This function retrieves and displays pre-registration data for all events
    belonging to the current association. It shows either preference-based
    counts or total registration counts depending on configuration.

    Args:
        request: Django HTTP request object containing user and association data

    Returns:
        HttpResponse: Rendered HTML page showing pre-registration statistics
            with counts organized by preference level or total counts

    """
    # Check user permissions and initialize context
    context = check_association_context(request, "exe_pre_registrations")
    context["list"] = []
    context["pr"] = []
    context["seen"] = []

    # Get preference configuration for the association
    context["preferences"] = get_association_config(context["association_id"], "pre_reg_preferences", context=context)

    # Track which events we've already processed
    seen_events = set()

    # Iterate through all runs with pre-registration status for this association
    for run in Run.objects.filter(
        event__association_id=context["association_id"],
        event__template=False,
        registration_status=RegistrationStatus.PRE,
    ).select_related("event"):
        # Skip if we've already processed this event
        if run.event_id in seen_events:
            continue
        seen_events.add(run.event_id)

        event = run.event

        # Get pre-registration data for current event
        pr = get_pre_registration(event)

        if context["preferences"]:
            # Process preference-based registration counts (1-5 scale)
            event.count = {}
            for idx in range(1, 6):
                event.count[idx] = 0
                # Set actual count if preference level exists in data
                if idx in pr:
                    event.count[idx] = pr[idx]
        else:
            # Use simple total count for non-preference based systems
            event.total = len(pr["list"])

        # Add processed event to results list
        context["list"].append(event)

    return render(request, "larpmanager/exe/pre_registrations.html", context)


@login_required
def exe_deadlines(request: HttpRequest) -> HttpResponse:
    """Display upcoming run deadlines for the association."""
    # Check user has permission to view deadlines
    context = check_association_context(request, "exe_deadlines")

    # Get upcoming runs and check their deadlines
    runs = get_coming_runs(context["association_id"], include_hidden=True)
    context["list"] = check_run_deadlines(runs)

    return render(request, "larpmanager/exe/deadlines.html", context)


@login_required
def exe_events_delete(request: HttpRequest, run_uuid: str) -> HttpResponse:
    """Delete a run (or its event, if it is the only run) after name confirmation.

    Restricted to members with the main association role (number 1). On GET shows a
    warning page asking to type the full run name; on POST checks the name and deletes.
    """
    context = check_association_context(request, "exe_events")
    if not is_association_admin(context):
        raise UserPermissionError

    backend_get(context, Run, run_uuid, "event")
    run = context["el"]

    is_frame = request.GET.get("frame") == "1" or request.POST.get("frame") == "1"
    context["frame"] = is_frame
    context["delete_event"] = is_last_run(run)

    if request.method == "POST":
        if (request.POST.get("delete_event") == "1") != context["delete_event"]:
            context["error_message"] = _("The event sessions have changed, please review and confirm again")
        elif request.POST.get("confirm_name", "").strip() == run.search.strip():
            delete_run_task(str(run.uuid), whole_event=context["delete_event"])
            messages.success(request, _("Deletion started, it may take a few minutes to complete"))
            if is_frame:
                return render(request, "elements/dashboard/form_success.html", context)
            return redirect("exe_events")
        else:
            context["error_message"] = _("The name entered does not match")

    return render(request, "larpmanager/exe/events_delete.html", context)
