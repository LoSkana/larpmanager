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

"""Tests for the default ticket selection of the organizer casting options form."""

import pytest

from larpmanager.forms.miscellanea import OrganizerCastingOptionsForm
from larpmanager.models.registration import TicketTier
from larpmanager.tests.unit.base import BaseTestCase


@pytest.mark.django_db(transaction=True)
class TestCastingOptionsFormTickets(BaseTestCase):
    """Test which tickets are selected by default in the casting options form."""

    def test_staff_npc_waiting_not_selected_by_default(self) -> None:
        """Staff and NPC tickets are listed but unselected, waiting tickets are not listed."""
        event = self.get_event()
        standard = self.ticket(event=event, tier=TicketTier.STANDARD)
        staff = self.ticket(event=event, tier=TicketTier.STAFF)
        npc = self.ticket(event=event, tier=TicketTier.NPC)
        waiting = self.ticket(event=event, tier=TicketTier.WAITING)

        form = OrganizerCastingOptionsForm(context={"event": event, "features": {}})

        choices = {value for value, _label in form.fields["tickets"].choices}
        selected = set(form.get_data()["tickets"])

        assert str(standard.uuid) in selected
        assert str(staff.uuid) in choices
        assert str(npc.uuid) in choices
        assert str(staff.uuid) not in selected
        assert str(npc.uuid) not in selected
        assert str(waiting.uuid) not in choices

    def test_has_custom_filters(self) -> None:
        """Filters are custom only when the submitted selection differs from the default."""
        event = self.get_event()
        standard = self.ticket(event=event, tier=TicketTier.STANDARD)
        staff = self.ticket(event=event, tier=TicketTier.STAFF)
        context = {"event": event, "features": {}}

        unbound_form = OrganizerCastingOptionsForm(context=context)
        assert not unbound_form.has_custom_filters()

        default_post = unbound_form.get_data()
        assert str(standard.uuid) in default_post["tickets"]
        default_form = OrganizerCastingOptionsForm(default_post, context=context)
        assert default_form.is_valid()
        assert not default_form.has_custom_filters()

        custom_post = {**default_post, "tickets": [*default_post["tickets"], str(staff.uuid)]}
        custom_form = OrganizerCastingOptionsForm(custom_post, context=context)
        assert custom_form.is_valid()
        assert custom_form.has_custom_filters()
