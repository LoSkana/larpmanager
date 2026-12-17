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

from django.conf import settings as conf_settings
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist

from larpmanager.models.association import AssociationSkin
from larpmanager.utils.core.installation import default_mail_sender
from larpmanager.utils.larpmanager.versions import LATEST_AVAILABLE_VERSION

SKIN_DOMAINS_KEY = "skin_domains"


def clear_skin_cache(domain: str) -> None:
    """Clear cached skin data of a domain and the list of skin domains."""
    cache.delete(cache_skin_key(domain))
    cache.delete(SKIN_DOMAINS_KEY)


def on_association_skin_pre_save_clear_old_domain(instance: AssociationSkin) -> None:
    """Clear the cached skin data of the previous domain when it changes."""
    if not instance.pk:
        return
    previous_domain = AssociationSkin.objects.filter(pk=instance.pk).values_list("domain", flat=True).first()
    if previous_domain is not None and previous_domain != instance.domain:
        clear_skin_cache(previous_domain)


def get_skin_domains() -> list[str]:
    """Return the domains of all the skins, longest first."""
    domains = cache.get(SKIN_DOMAINS_KEY)
    if domains is None:
        domains = sorted(
            AssociationSkin.objects.exclude(domain="").values_list("domain", flat=True), key=len, reverse=True
        )
        cache.set(SKIN_DOMAINS_KEY, domains, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)
    return domains


def split_host(host: str) -> tuple[str, str]:
    """Split a request host into subdomain (first label) and base domain.

    The base domain is the longest skin domain the host belongs to, so skins can
    live on nested domains (e.g. ``events.example.org``); otherwise it is made
    of the last two labels.
    """
    host = host.split(":", maxsplit=1)[0].lower()
    subdomain = host.split(".")[0]
    for domain in get_skin_domains():
        if host == domain or host.endswith(f".{domain}"):
            return subdomain, domain
    return subdomain, ".".join(host.split(".")[-2:])


def get_host_base_domain(host: str) -> str:
    """Return the base domain of a host (see ``split_host``), keeping its port."""
    host_without_port, _sep, port = host.partition(":")
    base_domain = split_host(host_without_port)[1] if "." in host_without_port else host_without_port
    return f"{base_domain}:{port}" if port else base_domain


def cache_skin_key(domain: str) -> str:
    """Return cache key for skin."""
    return f"skin_{domain}"


def get_cache_skin(skin_identifier: str) -> dict | None:
    """Get cached skin data or initialize if not found.

    Args:
        skin_identifier: Skin identifier string.

    Returns:
        Cached skin data dictionary or None if initialization fails.

    """
    # Generate cache key for the skin
    cache_key = cache_skin_key(skin_identifier)
    cached_skin_data = cache.get(cache_key)

    # Initialize cache if not found
    if cached_skin_data is None:
        cached_skin_data = init_cache_skin(skin_identifier)
        if not cached_skin_data:
            return None
        # Cache the result for one day
        cache.set(cache_key, cached_skin_data, timeout=conf_settings.CACHE_TIMEOUT_1_DAY)
    return cached_skin_data


def init_cache_skin(domain: str) -> dict | None:
    """Initialize skin cache data for a given domain.

    Retrieves the AssociationSkin object for the specified domain and builds
    a standardized skin configuration dictionary with default values and
    skin-specific data.

    Args:
        domain (str): Domain name to lookup skin configuration for.

    Returns:
        dict | None: Skin configuration dictionary containing skin metadata
            and styling information, or None if no skin found for domain.

    Raises:
        ObjectDoesNotExist: When no AssociationSkin exists for the domain.

    """
    try:
        # Lookup skin configuration by domain
        association_skin = AssociationSkin.objects.get(domain=domain)
    except ObjectDoesNotExist:
        # Return None if no skin configuration exists for this domain
        return None

    # Build standardized skin configuration dictionary
    # with default LarpManager branding and skin-specific data
    return {
        "id": 0,
        "name": association_skin.name,
        "shuttle": [],
        "features": [],
        # Default CSS configuration
        "css_code": "main",
        "slug": "lm",
        # Default LarpManager branding assets
        "logo": "https://larpmanager.com/static/lm_logo.png",
        "main_mail": default_mail_sender()[0] or "info@larpmanager.com",
        "favicon": "https://larpmanager.com/static/lm_fav.png",
        # Domain and skin identification
        "base_domain": domain,
        "skin_id": association_skin.id,
        "assoc_version": LATEST_AVAILABLE_VERSION,
        "footer": "",
    }
