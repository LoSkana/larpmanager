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

"""Tests for the rules deciding when an event takes the signup requests of other events."""

from datetime import date, timedelta
from typing import Any

from django.utils import timezone

from larpmanager.cache.config import (
    CONFIG_DEFAULTS,
    EVENT_CONFIGS_OWN_CHILD,
    SIGNUP_REQUESTS_OWNER,
    get_event_config,
    save_single_config,
)
from larpmanager.models.event import DevelopStatus, Event, Run
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.registrations.shared_requests import (
    find_group_registration,
    get_assignable_runs,
    get_linked_event,
    get_live_runs,
    get_pointing_events,
    get_requests_owner,
    get_requests_owner_run,
)

APPROVAL = "registration_approval_process"


class SharedRequestsTestCase(BaseTestCase):
    """Helpers to build events linked by their signup requests."""

    def create_approval_event(self, name: str, **kwargs: Any) -> Event:
        """Create an event with the approval process enabled (its first run is created by signals)."""
        event = self.create_event(name=name, **kwargs)
        save_single_config(event, APPROVAL, True)
        return event

    def link(self, event: Event, owner: Event) -> None:
        """Make the event send its signup requests to the owner."""
        save_single_config(event, SIGNUP_REQUESTS_OWNER, owner.uuid)

    def create_linked_events(self) -> tuple[Event, Event, Event]:
        """Create an owner event and two events pointing to it."""
        owner, second, third = (self.create_approval_event(f"Weekend {name}", slug=f"weekend{name}") for name in "abc")
        self.link(second, owner)
        self.link(third, owner)
        return owner, second, third

    def get_first_run(self, event: Event) -> Run:
        """Get the run created together with the event."""
        return Run.objects.select_related("event").get(event=event, number=1)

    def set_development(self, event: Event, development: str) -> None:
        """Set the development status of all the runs of the event."""
        Run.objects.filter(event=event).update(development=development)

    def set_past(self, event: Event) -> None:
        """Make all the runs of the event visible and ended yesterday."""
        yesterday = timezone.localdate() - timedelta(days=1)
        Run.objects.filter(event=event).update(development=DevelopStatus.SHOW, start=yesterday, end=yesterday)


class TestOwnerSetting(SharedRequestsTestCase):
    """The owner setting belongs to the single event, approval to the whole campaign."""

    def test_approval_still_inherits_from_parent(self) -> None:
        """A campaign child reads the approval process of its parent."""
        parent = self.create_approval_event("Campaign")
        child = self.create_event(name="Chapter", parent=parent)

        assert get_event_config(child.id, APPROVAL) is True

    def test_owner_setting_read_from_child(self) -> None:
        """A campaign child reads its own owner setting, never the one of its parent."""
        owner = self.create_approval_event("Owner")
        parent = self.create_approval_event("Campaign")
        child = self.create_event(name="Chapter", parent=parent)

        self.link(parent, owner)
        assert get_event_config(child.id, SIGNUP_REQUESTS_OWNER) == ""

        self.link(child, owner)
        assert get_event_config(child.id, SIGNUP_REQUESTS_OWNER) == owner.uuid

    def test_owner_setting_shares_no_prefix(self) -> None:
        """Prefix matching of per-event configs never mixes the owner setting with another config."""
        clashing_names = [
            name for name in CONFIG_DEFAULTS if name != SIGNUP_REQUESTS_OWNER and name.startswith(SIGNUP_REQUESTS_OWNER)
        ]
        clashing_prefixes = [
            prefix
            for prefix in EVENT_CONFIGS_OWN_CHILD
            if prefix != SIGNUP_REQUESTS_OWNER and SIGNUP_REQUESTS_OWNER.startswith(prefix)
        ]

        assert clashing_names == []
        assert clashing_prefixes == []


