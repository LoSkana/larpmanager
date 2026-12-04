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

"""Tests for the event setting choosing which event takes the signup requests."""

from typing import Any

from django.db import connection
from django.test.utils import CaptureQueriesContext

from larpmanager.cache.config import get_event_config, save_single_config
from larpmanager.cache.wwyltd import _extract_config_fields
from larpmanager.forms.event import ExeEventForm, OrgaConfigForm
from larpmanager.models.event import DevelopStatus, Event, EventConfig, Run
from larpmanager.tests.unit.base import APPROVAL, SharedRequestsTestCase
from larpmanager.utils.core.copy import copy_event
from larpmanager.utils.larpmanager.chat import _config_catalog, _config_fields
from larpmanager.utils.registrations.shared_requests import get_requests_owner

CUSTOM_REASON = "payment_custom_reason"


class ConfigFormTestCase(SharedRequestsTestCase):
    """Helpers to use the event configuration form."""

    def get_form(self, event: Event, data: dict | None = None, **params: Any) -> OrgaConfigForm:
        """Build the form on a fresh copy of the event, like a new request does."""
        instance = Event.objects.get(pk=event.pk)
        context = {"features": {"payment": 1}, "association_id": instance.association_id, **params}
        return OrgaConfigForm(data, instance=instance, context=context)

    def save_form(self, event: Event, data: dict, **params: Any) -> None:
        """Submit the form, with the approval process on unless stated otherwise."""
        form = self.get_form(event, {APPROVAL: "on", **data}, **params)
        assert form.is_valid(), form.errors
        form.save()

    def get_offered_events(self, event: Event) -> list[str]:
        """Get the names of the events offered in the form, without the empty choice."""
        choices = self.get_form(event).fields["signup_requests_owner"].choices
        assert choices[0] == ("", "This event")
        return [label for _value, label in choices[1:]]

    def get_stored(self, event: Event, name: str = "signup_requests_owner") -> list[str]:
        """Get the values of a config stored on exactly this event."""
        return list(EventConfig.objects.filter(event_id=event.id, name=name).values_list("value", flat=True))


class TestSave(ConfigFormTestCase):
    """The setting is read from and saved on the event itself, the other ones on its campaign parent."""

    def setUp(self) -> None:
        """Create a campaign with a child event, and an event to point to."""
        super().setUp()
        self.owner = self.create_approval_event("Owner")
        self.parent = self.create_approval_event("Campaign")
        self.child = self.create_event(name="Chapter", parent=self.parent)

    def test_child_saves_on_child(self) -> None:
        """The setting of a campaign child is saved on it and shown back, without touching its parent."""
        assert get_event_config(self.child.id, "signup_requests_owner") == ""

        self.save_form(self.child, {"signup_requests_owner": self.owner.uuid})

        assert self.get_stored(self.child) == [self.owner.uuid]
        assert self.get_stored(self.parent) == []
        assert self.get_form(self.child)["signup_requests_owner"].value() == self.owner.uuid
        assert self.get_form(self.parent)["signup_requests_owner"].value() is None
        assert get_requests_owner(self.child) == self.owner
        assert get_requests_owner(self.parent) is None

    def test_child_setting_removed(self) -> None:
        """Choosing the empty value removes the link."""
        self.link(self.child, self.owner)

        self.save_form(self.child, {"signup_requests_owner": ""})

        assert self.get_stored(self.child) == [""]
        assert get_requests_owner(self.child) is None
        assert not self.get_form(self.child)["signup_requests_owner"].value()

    def test_parent_value_is_not_shown_on_child(self) -> None:
        """A campaign child neither shows nor changes the setting of its parent."""
        other = self.create_approval_event("Other")
        self.link(self.parent, self.owner)
        assert not self.get_form(self.child)["signup_requests_owner"].value()

        self.save_form(self.child, {"signup_requests_owner": other.uuid})

        assert self.get_stored(self.child) == [other.uuid]
        assert self.get_stored(self.parent) == [self.owner.uuid]

    def test_event_without_campaign(self) -> None:
        """An event outside campaigns saves the setting on itself and shows it back."""
        event = self.create_approval_event("Single")

        self.save_form(event, {"signup_requests_owner": self.owner.uuid})

        assert self.get_stored(event) == [self.owner.uuid]
        assert self.get_form(event)["signup_requests_owner"].value() == self.owner.uuid
        assert get_requests_owner(event) == self.owner

    def test_other_configs_still_on_parent(self) -> None:
        """In the same save every config not owned by the child is written on the parent only, and shown from it."""
        self.save_form(
            self.child, {"signup_requests_owner": self.owner.uuid, CUSTOM_REASON: "reason", "show_export": "on"}
        )

        for name, value in {APPROVAL: "True", "show_export": "True"}.items():
            with self.subTest(name):
                assert self.get_stored(self.parent, name) == [value]
                assert self.get_stored(self.child, name) == []
        assert set(self.child.configs.values_list("name", flat=True)) == {"signup_requests_owner", CUSTOM_REASON}
        assert self.get_form(self.child)["show_export"].value()

    def test_own_child_configs_on_child(self) -> None:
        """Configs owned by the child are shown from it and saved to it, leaving those of the parent alone."""
        save_single_config(self.child, CUSTOM_REASON, "of child")
        save_single_config(self.parent, CUSTOM_REASON, "of parent")
        assert self.get_form(self.child)[CUSTOM_REASON].value() == "of child"

        self.save_form(self.child, {"signup_requests_owner": self.owner.uuid, CUSTOM_REASON: "new"})

        assert self.get_stored(self.child, CUSTOM_REASON) == ["new"]
        assert self.get_stored(self.parent, CUSTOM_REASON) == ["of parent"]


