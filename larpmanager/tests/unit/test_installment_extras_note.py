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

"""Tests for the text telling players that the first installment includes donation and options."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from larpmanager.accounting.base import get_installment_extras_note
from larpmanager.mail.templates import registration_options
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, EventConfig, RegistrationStatus
from larpmanager.models.form import RegistrationChoice
from larpmanager.models.registration import RegistrationInstallment
from larpmanager.tests.unit.base import BaseTestCase

NOTE = (
    "Installments apply to the ticket price only: your donation and chosen options (70\u20ac in total) "
    "are added to the first installment, or to the next one if you add them later."
)
FORM_NOTE = (
    "Installments apply to the ticket price only: the donation and the price of the chosen options "
    "are added to the first installment, or to the next one if you add them later."
)


@pytest.mark.django_db(transaction=True)
class TestInstallmentExtrasNote(BaseTestCase):
    """Test where the text on the first installment is shown to players."""

    def _registration(self, *, enabled: bool = True, extras: bool = True, installments: bool = True) -> Any:
        """Create a registration with a 300 ticket, and optionally a 50 option and a 20 donation."""
        run = self.get_run()
        run.event.slug = "larp"
        run.event.save()
        run.development = DevelopStatus.SHOW
        run.registration_status = RegistrationStatus.OPEN
        run.start = timezone.localdate() + timedelta(days=90)
        run.end = run.start
        run.save()

        self._activate(run.event.association, "payment")
        if installments:
            self._activate(run.event, "reg_installments")
        if enabled:
            EventConfig.objects.create(event=run.event, name="payment_extras_first_installment", value="True")
        for order, (amount, days) in enumerate([(100, 10), (0, 60)], start=1):
            RegistrationInstallment.objects.create(
                event=run.event,
                amount=amount,
                date_deadline=timezone.localdate() + timedelta(days=days),
                order=order,
                number=order,
            )

        ticket = self.ticket(event=run.event, price=Decimal("300.00"))
        registration = self.create_registration(
            member=self.get_member(), run=run, ticket=ticket, pay_what=20 if extras else 0
        )
        if extras:
            question, option, _other_option = self.question_with_options(event=run.event)
            RegistrationChoice.objects.create(registration=registration, option=option, question=question)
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

    def _note(self, registration: Any, features: tuple = ("payment", "reg_installments")) -> str:
        """Return the note for a registration."""
        return str(get_installment_extras_note(registration, dict.fromkeys(features, 1), "\u20ac"))

    def _get(self, registration: Any, url: str) -> str:
        """Return the content of a page opened by the player."""
        client = Client()
        client.force_login(registration.member.user, backend="django.contrib.auth.backends.ModelBackend")
        with override_settings(SINGLE_ORGANIZATION=registration.run.event.association.slug):
            response = client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def _payment_page(self, registration: Any) -> str:
        """Return the content of the payment page."""
        return self._get(
            registration,
            reverse("event_payments_registration", args=[registration.run.get_slug(), registration.uuid]),
        )

    def _signup_page(self, registration: Any) -> str:
        """Return the content of the registration form."""
        return self._get(registration, reverse("register", args=[registration.run.get_slug()]))

    def test_note_shows_extras_total(self) -> None:
        """Test the note includes the total of donation and options."""
        self.assertEqual(self._note(self._registration()), NOTE)

    def test_no_note_when_disabled(self) -> None:
        """Test no note is returned when the config is off."""
        self.assertEqual(self._note(self._registration(enabled=False)), "")

    def test_no_note_without_extras(self) -> None:
        """Test no note is returned when there is nothing to add to the first installment."""
        self.assertEqual(self._note(self._registration(extras=False)), "")

    def test_no_note_without_features(self) -> None:
        """Test no note is returned when payments or fixed installments are not active."""
        registration = self._registration()

        self.assertEqual(self._note(registration, ("payment",)), "")
        self.assertEqual(self._note(registration, ("reg_installments",)), "")

    def test_signup_mail(self) -> None:
        """Test the signup mail explains the requested amount."""
        registration = self._registration()
        self.assertEqual(registration.quota, Decimal("170.00"))

        self.assertIn(NOTE, registration_options(registration))

    def test_signup_mail_when_disabled(self) -> None:
        """Test the signup mail does not change when the config is off."""
        registration = self._registration(enabled=False)
        self.assertEqual(registration.quota, Decimal("100.00"))

        self.assertNotIn("Installments apply", registration_options(registration))

    def test_payment_page(self) -> None:
        """Test the payment page explains the requested amount."""
        self.assertIn(NOTE, self._payment_page(self._registration()))

    def test_payment_page_when_disabled(self) -> None:
        """Test the payment page does not change when the config is off."""
        content = self._payment_page(self._registration(enabled=False))

        self.assertIn("next instalment", content)
        self.assertNotIn("Installments apply", content)

    def test_signup_page(self) -> None:
        """Test the summary of the registration form explains the first installment."""
        self.assertIn(FORM_NOTE, self._signup_page(self._registration()))

    def test_signup_page_when_disabled(self) -> None:
        """Test the registration form does not change when the config is off."""
        content = self._signup_page(self._registration(enabled=False))

        self.assertIn("Your updated registration total is", content)
        self.assertNotIn("Installments apply", content)