class TestLink(SharedRequestsTestCase):
    """A link is followed only while every one of its conditions holds."""

    def create_pair(self) -> tuple[Event, Event]:
        """Create an owner event and one event pointing to it."""
        owner = self.create_approval_event("Weekend a")
        pointing = self.create_approval_event("Weekend b")
        self.link(pointing, owner)
        return owner, pointing

    def test_valid_link(self) -> None:
        """Both sides of an active link agree on it."""
        owner, pointing = self.create_pair()

        assert get_linked_event(pointing) == owner
        assert get_requests_owner(pointing) == owner
        assert get_pointing_events(owner) == [pointing]

    def test_valid_link_of_campaign_child(self) -> None:
        """A campaign child with inherited approval can point to another event without linking its campaign."""
        owner = self.create_approval_event("Owner")
        parent = self.create_approval_event("Campaign")
        child = self.create_event(name="Chapter", parent=parent)
        self.link(child, owner)

        assert get_requests_owner(child) == owner
        assert get_requests_owner(parent) is None
        assert get_pointing_events(owner) == [child]

    def test_invalid_links_are_unset(self) -> None:
        """A link missing any of its conditions is ignored from both sides."""

        def move_to_other_organization(event: Event) -> None:
            event.association = self.create_association(name="Other", slug="other")
            event.save()

        cases = {
            "unset": lambda _owner, pointing: save_single_config(pointing, SIGNUP_REQUESTS_OWNER, ""),
            "deleted setting": lambda _owner, pointing: pointing.configs.get(name=SIGNUP_REQUESTS_OWNER).delete(),
            "garbage uuid": lambda _owner, pointing: save_single_config(pointing, SIGNUP_REQUESTS_OWNER, "garbage"),
            "deleted owner": lambda owner, _pointing: owner.delete(),
            "other organization": lambda owner, _pointing: move_to_other_organization(owner),
            "self": lambda _owner, pointing: self.link(pointing, pointing),
            "approval off in owner": lambda owner, _pointing: save_single_config(owner, APPROVAL, False),
            "approval off in pointing event": lambda _owner, pointing: save_single_config(pointing, APPROVAL, False),
            "owner concluded": lambda owner, _pointing: self.set_development(owner, DevelopStatus.DONE),
            "owner cancelled": lambda owner, _pointing: self.set_development(owner, DevelopStatus.CANC),
            "owner past": lambda owner, _pointing: self.set_past(owner),
            "chain": lambda owner, _pointing: self.link(owner, self.create_approval_event("Weekend c")),
            "mutual": lambda owner, pointing: self.link(owner, pointing),
        }

        for name, break_link in cases.items():
            with self.subTest(name):
                owner, pointing = self.create_pair()
                assert get_requests_owner(pointing) == owner
                assert get_pointing_events(owner) == [pointing]

                break_link(owner, pointing)

                assert get_requests_owner(pointing) is None
                assert pointing not in get_pointing_events(owner)
                assert pointing not in get_pointing_events(pointing)

    def test_mutual_links_cancel_out(self) -> None:
        """Two events pointing at each other both handle their own requests."""
        owner, pointing = self.create_pair()
        self.link(owner, pointing)

        for event in (owner, pointing):
            assert get_requests_owner(event) is None
            assert get_pointing_events(event) == []

    def test_broken_link_of_owner_does_not_make_a_chain(self) -> None:
        """An owner whose own link is not valid still takes the requests of the events pointing to it."""
        owner, pointing = self.create_pair()
        save_single_config(owner, SIGNUP_REQUESTS_OWNER, "garbage")

        assert get_requests_owner(pointing) == owner
        assert get_pointing_events(owner) == [pointing]

    def test_self_link_of_owner_does_not_make_a_chain(self) -> None:
        """An owner pointing to itself still takes the requests of the events pointing to it."""
        owner, pointing = self.create_pair()
        self.link(owner, owner)

        assert get_linked_event(owner) is None
        assert get_requests_owner(pointing) == owner
        assert get_pointing_events(owner) == [pointing]

    def test_other_settings_with_the_same_value(self) -> None:
        """Only the owner setting links events, not another one holding the uuid of the owner."""
        owner, pointing = self.create_pair()
        unlinked = self.create_approval_event("Weekend c")
        save_single_config(unlinked, "another_setting", owner.uuid)

        assert get_pointing_events(owner) == [pointing]

    def test_deleted_pointing_event(self) -> None:
        """A deleted event is not among the ones pointing to the owner."""
        owner, pointing = self.create_pair()
        pointing.delete()

        assert get_pointing_events(owner) == []

    def test_no_queries_without_link(self) -> None:
        """Following the link of an event without one relies only on cached configs."""
        event = self.create_approval_event("Weekend a")
        get_event_config(event.id, SIGNUP_REQUESTS_OWNER)

        with self.assertNumQueries(0):
            assert get_linked_event(event) is None
            assert get_requests_owner(event) is None


