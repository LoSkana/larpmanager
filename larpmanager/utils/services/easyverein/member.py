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

"""Synchronization of member data and membership status from EasyVerein."""

from __future__ import annotations

import gettext
import json
import logging
import re
from datetime import date
from functools import cache
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

import phonenumbers
import pycountry
import requests
import urllib3
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import DatabaseError, transaction
from django.utils import timezone
from PIL import Image

from larpmanager.cache.config import (
    get_association_config,
    get_member_config,
    reset_member_configs,
    save_single_config,
    save_single_config_by_id,
)
from larpmanager.models.member import Member, MemberConfig
from larpmanager.utils.larpmanager.tasks import background_auto
from larpmanager.utils.services.easyverein.client import (
    EasyvereinClient,
    EasyvereinError,
    get_easyverein_orgs,
    get_org_client,
    is_easyverein_active,
)
from larpmanager.utils.services.easyverein.login import get_claim_org

logger = logging.getLogger(__name__)

EASYVEREIN_PICTURE_HOST = "easyverein.com"
EASYVEREIN_PICTURE_MAX_SIZE = 5 * 1024 * 1024
EASYVEREIN_PICTURE_TIMEOUT = 10
EASYVEREIN_SYNC_CHUNK = 100
EASYVEREIN_PHONE_REGION = "DE"

# Member fields managed by EasyVerein, locked in the profile when synchronized
EASYVEREIN_LOCKED_FIELDS = (
    "name",
    "surname",
    "nickname",
    "birth_date",
    "residence_address",
    "phone_contact",
    "nationality",
)

# Names of the EasyVerein custom fields read at login, normalized (see _custom_key)
CUSTOM_NICKNAME = ("nickname", "spitzname")
CUSTOM_NATIONALITY = ("nationality", "nationalitaet", "staatsangehoerigkeit", "staatsbuergerschaft", "citizenship")

# Nationality adjectives (German, English) of the countries whose name differs from them
NATIONALITY_ADJECTIVES = {
    "deutsch": "DE",
    "german": "DE",
    "oesterreichisch": "AT",
    "austrian": "AT",
    "schweizerisch": "CH",
    "schweizer": "CH",
    "swiss": "CH",
    "italienisch": "IT",
    "italian": "IT",
    "franzoesisch": "FR",
    "french": "FR",
    "niederlaendisch": "NL",
    "hollaendisch": "NL",
    "dutch": "NL",
    "belgisch": "BE",
    "belgian": "BE",
    "luxemburgisch": "LU",
    "luxembourgish": "LU",
    "daenisch": "DK",
    "danish": "DK",
    "polnisch": "PL",
    "polish": "PL",
    "tschechisch": "CZ",
    "czech": "CZ",
    "spanisch": "ES",
    "spanish": "ES",
    "portugiesisch": "PT",
    "portuguese": "PT",
    "britisch": "GB",
    "british": "GB",
    "englisch": "GB",
    "english": "GB",
    "irisch": "IE",
    "irish": "IE",
    "schwedisch": "SE",
    "swedish": "SE",
    "norwegisch": "NO",
    "norwegian": "NO",
    "finnisch": "FI",
    "finnish": "FI",
    "ungarisch": "HU",
    "hungarian": "HU",
    "slowakisch": "SK",
    "slovak": "SK",
    "slowenisch": "SI",
    "slovenian": "SI",
    "kroatisch": "HR",
    "croatian": "HR",
    "rumaenisch": "RO",
    "romanian": "RO",
    "bulgarisch": "BG",
    "bulgarian": "BG",
    "griechisch": "GR",
    "greek": "GR",
    "tuerkisch": "TR",
    "turkish": "TR",
    "russisch": "RU",
    "russian": "RU",
    "ukrainisch": "UA",
    "ukrainian": "UA",
    "amerikanisch": "US",
    "american": "US",
    "kanadisch": "CA",
    "canadian": "CA",
    "liechtensteinisch": "LI",
}

