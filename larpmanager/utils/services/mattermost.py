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

"""Mattermost integration: participants with a confirmed registration join the team and channels of the event.

The organization configures server and access token, each event its team, each ticket its channels.
People without a Mattermost account get an invitation to the team by mail, and are added to the
team and the channels once their account exists (the daily catch-up tries again).
"""

from __future__ import annotations

import hashlib
import logging
import re
from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.db import transaction
from django.utils import timezone

from larpmanager.accounting.base import is_registration_provisional
from larpmanager.cache.basic import get_run_basic_cache
from larpmanager.cache.config import (
    get_association_config,
    get_event_config,
    get_member_config,
    save_single_config,
    save_single_config_by_id,
)
from larpmanager.cache.feature import get_association_features
from larpmanager.models.association import Association
from larpmanager.models.event import DevelopStatus
from larpmanager.models.registration import Registration, RegistrationTicket, TicketTier
from larpmanager.utils.larpmanager.tasks import background_auto

logger = logging.getLogger(__name__)

MATTERMOST_TOKEN_CONFIG = "mattermost_token"  # noqa: S105  # config name, not a secret
MATTERMOST_TIMEOUT = 30
STATE_DONE = "done"
STATE_INVITED = "invited"


class MattermostError(Exception):
    """Raised when the Mattermost API cannot be reached or returns an error."""


def ticket_channels_config(ticket_uuid: str) -> str:
    """Return the name of the event config holding the channels of a ticket."""
    return f"mattermost_channels_{ticket_uuid}"


def _get_cipher(association_id: int) -> Fernet:
    """Return the cipher of the organization key."""
    key = Association.objects.values_list("key", flat=True).get(pk=association_id)
    if not key:
        msg = f"Organization {association_id} has no encryption key"
        raise MattermostError(msg)
    return Fernet(bytes(key))


def encrypt_mattermost_token(association_id: int, token: str) -> str:
    """Encrypt an access token with the organization key."""
    return _get_cipher(association_id).encrypt(token.encode()).decode()


def save_mattermost_token(association_id: int, token: str) -> None:
    """Store the access token of an organization, encrypted."""
    save_single_config_by_id(
        Association, association_id, MATTERMOST_TOKEN_CONFIG, encrypt_mattermost_token(association_id, token)
    )


def get_mattermost_token(association_id: int) -> str:
    """Return the decrypted access token of an organization, or an empty string."""
    stored = get_association_config(association_id, MATTERMOST_TOKEN_CONFIG)
    if not stored:
        return ""
    try:
        return _get_cipher(association_id).decrypt(str(stored).encode()).decode()
    except (InvalidToken, MattermostError):
        logger.warning("Mattermost token of organization %s cannot be decrypted", association_id)
        return ""


def is_mattermost_active(association_id: int) -> bool:
    """Return whether the organization has the Mattermost feature, a server and an access token."""
    return (
        "mattermost" in get_association_features(association_id)
        and bool(get_association_config(association_id, "mattermost_url"))
        and bool(get_mattermost_token(association_id))
    )


class MattermostClient:
    """Minimal client of the Mattermost REST API (v4), authenticated with an access token."""

    def __init__(self, association_id: int) -> None:
        """Read server and token of the organization."""
        self.association_id = association_id
        url = str(get_association_config(association_id, "mattermost_url") or "").strip().rstrip("/")
        # Config values are stored with "//" collapsed: restore the slashes of the scheme
        url = re.sub(r"^(https?):/+", r"\1://", url)
        if url and not re.match(r"^https?://", url):
            url = f"https://{url}"
        self.base_url = url
        self.token = get_mattermost_token(association_id)
        if not self.base_url or not self.token:
            msg = f"Mattermost is not configured for organization {association_id}"
            raise MattermostError(msg)
        self.session = requests.Session()

    def request(self, method: str, path: str, payload: Any = None, *, allow_missing: bool = False) -> Any:
        """Send a request, returning the decoded JSON (None for empty bodies, or not found if allowed)."""
        url = f"{self.base_url}/api/v4/{path.lstrip('/')}"
        try:
            response = self.session.request(
                method,
                url,
                json=payload,
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=MATTERMOST_TIMEOUT,
            )
        except requests.RequestException as error:
            msg = f"Mattermost {method} {path} failed: {error}"
            raise MattermostError(msg) from error
        if allow_missing and response.status_code == HTTPStatus.NOT_FOUND:
            return None
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            msg = f"Mattermost {method} {path} returned {response.status_code}: {response.text[:500]}"
            raise MattermostError(msg)
        if not response.content:
            return None
        return response.json()

    def get_team(self, name: str) -> dict | None:
        """Return a team by its name (as in its URL)."""
        return self.request("GET", f"teams/name/{quote(name, safe='')}", allow_missing=True)

    def get_user_by_email(self, email: str) -> dict | None:
        """Return the account with the given email, if any."""
        return self.request("GET", f"users/email/{quote(email, safe='')}", allow_missing=True)

    def add_team_member(self, team_id: str, user_id: str) -> None:
        """Add an account to a team (no change if already a member)."""
        self.request("POST", f"teams/{team_id}/members", {"team_id": team_id, "user_id": user_id})

    def invite_to_team(self, team_id: str, email: str) -> None:
        """Invite an email address without account to a team."""
        self.request("POST", f"teams/{team_id}/invite/email", [email])

    def get_channel(self, team_id: str, name: str) -> dict | None:
        """Return a channel of a team by its name (as in its URL)."""
        return self.request("GET", f"teams/{team_id}/channels/name/{quote(name, safe='')}", allow_missing=True)

    def add_channel_member(self, channel_id: str, user_id: str) -> None:
        """Add an account to a channel (no change if already a member)."""
        self.request("POST", f"channels/{channel_id}/members", {"user_id": user_id})