class TestChoices(ConfigFormTestCase):
    """Events that can be chosen to take the signup requests."""

    def setUp(self) -> None:
        """Create the event with the setting."""
        super().setUp()
        self.event = self.create_approval_event("Weekend a")

    def test_choices(self) -> None:
        """Other events of the organization with a live run are offered by name, unless they cannot take requests."""
        self.create_approval_event("Weekend d")
        self.create_event(name="Weekend b, without approval")
        pointing_to_nothing = self.create_approval_event("Weekend c, pointing to nothing")
        save_single_config(pointing_to_nothing, "signup_requests_owner", "garbage")

        template = self.create_approval_event("Template")
        Event.objects.filter(pk=template.pk).update(template=True)
        other_association = self.create_association(name="Other", slug="other")
        self.create_approval_event("Other organization", association=other_association)
        for development in (DevelopStatus.DONE, DevelopStatus.CANC):
            self.set_development(self.create_approval_event(f"Weekend {development.label}"), development)
        self.set_past(self.create_approval_event("Weekend past"))
        self.create_approval_event("Weekend deleted").delete()
        self.get_first_run(self.create_approval_event("Weekend without runs")).delete()
        owner = self.create_approval_event("Weekend z")
        self.link(self.create_approval_event("Weekend pointing elsewhere"), owner)

        assert self.get_offered_events(self.event) == [
            "Weekend b, without approval",
            "Weekend c, pointing to nothing",
            "Weekend d",
            "Weekend z",
        ]

    def test_choice_value_is_uuid(self) -> None:
        """Events are identified by their uuid."""
        owner = self.create_approval_event("Weekend b")

        assert self.get_form(self.event).fields["signup_requests_owner"].choices == [
            ("", "This event"),
            (owner.uuid, "Weekend b"),
        ]

    def test_other_empty_configs_do_not_matter(self) -> None:
        """Only the owner setting tells if an event points elsewhere, whatever its other configs hold."""
        owner = self.create_approval_event("Weekend b")
        pointing = self.create_approval_event("Weekend c")
        self.link(pointing, owner)
        for event in (owner, pointing):
            save_single_config(event, CUSTOM_REASON, "")

        assert self.get_offered_events(self.event) == ["Weekend b"]

    def test_removed_link_is_offered(self) -> None:
        """An event whose setting is empty, or was deleted, is offered."""
        owner = self.create_approval_event("Weekend b")
        unset = self.create_approval_event("Weekend c")
        self.link(unset, owner)
        save_single_config(unset, "signup_requests_owner", "")
        deleted = self.create_approval_event("Weekend d")
        self.link(deleted, owner)
        deleted.configs.get(name="signup_requests_owner").delete()

        assert self.get_offered_events(self.event) == ["Weekend b", "Weekend c", "Weekend d"]

    def test_pointing_events_are_not_offered(self) -> None:
        """The events pointing to this one are not offered to it."""
        self.create_approval_event("Weekend b")
        self.link(self.create_approval_event("Weekend c"), self.event)

        assert self.get_offered_events(self.event) == ["Weekend b"]

    def test_current_selection_is_kept(self) -> None:
        """The selected event stays in the list even when it would not be offered anymore."""

        cases = {
            "concluded": lambda owner: self.set_development(owner, DevelopStatus.DONE),
            "past": self.set_past,
            "pointing elsewhere": lambda owner: self.link(owner, self.create_approval_event("Weekend y")),
        }
        self.create_event(name="Weekend z")

        for name, change in cases.items():
            with self.subTest(name):
                owner = self.create_approval_event("Weekend b")
                self.link(self.event, owner)
                change(owner)

                assert (owner.uuid, "Weekend b") in self.get_form(self.event).fields["signup_requests_owner"].choices
                self.save_form(self.event, {"signup_requests_owner": owner.uuid})
                assert self.get_stored(self.event) == [owner.uuid]

    def test_template_selection_is_dropped(self) -> None:
        """A selected event turned into a template is neither offered nor followed."""
        owner = self.create_approval_event("Weekend b")
        self.link(self.event, owner)
        Event.objects.filter(pk=owner.pk).update(template=True)

        assert (owner.uuid, "Weekend b") not in self.get_form(self.event).fields["signup_requests_owner"].choices
        assert get_requests_owner(self.event) is None

    def test_new_template_selection_is_refused(self) -> None:
        """A template cannot be chosen, even if submitted by hand."""
        owner = self.create_approval_event("Weekend b")
        Event.objects.filter(pk=owner.pk).update(template=True)

        form = self.get_form(self.event, {APPROVAL: "on", "signup_requests_owner": owner.uuid})

        assert not form.is_valid()
        assert "signup_requests_owner" in form.errors

    def test_current_selection_listed_once(self) -> None:
        """The selected event is offered once when it could still be chosen."""
        self.create_approval_event("Weekend c")
        self.link(self.event, self.create_approval_event("Weekend b"))

        assert self.get_offered_events(self.event) == ["Weekend b", "Weekend c"]

    def test_current_selection_not_valid_is_dropped(self) -> None:
        """The selected event is not kept when it belongs to another organization."""
        self.create_approval_event("Weekend b")
        other_association = self.create_association(name="Other", slug="other")
        self.link(self.event, self.create_approval_event("Other organization", association=other_association))

        assert self.get_offered_events(self.event) == ["Weekend b"]

    def test_choices_of_child_include_campaign(self) -> None:
        """A campaign child can point to its parent, or to another event of the campaign."""
        child = self.create_event(name="Chapter 1", parent=self.event)
        self.create_event(name="Chapter 2", parent=self.event)

        assert self.get_offered_events(child) == ["Chapter 2", "Weekend a"]

    def test_queries_do_not_grow_with_events(self) -> None:
        """The queries are the same whatever the number of events, whose configs are not cached yet."""

        def count_queries() -> int:
            with CaptureQueriesContext(connection) as queries:
                self.get_form(self.event)
            return len(queries)

        self.create_approval_event("Weekend b")
        self.get_form(self.event)
        self.create_approval_event("Weekend c")
        queries_with_one_new_event = count_queries()
        for number in range(4):
            self.create_approval_event(f"Weekend {number}")

        assert count_queries() == queries_with_one_new_event


