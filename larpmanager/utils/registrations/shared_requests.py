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
"""Rules deciding when an event takes the signup requests of other events."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from larpmanager.cache.config import get_event_config
from larpmanager.cache.registration_counts import clear_registration_counts_cache
from larpmanager.cache.widget import reset_widgets
from larpmanager.models.event import DevelopStatus, Event, EventConfig, Run
from larpmanager.models.registration import Registration
from larpmanager.utils.registrations.characters import registration_find

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db.models import QuerySet

    from larpmanager.models.member import Member


def get_live_runs(event_id: int) -> QuerySet[Run]:
    """Return the runs of an event that are neither concluded, cancelled nor ended, in chronological order."""
    return _get_live_runs_of_events([event_id])


def _get_live_runs_of_events(event_ids: Iterable[int]) -> QuerySet[Run]:
    """Return the runs of the events that are neither concluded, cancelled nor ended, in chronological order.

    A run without an end date has not ended.
    """
    return (
        Run.objects.filter(event_id__in=event_ids)
        .exclude(development__in=[DevelopStatus.DONE, DevelopStatus.CANC])
        .filter(Q(end__isnull=True) | Q(end__gte=timezone.localdate()))
        .select_related("event")
        .order_by(F("start").asc(nulls_last=True), "number", "event_id")
    )


def get_linked_event(event: Event, *, context: dict | None = None) -> Event | None:
    """Return the event this one points to for its signup requests, ignoring where that event points in turn."""
    owner_uuid = get_event_config(event.id, "signup_requests_owner", context=context)
    if not owner_uuid:
        return None

    owner = Event.objects.filter(uuid=owner_uuid).first()
    if owner and _can_point_to(event, owner, context=context):
        return owner
    return None


def _can_point_to(event: Event, owner: Event, *, context: dict | None = None) -> bool:
    """Check if the events are different, of the same organization, the owner not a template, both with approval."""
    return (
        event.id != owner.id
        and not owner.template
        and event.association_id == owner.association_id
        and all(
            get_event_config(event_id, "registration_approval_process", context=context)
            for event_id in (event.id, owner.id)
        )
    )


def _can_own_requests(event: Event, *, context: dict | None = None) -> bool:
    """Check if the event can take the requests of others: it has a live run, and does not point elsewhere."""
    return get_linked_event(event, context=context) is None and get_live_runs(event.id).exists()


def get_requests_owner(event: Event, *, context: dict | None = None) -> Event | None:
    """Return the event that takes the signup requests of this one, if it has an active link."""
    owner = get_linked_event(event, context=context)
    if owner and _can_own_requests(owner, context=context):
        return owner
    return None


def get_requests_owner_run(event: Event, *, context: dict | None = None) -> Run | None:
    """Return the run where the players of this event send their signup requests, if another event takes them.

    It is the first live run of that event that is not hidden, or its first live run if all of them are.
    """
    owner = get_requests_owner(event, context=context)
    if not owner:
        return None
    live_runs = get_live_runs(owner.id)
    return live_runs.exclude(development=DevelopStatus.START).first() or live_runs.first()


def get_owner_candidates(event: Event, *, context: dict | None = None) -> list[Event]:
    """Return the events this one can choose to point to, ordered by name.

    They have a live run and do not point elsewhere; the event already pointed to is always included.
    """
    linked_event = get_linked_event(event, context=context)
    linked_id = linked_event.id if linked_event else None

    other_events = Event.objects.filter(association_id=event.association_id).exclude(pk=event.pk)
    live_event_ids = _get_live_runs_of_events(other_events.values("pk")).values("event_id")
    candidates = other_events.filter(Q(pk__in=live_event_ids) | Q(pk=linked_id), template=False).order_by("name", "pk")

    # Only the events with the setting can point elsewhere
    owner_uuid_by_event = dict(
        EventConfig.objects.filter(event__association_id=event.association_id, name="signup_requests_owner")
        .exclude(value="")
        .values_list("event_id", "value")
    )
    owners_by_uuid = {owner.uuid: owner for owner in Event.objects.filter(uuid__in=owner_uuid_by_event.values())}

    def points_elsewhere(candidate: Event) -> bool:
        owner = owners_by_uuid.get(owner_uuid_by_event.get(candidate.id))
        return owner is not None and _can_point_to(candidate, owner, context=context)

    return [candidate for candidate in candidates if candidate.id == linked_id or not points_elsewhere(candidate)]


def get_copied_config_ids(event_id: int) -> list[int]:
    """Return the configs of the event to copy to another one.

    Left out are the event its signup requests go to, and its Mattermost team and ticket channels:
    participants of the copy must not join the team of the source event.
    """
    return list(
        EventConfig.objects.filter(event_id=event_id)
        .exclude(name="signup_requests_owner")
        .exclude(name__startswith="mattermost_")
        .values_list("pk", flat=True)
    )


def get_requests_owner_error(
    event: Event, owner_uuid: str, previous_uuid: str | None, *, context: dict | None = None
) -> str | None:
    """Return why the event cannot send its signup requests to the chosen owner, None if it can.

    An event handling the signup requests of others cannot send its own elsewhere. A newly chosen owner must be another
    non template event of the same organization with the approval process enabled; the saved one is kept as it is,
    since the organizers of this event may not be able to change the other.
    """
    if not owner_uuid:
        return None

    pointing_names = get_pointing_event_names(event, context=context)
    if pointing_names:
        return _("This event handles the signup requests of %(events)s, so it cannot send its own to another event") % {
            "events": pointing_names
        }

    if owner_uuid == previous_uuid:
        return None

    owner = Event.objects.filter(uuid=owner_uuid, association_id=event.association_id, template=False).first()
    if not owner or owner.id == event.id:
        return _("Select a valid event")

    if not get_event_config(owner.id, "registration_approval_process", context=context):
        return _("Enable the approval process in %(event)s first") % {"event": owner.name}

    return None


def get_pointing_events(owner: Event, *, context: dict | None = None) -> list[Event]:
    """Return the events with an active link to the owner."""
    candidates = Event.objects.filter(
        association_id=owner.association_id,
        configs__name="signup_requests_owner",
        configs__value=owner.uuid,
        configs__deleted__isnull=True,
    ).order_by("pk")
    pointing_events = [event for event in candidates if _can_point_to(event, owner, context=context)]

    if pointing_events and _can_own_requests(owner, context=context):
        return pointing_events
    return []


def get_pointing_event_names(owner: Event, *, context: dict | None = None) -> str:
    """Return the names of the events with an active link to the owner, comma separated."""
    return ", ".join(event.name for event in get_pointing_events(owner, context=context))


def _get_group_runs(owner: Event, pointing_events: list[Event]) -> QuerySet[Run]:
    """Return the live runs of the owner and of the events pointing to it, in chronological order."""
    return _get_live_runs_of_events([owner.id, *(event.id for event in pointing_events)])


def get_assignable_runs(run: Run, *, context: dict | None = None) -> list[Run]:
    """Return the runs where a request for this run can be approved: its own first, then the other live runs.

    None if no event points to its event, or if there is no other live run.
    """
    pointing_events = get_pointing_events(run.event, context=context)
    if not pointing_events:
        return []
    other_runs = list(_get_group_runs(run.event, pointing_events).exclude(id=run.id))
    return [run, *other_runs] if other_runs else []


def get_request_run_names(run: Run, *, context: dict | None = None) -> str:
    """Return the names of the runs where a request for this run can be approved, as shown to players.

    The other runs that are hidden are left out; empty if only its own is left.
    """
    other_names = [
        str(other_run)
        for other_run in get_assignable_runs(run, context=context)[1:]
        if other_run.development != DevelopStatus.START
    ]
    return ", ".join([str(run), *other_names]) if other_names else ""


def find_group_registration(run: Run, member: Member, *, context: dict | None = None) -> Registration | None:
    """Find the active registration of a member in the other live runs of the linked events.

    Pending requests come first, then the earliest run.
    """
    owner = get_requests_owner(run.event, context=context) or run.event
    pointing_events = get_pointing_events(owner, context=context)
    if not pointing_events:
        return None

    group_runs = _get_group_runs(owner, pointing_events).exclude(id=run.id)
    return (
        Registration.objects.filter(
            run__in=group_runs,
            member=member,
            redeem_code__isnull=True,
            cancellation_date__isnull=True,
        )
        .select_related("run__event")
        .order_by("-pending", F("run__start").asc(nulls_last=True), "run__number", "run__event_id")
        .first()
    )


def get_covered_runs(pending_requests: list[Registration], *, context: dict | None = None) -> set[int]:
    """Return the ids of the runs covered by the pending signup requests of a member.

    A request covers the other live runs of the linked events, hidden ones left out.
    """
    request_run_ids = {signup_request.run_id for signup_request in pending_requests}
    covered_runs: set[int] = set()
    for signup_request in pending_requests:
        # Without the approval process the event has no active links
        if not get_event_config(signup_request.run.event_id, "registration_approval_process", context=context):
            continue

        request_event = signup_request.run.event
        owner = get_requests_owner(request_event, context=context) or request_event
        pointing_events = get_pointing_events(owner, context=context)
        if not pointing_events:
            continue

        group_runs = list(_get_group_runs(owner, pointing_events))
        # A request in a run no longer live covers nothing
        if signup_request.run_id not in {run.id for run in group_runs}:
            continue
        covered_runs.update(run.id for run in group_runs if run.development != DevelopStatus.START)

    return covered_runs - request_run_ids


def get_linked_covered_runs(event: Event, member: Member | None, *, context: dict | None = None) -> set[int]:
    """Return the ids of the runs covered by the pending signup requests of the member, for an event pointing to another.

    The events without the approval process, or that do not point to another, need no query.
    """
    if not member:
        return set()
    if not get_event_config(event.id, "registration_approval_process", context=context):
        return set()
    if not get_event_config(event.id, "signup_requests_owner", context=context):
        return set()

    pending_requests = Registration.objects.filter(
        run__event__association_id=event.association_id,
        member=member,
        pending=True,
        redeem_code__isnull=True,
        cancellation_date__isnull=True,
    ).select_related("run__event")
    return get_covered_runs(list(pending_requests), context=context)


def assign_request(registration_id: int, runs: list[Run]) -> bool:
    """Approve a pending signup request into the runs.

    The request becomes the registration of its own run or, if that is not one of the runs, it is removed without
    notifying anyone. Return False, without any change, if the request is not pending.
    """
    with transaction.atomic():
        signup_request = (
            Registration.objects.select_for_update()
            .filter(pk=registration_id, pending=True, cancellation_date__isnull=True)
            .first()
        )
        if not signup_request:
            return False

        other_runs = [run for run in runs if run.id != signup_request.run_id]
        changed_registrations = [_assign_to_run(signup_request, run) for run in other_runs]

        if signup_request.run_id in {run.id for run in runs}:
            signup_request.pending = False
            signup_request.save()
        else:
            signup_request.skip_deletion_email = True
            signup_request.delete()

        for registration in (signup_request, *changed_registrations):
            if registration:
                transaction.on_commit(partial(reset_widgets, registration))
                transaction.on_commit(partial(clear_registration_counts_cache, registration.run_id))

    return True


def _assign_to_run(signup_request: Registration, run: Run) -> Registration | None:
    """Give the member of the request an approved registration in another run, unless there is one already.

    Return the registration created or approved. A new one has the date of the request.
    """
    member = signup_request.member
    registration = registration_find(run, member)
    if not registration:
        try:
            with transaction.atomic():
                return Registration.objects.create(
                    run=run, member=member, created=signup_request.created, pending=False
                )
        except IntegrityError:
            # Go on only if an active registration was created in the meantime
            registration = registration_find(run, member)
            if not registration:
                raise

    if not registration.pending:
        return None
    registration.pending = False
    registration.save()
    return registration