# Member configs describing the linked EasyVerein member. The url of the picture is not one of them:
# it tells that the portrait comes from EasyVerein, so that the next one can replace it
EASYVEREIN_IDENTITY_CONFIGS = (
    "easyverein_member_id",
    "easyverein_org",
    "easyverein_fields",
    "easyverein_groups",
    "easyverein_join_date",
    "easyverein_resignation_date",
    "easyverein_resigned",
)

EASYVEREIN_MEMBER_QUERY = (
    "{id,joinDate,resignationDate,_profilePicture,memberGroups{start,end,memberGroup{name}},"
    "contactDetails{firstName,familyName,dateOfBirth,street,zip,city,state,country,mobilePhone,privatePhone}}"
)


def get_easyverein_claims(extra_data: dict) -> dict:
    """Merge the ID token and UserInfo claims of an OpenID Connect login.

    UserInfo values win, except when empty (EasyVerein may return a filled
    claim in the ID token and an empty string in UserInfo).
    """
    id_token = extra_data.get("id_token") or {}
    userinfo = extra_data.get("userinfo") or {}
    if not id_token and not userinfo:
        return dict(extra_data)
    merged = dict(id_token)
    for key, value in userinfo.items():
        if value not in (None, "", [], {}) or key not in merged:
            merged[key] = value
    return merged


# Profile values that the API provides with their dates, while the login claims do not
EASYVEREIN_DATED_FIELDS = ("groups", "group_assignments", "join_date", "resignation_date", "resigned")


def _iso_date(value: Any) -> str:
    """Return a date as ISO string, or an empty string."""
    parsed = _parse_date(value)
    return parsed.isoformat() if parsed else ""


def _is_current_period(start: Any, end: Any, today: date | None = None) -> bool:
    """Return whether a period is valid today: start empty or not after today, end empty or after today."""
    today = today or timezone.localdate()
    start_date = _parse_date(start)
    end_date = _parse_date(end)
    return (start_date is None or start_date <= today) and (end_date is None or end_date > today)


def _group_assignments(value: Any) -> list[dict]:
    """Extract the group assignments (name, start, end) from a claim or API value.

    Accepts names, group objects and group assignments. Plain names (as in the login
    claims) carry no dates and count as valid at any time. A member may hold several
    assignments of the same group (e.g. an ended and a new one), so all are kept.
    """
    found: list[dict] = []
    if isinstance(value, str):
        if value.strip():
            found.append({"name": value.strip(), "start": "", "end": ""})
    elif isinstance(value, dict):
        dates = {"start": _iso_date(value.get("start")), "end": _iso_date(value.get("end"))}
        if isinstance(value.get("memberGroup"), dict):
            found.extend({**assignment, **dates} for assignment in _group_assignments(value["memberGroup"]))
        elif value.get("name"):
            found.append({"name": str(value["name"]).strip(), **dates})
    elif isinstance(value, list):
        for entry in value:
            found.extend(_group_assignments(entry))
    unique = {(item["name"], item["start"], item["end"]): item for item in found}
    return [unique[key] for key in sorted(unique)]


def _current_group_names(assignments: list) -> list[str]:
    """Return the names of the group assignments valid today (legacy entries are plain names)."""
    names = set()
    for assignment in assignments:
        if isinstance(assignment, str):
            names.add(assignment)
        elif (
            isinstance(assignment, dict)
            and assignment.get("name")
            and _is_current_period(assignment.get("start"), assignment.get("end"))
        ):
            names.add(str(assignment["name"]))
    return sorted(names)


def _group_names(value: Any) -> list[str]:
    """Extract the names of the groups valid today from a claim or API value."""
    return _current_group_names(_group_assignments(value))


@cache
def _country_codes() -> dict[str, str]:
    """Map lowercase English and German country names to ISO alpha-2 codes."""
    german = gettext.translation("iso3166-1", pycountry.LOCALES_DIR, languages=["de"], fallback=True)
    codes = {}
    for country in pycountry.countries:
        for name in (country.name, getattr(country, "common_name", ""), german.gettext(country.name)):
            if name:
                codes[name.lower()] = country.alpha_2
        codes[country.alpha_2.lower()] = country.alpha_2
    return codes


