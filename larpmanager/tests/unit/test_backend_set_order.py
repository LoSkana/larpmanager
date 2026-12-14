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

"""Unit tests for the drag-and-drop bulk reorder of event elements."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from larpmanager.models.writing import Character
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.edit.backend import backend_set_order


@pytest.mark.django_db
class TestBackendSetOrder(BaseTestCase):
    """Check order assignment, row locking and skipping of unchanged rows."""

    def setUp(self) -> None:
        """Create three characters in the test event."""
        super().setUp()
        self.event = self.get_event()
        self.chars = [Character.objects.create(event=self.event, name=f"Char {i}", number=i) for i in range(1, 4)]

    def _orders(self) -> list[int]:
        """Return the stored order of the test characters."""
        return [Character.objects.get(pk=char.pk).order for char in self.chars]

    def test_sets_spaced_order_from_uuid_list(self) -> None:
        """Order follows the uuid list with a spacing of 10."""
        uuids = [str(char.uuid) for char in reversed(self.chars)]
        backend_set_order({"event": self.event}, Character, uuids)
        assert self._orders() == [30, 20, 10]

    def test_ignores_unknown_and_foreign_uuids(self) -> None:
        """Unknown uuids and elements of other events are left untouched."""
        other_event = self.create_event()
        foreign = Character.objects.create(event=other_event, name="Foreign", number=1)
        foreign_order = foreign.order
        uuids = [str(foreign.uuid), "not-a-real-uuid", *[str(char.uuid) for char in self.chars]]
        backend_set_order({"event": self.event}, Character, uuids)
        assert self._orders() == [30, 40, 50]
        assert Character.objects.get(pk=foreign.pk).order == foreign_order

    def test_locks_rows_and_skips_unchanged(self) -> None:
        """Rows are locked before writing, and an unchanged order issues no UPDATE."""
        uuids = [str(char.uuid) for char in self.chars]
        backend_set_order({"event": self.event}, Character, uuids)
        with CaptureQueriesContext(connection) as queries:
            backend_set_order({"event": self.event}, Character, uuids)
        sqls = [query["sql"] for query in queries.captured_queries]
        assert any("FOR UPDATE" in sql for sql in sqls)
        assert not any(sql.lstrip().upper().startswith("UPDATE") for sql in sqls)
        assert self._orders() == [10, 20, 30]
