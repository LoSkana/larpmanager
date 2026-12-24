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

"""Tests for who can submit and confirm payment invoices, and how."""

from decimal import Decimal

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from larpmanager.cache.config import save_single_config
from larpmanager.models.access import (
    AssociationPermission,
    AssociationRole,
    EventPermission,
    EventRole,
    PermissionModule,
)
from larpmanager.models.accounting import (
    AccountingItemDonation,
    AccountingItemMembership,
    AccountingItemPayment,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
)
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus, Run
from larpmanager.models.member import Member
from larpmanager.tests.unit.base import BaseTestCase

PERMISSION_TEMPLATE = "exception/permission.html"
CONFIRM_TEMPLATE = "elements/confirm_action.html"


class InvoiceAccessTestCase(BaseTestCase):
    """Helpers to send requests about the invoices of a player."""

    def setUp(self) -> None:
        """Create the player with a registration, and a colleague without any role."""
        super().setUp()
        self.association = self.get_association()
        site_settings = override_settings(SINGLE_ORGANIZATION=self.association.slug)
        site_settings.enable()
        self.addCleanup(site_settings.disable)

        self.player = self.create_named_member("player")
        self.colleague = self.create_named_member("colleague")
        self.event = self.create_event(slug="invoiceevent")
        today = timezone.localdate()
        Run.objects.filter(event=self.event).update(development=DevelopStatus.SHOW, start=today, end=today)
        run = Run.objects.get(event=self.event)
        self.registration = self.create_registration(member=self.player, run=run)
        self.method = self.payment_method(slug="wire")

        # Placeholder features are always active
        self.feature = Feature.objects.create(name="Accounting", slug="accounting_test", placeholder=True)
        self.module = PermissionModule.objects.create(name="Accounting", slug="accounting_test", icon="tag")

    def create_named_member(self, name: str) -> Member:
        """Create a member of the organization."""
        return self.create_member(user=self.create_user(username=name, email=f"{name}@example.com"))

    def create_invoice(
        self, typ: str = PaymentType.REGISTRATION, status: str = PaymentStatus.SUBMITTED
    ) -> PaymentInvoice:
        """Create an invoice of the player."""
        registration = self.registration if typ == PaymentType.REGISTRATION else None
        return PaymentInvoice.objects.create(
            member=self.player,
            association=self.association,
            method=self.method,
            typ=typ,
            status=status,
            mc_gross=Decimal("100.00"),
            causal="Test payment",
            cod=f"COD{PaymentInvoice.objects.count()}",
            txn_id="TXN456",
            registration=registration,
            idx=registration.id if registration else 0,
        )

    def grant_association(self, member: Member, *slugs: str) -> None:
        """Give the member an organization role with only the permissions."""
        role = AssociationRole.objects.create(association=self.association, name="Staff", number=7)
        for number, slug in enumerate(slugs, start=1):
            permission, _created = AssociationPermission.objects.get_or_create(
                slug=slug,
                defaults={"name": slug, "number": number, "feature": self.feature, "module": self.module},
            )
            role.permissions.add(permission)
        role.members.add(member)

    def grant_event(self, member: Member, *slugs: str) -> None:
        """Give the member an event role with only the permissions."""
        role = EventRole.objects.create(event=self.event, name="Staff", number=7)
        for number, slug in enumerate(slugs, start=1):
            permission, _created = EventPermission.objects.get_or_create(
                slug=slug,
                defaults={"name": slug, "number": number, "feature": self.feature, "module": self.module},
            )
            role.permissions.add(permission)
        role.members.add(member)

    def assert_status(self, invoice: PaymentInvoice, status: str) -> None:
        """Check the stored status of the invoice."""
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, status)