def _custom_key(name: str) -> str:
    """Normalize the name of a custom field: lowercase letters only, umlauts spelled out."""
    name = name.lower()
    for umlaut, spelled in (("\u00e4", "ae"), ("\u00f6", "oe"), ("\u00fc", "ue"), ("\u00df", "ss")):
        name = name.replace(umlaut, spelled)
    return re.sub(r"[^a-z]", "", name)


def _custom_value(custom: Any, names: tuple[str, ...]) -> str:
    """Return the value of the first custom field with one of the given (normalized) names."""
    if not isinstance(custom, dict):
        return ""
    values = {_custom_key(str(key)): value for key, value in custom.items()}
    for name in names:
        if values.get(name):
            return str(values[name]).strip()
    return ""


def nationality_code(value: str | None) -> str:
    """Return the ISO alpha-2 code of a nationality: a country code or name, or a nationality adjective."""
    if not value:
        return ""
    code = _country_code(value)
    if code:
        return code
    adjective = _custom_key(value)
    for suffix in ("en", "er", "es", "e"):
        if adjective not in NATIONALITY_ADJECTIVES and adjective.endswith(suffix):
            stem = adjective.removesuffix(suffix)
            if stem in NATIONALITY_ADJECTIVES:
                return NATIONALITY_ADJECTIVES[stem]
    return NATIONALITY_ADJECTIVES.get(adjective, "")


def _country_code(name: str | None) -> str:
    """Return the ISO alpha-2 code of a country name, or an empty string."""
    if not name:
        return ""
    return _country_codes().get(name.strip().lower(), "")


def country_name(code: str | None) -> str:
    """Return the German name of a country ISO alpha-2 code, as EasyVerein stores countries."""
    country = pycountry.countries.get(alpha_2=(code or "").upper()) if code else None
    if not country:
        return code or ""
    german = gettext.translation("iso3166-1", pycountry.LOCALES_DIR, languages=["de"], fallback=True)
    return german.gettext(country.name)


@cache
def _subdivision_names(country_code: str) -> list[tuple[str, set[str]]]:
    """Return the subdivisions of a country with their lowercase names in English, German, French and Italian."""
    translations = [
        gettext.translation("iso3166-2", pycountry.LOCALES_DIR, languages=[language], fallback=True)
        for language in ("de", "fr", "it")
    ]
    result = []
    for subdivision in pycountry.subdivisions.get(country_code=country_code) or []:
        names = {subdivision.name.lower(), subdivision.code.lower()}
        names.update(translation.gettext(subdivision.name).lower() for translation in translations)
        result.append((subdivision.code, names))
    return result


def _subdivision_code(country_code: str, name: str | None) -> str:
    """Return the ISO code of a subdivision of a country, or an empty string.

    Matches exact names first, then a unique name starting with the given one (e.g. Bern - Berne).
    """
    if not country_code or not name:
        return ""
    target = name.strip().lower()
    subdivisions = _subdivision_names(country_code)
    for code, names in subdivisions:
        if target in names:
            return code
    prefixed = {code for code, names in subdivisions if any(candidate.startswith(target) for candidate in names)}
    return prefixed.pop() if len(prefixed) == 1 else ""


def _split_street(street: str, suffix: str = "") -> tuple[str, str]:
    """Split a street line into street name and house number."""
    street = (street or "").strip()
    suffix = (suffix or "").strip()
    if suffix and street.endswith(suffix):
        return street[: -len(suffix)].strip(), suffix
    match = re.match(r"^(.*\D)\s+(\d+\s*\w?)$", street)
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return street, suffix