class TestValidation(ConfigFormTestCase):
    """Values that cannot be saved."""

    def test_owner_cannot_point_elsewhere(self) -> None:
        """An event that takes the requests of others cannot send its own to another event."""
        owner = self.create_approval_event("Weekend a")
        self.link(self.create_approval_event("Weekend b"), owner)
        other = self.create_approval_event("Weekend c")

        form = self.get_form(owner, {APPROVAL: "on", "signup_requests_owner": other.uuid})

        assert form.errors == {
            "signup_requests_owner": [
                "This event handles the signup requests of Weekend b, so it cannot send its own to another event"
            ]
        }

    def test_owner_can_keep_its_own_requests(self) -> None:
        """An event that takes the requests of others can be saved with the empty value."""
        owner = self.create_approval_event("Weekend a")
        self.link(self.create_approval_event("Weekend b"), owner)
        self.create_approval_event("Weekend c")

        self.save_form(owner, {"signup_requests_owner": ""})

        assert self.get_stored(owner) == [""]

    def test_inactive_links_do_not_matter(self) -> None:
        """An event can point elsewhere when the events pointing to it have no active link."""
        event = self.create_approval_event("Weekend a")
        pointing = self.create_approval_event("Weekend b")
        self.link(pointing, event)
        save_single_config(pointing, APPROVAL, False)
        other = self.create_approval_event("Weekend c")

        self.save_form(event, {"signup_requests_owner": other.uuid})

        assert self.get_stored(event) == [other.uuid]

    def test_owner_without_approval_rejected(self) -> None:
        """An event without the approval process is offered, but cannot be chosen until it is enabled there."""
        event = self.create_approval_event("Weekend a")
        owner = self.create_event(name="Weekend b")

        form = self.get_form(event, {APPROVAL: "on", "signup_requests_owner": owner.uuid})

        assert form.errors == {"signup_requests_owner": ["Enable the approval process in Weekend b first"]}
        assert self.get_stored(event) == []

        self.save_form(event, {"signup_requests_owner": ""})
        assert self.get_stored(event) == [""]

        save_single_config(owner, APPROVAL, True)
        self.save_form(event, {"signup_requests_owner": owner.uuid})
        assert self.get_stored(event) == [owner.uuid]

    def test_saved_owner_without_approval_kept(self) -> None:
        """An event saved before its approval process was turned off does not block saving the other settings."""
        event = self.create_approval_event("Weekend a")
        owner = self.create_approval_event("Weekend b")
        self.link(event, owner)
        save_single_config(owner, APPROVAL, False)

        self.save_form(event, {"signup_requests_owner": owner.uuid, CUSTOM_REASON: "reason"})

        assert self.get_stored(event) == [owner.uuid]
        assert self.get_stored(event, CUSTOM_REASON) == ["reason"]

    def test_events_not_offered_are_rejected(self) -> None:
        """Only the offered events are accepted."""
        event = self.create_approval_event("Weekend a")
        self.create_approval_event("Weekend b")
        other_association = self.create_association(name="Other", slug="other")
        other = self.create_approval_event("Other organization", association=other_association)

        for value in (other.uuid, event.uuid, str(event.pk), "garbage"):
            with self.subTest(value):
                form = self.get_form(event, {APPROVAL: "on", "signup_requests_owner": value})
                assert list(form.errors) == ["signup_requests_owner"]


