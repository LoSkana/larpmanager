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

"""Tests for the escaping of user data in the server-side tables, the member popups and the staff warnings."""

from decimal import Decimal
from http import HTTPStatus

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import reverse
from django.utils.html import escape

from larpmanager.cache.config import save_single_config
from larpmanager.cache.feature import clear_event_features_cache, reset_association_features
from larpmanager.models.access import (
    AssociationPermission,
    AssociationRole,
    EventPermission,
    EventRole,
    PermissionModule,
)
from larpmanager.models.accounting import (
    AccountingItemExpense,
    AccountingItemPayment,
    PaymentChoices,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
    RefundRequest,
)
from larpmanager.models.base import Feature, PaymentMethod
from larpmanager.models.member import Member, MemberFlagDef, Membership
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.edit.backend import _process_working_ticket

MARKUP = "<img src=x onerror=run()>"


class TestTableEscaping(BaseTestCase):
    """Data written by the users is shown to the staff as text, keeping the links of the tables."""

    def setUp(self) -> None:
        """Create a player with markup in the surname, and an administrator."""
        super().setUp()
        self.association = self.get_association()
        self.run = self.get_run()
        self.event = self.run.event
        self.event.slug = "tableevent"
        self.event.save()
        self._create_permissions()

        self.player = self._create_member("table_player")
        self.player.surname = MARKUP
        self.player.save()
        self.admin = self._create_member("table_admin")
        role, _created = AssociationRole.objects.get_or_create(
            association=self.association, number=1, defaults={"name": "Admin"}
        )
        role.members.add(self.admin)
        EventRole.objects.get_or_create(event=self.event, number=1, defaults={"name": "Organizer"})[0].members.add(
            self.admin
        )

        self.client.force_login(self.admin.user, backend="django.contrib.auth.backends.ModelBackend")
        session = self.client.session
        session["debug_slug"] = self.association.slug
        session.save()

    def _create_permissions(self) -> None:
        """Create the permissions of the pages under test."""
        module = PermissionModule.objects.create(name="Tables", slug="tablestest", icon="tag")
        feature = Feature.objects.create(name="Tables", slug="tablestest", placeholder=True)
        for model, slugs in (
            (AssociationPermission, ("exe_expenses", "exe_payments", "exe_refunds")),
            (EventPermission, ("orga_registrations", "orga_characters", "orga_payments")),
        ):
            for slug in slugs:
                model.objects.get_or_create(
                    slug=slug, defaults={"name": slug, "number": 1, "feature": feature, "module": module}
                )
        reset_association_features(self.association.id)
        clear_event_features_cache(self.event.id)

    def _create_member(self, username: str) -> Member:
        member = User.objects.create_user(username=username, email=f"{username}@example.com").member
        Membership.objects.get_or_create(member=member, association=self.association)
        return member

    def _row(self, view_name: str) -> str:
        """Return the cells of the only row of a table."""
        response = self.client.post(reverse(view_name), {"start": 0, "length": 10, "draw": 1})
        assert response.status_code == HTTPStatus.OK
        rows = response.json()["data"]
        assert len(rows) == 1
        return " ".join(str(cell) for cell in rows[0].values())

    def _assert_escaped(self, content: str) -> None:
        assert MARKUP not in content
        assert escape(MARKUP) in content

    def test_expenses(self) -> None:
        """Member and description are escaped, the receipt and approval links are kept."""
        AccountingItemExpense.objects.create(
            member=self.player,
            association=self.association,
            run=self.run,
            value=Decimal(10),
            descr=f"Wood {MARKUP}",
            invoice=ContentFile(b"x", name="receipt.pdf"),
        )
        row = self._row("exe_expenses")
        self._assert_escaped(row)
        assert "class='frame-confirm'>" in row
        assert ">Download</a>" in row
        assert '<i class="fas fa-edit"></i>' in row

    def test_payments(self) -> None:
        """The member is escaped, the link to the member flags is kept."""
        save_single_config(self.association, "member_flags_active", "True")
        MemberFlagDef.objects.create(association=self.association, name=f"Flag {MARKUP}", order=1)
        registration = self.create_registration(member=self.player, run=self.run)
        AccountingItemPayment.objects.create(
            member=self.player,
            association=self.association,
            registration=registration,
            pay=PaymentChoices.MONEY,
            value=Decimal(10),
        )
        row = self._row("exe_payments")
        self._assert_escaped(row)
        assert "class='member_flags_eye'" in row

    def test_refunds(self) -> None:
        """The details written by the member are escaped."""
        RefundRequest.objects.create(
            member=self.player, association=self.association, value=Decimal(10), details=f"IBAN {MARKUP}"
        )
        row = self._row("exe_refunds")
        self._assert_escaped(row)
        assert "</a>" in row

    def test_member_popups(self) -> None:
        """The popups with the data and the flags of a member escape the values, not the markup around them."""
        save_single_config(self.association, "member_flags_active", "True")
        MemberFlagDef.objects.create(association=self.association, name="Trusted", order=1)
        self.create_registration(member=self.player, run=self.run)

        for url in (
            reverse("orga_registration_member", args=[self.run.get_slug()]),
            reverse("orga_payment_member_flags", args=[self.run.get_slug()]),
            reverse("exe_payment_member_flags"),
        ):
            with self.subTest(url=url):
                content = self.client.post(url, {"mid": str(self.player.uuid)}).json()["v"]
                self._assert_escaped(content)
                assert content.startswith("<h2>")
                assert "<td>Trusted</td>" in content

    def test_pending_invoice_details(self) -> None:
        """The text written with a manual payment is escaped."""
        method = PaymentMethod.objects.get_or_create(slug="wire", defaults={"name": "wire", "fields": ""})[0]
        invoice = PaymentInvoice(
            member=self.player,
            association=self.association,
            method=method,
            typ=PaymentType.DONATE,
            status=PaymentStatus.SUBMITTED,
            mc_gross=Decimal(10),
            causal="Test",
            cod="COD-TABLE",
            text=MARKUP,
        )
        self._assert_escaped(Template("{{ inv.get_details }}").render(Context({"inv": invoice})))

    def test_concurrent_edit_warning(self) -> None:
        """The names of the other users editing the same element are escaped."""
        for member, token in ((self.player, "a"), (self.admin, "b")):
            request = RequestFactory().post("/")
            request.user = member.user
            request.session = self.client.session
            request.association = {"id": self.association.id, "slug": self.association.slug, "features": {}}
            warning = _process_working_ticket(request, "character", "someuuid", token)
        self._assert_escaped(str(warning))