def build_residence_address(data: dict) -> str:
    """Build the pipe-separated residence address used by the member profile.

    Returns an empty string unless all the parts required by the profile form are known.
    """
    country = _country_code(data.get("country"))
    street, number = _split_street(data.get("street") or "", data.get("address_suffix") or "")
    parts = [
        country,
        _subdivision_code(country, data.get("state")),
        str(data.get("city") or "")[:100],
        str(data.get("zip") or "")[:7],
        street[:30],
        number[:10],
    ]
    parts = [part.replace("|", " ").strip() for part in parts]
    if not all(part for index, part in enumerate(parts) if index != 1):
        return ""
    return "|".join(parts)


def _parse_date(value: Any) -> date | None:
    """Parse an ISO date (or datetime) string."""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _phone_number(*candidates: Any) -> str:
    """Return the first valid phone number among the candidates, in E.164 format, or an empty string."""
    for candidate in candidates:
        if not candidate:
            continue
        try:
            number = phonenumbers.parse(str(candidate), EASYVEREIN_PHONE_REGION)
        except phonenumbers.NumberParseException:
            continue
        if phonenumbers.is_valid_number(number):
            return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
    return ""


def profile_from_claims(claims: dict) -> dict:
    """Normalize the EasyVerein OpenID Connect claims into profile data."""
    myself = claims.get("myself") or {}
    custom = claims.get("custom") or {}
    return {
        # sub is the EasyVerein member id, myself.id the id of its contact details
        "member_id": str(claims.get("sub") or ""),
        "org": get_claim_org(claims),
        "contact_id": str(myself.get("id") or ""),
        "name": myself.get("first_name") or claims.get("given_name") or "",
        "surname": myself.get("family_name") or claims.get("family_name") or "",
        "nickname": _custom_value(custom, CUSTOM_NICKNAME),
        "nationality": nationality_code(_custom_value(custom, CUSTOM_NATIONALITY)),
        "birth_date": _parse_date(myself.get("date_of_birth")),
        "residence_address": build_residence_address(myself),
        "phone_contact": _phone_number(myself.get("mobile_phone"), myself.get("private_phone")),
        "groups": _group_names(myself.get("member_groups") or claims.get("groups")),
        "group_assignments": _group_assignments(myself.get("member_groups") or claims.get("groups")),
        "join_date": _iso_date(myself.get("join_date")),
        "resignation_date": _iso_date(myself.get("resignation_date")),
        "resigned": _is_resigned(myself.get("resignation_date")),
        "picture": myself.get("profile_picture") or "",
    }


def profile_from_api(data: dict) -> dict:
    """Normalize an EasyVerein API member into profile data."""
    contact = data.get("contactDetails") or {}
    if not isinstance(contact, dict):
        contact = {}
    return {
        "member_id": str(data.get("id") or ""),
        "name": contact.get("firstName") or "",
        "surname": contact.get("familyName") or "",
        "birth_date": _parse_date(contact.get("dateOfBirth")),
        "residence_address": build_residence_address(contact),
        "phone_contact": _phone_number(contact.get("mobilePhone"), contact.get("privatePhone")),
        "groups": _group_names(data.get("memberGroups")),
        "group_assignments": _group_assignments(data.get("memberGroups")),
        "join_date": _iso_date(data.get("joinDate")),
        "resignation_date": _iso_date(data.get("resignationDate")),
        "resigned": _is_resigned(data.get("resignationDate")),
        "picture": data.get("_profilePicture") or "",
    }


def _is_resigned(resignation_date: Any) -> bool:
    """Return whether a resignation date is reached."""
    parsed = _parse_date(resignation_date)
    return parsed is not None and parsed <= timezone.localdate()


def _fit_field(field: str, value: Any) -> Any:
    """Return the value of a member field, a text cut to the length of the field."""
    return value[: Member._meta.get_field(field).max_length] if isinstance(value, str) else value  # noqa: SLF001


def apply_easyverein_profile(member: Member, profile: dict) -> None:
    """Update the member fields and the EasyVerein status from normalized profile data, all or nothing."""
    try:
        with transaction.atomic():
            _save_easyverein_profile(member, profile)
    except Exception:
        # The values cached meanwhile were not saved
        reset_member_configs(member.id)
        raise


