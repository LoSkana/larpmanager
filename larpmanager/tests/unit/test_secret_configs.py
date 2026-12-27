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

"""Tests for the encryption of the secret configs."""

import importlib

from django.apps import apps

from larpmanager.cache.config import (
    get_association_config,
    get_event_config,
    reset_association_configs,
    save_single_config,
)
from larpmanager.forms.association import ExeConfigForm
from larpmanager.forms.event import OrgaConfigForm
from larpmanager.mail.factory import _get_association_smtp_config, _get_event_smtp_config
from larpmanager.models.association import AssociationConfig
from larpmanager.models.event import EventConfig
from larpmanager.models.larpmanager import LarpManagerDemoType
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.download.backup import export_event
from larpmanager.utils.larpmanager.chat import _enabled_configs
from larpmanager.utils.services.demo import clone_association
from larpmanager.utils.services.secrets import decrypt_association_secret, decrypt_secret, encrypt_secret

PASSWORD = "p//ss word"
NAME = "mail_server_host_password"


class TestSecretConfigs(BaseTestCase):
    """Secrets are stored encrypted, never shown back nor given out."""

    def setUp(self) -> None:
        """Get an organization with an event."""
        super().setUp()
        self.association = self.get_association()
        self.association.save()
        self.run = self.get_run()
        self.event = self.run.event

    def save_form(self, form_class: type, instance: object, **data: str) -> object:
        """Submit a configuration form, returning it as opened again after saving."""
        params = {
            "features": {"custom_mail": 1, "app_integration": 1, "publisher": 1},
            "association_id": self.association.id,
            "event": self.event,
            "run": self.run,
            "member": self.get_member(),
        }
        form = form_class(data, instance=instance, context=params)
        form.full_clean()
        for name in data:
            assert name not in form.errors, form.errors
        form.save()
        instance.refresh_from_db()
        return form_class(instance=instance, context=params)

    def test_association_form(self) -> None:
        """The form of the organization encrypts the secrets, and an empty field keeps them."""
        secrets = {NAME: PASSWORD, "app_integration_secret": "shared", "ildb_api_key": "apikey"}
        form = self.save_form(ExeConfigForm, self.association, mail_server_host_user="user", **secrets)
        for name, value in secrets.items():
            assert value not in get_association_config(self.association.id, name)
            assert decrypt_association_secret(self.association.id, name) == value
            assert name not in form.initial
            assert form.fields[name].widget.input_type == "password"

        self.save_form(ExeConfigForm, self.association, mail_server_host_user="user", **{NAME: ""})
        assert _get_association_smtp_config(self.association.id)["password"] == PASSWORD

    def test_event_form(self) -> None:
        """The form of the event encrypts the password of the mail server."""
        form = self.save_form(OrgaConfigForm, self.event, mail_server_host_user="user", **{NAME: PASSWORD})
        assert PASSWORD not in get_event_config(self.event.id, NAME)
        assert NAME not in form.initial
        assert _get_event_smtp_config(self.run.id)["password"] == PASSWORD

    def test_not_given_out(self) -> None:
        """Secrets are left out of the event backup, the assistant prompt and the demo clones."""
        stored = encrypt_secret(self.association.id, PASSWORD)
        save_single_config(self.association, NAME, stored)
        save_single_config(self.event, NAME, stored)

        rows = export_event({"event": self.event, "run": self.run})[0][2]
        assert NAME not in {row[1] for row in rows}
        assert NAME not in _enabled_configs(self.association.id, "association")

        demo_type = LarpManagerDemoType.objects.create(
            name="Fantasy", slug="fantasy", template_association=self.association
        )
        clone_id = clone_association(demo_type, "secretclone", self.association.skin_id).id
        assert not AssociationConfig.objects.filter(association_id=clone_id, name=NAME).exists()
        assert not EventConfig.objects.filter(event__association_id=clone_id, name=NAME).exists()

    def test_wrong_key(self) -> None:
        """A value not encrypted with the key of the organization is not returned."""
        assert decrypt_secret(self.association.id, "plain") == ""

    def test_migration_leaves_unset_values(self) -> None:
        """Values counting as not set do not become a secret."""
        migration = importlib.import_module("larpmanager.migrations.0219_encrypt_secret_configs")
        config = AssociationConfig.objects.create(
            association=self.association, name="app_integration_secret", value="None"
        )
        for value in ("None", "", " "):
            AssociationConfig.objects.filter(pk=config.pk).update(value=value)
            reset_association_configs(self.association.id)
            migration.encrypt_secrets(apps, None)
            config.refresh_from_db()
            assert config.value == value
            assert decrypt_association_secret(self.association.id, "app_integration_secret") == ""

    def test_migration(self) -> None:
        """The migration encrypts the values stored in clear once, and can be reverted."""
        migration = importlib.import_module("larpmanager.migrations.0219_encrypt_secret_configs")
        association_config = AssociationConfig.objects.create(
            association=self.association, name="ildb_api_key", value="apikey"
        )
        event_config = EventConfig.objects.create(event=self.event, name=NAME, value=PASSWORD)

        for _attempt in range(2):
            migration.encrypt_secrets(apps, None)
            for config, value in ((association_config, "apikey"), (event_config, PASSWORD)):
                config.refresh_from_db()
                assert value not in config.value
                assert decrypt_secret(self.association.id, config.value) == value

        migration.decrypt_secrets(apps, None)
        for config, value in ((association_config, "apikey"), (event_config, PASSWORD)):
            config.refresh_from_db()
            assert config.value == value