class TestRuns(SharedRequestsTestCase):
    """Runs where the requests sent to the owner can be approved."""

    def test_live_runs(self) -> None:
        """Runs neither concluded nor cancelled are ordered by start, undated ones last, then by number."""
        event = self.create_approval_event("Weekend a", slug="weekend-a")
        undated = self.get_first_run(event)
        later = self.create_run(event=event, number=2, start=date(2030, 2, 1))
        same_day = self.create_run(event=event, number=4, start=date(2030, 1, 1))
        earlier = self.create_run(event=event, number=3, start=date(2030, 1, 1))
        self.create_run(event=event, number=5, development=DevelopStatus.DONE)
        self.create_run(event=event, number=6, development=DevelopStatus.CANC)
        self.create_run(event=event, number=7).delete()

        assert list(get_live_runs(event.id)) == [earlier, same_day, later, undated]

    def test_past_runs_are_not_live(self) -> None:
        """A run that ended before today is not live even if visible, one ending today or without an end still is."""
        event = self.create_approval_event("Weekend a", slug="weekend-a")
        undated = self.get_first_run(event)
        today = timezone.localdate()
        ending_today = self.create_run(event=event, number=2, start=today - timedelta(days=2), end=today)
        self.create_run(
            event=event,
            number=3,
            start=today - timedelta(days=3),
            end=today - timedelta(days=1),
            development=DevelopStatus.SHOW,
        )

        assert list(get_live_runs(event.id)) == [ending_today, undated]

    def test_assignable_runs(self) -> None:
        """The run of the request comes first, followed by the live runs of the events pointing to its event."""
        owner, second, third = self.create_linked_events()
        run_a, run_b, run_c = (self.get_first_run(event) for event in (owner, second, third))

        assert get_assignable_runs(run_a) == [run_a, run_b, run_c]
        assert get_assignable_runs(run_b) == []

        self.create_run(event=second, number=2, development=DevelopStatus.CANC)
        assert get_assignable_runs(run_a) == [run_a, run_b, run_c]

        Run.objects.filter(pk=run_b.pk).update(start=date(2030, 2, 1))
        Run.objects.filter(pk=run_c.pk).update(start=date(2030, 1, 1))
        assert get_assignable_runs(run_a) == [run_a, run_c, run_b]

    def test_past_runs_not_assignable(self) -> None:
        """The runs of the events pointing to the owner that ended before today are not listed."""
        owner, second, third = self.create_linked_events()
        run_a, run_b, run_c = (self.get_first_run(event) for event in (owner, second, third))
        self.set_past(second)

        assert get_assignable_runs(run_a) == [run_a, run_c]

    def test_assignable_runs_without_other_runs(self) -> None:
        """Without live runs in the events pointing to it there is nothing to choose from."""
        owner, second, third = self.create_linked_events()
        self.set_development(second, DevelopStatus.DONE)
        self.set_development(third, DevelopStatus.CANC)

        assert get_pointing_events(owner) == [second, third]
        assert get_assignable_runs(self.get_first_run(owner)) == []

    def test_owner_run_skips_past_runs(self) -> None:
        """Players are sent to the first run of the owner that has not ended yet."""
        owner, second, _third = self.create_linked_events()
        self.set_past(owner)
        next_run = self.create_run(event=owner, number=2)

        assert get_requests_owner_run(second) == next_run

    def test_assignable_runs_without_link(self) -> None:
        """Without events pointing to it there is nothing to choose from."""
        event = self.create_approval_event("Weekend a")
        self.create_approval_event("Weekend b")

        assert get_assignable_runs(self.get_first_run(event)) == []

    def test_assignable_run_labels_need_no_queries(self) -> None:
        """The event of each run is already loaded."""
        runs = get_assignable_runs(self.get_first_run(self.create_linked_events()[0]))

        with self.assertNumQueries(0):
            assert [str(run) for run in runs] == ["Weekend a", "Weekend b", "Weekend c"]