def _save_easyverein_profile(member: Member, profile: dict) -> None:
    """Save the member fields and the EasyVerein configs of a profile."""
    _clear_previous_easyverein_link(member.id, profile)
    changed = False
    managed = set(get_easyverein_managed_fields(member.id))
    for field in EASYVEREIN_LOCKED_FIELDS:
        if field not in profile:
            # Not provided by this source: e.g. the API sync does not read the custom fields
            continue
        value = _fit_field(field, profile[field])
        if not value or (field == "phone_contact" and _phone_taken(member, value)):
            managed.discard(field)
            continue
        managed.add(field)
        if str(getattr(member, field) or "") != str(value):
            setattr(member, field, value)
            changed = True
    if changed:
        member.save()
    save_single_config(member, "easyverein_fields", json.dumps(sorted(managed)))

    if profile.get("member_id"):
        save_single_config(member, "easyverein_member_id", profile["member_id"])
    if profile.get("org"):
        save_single_config(member, "easyverein_org", profile["org"])
    if profile.get("contact_id") and profile.get("org"):
        save_single_config(member, contact_config_name(profile["org"]), profile["contact_id"])
    if "group_assignments" not in profile:
        # Groups and membership come only from the EasyVerein API: without it they are kept as they are
        return
    # Groups and membership are stored with their dates and checked against the current day when used,
    # so that assignments starting or ending later take effect without a new sync
    save_single_config(member, "easyverein_groups", json.dumps(profile.get("group_assignments", [])))
    save_single_config(member, "easyverein_join_date", profile.get("join_date") or "")
    save_single_config(member, "easyverein_resignation_date", profile.get("resignation_date") or "")
    save_single_config(member, "easyverein_resigned", str(bool(profile.get("resigned"))))


def contact_config_name(org: str, suffix: str = "id") -> str:
    """Return the member config name of the EasyVerein contact of a member in an organization.

    Contacts belong to one EasyVerein organization: their ids are kept by organization.
    """
    return f"easyverein_contact_{suffix}_{org}"


def _phone_taken(member: Member, phone: str) -> bool:
    """Return whether another member already has the phone number: it must be unique, deleted members included."""
    return Member.all_objects.filter(phone_contact=phone).exclude(pk=member.pk).exists()


def _lock_easyverein_link(member_id: int, easyverein_id: str) -> bool:
    """Return whether the member is linked to the EasyVerein member, locking the link until the transaction ends."""
    link = MemberConfig.objects.select_for_update().filter(member_id=member_id, name="easyverein_member_id").first()
    return link is not None and link.value == easyverein_id


def _clear_easyverein_data(member_id: int, org: str = "") -> None:
    """Empty the data of the linked EasyVerein member, with its contact in the organization if given.

    Only existing configs are updated, so that it can run while the member is being deleted.
    """
    names = list(EASYVEREIN_IDENTITY_CONFIGS)
    if org:
        names.extend(contact_config_name(org, suffix) for suffix in ("id", "owned", "hash"))
    MemberConfig.objects.filter(member_id=member_id, name__in=names).update(value="")
    reset_member_configs(member_id)
    # Again once the change is visible to the other requests, that may have cached the old values
    transaction.on_commit(lambda: reset_member_configs(member_id))


def unlink_easyverein_member(member_id: int, easyverein_id: str) -> bool:
    """Forget the EasyVerein data of a member, if linked to the given EasyVerein member; return whether it was."""
    with transaction.atomic():
        if not _lock_easyverein_link(member_id, easyverein_id):
            return False
        org = MemberConfig.objects.filter(member_id=member_id, name="easyverein_org").first()
        _clear_easyverein_data(member_id, org.value if org else "")
    return True


def link_easyverein_member(member_id: int, easyverein_id: str, org: str) -> None:
    """Link a member to an EasyVerein member, whose data are read in the background."""
    save_single_config_by_id(Member, member_id, "easyverein_member_id", easyverein_id)
    save_single_config_by_id(Member, member_id, "easyverein_org", org)
    transaction.on_commit(lambda: sync_easyverein_member(member_id))


