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


"""Tests for the event restore from a backup zip: configuration and features"""

import pytest

from larpmanager.cache.config import get_element_configs
from larpmanager.cache.feature import get_event_features
from larpmanager.models.base import Feature
from larpmanager.models.event import EventConfig
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.download import zip_exports
from larpmanager.utils.io.download.backup import export_event
from larpmanager.utils.io.restore import execute_restore
from larpmanager.utils.io.upload import activate_configs, activate_features


@pytest.mark.django_db(transaction=True)
class TestRestoreEvent(BaseTestCase):
    """Test cases for restoring event configuration and features"""

    def setUp(self) -> None:
        self.event = self.get_event()
        self.context = {
            "event": self.event,
            "run": self.get_run(),
            "features": set(),
            "association_id": self.event.association_id,
            "member": self.get_member(),
        }

    def test_restore_sets_features_and_configs(self) -> None:
        """Features and configs of the backup are active right after the restore"""
        feature = Feature.objects.create(name="Restore test", slug="restore_test", overall=False)
        self.event.features.add(feature)
        EventConfig.objects.create(event=self.event, name="restore_test_config", value="restored")
        zip_bytes = zip_exports(self.context, export_event(self.context), "backup").content

        # Remove them, and warm the caches so that the restore must invalidate them
        self.event.features.remove(feature)
        EventConfig.objects.filter(event=self.event, name="restore_test_config").delete()
        self.event.save()
        assert feature.slug not in get_event_features(self.event.id)
        assert "restore_test_config" not in get_element_configs(self.event.id, "event")

        logs = execute_restore(self.context, zip_bytes)
        assert not [log for log in logs if log.startswith(("ERR", "WARN"))], logs

        assert feature.slug in get_event_features(self.event.id)
        assert get_element_configs(self.event.id, "event").get("restore_test_config") == "restored"

    def test_restore_features_without_configs(self) -> None:
        """Features of the backup are active right after the restore, even with no event config to restore"""
        feature = Feature.objects.create(name="Restore test", slug="restore_test", overall=False)
        self.event.features.add(feature)
        EventConfig.objects.filter(event=self.event).delete()
        zip_bytes = zip_exports(self.context, export_event(self.context), "backup").content

        self.event.features.remove(feature)
        self.event.save()
        assert feature.slug not in get_event_features(self.event.id)

        logs = execute_restore(self.context, zip_bytes)
        assert not [log for log in logs if log.startswith(("ERR", "WARN"))], logs

        assert feature.slug in get_event_features(self.event.id)

    def test_restore_campaign_child_uses_parent(self) -> None:
        """Restoring on a campaign child sets features and shared configs on the parent, read by the child"""
        feature = Feature.objects.create(name="Restore test", slug="restore_test", overall=False)
        child = self.create_event(parent=self.event, slug="child-event")
        context = {**self.context, "event": child, "run": child.runs.first()}
        child.features.add(feature)
        EventConfig.objects.create(event=child, name="restore_test_config", value="restored")
        zip_bytes = zip_exports(context, export_event(context), "backup").content
        child.features.remove(feature)
        EventConfig.objects.filter(event=child, name="restore_test_config").delete()

        logs = execute_restore(context, zip_bytes)
        assert not [log for log in logs if log.startswith(("ERR", "WARN"))], logs

        assert self.event.features.filter(pk=feature.pk).exists()
        assert feature.slug in get_event_features(child.id)
        assert EventConfig.objects.filter(event=self.event, name="restore_test_config", value="restored").exists()
        assert get_element_configs(self.event.id, "event").get("restore_test_config") == "restored"

    def test_upload_activate_features_resets_cache(self) -> None:
        """Features auto-activated by an upload are active right after, on the parent for a campaign child"""
        feature = Feature.objects.create(name="Restore test", slug="restore_test", overall=False)
        child = self.create_event(parent=self.event, slug="child-event")
        assert feature.slug not in get_event_features(child.id)

        activate_features({"event": child}, {feature.slug})

        assert self.event.features.filter(pk=feature.pk).exists()
        assert not child.features.filter(pk=feature.pk).exists()
        assert feature.slug in get_event_features(child.id)

    def test_upload_activate_configs_ignores_deleted(self) -> None:
        """Configs auto-activated by an upload go to the campaign parent, also when a deleted one exists"""
        child = self.create_event(parent=self.event, slug="child-event")
        EventConfig.objects.create(event=self.event, name="writing_title", value="True").delete()

        activate_configs({"event": child}, {"writing_title"})

        assert EventConfig.objects.filter(event=self.event, name="writing_title", deleted__isnull=True).exists()
        assert not EventConfig.objects.filter(event=child, name="writing_title").exists()
        assert get_element_configs(self.event.id, "event").get("writing_title") == "True"
