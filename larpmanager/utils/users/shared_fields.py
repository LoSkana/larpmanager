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

"""Profile fields shared by each member with each association.

The profile is one for the whole platform: an association reads only the fields that
the member confirmed on its own profile page.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from larpmanager.models.member import Member, Membership

if TYPE_CHECKING:
    from collections.abc import Iterable

# Profile fields readable by an association only when shared with it
SHARED_PROFILE_FIELDS = (
    "pronoun",
    "social_contact",
    "first_aid",
    "diet",
    "safety",
    "accessibility",
    "presentation",
    "birth_date",
    "birth_place",
    "birth_province",
    "nationality",
    "document_type",
    "document",
    "document_issued",
    "document_expiration",
    "fiscal_code",
    "phone_contact",
    "legal_name",
    "gender",
    "residence_address",
)


def get_shared_fields(member_ids: Iterable[int], association_id: int) -> dict[int, set[str]]:
    """Return the names of the fields shared with the association, by member id."""
    return {
        member_id: set(shared_fields.split(","))
        for member_id, shared_fields in Membership.objects.filter(
            association_id=association_id, member_id__in=member_ids
        ).values_list("member_id", "shared_fields")
    }


def hide_unshared_fields(
    members: Iterable[Member], association_id: int, field_names: Iterable[str] = SHARED_PROFILE_FIELDS
) -> None:
    """Empty, on the given instances, the fields not shared with the association.

    The instances must only be shown afterwards, never saved.
    """
    members = list(members)
    shared_fields = get_shared_fields({member.id for member in members}, association_id)
    for member in members:
        for field_name in field_names:
            if field_name not in shared_fields.get(member.id, ()):
                empty = None if Member._meta.get_field(field_name).null else ""  # noqa: SLF001  # Django model metadata
                setattr(member, field_name, empty)