def _clear_previous_easyverein_link(member_id: int, profile: dict) -> None:
    """Empty the data of the EasyVerein member linked before, when the profile is of another one."""
    linked_id = get_member_config(member_id, "easyverein_member_id")
    linked_org = get_member_config(member_id, "easyverein_org")
    org = profile.get("org") or ""
    if not linked_id or not profile.get("member_id"):
        return
    if linked_id == profile["member_id"] and (not linked_org or not org or linked_org == org):
        return
    # Contacts are kept by organization: that of another one is still valid
    _clear_easyverein_data(member_id, org if org == linked_org else "")


def is_easyverein_linked(member_id: int) -> bool:
    """Return whether the member is linked to an EasyVerein member."""
    return bool(get_member_config(member_id, "easyverein_member_id"))


def is_linked_to_association(member_id: int, association_id: int) -> bool:
    """Return whether the member is linked to a member of the EasyVerein organizations of the association token."""
    if not is_easyverein_linked(member_id):
        return False
    org = get_member_config(member_id, "easyverein_org")
    return bool(org) and org in get_easyverein_orgs(association_id)


def get_easyverein_managed_fields(member_id: int) -> list[str]:
    """Return the profile fields of the member whose value was provided by EasyVerein."""
    try:
        fields = json.loads(get_member_config(member_id, "easyverein_fields") or "[]")
    except (TypeError, ValueError):
        return []
    return [field for field in EASYVEREIN_LOCKED_FIELDS if field in fields] if isinstance(fields, list) else []


def get_easyverein_groups(member_id: int) -> list[str]:
    """Return the EasyVerein group names of a linked member valid today.

    An assignment counts from its start date (included) until its end date (excluded).
    """
    raw = get_member_config(member_id, "easyverein_groups")
    try:
        groups = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return _current_group_names(groups) if isinstance(groups, list) else []


def is_easyverein_active_member(member_id: int) -> bool:
    """Return whether a linked member is a member of the club today.

    The membership must be confirmed by the API, the join date reached and the resignation
    date (if any) still ahead.
    """
    if not is_easyverein_linked(member_id) or get_member_config(member_id, "easyverein_resigned"):
        return False
    # Groups and membership are written only from the API: a member it never confirmed is no member
    if not get_member_config(member_id, "easyverein_groups"):
        return False
    return _is_current_period(
        get_member_config(member_id, "easyverein_join_date"),
        get_member_config(member_id, "easyverein_resignation_date"),
    )


def _configured_groups(association_id: int, config_name: str) -> set[str]:
    """Return the group names set in a comma-separated organization config."""
    value = get_association_config(association_id, config_name) or ""
    return {name.strip().lower() for name in value.split(",") if name.strip()}


def is_easyverein_association_member(member_id: int, association_id: int) -> bool:
    """Return whether the member is an active member of the association in EasyVerein.

    Without configured member groups, every active member of its EasyVerein organizations counts.
    """
    if not is_linked_to_association(member_id, association_id) or not is_easyverein_active_member(member_id):
        return False
    required = _configured_groups(association_id, "easyverein_member_groups")
    if not required:
        return True
    return bool(required & {name.lower() for name in get_easyverein_groups(member_id)})


def is_easyverein_department_member(member_id: int, association_id: int) -> bool:
    """Return whether the member belongs to one of the department groups of the organization."""
    if not is_linked_to_association(member_id, association_id) or not is_easyverein_active_member(member_id):
        return False
    required = _configured_groups(association_id, "easyverein_department_groups")
    return bool(required & {name.lower() for name in get_easyverein_groups(member_id)})


def _portrait_content(member: Member, content: bytes) -> bytes | None:
    """Return a downloaded picture as the JPEG of a portrait, None if too big or not a valid image."""
    if len(content) > EASYVEREIN_PICTURE_MAX_SIZE:
        return None
    # Circular: the upload package imports the registrations, which import easyverein.invoice
    from larpmanager.utils.io.upload.images import normalize_profile_image  # noqa: PLC0415

    try:
        return normalize_profile_image(content)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as err:
        # The image library raises SyntaxError on some broken files
        logger.warning("Ignoring EasyVerein picture of member %s, not a valid image: %s", member.id, err)
        return None


