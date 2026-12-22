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


"""Tests for the player spots check when a registration is saved."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied

from larpmanager.cache.registration_counts import (
    _NON_PLAYER_TIER_COUNTERS,
    count_occupied_spots,
    get_registration_counts,
)
from larpmanager.forms.registration import RegistrationForm
from larpmanager.models.accounting import PaymentStatus, PaymentType
from larpmanager.models.form import RegistrationChoice
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.registrations.capacity import (
    enforce_capacity_under_lock,
    get_remaining_option_spots,
    get_remaining_player_spots,
    get_remaining_ticket_spots,
    get_saved_held_spots,
)
from larpmanager.utils.registrations.context import _register_prepare
from larpmanager.utils.registrations.save import save_registration


class TestRegistrationCapacity(BaseTestCase):
    """Test which registrations take the player spots of an event"""

    def setUp(self) -> None:
        """Create an event with three player spots."""
        super().setUp()
        self.enterContext(patch("larpmanager.mail.registration.my_send_mail"))
        self.run_obj = self.get_run()
        Registration.objects.filter(run=self.run_obj).delete()
        self.run_obj.event.max_pg = 3
        self.run_obj.event.save()
        self.standard = self.ticket(event=self.run_obj.event)
        self.player = self.create_member(user=self.create_user(username="player", email="player@test.it"))

    def _new(self, **kwargs: Any) -> Registration:
        defaults = {"run": self.run_obj, "member": self.player, "ticket": self.standard}
        return Registration(**{**defaults, **kwargs})

    def _other(self, **kwargs: Any) -> Registration:
        member = self.create_member(user=self.create_user(username="other", email="other@test.it"))
        return self.create_registration(member=member, run=self.run_obj, **kwargs)

    def test_own_additionals_take_spots(self) -> None:
        """The additional tickets of the new registration must fit in the event"""
        enforce_capacity_under_lock(self.run_obj, self._new(additionals=2))
        with self.assertRaises(PermissionDenied):
            enforce_capacity_under_lock(self.run_obj, self._new(additionals=3))

    def test_other_additionals_take_spots(self) -> None:
        """The additional tickets of the other registrations are counted"""
        self._other(ticket=self.standard, additionals=2)
        with self.assertRaises(PermissionDenied):
            enforce_capacity_under_lock(self.run_obj, self._new())

    def test_pending_requests_take_no_spot(self) -> None:
        """Pending signup requests leave the spots free"""
        self.run_obj.event.max_pg = 1
        self._other(pending=True)
        enforce_capacity_under_lock(self.run_obj, self._new())

    def test_non_player_ticket_not_limited(self) -> None:
        """Tickets of non player tiers ignore the player spots"""
        self._other(ticket=self.standard, additionals=2)
        staff = self.ticket(event=self.run_obj.event, tier=TicketTier.STAFF, name="Staff", number=2)
        enforce_capacity_under_lock(self.run_obj, self._new(ticket=staff))

    def test_form_reports_too_many_additionals(self) -> None:
        """The form shows an error when the additional tickets do not fit"""
        for additionals, fits in ((2, True), (3, False)):
            with self.subTest(additionals=additionals):
                errors = []
                form = SimpleNamespace(
                    params={"run": self.run_obj},
                    instance=Registration(),
                    add_error=lambda field, message, errors=errors: errors.append((field, message)),
                )
                data = {"ticket": self.standard, "additionals": str(additionals)}
                with patch("larpmanager.forms.registration.get_registration_counts", return_value={}):
                    RegistrationForm._validate_capacity(form, data)
                assert not errors if fits else errors[0][0] == "additionals"

    def _limited_ticket(self, max_available: int) -> Any:
        return self.ticket(event=self.run_obj.event, name="Limited", number=5, max_available=max_available)

    def _limited_option(self) -> tuple[Any, Any]:
        question, option, _unused = self.question_with_options(event=self.run_obj.event)
        option.max_available = 1
        option.save()
        return question, option

    def _choose(self, registration: Registration, question: Any, option: Any) -> None:
        RegistrationChoice.objects.create(registration=registration, question=question, option=option)

    def test_additionals_take_ticket_spots(self) -> None:
        """The additional tickets of the new registration must fit in the ticket limit"""
        limited = self._limited_ticket(2)
        enforce_capacity_under_lock(self.run_obj, self._new(ticket=limited, additionals=1))
        with self.assertRaises(PermissionDenied):
            enforce_capacity_under_lock(self.run_obj, self._new(ticket=limited, additionals=2))

    def test_pending_requests_take_no_ticket_spot(self) -> None:
        """Pending signup requests leave the spots of the ticket free"""
        limited = self._limited_ticket(1)
        self._other(ticket=limited, pending=True)
        enforce_capacity_under_lock(self.run_obj, self._new(ticket=limited))

    def test_edit_checked_only_when_taking_more_spots(self) -> None:
        """A registration over a lowered limit can be saved, but not take more spots"""
        registration = self._other(ticket=self.standard, additionals=2)
        self.run_obj.event.max_pg = 2
        held = get_saved_held_spots(registration.pk)

        enforce_capacity_under_lock(self.run_obj, registration, held)
        registration.additionals = 1
        enforce_capacity_under_lock(self.run_obj, registration, held)
        registration.additionals = 3
        with self.assertRaises(PermissionDenied):
            enforce_capacity_under_lock(self.run_obj, registration, held)

    def test_edit_counts_own_spots_once(self) -> None:
        """An edit can fill the spots left, the ones already held are not counted twice"""
        registration = self._other(ticket=self.standard, additionals=1)
        held = get_saved_held_spots(registration.pk)
        registration.additionals = 2
        enforce_capacity_under_lock(self.run_obj, registration, held)

    def test_edit_to_full_ticket(self) -> None:
        """Switching to a sold out ticket is refused"""
        limited = self._limited_ticket(1)
        self._other(ticket=limited)
        registration = self.create_registration(member=self.player, run=self.run_obj, ticket=self.standard)
        held = get_saved_held_spots(registration.pk)
        registration.ticket = limited
        with self.assertRaises(PermissionDenied):
            enforce_capacity_under_lock(self.run_obj, registration, held)

    def test_option_limit(self) -> None:
        """A sold out option is refused if newly chosen, and kept if already held"""
        question, option = self._limited_option()
        self._choose(self._other(ticket=self.standard), question, option)
        registration = self.create_registration(member=self.player, run=self.run_obj, ticket=self.standard)
        held = get_saved_held_spots(registration.pk)
        enforce_capacity_under_lock(self.run_obj, registration, held)

        self._choose(registration, question, option)
        with self.assertRaises(PermissionDenied):
            enforce_capacity_under_lock(self.run_obj, registration, held)
        enforce_capacity_under_lock(self.run_obj, registration, get_saved_held_spots(registration.pk))

    def test_option_takes_one_spot_with_additionals(self) -> None:
        """An option takes one spot for each registration, whatever the additional tickets"""
        question, option = self._limited_option()
        registration = self.create_registration(
            member=self.player, run=self.run_obj, ticket=self.standard, additionals=2
        )
        self._choose(registration, question, option)
        enforce_capacity_under_lock(self.run_obj, registration)

    def _save(self, registration: Registration | None, question: Any = None, option: Any = None, **data: Any) -> Any:
        """Save the registration as the player form does."""

        def save_questions(saved: Registration, **_kwargs: Any) -> None:
            if option:
                self._choose(saved, question, option)

        form = SimpleNamespace(cleaned_data=data, save_registration_questions=save_questions)
        event = self.run_obj.event
        context = {
            "member": self.player,
            "association_id": event.association_id,
            "features": {},
            "tot_payed": 0,
            "run": self.run_obj,
            "event": event,
        }
        return save_registration(context, form, self.run_obj, event, registration)

    def test_save_enforces_limits_on_new_and_edited(self) -> None:
        """Saving refuses the spots over the limit and leaves the stored registration unchanged"""
        with self.assertRaises(PermissionDenied):
            self._save(None, ticket=self.standard, additionals="3")
        assert not Registration.objects.filter(run=self.run_obj).exists()

        registration = self._save(None, ticket=self.standard, additionals="1")
        with self.assertRaises(PermissionDenied):
            self._save(Registration.objects.get(pk=registration.pk), ticket=self.standard, additionals="3")
        assert Registration.objects.get(pk=registration.pk).additionals == 1

        self._save(Registration.objects.get(pk=registration.pk), ticket=self.standard, additionals="2")
        assert Registration.objects.get(pk=registration.pk).additionals == 2

    def test_submitted_payment_keeps_limits(self) -> None:
        """A registration with a payment awaiting confirmation holds its spots, and can't exceed the limits"""
        registration = self._save(None, ticket=self.standard, additionals="1")
        self.payment_invoice(
            member=self.player, idx=registration.id, typ=PaymentType.REGISTRATION, status=PaymentStatus.SUBMITTED
        ).save()

        for additionals, fits in (("3", False), ("2", True)):
            with self.subTest(additionals=additionals):
                edited = Registration.objects.get(pk=registration.pk)
                context = {"features": {}}
                _register_prepare(context, edited)
                assert context["payment_lock"] is True
                if fits:
                    self._save(edited, ticket=self.standard, additionals=additionals)
                else:
                    with self.assertRaises(PermissionDenied):
                        self._save(edited, ticket=self.standard, additionals=additionals)

        stored = Registration.objects.get(pk=registration.pk)
        assert (stored.additionals, stored.pending) == (2, False)

    def test_save_enforces_option_limit(self) -> None:
        """Saving refuses a sold out option, together with its answer"""
        question, option = self._limited_option()
        self._choose(self._other(ticket=self.standard), question, option)
        with self.assertRaises(PermissionDenied):
            self._save(None, question, option, ticket=self.standard)
        assert RegistrationChoice.objects.filter(option=option).count() == 1

    def test_form_validates_edits(self) -> None:
        """The form of a saved registration shows an error only when it takes more spots than those left"""
        registration = self._other(ticket=self.standard, additionals=1)
        get_registration_counts(self.run_obj.id, self.run_obj.event_id, reset_cache=True)
        for additionals, fits in ((0, True), (2, True), (3, False)):
            with self.subTest(additionals=additionals):
                add_error = Mock()
                form = SimpleNamespace(params={"run": self.run_obj}, instance=registration, add_error=add_error)
                RegistrationForm._validate_capacity(form, {"ticket": self.standard, "additionals": str(additionals)})
                assert add_error.called != fits

    def test_cached_counts_equal_locked_counts(self) -> None:
        """The spots shown are the same enforced when saving"""
        self.run_obj.event.max_pg = 10
        limited = self._limited_ticket(5)
        question, option = self._limited_option()
        self._choose(self._other(ticket=limited, additionals=2), question, option)
        waiting = self.ticket(event=self.run_obj.event, tier=TicketTier.WAITING, name="Waiting", number=6)
        for number, values in enumerate(
            ({"ticket": self.standard}, {"ticket": waiting}, {"ticket": None}, {"ticket": limited, "pending": True})
        ):
            member = self.create_member(user=self.create_user(username=f"m{number}", email=f"m{number}@test.it"))
            self.create_registration(member=member, run=self.run_obj, **values)

        cached = get_registration_counts(self.run_obj.id, self.run_obj.event_id, reset_cache=True)
        locked = count_occupied_spots(self.run_obj.id)
        assert {key: cached[key] for key in locked} == locked
        for counts in (cached, locked):
            assert get_remaining_player_spots(self.run_obj, counts) == 6
            assert get_remaining_ticket_spots(limited.id, 5, counts) == 2
            assert get_remaining_option_spots(option.id, 1, counts) == 0

    def test_every_non_player_tier_has_a_counter(self) -> None:
        """The tiers counted apart are those that do not take player spots"""
        assert set(_NON_PLAYER_TIER_COUNTERS) == TicketTier.non_player_tiers()