class TestHidden(ConfigFormTestCase):
    """The setting is hidden when it has no use, and then its stored value is left alone."""

    def test_hidden(self) -> None:
        """The setting needs approval or a saved event, and an event that is not a template."""
        event = self.create_approval_event("Weekend a")
        assert "signup_requests_owner" in self.get_form(event).fields

        other = self.create_approval_event("Weekend b")
        assert "signup_requests_owner" in self.get_form(event).fields

        save_single_config(event, APPROVAL, False)
        assert "signup_requests_owner" not in self.get_form(event).fields
        assert "signup_requests_owner" in self.get_form(other).fields

        save_single_config(event, APPROVAL, True)
        Event.objects.filter(pk=event.pk).update(template=True)
        assert "signup_requests_owner" not in self.get_form(event).fields

    def test_shown_with_saved_value_and_approval_off(self) -> None:
        """A saved event keeps the setting visible, so it can be cleared once the approval process is off."""
        event = self.create_approval_event("Weekend a")
        owner = self.create_approval_event("Weekend b")
        self.link(event, owner)
        save_single_config(event, APPROVAL, False)

        assert "signup_requests_owner" in self.get_form(event).fields
        self.save_form(event, {"signup_requests_owner": ""})
        assert self.get_stored(event) == [""]

    def test_shown_with_current_selection_only(self) -> None:
        """The setting is shown when the only event in the list is the selected one."""
        event = self.create_approval_event("Weekend a")
        owner = self.create_approval_event("Weekend b")
        self.link(event, owner)
        self.set_development(owner, DevelopStatus.DONE)

        assert self.get_offered_events(event) == ["Weekend b"]

    def test_position(self) -> None:
        """The setting comes right after the approval process."""
        event = self.create_approval_event("Weekend a")
        self.create_approval_event("Weekend b")

        names = list(self.get_form(event).fields)
        assert names.index("signup_requests_owner") == names.index(APPROVAL) + 1

    def test_approval_off_searches_no_events(self) -> None:
        """Without the approval process no event is searched."""
        event = self.create_approval_event("Weekend a")
        self.create_approval_event("Weekend b")

        def searches_events() -> bool:
            with CaptureQueriesContext(connection) as queries:
                self.get_form(event)
            return any('"larpmanager_run"' in query["sql"] for query in queries)

        assert searches_events()
        save_single_config(event, APPROVAL, False)
        assert not searches_events()

    def test_stored_value_is_kept_when_hidden(self) -> None:
        """Saving the form without the setting changes neither the event nor its parent."""
        owner = self.create_approval_event("Owner")
        parent = self.create_approval_event("Campaign")
        child = self.create_event(name="Chapter", parent=parent)
        self.link(child, owner)

        cases = {
            "other section": {"frame": True, "jump_section": "visualisation"},
            "demo": {"demo_allowed_config": ["visualisation"]},
        }
        for name, params in cases.items():
            with self.subTest(name):
                assert "signup_requests_owner" not in self.get_form(child, **params).fields
                self.save_form(child, {"show_export": "on", "signup_requests_owner": ""}, **params)

                assert self.get_stored(parent, "show_export") == ["True"]
                assert self.get_stored(child) == [owner.uuid]
                assert self.get_stored(parent) == []