def download_easyverein_picture(member: Member, url: str, client: EasyvereinClient | None) -> None:
    """Store the EasyVerein profile picture as portrait, unless the member uploaded one of their own.

    EasyVerein serves pictures only with an API token (not with the login token of the
    member). The picture is replaced only when the member has no portrait, or the
    current one came from EasyVerein and its URL changed.
    """
    if client is None:
        return
    previous_url = get_member_config(member.id, "easyverein_picture")
    if not url or url == previous_url or (member.profile and not previous_url):
        return
    parsed = urlparse(url)
    if parsed.scheme != "https" or not (
        parsed.netloc == EASYVEREIN_PICTURE_HOST or parsed.netloc.endswith("." + EASYVEREIN_PICTURE_HOST)
    ):
        logger.warning("Ignoring EasyVerein picture on unexpected host: %s", parsed.netloc)
        return

    headers = {"Authorization": f"Bearer {client.token}"}
    try:
        response = client.session.get(url, headers=headers, timeout=EASYVEREIN_PICTURE_TIMEOUT, stream=True)
        response.raise_for_status()
        if not response.headers.get("Content-Type", "").startswith("image/"):
            return
        content = response.raw.read(EASYVEREIN_PICTURE_MAX_SIZE + 1, decode_content=True)
    except (requests.RequestException, urllib3.exceptions.HTTPError) as err:
        # Reading the raw body raises the errors of urllib3
        logger.warning("Cannot download EasyVerein picture of member %s: %s", member.id, err)
        return
    portrait = _portrait_content(member, content)
    if not portrait:
        return

    filename = f"{PurePosixPath(parsed.path).stem or 'easyverein'}.jpg"
    member.profile.save(filename, ContentFile(portrait), save=True)
    save_single_config(member, "easyverein_picture", url)


def _login_client(association_id: int | None, org: str) -> EasyvereinClient | None:
    """Return the client to read a member who logged in: of the login organization if its token reaches them."""
    if association_id and is_easyverein_active(association_id) and org in get_easyverein_orgs(association_id):
        try:
            return EasyvereinClient(association_id, interactive=True)
        except EasyvereinError as err:
            logger.warning("EasyVerein client of association %s not usable: %s", association_id, err)
    return get_org_client(org)


def sync_member_from_login(member: Member, extra_data: dict, association_id: int | None = None) -> None:
    """Synchronize a member with the claims received at an EasyVerein login.

    Groups and membership dates are taken from the API only, never from the claims alone.
    """
    claims = get_easyverein_claims(extra_data)
    profile = profile_from_claims(claims)
    if not profile["member_id"]:
        logger.warning("EasyVerein login of member %s without member id claim", member.id)
        return
    client = _login_client(association_id, profile["org"])
    api_data = fetch_easyverein_member(client, profile["member_id"])
    for field in EASYVEREIN_DATED_FIELDS:
        profile.pop(field, None)
    if api_data:
        api_profile = profile_from_api(api_data)
        for field in EASYVEREIN_DATED_FIELDS:
            profile[field] = api_profile[field]
    apply_easyverein_profile(member, profile)
    download_easyverein_picture(member, profile.get("picture", ""), client)
    if client and not api_data:
        # The login does not wait for a slow EasyVerein: groups and membership are read again in the background
        sync_easyverein_member(member.id)

    # Invoices that could not be issued before (e.g. EasyVerein unreachable) are retried at login
    # Circular: easyverein.invoice imports this module
    from larpmanager.utils.services.easyverein.invoice import sync_member_missing_invoices  # noqa: PLC0415

    sync_member_missing_invoices(member.id)


