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

"""Tests for the installment and quota schedules shown to players on the payment page."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from larpmanager.accounting.registration import get_installment_schedule, get_quota_schedule
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, RegistrationStatus
from larpmanager.models.member import get_user_membership
from larpmanager.models.registration import RegistrationInstallment
from larpmanager.tests.unit.base import BaseTestCase


@pytest.mark.django_db(transaction=True)
class TestInstallmentSchedule(BaseTestCase):
    """Test the schedule of fixed installments of a registration."""

    def _registration(self, installments: list[tuple[int, int]]) -> Any:
        """Create a registration with a 300 ticket and the given (amount, days from today) installments."""
        run = self.get_run()
        run.event.slug = "larp"
        run.event.save()
        run.development = DevelopStatus.SHOW
        run.registration_status = RegistrationStatus.OPEN
        run.start = timezone.localdate() + timedelta(days=200)
        run.end = run.start
        run.save()

        self._activate(run.event.association, "payment")
        self._activate(run.event, "reg_installments")
        for order, (amount, days) in enumerate(installments, start=1):
            RegistrationInstallment.objects.create(
                event=run.event,
                amount=amount,
                date_deadline=timezone.localdate() + timedelta(days=days),
                order=order,
                number=order,
            )

        ticket = self.ticket(event=run.event, price=Decimal("300.00"))
        registration = self.create_registration(member=self.get_member(), run=run, ticket=ticket)
        registration.save()
        registration.refresh_from_db()
        return registration

    def _activate(self, element: Any, slug: str) -> None:
        """Activate a feature on an association or event."""
        feature, _created = Feature.objects.get_or_create(
            slug=slug, defaults={"name": slug, "order": 1, "overall": slug == "payment"}
        )
        element.features.add(feature)
        element.save()

    def _schedule(self, registration: Any) -> list[dict]:
        """Return the schedule of a registration."""
        return get_installment_schedule(registration, registration.run.event.association_id)

    def test_schedule(self) -> None:
        """Test amounts, dates and paid status of each installment."""
        registration = self._registration([(100, 60), (100, 90), (0, 120)])
        registration.tot_payed = Decimal(100)

        schedule = self._schedule(registration)

        self.assertEqual([entry["amount"] for entry in schedule], [100, 100, 100])
        self.assertEqual(
            [entry["date"] for entry in schedule],
            [timezone.localdate() + timedelta(days=days) for days in (60, 90, 120)],
        )
        self.assertEqual([entry["paid"] for entry in schedule], [True, False, False])

    def test_schedule_stops_at_total(self) -> None:
        """Test installments past the registration total are left out, and the last one is capped."""
        registration = self._registration([(200, 60), (200, 90), (100, 120)])

        self.assertEqual([entry["amount"] for entry in self._schedule(registration)], [200, 100])

    def test_schedule_skips_other_tickets(self) -> None:
        """Test installments of other tickets are left out."""
        registration = self._registration([(100, 60), (200, 90)])
        other_ticket = self.ticket(event=registration.run.event, price=Decimal("500.00"))
        RegistrationInstallment.objects.get(order=2, event=registration.run.event).tickets.add(other_ticket)

        self.assertEqual([entry["amount"] for entry in self._schedule(registration)], [100])

    def test_payment_page_before_first_installment(self) -> None:
        """Test the payment page explains no installment is due yet and lists the schedule."""
        registration = self._registration([(100, 60), (200, 90)])
        self.assertEqual(registration.quota, 0)

        client = Client()
        client.force_login(registration.member.user, backend="django.contrib.auth.backends.ModelBackend")
        with override_settings(SINGLE_ORGANIZATION=registration.run.event.association.slug):
            response = client.get(
                reverse("event_payments_registration", args=[registration.run.get_slug(), registration.uuid])
            )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()

        self.assertIn("No installment is due yet", content)
        self.assertIn("payment-schedule", content)
        self.assertNotIn("We ask you to pay the remaining amount", content)


@pytest.mark.django_db(transaction=True)
class TestQuotaSchedule(BaseTestCase):
    """Test the schedule of dynamic quotas of a registration."""

    def _registration(self, quotas: int) -> Any:
        """Create a registration with a 400 ticket, split in the given quotas, for a run in 90 days."""
        run = self.get_run()
        run.start = timezone.localdate() + timedelta(days=90)
        run.end = run.start
        run.save()

        ticket = self.ticket(event=run.event, price=Decimal("400.00"))
        registration = self.create_registration(member=self.get_member(), run=run, ticket=ticket)
        registration.quotas = quotas
        registration.save()
        registration.refresh_from_db()
        return registration

    def test_schedule(self) -> None:
        """Test amounts, dates and paid status of each quota."""
        registration = self._registration(4)
        membership = get_user_membership(registration.member, registration.run.event.association_id)
        membership.date = None
        membership.save()
        registration.tot_payed = Decimal(100)

        schedule = get_quota_schedule(registration, registration.run.event.association_id)

        self.assertEqual([entry["amount"] for entry in schedule], [100, 100, 100, 100])
        self.assertEqual(
            [entry["date"] for entry in schedule],
            [timezone.localdate() + timedelta(days=days) for days in (8, 22, 45, 67)],
        )
        self.assertEqual([entry["paid"] for entry in schedule], [True, False, False, False])

    def test_no_schedule_for_single_quota(self) -> None:
        """Test a single quota gives no schedule."""
        registration = self._registration(1)

        self.assertEqual(get_quota_schedule(registration, registration.run.event.association_id), [])
