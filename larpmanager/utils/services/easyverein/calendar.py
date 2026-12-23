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

"""Sessions published as events in the EasyVerein department calendar.

Visible and concluded sessions with dates are created or updated in the
configured calendar; cancelled sessions are marked as cancelled (then final in
EasyVerein: a session active again gets a new event); hidden or
deleted sessions are removed, and all of them once no calendar is set.
"""

from __future__ import annotations

import logging
from functools import partial

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.html import format_html

from larpmanager.cache.basic import get_event_basic_cache
from larpmanager.cache.config import get_association_config, save_single_config_by_id
from larpmanager.models.event import DevelopStatus, Event, Run, RunConfig
from larpmanager.models.miscellanea import EasyvereinLink
from larpmanager.templatetags.show_tags import _sanitize_html
from larpmanager.utils.core.headers import get_association_url
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.services.easyverein.client import EasyvereinClient, EasyvereinError, is_easyverein_active

logger = logging.getLogger(__name__)

LINK_RUN = "run"
CALENDAR_CACHE_SECONDS = 24 * 60 * 60
# Syncs of the same session do not overlap: a later one is tried again after this delay
SYNC_LOCK_SECONDS = 10 * 60
SYNC_RETRY_SECONDS = 30
# Config set on the sessions whose last sync failed
FAILED_CONFIG = "easyverein_calendar_failed"
# Configs of an organization that change the events already published
CALENDAR_CONFIGS = ("easyverein_calendar_id", "easyverein_calendar_public")
PUBLISHED_STATUSES = (DevelopStatus.SHOW, DevelopStatus.DONE, DevelopStatus.CANC)


def is_easyverein_calendar(association_id: int) -> bool:
    """Return whether the sessions of the organization are published in an EasyVerein calendar."""
    return is_easyverein_active(association_id) and bool(
        get_association_config(association_id, "easyverein_calendar_id")
    )


def get_calendar_id(client: EasyvereinClient, calendar: str) -> int:
    """Return the id of an EasyVerein calendar given its id, name or short name (cached for a day)."""
    calendar = str(calendar).strip()
    if calendar.isdigit():
        return int(calendar)
    cache_key = f"easyverein_calendar_{client.association_id}_{calendar.lower()}"
    calendar_id = cache.get(cache_key)
    if calendar_id:
        return calendar_id
    for data in client.get_all("calendar", {"query": "{id,name,short}"}):
        if calendar.lower() in (str(data.get("name") or "").lower(), str(data.get("short") or "").lower()):
            calendar_id = int(data["id"])
            cache.set(cache_key, calendar_id, CALENDAR_CACHE_SECONDS)
            return calendar_id
    msg = f"EasyVerein calendar {calendar} not found"
    raise EasyvereinError(msg)


def _calendar_description(run: Run, association_id: int) -> str:
    """Return the HTML description of the calendar event: the event description, then the URL of the event page."""
    event_url = get_association_url(reverse("event", kwargs={"event_slug": run.get_slug()}).lstrip("/"), association_id)
    # EasyVerein mangles HTML attributes (it turns the quotes of href="..." into typographic ones), so the
    # link is the bare URL in its own paragraph rather than an <a> tag.
    link = format_html("<p>{}</p>", event_url)
    description = (_sanitize_html(run.event.description or "") or "").strip()
    return f"{description}{link}"


def _calendar_payload(run: Run, association_id: int, calendar_id: int) -> dict:
    """Build the EasyVerein calendar event of a session."""
    end = run.end or run.start
    return {
        "name": str(run)[:500],
        "description": _calendar_description(run, association_id),
        "start": f"{run.start.isoformat()}T00:00:00",
        "end": f"{end.isoformat()}T23:59:59",
        "allDay": True,
        "calendar": calendar_id,
        "isPublic": bool(get_association_config(association_id, "easyverein_calendar_public")),
        "canceled": run.development == DevelopStatus.CANC,
    }


@background_auto(queue="easyverein", skip_duplicates=True, requeue_running=True)
def sync_run_calendar(run_id: int) -> None:
    """Create, update or remove the EasyVerein calendar event of a session."""
    lock = f"easyverein_calendar_lock_{run_id}"
    if not cache.add(lock, 1, SYNC_LOCK_SECONDS):
        sync_run_calendar(run_id, schedule=SYNC_RETRY_SECONDS)
        return
    try:
        _sync_run_calendar(run_id)
    finally:
        cache.delete(lock)


def _delete_calendar_event(client: EasyvereinClient, link: EasyvereinLink) -> None:
    """Delete a calendar event and its link; an event already deleted in EasyVerein counts as done."""
    try:
        client.delete(f"event/{link.easyverein_id}")
    except EasyvereinError as err:
        if not err.is_not_found:
            raise
    link.delete()


def _get_calendar_event(client: EasyvereinClient, link: EasyvereinLink) -> dict | None:
    """Return a calendar event, None if it was deleted in EasyVerein."""
    try:
        return client.get(f"event/{link.easyverein_id}", {"query": "{id,canceled}"}) or {}
    except EasyvereinError as err:
        if err.is_not_found:
            return None
        raise


