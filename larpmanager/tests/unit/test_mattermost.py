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

"""Tests for the Mattermost integration: confirmed registrations join the team and channels of the event."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch
from urllib.parse import unquote

from cryptography.fernet import Fernet
from django.utils import timezone

from larpmanager.cache.config import get_association_config, get_member_config, save_single_config
from larpmanager.cache.feature import clear_event_features_cache, reset_association_features
from larpmanager.models.base import Feature
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.services.mattermost import (
    MattermostClient,
    get_mattermost_token,
    save_mattermost_token,
    sync_missing_mattermost,
    ticket_channels_config,
)

TOKEN = "test-token-value"  # noqa: S105  # fake token of the simulated server


class FakeResponse:
    """Response of the simulated Mattermost server."""

    def __init__(self, status_code: int, payload: Any = None) -> None:
        """Store status and JSON body."""
        self.status_code = status_code
        self.payload = payload
        self.content = b"" if payload is None else json.dumps(payload).encode()
        self.text = self.content.decode()

    def json(self) -> Any:
        """Return the JSON body."""
        return self.payload


class FakeMattermost:
    """Simulated Mattermost server with one team, two channels and some accounts."""

    def __init__(self) -> None:
        """Set up the server state."""
        self.teams = {"crew": "team1"}
        self.channels = {("team1", "town-square"): "ch1", ("team1", "camp"): "ch2"}
        self.users: dict[str, str] = {}
        self.team_members: set[tuple[str, str]] = set()
        self.channel_members: set[tuple[str, str]] = set()
        self.invites: list[tuple[str, str]] = []
        self.calls: list[tuple[str, str]] = []
        self.tokens: set[str] = set()

    def request(self, method: str, url: str, json: Any = None, headers: dict | None = None, **kwargs: Any) -> Any:  # noqa: ARG002
        """Answer an API request."""
        self.tokens.add((headers or {}).get("Authorization", ""))
        path = url.split("/api/v4/", 1)[1]
        self.calls.append((method, path))
        parts = [unquote(part) for part in path.split("/")]
        if method == "GET" and parts[:2] == ["teams", "name"]:
            team_id = self.teams.get(parts[2])
            return FakeResponse(200, {"id": team_id, "name": parts[2]}) if team_id else FakeResponse(404, {})
        if method == "GET" and parts[:2] == ["users", "email"]:
            user_id = self.users.get(parts[2])
            return FakeResponse(200, {"id": user_id}) if user_id else FakeResponse(404, {})
        if method == "POST" and parts[0] == "teams" and parts[2:] == ["invite", "email"]:
            self.invites.extend((parts[1], email) for email in json)
            return FakeResponse(200, {"status": "OK"})
        if method == "POST" and parts[0] == "teams" and parts[2] == "members":
            self.team_members.add((parts[1], json["user_id"]))
            return FakeResponse(201, {})
        if method == "GET" and parts[0] == "teams" and parts[2:4] == ["channels", "name"]:
            channel_id = self.channels.get((parts[1], parts[4]))
            return FakeResponse(200, {"id": channel_id}) if channel_id else FakeResponse(404, {})
        if method == "POST" and parts[0] == "channels" and parts[2] == "members":
            self.channel_members.add((parts[1], json["user_id"]))
            return FakeResponse(201, {})
        return FakeResponse(501, {"message": "not simulated"})


class TestMattermost(BaseTestCase):
    """Test the Mattermost sync of registrations."""

    def setUp(self) -> None:
        """Configure Mattermost for the organization, a future event with a team and a ticket with channels."""
        super().setUp()
        self.server = FakeMattermost()
        patcher = patch("larpmanager.utils.services.mattermost.requests.Session")
        session_class = patcher.start()
        session_class.return_value.request.side_effect = self.server.request
        self.addCleanup(patcher.stop)

        self.association = self.get_association()
        if not self.association.key:
            self.association.key = Fernet.generate_key()
            self.association.save()
        self.feature, _created = Feature.objects.get_or_create(
            slug="mattermost", defaults={"name": "Mattermost", "overall": True}
        )
        self.association.features.add(self.feature)
        reset_association_features(self.association.id)
        save_single_config(self.association, "mattermost_url", "https:/chat.example.org/")
        save_mattermost_token(self.association.id, TOKEN)

        self.event = self.create_event(name="Mattermost Event", slug="mmevent")
        start = timezone.localdate() + timedelta(days=30)
        self.run = self.event.runs.first() or self.create_run(event=self.event)
        self.run.start, self.run.end = start, start + timedelta(days=2)
        self.run.save()
        save_single_config(self.event, "mattermost_team", "crew")
        self.player_ticket = self.ticket(event=self.event, name="Player")
        save_single_config(self.event, ticket_channels_config(self.player_ticket.uuid), "town-square, camp")
        clear_event_features_cache(self.event.id)

        self.member = self.get_member()
        self.member.email = "player@example.org"
        self.member.save()

    def register(self, **kwargs: Any) -> Registration:
        """Create a registration committing the transaction callbacks."""
        defaults = {"member": self.member, "run": self.run, "ticket": self.player_ticket, "tot_iscr": Decimal(0)}
        defaults.update(kwargs)
        with self.captureOnCommitCallbacks(execute=True):
            return Registration.objects.create(**defaults)

    def test_token_is_stored_encrypted(self) -> None:
        """The access token is not stored in clear and is decrypted with the organization key."""
        stored = get_association_config(self.association.id, "mattermost_token")
        assert TOKEN not in stored
        assert get_mattermost_token(self.association.id) == TOKEN

    def test_client_repairs_collapsed_url(self) -> None:
        """The server address keeps the slashes of its scheme."""
        assert MattermostClient(self.association.id).base_url == "https://chat.example.org"

    def test_existing_account_joins_team_and_channels(self) -> None:
        """A confirmed registration of an existing account joins the team and the ticket channels."""
        self.server.users["player@example.org"] = "u1"
        registration = self.register()
        assert ("team1", "u1") in self.server.team_members
        assert self.server.channel_members == {("ch1", "u1"), ("ch2", "u1")}
        assert self.server.tokens == {f"Bearer {TOKEN}"}
        state = get_member_config(self.member.id, f"mattermost_{registration.uuid}")
        assert state.startswith("done:")

    def test_resave_does_not_call_again(self) -> None:
        """Saving a registration already synchronized makes no more calls."""
        self.server.users["player@example.org"] = "u1"
        registration = self.register()
        calls = len(self.server.calls)
        with self.captureOnCommitCallbacks(execute=True):
            registration.save()
        assert len(self.server.calls) == calls

    def test_new_channel_is_added_on_change(self) -> None:
        """Changing the ticket channels synchronizes the registration again at the next save."""
        self.server.users["player@example.org"] = "u1"
        registration = self.register()
        self.server.channels[("team1", "extra")] = "ch3"
        save_single_config(self.event, ticket_channels_config(self.player_ticket.uuid), "town-square, camp, extra")
        with self.captureOnCommitCallbacks(execute=True):
            registration.save()
        assert ("ch3", "u1") in self.server.channel_members

    def test_without_account_is_invited_once(self) -> None:
        """An email without account is invited to the team only once."""
        registration = self.register()
        assert self.server.invites == [("team1", "player@example.org")]
        with self.captureOnCommitCallbacks(execute=True):
            registration.save()
        assert len(self.server.invites) == 1
        assert not self.server.channel_members

    def test_catch_up_after_account_created(self) -> None:
        """The daily catch-up adds invited people to team and channels once their account exists."""
        self.register()
        self.server.users["player@example.org"] = "u1"
        assert sync_missing_mattermost() == 1
        assert ("team1", "u1") in self.server.team_members
        assert self.server.channel_members == {("ch1", "u1"), ("ch2", "u1")}
        assert sync_missing_mattermost() == 0

    def test_missing_channel_is_skipped(self) -> None:
        """A channel not found in the team is skipped, the others are joined."""
        self.server.users["player@example.org"] = "u1"
        save_single_config(self.event, ticket_channels_config(self.player_ticket.uuid), "town-square, nowhere")
        self.register()
        assert self.server.channel_members == {("ch1", "u1")}

    def test_past_session_is_ignored(self) -> None:
        """Registrations of sessions already ended are not synchronized."""
        self.server.users["player@example.org"] = "u1"
        past = timezone.localdate() - timedelta(days=10)
        self.run.start, self.run.end = past, past
        self.run.save()
        self.register()
        assert not self.server.calls

    def test_cancelled_registration_is_ignored(self) -> None:
        """Cancelled registrations are not synchronized."""
        self.server.users["player@example.org"] = "u1"
        self.register(cancellation_date=timezone.now())
        assert not self.server.calls

    def test_waiting_ticket_is_ignored(self) -> None:
        """Registrations on the waiting list are not synchronized."""
        self.server.users["player@example.org"] = "u1"
        waiting = self.ticket(event=self.event, name="Waiting", tier=TicketTier.WAITING, number=2)
        self.register(ticket=waiting)
        assert not self.server.calls

    def test_provisional_registration_waits_for_payment(self) -> None:
        """With payments active, a registration is synchronized only once paid."""
        self.server.users["player@example.org"] = "u1"
        payment, _created = Feature.objects.get_or_create(slug="payment", defaults={"name": "Payment"})
        self.event.features.add(payment)
        clear_event_features_cache(self.event.id)
        registration = self.register(tot_iscr=Decimal(100), tot_payed=Decimal(0))
        assert not self.server.calls
        with self.captureOnCommitCallbacks(execute=True):
            self.payment_item(member=self.member, registration=registration, value=Decimal(100)).save()
        assert ("team1", "u1") in self.server.team_members

    def test_feature_disabled_does_nothing(self) -> None:
        """Without the feature no call is made."""
        self.server.users["player@example.org"] = "u1"
        self.association.features.remove(self.feature)
        reset_association_features(self.association.id)
        self.register()
        assert not self.server.calls
