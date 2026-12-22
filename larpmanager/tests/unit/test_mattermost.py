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
import socket
import threading
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch
from urllib.parse import unquote

import requests
from cryptography.fernet import Fernet
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from larpmanager.cache.config import (
    get_association_config,
    get_event_config,
    get_member_config,
    save_single_config,
)
from larpmanager.cache.feature import clear_event_features_cache, reset_association_features
from larpmanager.models.base import Feature
from larpmanager.models.event import EventConfig
from larpmanager.models.registration import Registration, RegistrationTicket, TicketTier
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.copy import copy_registration
from larpmanager.utils.core.copy_class import copy_class
from larpmanager.utils.registrations.shared_requests import get_copied_config_ids
from larpmanager.utils.services.mattermost import (
    MattermostClient,
    MattermostError,
    PublicHTTPSAdapter,
    get_mattermost_token,
    is_public_address,
    save_mattermost_token,
    sync_missing_mattermost,
    ticket_channels_config,
    validate_mattermost_url,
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
        self.forbidden: set[str] = set()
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
        if method == "POST" and parts[0] == "channels" and parts[1] in self.forbidden:
            return FakeResponse(403, {"message": "forbidden"})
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
        assert state.startswith("joined:")
        assert state.endswith(":camp,town-square")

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

    def test_missing_channel_is_joined_once_created(self) -> None:
        """A channel created later is joined by the catch-up, without joining again what was left."""
        self.server.users["player@example.org"] = "u1"
        save_single_config(self.event, ticket_channels_config(self.player_ticket.uuid), "town-square, later")
        self.register()
        self.server.team_members.clear()
        self.server.channel_members.clear()
        assert sync_missing_mattermost() == 1
        self.server.channels[("team1", "later")] = "ch3"
        assert sync_missing_mattermost() == 1
        assert self.server.channel_members == {("ch3", "u1")}
        assert not self.server.team_members
        assert sync_missing_mattermost() == 0

    def test_failed_channel_does_not_repeat_the_others(self) -> None:
        """An error on a channel does not block the next ones, and only that channel is tried again."""
        self.server.users["player@example.org"] = "u1"
        self.server.forbidden = {"ch1"}
        registration = self.register()
        assert self.server.team_members == {("team1", "u1")}
        assert self.server.channel_members == {("ch2", "u1")}
        # The participant leaves: later saves and daily runs do not add them again
        self.server.team_members.clear()
        self.server.channel_members.clear()
        with self.captureOnCommitCallbacks(execute=True):
            registration.save()
        assert sync_missing_mattermost() == 1
        assert not self.server.team_members
        assert not self.server.channel_members
        self.server.forbidden.clear()
        assert sync_missing_mattermost() == 1
        assert not self.server.team_members
        assert self.server.channel_members == {("ch1", "u1")}
        assert sync_missing_mattermost() == 0

    def test_ticket_change_joins_only_new_channels(self) -> None:
        """A channel added to the ticket does not add again to the team and the channels already joined."""
        self.server.users["player@example.org"] = "u1"
        registration = self.register()
        self.server.team_members.clear()
        self.server.channel_members.clear()
        self.server.channels[("team1", "extra")] = "ch3"
        save_single_config(self.event, ticket_channels_config(self.player_ticket.uuid), "town-square, camp, extra")
        with self.captureOnCommitCallbacks(execute=True):
            registration.save()
        assert not self.server.team_members
        assert self.server.channel_members == {("ch3", "u1")}

    def test_event_copy_keeps_channels_but_not_team(self) -> None:
        """Copied tickets keep their channels, while the team of the source event is not copied."""
        target = self.create_event(name="Mattermost Copy", slug="mmcopy")
        copy_class(target.id, self.event.id, EventConfig, source_ids=get_copied_config_ids(self.event.id))
        copy_registration(target.id, self.event.id, ["ticket"], {})
        ticket = RegistrationTicket.objects.get(event=target, name=self.player_ticket.name)
        assert ticket.uuid != self.player_ticket.uuid
        assert get_event_config(target.id, ticket_channels_config(ticket.uuid)) == "town-square, camp"
        assert not get_event_config(target.id, "mattermost_team")
        assert not EventConfig.objects.filter(
            event=target, name=ticket_channels_config(self.player_ticket.uuid)
        ).exists()

    def test_unexpected_responses_are_errors(self) -> None:
        """Web pages and redirects in place of the API answer are reported as errors."""
        page = FakeResponse(200, {})
        page.json = lambda: json.loads("<html>")
        client = MattermostClient(self.association.id)
        for response in (page, FakeResponse(302, {})):
            client.session.request.side_effect = None
            client.session.request.return_value = response
            with self.assertRaises(MattermostError):
                client.get_team("crew")
        assert client.session.request.call_args.kwargs["allow_redirects"] is False

    @override_settings(SINGLE_ORGANIZATION=None, SLUG_ASSOC=None)
    def test_shared_installation_requires_https(self) -> None:
        """With several organizations, the token is never sent to an unencrypted server."""
        save_single_config(self.association, "mattermost_url", "http:/chat.example.org")
        with self.assertRaises(MattermostError):
            MattermostClient(self.association.id)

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


class TestMattermostAddress(TestCase):
    """Test the checks on the server address."""

    def test_validate_url(self) -> None:
        """Unencrypted addresses are accepted only with a single organization."""
        with override_settings(SINGLE_ORGANIZATION="def"):
            validate_mattermost_url("http://chat.example.org")
        with override_settings(SINGLE_ORGANIZATION=None, SLUG_ASSOC=None):
            validate_mattermost_url("https:/chat.example.org")
            validate_mattermost_url("chat.example.org")
            for url in ("http://chat.example.org", "HTTP:/chat.example.org"):
                with self.assertRaises(ValidationError):
                    validate_mattermost_url(url)

    def test_public_addresses(self) -> None:
        """Loopback, private and link-local addresses are not public."""
        assert is_public_address("8.8.8.8")
        assert is_public_address("2606:4700:4700::1111")
        for address in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1", "fe80::1%eth0"):
            assert not is_public_address(address), address

    def test_adapter_sends_nothing_to_private_address(self) -> None:
        """The connection to a private address is closed before sending anything."""
        received = []
        with socket.create_server(("127.0.0.1", 0)) as server:
            server.settimeout(5)

            def accept() -> None:
                connection, _address = server.accept()
                with connection:
                    connection.settimeout(5)
                    received.append(connection.recv(100))

            listener = threading.Thread(target=accept)
            listener.start()
            session = requests.Session()
            session.trust_env = False
            session.mount("https://", PublicHTTPSAdapter())
            with self.assertRaisesRegex(requests.ConnectionError, "Address not allowed"):
                session.get(f"https://127.0.0.1:{server.getsockname()[1]}/", timeout=5)
            listener.join()
        assert received == [b""]