def fetch_easyverein_member(client: EasyvereinClient | None, easyverein_id: str) -> dict | None:
    """Return a member from the EasyVerein API, or None if not available."""
    if client is None or not easyverein_id:
        return None
    try:
        data = client.get(f"member/{easyverein_id}/", {"query": EASYVEREIN_MEMBER_QUERY})
    except EasyvereinError as err:
        logger.warning("Cannot load EasyVerein member %s: %s", easyverein_id, err)
        return None
    return data if isinstance(data, dict) else None


@background_auto(queue="easyverein", skip_duplicates=True)
def sync_easyverein_member(member_id: int) -> None:
    """Refresh data and status of a linked member from the EasyVerein API."""
    easyverein_id = get_member_config(member_id, "easyverein_member_id")
    org = get_member_config(member_id, "easyverein_org") or ""
    client = get_org_client(org, interactive=False) if easyverein_id else None
    if client:
        _sync_org_members(client, org, [easyverein_id], {easyverein_id: [member_id]})


def sync_easyverein_members() -> int:
    """Refresh data and status of all the linked members from the EasyVerein API.

    Each member is read with a token of their EasyVerein organization; members no longer
    returned by it are marked as resigned. Members without organization, or of organizations
    no token reaches, are skipped.

    Returns:
        Number of members updated.

    """
    links = list(
        MemberConfig.objects.filter(name="easyverein_member_id").exclude(value="").values_list("value", "member_id")
    )
    if not links:
        return 0
    orgs = dict(
        MemberConfig.objects.filter(
            name="easyverein_org", member_id__in=[member_id for _easyverein_id, member_id in links]
        ).values_list("member_id", "value")
    )
    # Several accounts may be linked to the same EasyVerein member
    by_org: dict[str, dict[str, list[int]]] = {}
    for easyverein_id, member_id in links:
        by_org.setdefault(orgs.get(member_id, ""), {}).setdefault(easyverein_id, []).append(member_id)

    updated = 0
    for org, org_links in by_org.items():
        client = get_org_client(org, interactive=False)
        if not client:
            logger.warning("No EasyVerein token reaches organization %r: %s members skipped", org, len(org_links))
            continue
        updated += _sync_org_members(client, org, sorted(org_links), org_links)
    return updated


def _sync_org_members(
    client: EasyvereinClient, org: str, easyverein_ids: list[str], links: dict[str, list[int]]
) -> int:
    """Refresh the members linked to those of one EasyVerein organization; return how many were updated."""
    updated = 0
    for start in range(0, len(easyverein_ids), EASYVEREIN_SYNC_CHUNK):
        chunk = easyverein_ids[start : start + EASYVEREIN_SYNC_CHUNK]
        try:
            results = client.get_all("member", {"id__in": ",".join(chunk), "query": EASYVEREIN_MEMBER_QUERY})
        except EasyvereinError as err:
            logger.warning("EasyVerein member sync of organization %s failed: %s", org, err)
            return updated

        found = set()
        for data in results:
            profile = profile_from_api(data)
            member_ids = links.get(profile["member_id"])
            if not member_ids:
                continue
            found.add(profile["member_id"])
            profile["org"] = org
            for member_id in member_ids:
                updated += _sync_org_member(client, member_id, profile)

        for missing in set(chunk) - found:
            for member in Member.objects.filter(pk__in=links[missing]):
                with transaction.atomic():
                    if _lock_easyverein_link(member.id, missing):
                        save_single_config(member, "easyverein_resigned", "True")
    return updated


def _sync_org_member(client: EasyvereinClient, member_id: int, profile: dict) -> bool:
    """Refresh a linked member; return whether it was updated: one that cannot be saved is logged and skipped."""
    member = Member.objects.filter(pk=member_id).first()
    if not member:
        return False
    try:
        with transaction.atomic():
            if not _lock_easyverein_link(member_id, profile["member_id"]):
                # Disconnected, or linked to another EasyVerein member, while EasyVerein was replying
                return False
            apply_easyverein_profile(member, profile)
        download_easyverein_picture(member, profile.get("picture", ""), client)
    except (DatabaseError, ValidationError, ValueError, OSError):
        logger.exception("EasyVerein sync of member %s failed", member_id)
        return False
    return True
