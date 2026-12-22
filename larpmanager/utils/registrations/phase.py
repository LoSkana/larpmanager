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

"""Registration phase of a run: the single place deciding whether, and how, it accepts registrations."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any

from django.utils import timezone
from django.utils.translation import gettext as _

from larpmanager.models.event import DevelopStatus, RegistrationStatus
from larpmanager.utils.core.common import format_datetime, get_time_diff_today
from larpmanager.utils.registrations.availability import registration_available

if TYPE_CHECKING:
    from larpmanager.models.event import Run


class RegistrationPhase(StrEnum):
    """Phase of the registrations of a run."""

    EXTERNAL = "external"
    PREREGISTER = "preregister"
    NOT_SET = "not_set"
    FUTURE = "future"
    PRIMARY = "primary"
    FILLER = "filler"
    WAITING = "waiting"
    SOLD_OUT = "sold_out"
    CLOSED = "closed"
    CONCLUDED = "concluded"


# Phases with spots that can be taken, in order of preference
AVAILABLE_PHASES = (RegistrationPhase.PRIMARY, RegistrationPhase.FILLER, RegistrationPhase.WAITING)


def get_registration_phase(run: Run, availability: dict | None = None) -> tuple[RegistrationPhase, Any]:
    """Decide the registration phase of a run.

    Args:
        run: Run to check
        availability: Dictionary already filled by registration_available, computed only if needed when missing

    Returns:
        Tuple of the phase and its additional value: the link for EXTERNAL, the opening datetime for FUTURE,
        the remaining spots (None if unlimited or plentiful) for the available phases, None for the others

    """
    if run.development in (DevelopStatus.DONE, DevelopStatus.CANC) or (run.end and get_time_diff_today(run.end) < 0):
        return RegistrationPhase.CONCLUDED, None

    fixed_phases = {
        RegistrationStatus.EXTERNAL: (RegistrationPhase.EXTERNAL, run.register_link),
        RegistrationStatus.PRE: (RegistrationPhase.PREREGISTER, None),
        RegistrationStatus.CLOSED: (RegistrationPhase.CLOSED, None),
    }
    if run.registration_status in fixed_phases:
        return fixed_phases[run.registration_status]

    if run.registration_status == RegistrationStatus.FUTURE:
        if not run.registration_open:
            return RegistrationPhase.NOT_SET, None
        if run.registration_open > timezone.now():
            return RegistrationPhase.FUTURE, run.registration_open

    # Without a closing date, registrations never close
    if (
        run.registration_status == RegistrationStatus.CLOSING
        and run.registration_open
        and run.registration_open <= timezone.now()
    ):
        return RegistrationPhase.CLOSED, None

    return _get_available_phase(run, availability)


def _get_available_phase(run: Run, availability: dict | None) -> tuple[RegistrationPhase, Any]:
    """Return the phase given by the spots left in a run with open registrations, with their number."""
    if availability is None:
        availability = {}
        registration_available(run, {}, availability)

    for phase in AVAILABLE_PHASES:
        if phase in availability:
            return phase, availability.get("count")

    return RegistrationPhase.SOLD_OUT, None


def get_registration_phase_label(phase: RegistrationPhase, value: Any = None) -> str:
    """Return the localized description of a registration phase shown to organizers."""
    if phase == RegistrationPhase.FUTURE:
        return _("Registrations opening on: %(date)s") % {"date": timezone.localtime(value).strftime(format_datetime)}

    labels = {
        RegistrationPhase.EXTERNAL: _("Registrations on external link"),
        RegistrationPhase.PREREGISTER: _("Pre-registration active"),
        RegistrationPhase.NOT_SET: _("Registrations opening not set"),
        RegistrationPhase.PRIMARY: _("Registrations open"),
        RegistrationPhase.FILLER: _("Reserve registrations"),
        RegistrationPhase.WAITING: _("Waiting list registrations"),
    }
    return labels.get(phase, _("Registration closed"))