class TestGroupRegistration(SharedRequestsTestCase):
    """A member is found in any of the linked events."""

    def setUp(self) -> None:
        """Create three linked events and a member."""
        super().setUp()
        self.owner, self.second, self.third = self.create_linked_events()
        self.run_a, self.run_b, self.run_c = (
            self.get_first_run(event) for event in (self.owner, self.second, self.third)
        )
        self.member = self.get_member()

    def test_find_group_registration(self) -> None:
        """A registration is found from every other run of the group, with what its slug needs already loaded."""
        registration = self.create_registration(member=self.member, run=self.run_b)

        found_from_owner = find_group_registration(self.run_a, self.member)
        assert found_from_owner == registration
        assert find_group_registration(self.run_c, self.member) == registration
        assert find_group_registration(self.run_b, self.member) is None

        with self.assertNumQueries(0):
            assert found_from_owner.run.get_slug() == "weekendb"

    def test_found_in_owner(self) -> None:
        """A registration in the owner is found from the events pointing to it."""
        registration = self.create_registration(member=self.member, run=self.run_a)

        assert find_group_registration(self.run_b, self.member) == registration

    def test_found_in_other_run_of_owner(self) -> None:
        """The other runs of the owner belong to the group."""
        other_run = self.create_run(event=self.owner, number=2)
        registration = self.create_registration(member=self.member, run=other_run)

        assert find_group_registration(self.run_a, self.member) == registration

    def test_inactive_rows_are_ignored(self) -> None:
        """Cancelled, redeemed and deleted registrations, and those of other members, are not found."""
        self.create_registration(member=self.member, run=self.run_b, cancellation_date=timezone.now())
        self.create_registration(member=self.member, run=self.run_b, redeem_code="code")
        self.create_registration(member=self.member, run=self.run_b).delete()
        other_member = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        self.create_registration(member=other_member, run=self.run_b)

        assert find_group_registration(self.run_a, self.member) is None

    def test_runs_not_live_are_ignored(self) -> None:
        """A registration in a cancelled, concluded or past run is not found."""
        self.create_registration(member=self.member, run=self.run_b)
        cases = {
            "cancelled": lambda: self.set_development(self.second, DevelopStatus.CANC),
            "concluded": lambda: self.set_development(self.second, DevelopStatus.DONE),
            "past": lambda: self.set_past(self.second),
        }

        for name, make_not_live in cases.items():
            with self.subTest(name):
                make_not_live()
                assert find_group_registration(self.run_a, self.member) is None

    def test_past_run_of_owner_is_ignored(self) -> None:
        """A registration in a run of the owner that already ended is not found from its next run."""
        self.set_past(self.owner)
        next_run = self.create_run(event=self.owner, number=2)
        self.create_registration(member=self.member, run=self.run_a)

        for run in (next_run, self.run_b):
            assert find_group_registration(run, self.member) is None

    def test_pending_wins_over_approved(self) -> None:
        """A pending request comes before an approved registration, even in an earlier run."""
        Run.objects.filter(pk=self.run_b.pk).update(start=date(2030, 1, 1))
        Run.objects.filter(pk=self.run_c.pk).update(start=date(2030, 2, 1))
        self.create_registration(member=self.member, run=self.run_b)
        pending = self.create_registration(member=self.member, run=self.run_c, pending=True)

        assert find_group_registration(self.run_a, self.member) == pending

    def test_earlier_run_wins(self) -> None:
        """Among registrations in the same state the earliest run comes first, undated ones last."""
        Run.objects.filter(pk=self.run_c.pk).update(start=date(2030, 1, 1))
        undated = self.create_registration(member=self.member, run=self.run_b)
        dated = self.create_registration(member=self.member, run=self.run_c)

        assert find_group_registration(self.run_a, self.member) == dated

        Run.objects.filter(pk=self.run_b.pk).update(start=date(2029, 1, 1))
        assert find_group_registration(self.run_a, self.member) == undated

    def test_no_link(self) -> None:
        """Without an active link other events are not searched, at the cost of the link lookup alone."""
        unlinked_run = self.get_first_run(self.create_approval_event("Weekend d"))
        self.create_registration(member=self.member, run=self.run_b)
        get_event_config(unlinked_run.event_id, SIGNUP_REQUESTS_OWNER)

        with self.assertNumQueries(1):
            assert find_group_registration(unlinked_run, self.member) is None
