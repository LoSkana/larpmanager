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

"""Tests for the automatic EasyVerein member discounts."""

import json
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache

from larpmanager.cache.config import save_single_config
from larpmanager.cache.feature import clear_event_features_cache, reset_association_features
from larpmanager.models.accounting import AccountingItemDiscount, Discount, DiscountType
from larpmanager.models.base import Feature
from larpmanager.models.event import DevelopStatus
from larpmanager.models.member import Membership, MembershipStatus
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.io.upload.registration import _reg_load
from larpmanager.utils.registrations.discount import _check_discount
from larpmanager.utils.registrations.save import save_registration
from larpmanager.utils.services.easyverein.discount import apply_easyverein_discounts, upcoming_easyverein_discounts

ORG = "2143"


class TestEasyvereinDiscount(BaseTestCase):
    """Test application and removal of the member discounts by EasyVerein status."""

    def setUp(self) -> None:
        """Create a run with both EasyVerein discounts, and a linked member."""
        super().setUp()
        cache.clear()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="easyverein", defaults={"overall": True})
        self.association.features.add(feature)
        reset_association_features(self.association.id)
        save_single_config(self.association, "easyverein_orgs", ORG)
        save_single_config(self.association, "easyverein_member_groups", "Hauptverein")
        save_single_config(self.association, "easyverein_department_groups", "Abteilung A")

        self.run = self.get_run()
        discount_feature, _created = Feature.objects.get_or_create(slug="discount", defaults={"overall": False})
        self.run.event.features.add(discount_feature)
        clear_event_features_cache(self.run.event_id)
        self.member = self.get_member()
        self.member_discount = self._discount(DiscountType.EASYVEREIN_MEMBER, "5.00", 101)
        self.department_discount = self._discount(DiscountType.EASYVEREIN_DEPARTMENT, "10.00", 102)
        self.registration = self.create_registration(member=self.member, run=self.run)

    def _discount(self, typ: str, value: str, number: int, max_redeem: int = 0) -> Discount:
        """Create a discount on the test run."""
        discount = Discount.objects.create(
            name=f"Discount {number}",
            value=Decimal(value),
            max_redeem=max_redeem,
            typ=typ,
            event=self.run.event,
            number=number,
        )
        discount.runs.add(self.run)
        return discount

    def _link(self, member: object, groups: list[str], *, resigned: bool = False) -> None:
        """Link a member to EasyVerein with the given groups."""
        save_single_config(member, "easyverein_member_id", str(1000 + member.id))
        save_single_config(member, "easyverein_org", ORG)
        save_single_config(member, "easyverein_groups", json.dumps(groups))
        save_single_config(member, "easyverein_resigned", str(resigned))

    def _applied(self) -> set[int]:
        """Return the discounts applied to the test registration."""
        return set(
            AccountingItemDiscount.objects.filter(registration=self.registration).values_list("disc_id", flat=True)
        )

    def test_not_linked(self) -> None:
        """Members not linked to EasyVerein get no discount."""
        apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == set()

    def test_member_and_department(self) -> None:
        """Each discount follows its group, and both can apply."""
        self._link(self.member, ["Hauptverein"])
        apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == {self.member_discount.id}

        self._link(self.member, ["Hauptverein", "Abteilung A"])
        apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == {self.member_discount.id, self.department_discount.id}

        # Applying again does not duplicate the items
        apply_easyverein_discounts(self.registration, self.association.id)
        assert AccountingItemDiscount.objects.filter(registration=self.registration).count() == 2

    def test_removed_when_status_lost(self) -> None:
        """Discounts are removed once the member is no longer entitled."""
        self._link(self.member, ["Hauptverein", "Abteilung A"])
        apply_easyverein_discounts(self.registration, self.association.id)

        self._link(self.member, ["Hauptverein", "Abteilung A"], resigned=True)
        apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == set()

    def test_gifted_and_feature_off(self) -> None:
        """Gifted registrations and organizations without the feature get no discount."""
        self._link(self.member, ["Hauptverein"])
        self.registration.redeem_code = "gift"
        apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == set()

        self.registration.redeem_code = None
        self.association.features.remove(Feature.objects.get(slug="easyverein"))
        reset_association_features(self.association.id)
        apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == set()

    def test_discount_feature_off(self) -> None:
        """Without the discount feature on the event no discount is applied nor announced."""
        self._link(self.member, ["Hauptverein"])
        assert upcoming_easyverein_discounts(self.member.id, self.run.id, self.association.id)
        self.run.event.features.remove(Feature.objects.get(slug="discount"))
        clear_event_features_cache(self.run.event_id)
        assert not apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == set()
        assert upcoming_easyverein_discounts(self.member.id, self.run.id, self.association.id) == []

    def test_member_of_another_organization(self) -> None:
        """Members of an EasyVerein organization the association token does not reach get no discount."""
        self._link(self.member, ["Hauptverein", "Abteilung A"])
        save_single_config(self.member, "easyverein_org", "999")
        assert not apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == set()

    def test_kept_while_organization_unknown(self) -> None:
        """While the EasyVerein organization cannot be told, the applied discounts are kept."""
        self._link(self.member, ["Hauptverein"])
        assert apply_easyverein_discounts(self.registration, self.association.id)
        save_single_config(self.association, "easyverein_orgs", "")
        assert not apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == {self.member_discount.id}

    def test_kept_after_the_run(self) -> None:
        """The discounts of a concluded or cancelled run stay as they are, like the fee."""
        self._link(self.member, ["Hauptverein"])
        assert apply_easyverein_discounts(self.registration, self.association.id)
        self._link(self.member, ["Hauptverein"], resigned=True)
        for development in (DevelopStatus.DONE, DevelopStatus.CANC):
            self.registration.run.development = development
            assert not apply_easyverein_discounts(self.registration, self.association.id)
            assert self._applied() == {self.member_discount.id}

    def test_uploaded_registration(self) -> None:
        """A registration uploaded by an organizer gets the discount of the member."""
        other = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        Membership.objects.filter(member=other).update(status=MembershipStatus.JOINED)
        self._link(other, ["Hauptverein"])
        context = {"event": self.run.event, "run": self.run, "member": self.member, "features": {}}
        context["association_id"] = self.association.id
        assert _reg_load(context, {"email": "other@example.com"}, {}).startswith("OK")
        items = AccountingItemDiscount.objects.filter(registration__member=other, registration__run=self.run)
        assert [item.disc_id for item in items] == [self.member_discount.id]

    def test_max_redeem(self) -> None:
        """The redemption limit of the discount is respected."""
        self.member_discount.max_redeem = 1
        self.member_discount.save()
        other = self.create_member(user=self.create_user(username="other", email="other@example.com"))
        other_registration = self.create_registration(member=other, run=self.run)
        self._link(other, ["Hauptverein"])
        apply_easyverein_discounts(other_registration, self.association.id)

        self._link(self.member, ["Hauptverein"])
        apply_easyverein_discounts(self.registration, self.association.id)
        assert self._applied() == set()

    def test_codes_not_limited(self) -> None:
        """An automatic discount does not block a standard or play again code."""
        self._link(self.member, ["Hauptverein"])
        apply_easyverein_discounts(self.registration, self.association.id)
        standard = self._discount(DiscountType.STANDARD, "3.00", 103)
        standard.only_reg = False
        standard.save()
        assert _check_discount(standard, self.member, self.run, self.run.event) is None

    def test_percentage(self) -> None:
        """Percentage discounts deduct a share of the ticket price, not their raw value."""
        ticket = self.ticket(event=self.run.event, price=Decimal("80.00"))
        self.registration.ticket = ticket
        self.registration.save()
        self.member_discount.percentage = True
        self.member_discount.save()

        self._link(self.member, ["Hauptverein"])
        apply_easyverein_discounts(self.registration, self.association.id)
        item = AccountingItemDiscount.objects.get(registration=self.registration, disc=self.member_discount)
        assert item.deducted == Decimal("4.00")

    def test_organization_asked_before_locking_the_run(self) -> None:
        """Saving a registration asks EasyVerein its organization before opening the transaction locking the run."""
        module = "larpmanager.utils.registrations.save"
        context = {"association_id": self.association.id}
        with (
            patch(
                "larpmanager.utils.services.easyverein.discount.get_easyverein_orgs", side_effect=InterruptedError
            ) as ask,
            patch(f"{module}.transaction") as mock_transaction,
            self.assertRaises(InterruptedError),
        ):
            save_registration(context, None, self.registration.run, self.registration.run.event, self.registration)
        ask.assert_called_once_with(self.association.id)
        mock_transaction.atomic.assert_not_called()