def parse_channels(value: Any) -> list[str]:
    """Return the channel names of a comma or newline separated list."""
    return [name.strip() for name in re.split(r"[,\n]", str(value or "")) if name.strip()]


def _state_config(registration: Registration) -> str:
    """Return the name of the member config holding the Mattermost state of a registration."""
    return f"mattermost_{registration.uuid}"


def _target(registration: Registration, event_id: int) -> tuple[str, list[str]]:
    """Return team and channels a registration should join."""
    team = str(get_event_config(event_id, "mattermost_team") or "").strip()
    channels: list[str] = []
    if registration.ticket_id:
        ticket_uuid = RegistrationTicket.objects.values_list("uuid", flat=True).get(pk=registration.ticket_id)
        channels = parse_channels(get_event_config(event_id, ticket_channels_config(ticket_uuid)))
    return team, channels


def _fingerprint(email: str, team: str, channels: list[str]) -> str:
    """Return a stable fingerprint of what a registration was synchronized with."""
    data = "|".join([email.lower(), team.lower(), *sorted(channel.lower() for channel in channels)])
    return hashlib.sha256(data.encode()).hexdigest()[:32]


def _is_eligible(registration: Registration, event_id: int) -> bool:
    """Return whether a registration should be in Mattermost: confirmed, active, of a future session."""
    run = registration.run
    if registration.cancellation_date or registration.deleted or registration.pending:
        return False
    if run.development in (DevelopStatus.CANC, DevelopStatus.DONE):
        return False
    last_day = run.end or run.start
    if not last_day or last_day < timezone.localdate():
        return False
    if registration.ticket and registration.ticket.tier == TicketTier.WAITING:
        return False
    return not is_registration_provisional(registration, event_id=event_id)


def mattermost_pending(registration: Registration, event_id: int) -> bool:
    """Return whether a registration still has to be synchronized with its current team and channels."""
    team, channels = _target(registration, event_id)
    if not team or not registration.member.email:
        return False
    state = str(get_member_config(registration.member_id, _state_config(registration)) or "")
    return state != f"{STATE_DONE}:{_fingerprint(registration.member.email, team, channels)}"


@background_auto(queue="mattermost", skip_duplicates=True)
def sync_registration_mattermost(registration_id: int) -> None:
    """Bring the participant of a registration into the team of the event and the channels of the ticket.

    An account is looked up by the email of the participant: if found, it is added to the team
    and the channels; else the email is invited to the team once, and the channels follow at the
    next sync after the account is created.
    """
    registration = Registration.objects.select_related("run", "ticket", "member").filter(pk=registration_id).first()
    if not registration:
        return
    run_cache = get_run_basic_cache(registration.run_id)
    association_id, event_id = run_cache["association_id"], run_cache["event_id"]
    if not is_mattermost_active(association_id) or not _is_eligible(registration, event_id):
        return
    if not mattermost_pending(registration, event_id):
        return

    member = registration.member
    team_name, channels = _target(registration, event_id)
    fingerprint = _fingerprint(member.email, team_name, channels)
    state_name = _state_config(registration)
    try:
        client = MattermostClient(association_id)
        team = client.get_team(team_name)
        if not team:
            logger.warning("Mattermost team %s not found (registration %s)", team_name, registration_id)
            return
        user = client.get_user_by_email(member.email)
        if not user:
            # Invite once per team; the channels follow once the account exists
            invited = f"{STATE_INVITED}:{_fingerprint(member.email, team_name, [])}"
            if get_member_config(member.id, state_name) != invited:
                client.invite_to_team(team["id"], member.email)
                save_single_config(member, state_name, invited)
            return
        client.add_team_member(team["id"], user["id"])
        for channel_name in channels:
            channel = client.get_channel(team["id"], channel_name)
            if not channel:
                logger.warning(
                    "Mattermost channel %s not found in team %s (registration %s)",
                    channel_name,
                    team_name,
                    registration_id,
                )
                continue
            client.add_channel_member(channel["id"], user["id"])
        save_single_config(member, state_name, f"{STATE_DONE}:{fingerprint}")
    except MattermostError:
        logger.exception("Mattermost sync failed for registration %s", registration_id)


def queue_registration_mattermost(registration: Registration) -> None:
    """Schedule the Mattermost sync of a registration once the transaction is committed."""
    association_id = get_run_basic_cache(registration.run_id)["association_id"]
    if "mattermost" not in get_association_features(association_id):
        return
    registration_id = registration.id
    transaction.on_commit(lambda: sync_registration_mattermost(registration_id))


def sync_missing_mattermost() -> int:
    """Synchronize the confirmed registrations of future sessions not yet in Mattermost (e.g. new accounts).

    Returns:
        Number of registrations scheduled.

    """
    scheduled = 0
    today = timezone.localdate()
    association_ids = Association.objects.filter(features__slug="mattermost").values_list("id", flat=True)
    for association_id in association_ids:
        if not is_mattermost_active(association_id):
            continue
        registrations = (
            Registration.objects.filter(
                run__event__association_id=association_id,
                cancellation_date__isnull=True,
                pending=False,
                run__start__isnull=False,
            )
            .exclude(run__development__in=[DevelopStatus.CANC, DevelopStatus.DONE])
            .select_related("run", "ticket", "member")
        )
        for registration in registrations:
            last_day = registration.run.end or registration.run.start
            if last_day < today:
                continue
            event_id = get_run_basic_cache(registration.run_id)["event_id"]
            if _is_eligible(registration, event_id) and mattermost_pending(registration, event_id):
                sync_registration_mattermost(registration.id)
                scheduled += 1
    return scheduled