class TestAccountingConfirm(InvoiceAccessTestCase):
    """The confirmation by code requires a permission on the payments, and a POST."""

    def get_url(self, invoice: PaymentInvoice) -> str:
        """Get the url linked in the emails."""
        return reverse("accounting_confirm", args=[invoice.cod])

    def assert_denied(self, member: Member, invoice: PaymentInvoice) -> None:
        """Check the member can neither open the confirmation page nor confirm."""
        self.client.force_login(member.user)
        for send in (self.client.get, self.client.post):
            self.assertTemplateUsed(send(self.get_url(invoice)), PERMISSION_TEMPLATE)
            self.assert_status(invoice, PaymentStatus.SUBMITTED)

    def assert_allowed(self, member: Member, invoice: PaymentInvoice) -> None:
        """Check the member confirms with a POST, while a GET only shows the confirmation page."""
        self.client.force_login(member.user)
        self.assertTemplateUsed(self.client.get(self.get_url(invoice)), CONFIRM_TEMPLATE)
        self.assert_status(invoice, PaymentStatus.SUBMITTED)

        self.assertEqual(self.client.post(self.get_url(invoice)).status_code, 302)
        self.assert_status(invoice, PaymentStatus.CONFIRMED)

    def test_payer_denied_for_every_type(self) -> None:
        """The payer can't confirm their own payment."""
        for typ in PaymentType.values:
            with self.subTest(typ=typ):
                self.assert_denied(self.player, self.create_invoice(typ))

    def test_event_role_without_permission_denied(self) -> None:
        """An event role is not enough without the permission on payments."""
        self.grant_event(self.colleague)
        self.assert_denied(self.colleague, self.create_invoice())

    def test_event_permission_confirms_registration(self) -> None:
        """Who manages event payments confirms registration payments only."""
        self.grant_event(self.colleague, "orga_payments")
        self.assert_allowed(self.colleague, self.create_invoice())
        self.assertEqual(AccountingItemPayment.objects.count(), 1)
        self.assert_denied(self.colleague, self.create_invoice(PaymentType.DONATE))

    def test_association_permission_matches_type(self) -> None:
        """An organization permission only covers the invoices of its type."""
        self.grant_association(self.colleague, "exe_donations")
        self.assert_allowed(self.colleague, self.create_invoice(PaymentType.DONATE))
        self.assertEqual(AccountingItemDonation.objects.count(), 1)
        for typ in (PaymentType.MEMBERSHIP, PaymentType.COLLECTION, PaymentType.REGISTRATION):
            with self.subTest(typ=typ):
                self.assert_denied(self.colleague, self.create_invoice(typ))

    def test_association_payments_confirms_registration(self) -> None:
        """Who manages organization payments confirms registration payments without an event role."""
        self.grant_association(self.colleague, "exe_payments")
        self.assert_allowed(self.colleague, self.create_invoice())

    def test_treasurer_confirms(self) -> None:
        """An appointed treasurer confirms without any role."""
        feature, _created = Feature.objects.get_or_create(
            slug="treasurer", defaults={"name": "Treasurer", "overall": True}
        )
        self.association.features.add(feature)
        self.association.save()
        save_single_config(self.association, "treasurer_appointees", f"{self.player.id + 1000}, {self.colleague.id}")
        self.assert_allowed(self.colleague, self.create_invoice(PaymentType.MEMBERSHIP))
        self.assert_denied(self.player, self.create_invoice(PaymentType.DONATE))

    def test_duplicated_membership_fee_not_confirmed(self) -> None:
        """A payment that can't be registered shows the error, and stays submitted."""
        self.grant_association(self.colleague, "exe_membership")
        self.assert_allowed(self.colleague, self.create_invoice(PaymentType.MEMBERSHIP))
        invoice = self.create_invoice(PaymentType.MEMBERSHIP)
        self.assertEqual(self.client.post(self.get_url(invoice)).status_code, 302)
        self.assert_status(invoice, PaymentStatus.SUBMITTED)
        self.assertEqual(AccountingItemMembership.objects.count(), 1)

    def test_not_submitted_ignored(self) -> None:
        """Only submitted invoices are confirmed."""
        self.grant_association(self.colleague, "exe_payments")
        self.client.force_login(self.colleague.user)
        invoice = self.create_invoice(status=PaymentStatus.CREATED)
        self.client.post(self.get_url(invoice))
        self.assert_status(invoice, PaymentStatus.CREATED)


class TestExeInvoicesConfirm(InvoiceAccessTestCase):
    """The confirmation from the organization pages requires a POST."""

    def test_get_asks_confirmation(self) -> None:
        """A GET shows the confirmation page, only the POST confirms, and only once."""
        self.grant_association(self.colleague, "exe_donations")
        self.client.force_login(self.colleague.user)
        invoice = self.create_invoice(PaymentType.DONATE)
        url = reverse("exe_invoices_confirm", args=[invoice.uuid])

        self.assertTemplateUsed(self.client.get(url), CONFIRM_TEMPLATE)
        self.assertTemplateUsed(self.client.get(url, {"frame": 1}), "elements/dashboard/approve_confirm.html")
        self.assert_status(invoice, PaymentStatus.SUBMITTED)

        self.assertEqual(self.client.post(url).status_code, 302)
        self.assert_status(invoice, PaymentStatus.CONFIRMED)
        self.assertEqual(self.client.post(url).status_code, 404)


class TestExeInvoicesDelete(InvoiceAccessTestCase):
    """The deletion from the organization pages requires a POST."""

    def test_get_asks_confirmation(self) -> None:
        """A GET shows the confirmation page, only the POST deletes."""
        self.grant_association(self.colleague, "exe_donations")
        self.client.force_login(self.colleague.user)
        invoice = self.create_invoice(PaymentType.DONATE)
        url = reverse("exe_invoices_delete", args=[invoice.uuid])

        self.assertTemplateUsed(self.client.get(url), CONFIRM_TEMPLATE)
        self.assertEqual(self.client.get(url, {"frame": 1}).status_code, 200)
        self.assertTrue(PaymentInvoice.objects.filter(pk=invoice.pk).exists())

        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertFalse(PaymentInvoice.objects.filter(pk=invoice.pk).exists())


class TestAccountingSubmit(InvoiceAccessTestCase):
    """The submission is restricted to the payer, for invoices not submitted yet."""

    def submit(self, member: Member, invoice: PaymentInvoice) -> None:
        """Submit the invoice as the member."""
        self.client.force_login(member.user)
        url = reverse("accounting_submit", args=["any", invoice.uuid, "accounting"])
        self.assertEqual(self.client.post(url, {"text": "sent", "payment_confirmed": "on"}).status_code, 302)
        invoice.refresh_from_db()

    def test_payer_submits(self) -> None:
        """The payer submits their own invoice."""
        invoice = self.create_invoice(status=PaymentStatus.CREATED)
        self.submit(self.player, invoice)
        self.assertEqual((invoice.status, invoice.text), (PaymentStatus.SUBMITTED, "sent"))

    def test_other_member_denied(self) -> None:
        """Another member can't submit the invoice."""
        invoice = self.create_invoice(status=PaymentStatus.CREATED)
        self.submit(self.colleague, invoice)
        self.assertEqual((invoice.status, invoice.text), (PaymentStatus.CREATED, None))

    def test_processed_invoice_unchanged(self) -> None:
        """An invoice already submitted or paid keeps its status and data."""
        for status in (PaymentStatus.SUBMITTED, PaymentStatus.CONFIRMED, PaymentStatus.CHECKED):
            with self.subTest(status=status):
                invoice = self.create_invoice(status=status)
                self.submit(self.player, invoice)
                self.assertEqual((invoice.status, invoice.text, invoice.txn_id), (status, None, "TXN456"))
