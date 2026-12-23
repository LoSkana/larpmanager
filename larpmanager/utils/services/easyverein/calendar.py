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
deleted sessions are removed.
"""

from __future__ import annotations

import logging
from functools import partial

from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils.html import format_html

from larpmanager.cache.basic import get_event_basic_cache
from larpmanager.cache.config import get_association_config
from larpmanager.models.event import DevelopStatus, Event, Run
from larpmanager.models.miscellanea import EasyvereinLink
from larpmanager.templatetags.show_tags import _sanitize_html
from larpmanager.utils.core.headers import get_association_url
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.services.easyverein.client import EasyvereinClient, EasyvereinError, is_easyverein_active

logger = logging.getLogger(__name__)

LINK_RUN = "run"
CALENDAR_CACHE_SECONDS = 24 * 60 * 60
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


@background_auto(queue="easyverein", skip_duplicates=True)
def sync_run_calendar(run_id: int) -> None:
    """Create, update or remove the EasyVerein calendar event of a session."""
    run = Run.all_objects.select_related("event").filter(pk=run_id).first()
    if not run:
        return
    association_id = run.event.association_id
    if not is_easyverein_calendar(association_id):
        return

    link = EasyvereinLink.objects.filter(association_id=association_id, kind=LINK_RUN, object_id=run.id).first()
    published = not run.deleted and not run.event.deleted and run.start and run.development in PUBLISHED_STATUSES

    try:
        client = EasyvereinClient(association_id)
        if not published:
            if link:
                client.delete(f"event/{link.easyverein_id}")
                link.delete()
            return
        calendar_id = get_calendar_id(client, get_association_config(association_id, "easyverein_calendar_id"))
        payload = _calendar_payload(run, association_id, calendar_id)
        if link:
            # A cancelled EasyVerein event cannot be changed anymore
            remote = client.get(f"event/{link.easyverein_id}", {"query": "{id,canceled}"}) or {}
            if not remote.get("canceled"):
                # EasyVerein refuses "canceled": false on an existing event, even one never cancelled
                if not payload["canceled"]:
                    del payload["canceled"]
                client.patch(f"event/{link.easyverein_id}", payload)
            elif not payload["canceled"]:
                # The session is active again: publish it as a new event
                link.easyverein_id = str(client.post("event", payload)["id"])
                link.save()
        else:
            created = client.post("event", payload)
            EasyvereinLink.objects.create(
                association_id=association_id, kind=LINK_RUN, object_id=run.id, easyverein_id=str(created["id"])
            )
    except EasyvereinError:
        logger.exception("EasyVerein calendar sync failed for session %s", run_id)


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


def sync_missing_calendar_events() -> int:
    """Publish the visible sessions with dates that have no EasyVerein calendar event yet (e.g. after a failure).

    Returns:
        Number of sessions scheduled.

    """
    scheduled = 0
    runs = Run.objects.filter(development__in=PUBLISHED_STATUSES, start__isnull=False).select_related("event")
    for run in runs:
        association_id = run.event.association_id
        if not is_easyverein_calendar(association_id):
            continue
        if EasyvereinLink.objects.filter(association_id=association_id, kind=LINK_RUN, object_id=run.id).exists():
            continue
        sync_run_calendar(run.id)
        scheduled += 1
    return scheduled