class TestCatalogs(ConfigFormTestCase):
    """The setting is listed among the available options, where there is no saved event."""

    def test_catalogs(self) -> None:
        """The setting is listed without searching for events."""
        self.create_approval_event("Weekend a")

        with self.assertNumQueries(0):
            names = [config["key"] for config in _extract_config_fields(OrgaConfigForm, set())]
            chat_configs = {config["key"]: config for config in _config_fields(OrgaConfigForm, Event())}

        assert names.index("signup_requests_owner") == names.index(APPROVAL) + 1
        assert chat_configs["signup_requests_owner"]["extra"] == [("", "This event")]
        assert f"- Signup requests handled by [{"signup_requests_owner"}]: If set, players send" in _config_catalog()


class TestCopy(ConfigFormTestCase):
    """The setting is never copied to another event."""

    def setUp(self) -> None:
        """Create a linked event with another config."""
        super().setUp()
        self.owner = self.create_approval_event("Owner")
        self.source = self.create_approval_event("Source")
        self.link(self.source, self.owner)
        save_single_config(self.source, "show_export", True)

    def copy_configs(self, target: Event) -> None:
        """Copy the configs of the source to the target."""
        copy_event({}, target.id, ["config"], target, self.source.id, self.source, {})

    def test_copy_excludes_setting(self) -> None:
        """Copying the configs of an event copies the other ones only."""
        target = self.create_event(name="Target")

        self.copy_configs(target)

        assert self.get_stored(target, "show_export") == ["True"]
        assert self.get_stored(target, APPROVAL) == ["True"]
        assert self.get_stored(target) == []
        assert self.get_stored(self.source) == [self.owner.uuid]

    def test_copy_keeps_setting_of_target(self) -> None:
        """Copying the configs of an event leaves the setting of the target as it is."""
        target = self.create_event(name="Target")
        other = self.create_approval_event("Other")
        self.link(target, other)

        self.copy_configs(target)

        assert self.get_stored(target, "show_export") == ["True"]
        assert self.get_stored(target) == [other.uuid]

    def test_template_excludes_setting(self) -> None:
        """An event created from a template gets the other configs only."""
        Event.objects.filter(pk=self.source.pk).update(template=True)
        context = {"features": {"template": 1}, "association_id": self.source.association_id}
        data = {
            "name": "From template",
            "slug": "fromtemplate",
            "max_pg": 0,
            "max_filler": 0,
            "association": self.source.association.uuid,
            "template_event": self.source.pk,
        }
        form = ExeEventForm(data, context=context)
        assert form.is_valid(), form.errors

        event = form.save()

        assert Run.objects.filter(event=event).exists()
        assert self.get_stored(event, "show_export") == ["True"]
        assert self.get_stored(event) == []