def _publish_calendar_event(client: EasyvereinClient, link: EasyvereinLink | None, run: Run, payload: dict) -> None:
    """Create the calendar event of a session, or update the linked one."""
    remote = _get_calendar_event(client, link) if link else None
    if link and remote is None:
        # Deleted in EasyVerein: publish the session again
        link.delete()
        link = None
    if not link:
        created = client.post("event", payload)
        EasyvereinLink.objects.create(
            association_id=client.association_id, kind=LINK_RUN, object_id=run.id, easyverein_id=str(created["id"])
        )
    elif not remote.get("canceled"):
        # EasyVerein refuses "canceled": false on an existing event, even one never cancelled
        if not payload["canceled"]:
            del payload["canceled"]
        client.patch(f"event/{link.easyverein_id}", payload)
    elif not payload["canceled"]:
        # A cancelled EasyVerein event cannot be changed anymore: a session active again gets a new one
        link.easyverein_id = str(client.post("event", payload)["id"])
        link.save()


def _is_published(run: Run) -> bool:
    """Return whether a session belongs in the calendar."""
    return bool(not run.deleted and not run.event.deleted and run.start and run.development in PUBLISHED_STATUSES)


def _track_failure(run_id: int, *, failed: bool) -> None:
    """Remember whether the last sync of a session failed, so that the daily job runs it again."""
    if failed:
        save_single_config_by_id(Run, run_id, FAILED_CONFIG, "True")
    else:
        RunConfig.objects.filter(run_id=run_id, name=FAILED_CONFIG).delete()


def _sync_run_calendar(run_id: int) -> None:
    """Bring the EasyVerein calendar event of a session in line with it."""
    run = Run.all_objects.select_related("event").filter(pk=run_id).first()
    if not run:
        return
    association_id = run.event.association_id
    if not is_easyverein_active(association_id):
        return

    link = EasyvereinLink.objects.filter(association_id=association_id, kind=LINK_RUN, object_id=run.id).first()

    try:
        client = EasyvereinClient(association_id)
        if _is_published(run) and is_easyverein_calendar(association_id):
            calendar_id = get_calendar_id(client, get_association_config(association_id, "easyverein_calendar_id"))
            payload = _calendar_payload(run, association_id, calendar_id)
            _publish_calendar_event(client, link, run, payload)
        elif link:
            _delete_calendar_event(client, link)
    except EasyvereinError:
        logger.exception("EasyVerein calendar sync failed for session %s", run_id)
        _track_failure(run_id, failed=True)
    else:
        _track_failure(run_id, failed=False)


def queue_run_calendar(run: Run) -> None:
    """Schedule the EasyVerein calendar sync of a session once the transaction is committed."""
    association_id = get_event_basic_cache(run.event_id)["association_id"]
    if not is_easyverein_calendar(association_id):
        return
    run_id = run.id
    transaction.on_commit(lambda: sync_run_calendar(run_id))


def queue_event_calendar(event: Event) -> None:
    """Schedule the EasyVerein calendar sync of all the sessions of an event."""
    if not is_easyverein_calendar(event.association_id):
        return
    run_ids = list(Run.all_objects.filter(event_id=event.id).values_list("id", flat=True))
    for run_id in run_ids:
        transaction.on_commit(partial(sync_run_calendar, run_id))


def queue_association_calendar(association_id: int) -> None:
    """Schedule the calendar sync of the sessions of an organization, e.g. once its options change.

    These are the published ones or, without a calendar anymore, those whose event is to remove.
    """
    if not is_easyverein_active(association_id):
        return
    if is_easyverein_calendar(association_id):
        runs = Run.objects.filter(event__association_id=association_id, development__in=PUBLISHED_STATUSES)
        run_ids = runs.filter(start__isnull=False).values_list("id", flat=True)
    else:
        links = EasyvereinLink.objects.filter(association_id=association_id, kind=LINK_RUN)
        run_ids = links.values_list("object_id", flat=True)
    for run_id in list(run_ids):
        transaction.on_commit(partial(sync_run_calendar, run_id))


def sync_missing_calendar_events() -> int:
    """Run again the calendar syncs that did not get through.

    These are the sessions whose last sync failed, the visible ones without event and those that still have one
    while hidden, deleted or without a calendar set.

    Returns:
        Number of sessions scheduled.

    """
    failed_ids = set(RunConfig.objects.filter(name=FAILED_CONFIG).values_list("run_id", flat=True))
    links = set(EasyvereinLink.objects.filter(kind=LINK_RUN).values_list("association_id", "object_id"))
    linked_ids = {run_id for _association_id, run_id in links}
    candidates = Q(development__in=PUBLISHED_STATUSES, start__isnull=False, deleted__isnull=True)
    candidates |= Q(pk__in=failed_ids | linked_ids)
    scheduled = 0
    for run in Run.all_objects.filter(candidates).select_related("event"):
        association_id = run.event.association_id
        if not is_easyverein_active(association_id):
            continue
        linked = (association_id, run.id) in links
        published = _is_published(run) and is_easyverein_calendar(association_id)
        if run.id in failed_ids or linked != published:
            sync_run_calendar(run.id)
            scheduled += 1
    return scheduled
