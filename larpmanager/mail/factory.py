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

"""Factory for selecting appropriate email backend."""

import logging

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist

from larpmanager.cache.config import get_event_config
from larpmanager.mail.backends import DefaultEmailBackend, EmailBackend, SESEmailBackend, SMTPEmailBackend
from larpmanager.models.association import Association
from larpmanager.models.event import Run
from larpmanager.utils.services.secrets import decrypt_association_secret, decrypt_secret

logger = logging.getLogger(__name__)


class EmailConnectionFactory:
    """Factory for selecting appropriate email backend based on configuration priority."""

    @staticmethod
    def get_backend(association_id: int | None = None, run_id: int | None = None) -> EmailBackend:
        """Return appropriate email backend following priority order."""
        # Priority 1: Event-level custom SMTP
        if run_id:
            event_smtp_config = _get_event_smtp_config(run_id)
            if event_smtp_config:
                logger.debug("Using event-level SMTP for run_id=%s", run_id)
                return SMTPEmailBackend(event_smtp_config)

        # Priority 2: Association-level custom SMTP
        if association_id:
            assoc_smtp_config = _get_association_smtp_config(association_id)
            if assoc_smtp_config:
                logger.debug("Using association-level SMTP for association_id=%s", association_id)
                return SMTPEmailBackend(assoc_smtp_config)

        # Priority 3: Global Amazon SES
        if _is_ses_configured():
            logger.debug("Using Amazon SES backend")
            return SESEmailBackend()

        # Priority 4: Django default backend
        logger.debug("Using Django default email backend")
        return DefaultEmailBackend()


def _get_event_smtp_config(run_id: int) -> dict | None:
    """Get event-level SMTP configuration.

    Args:
        run_id: Run ID to fetch configuration for

    Returns:
        Dict with SMTP config or None if not configured
    """
    try:
        run = Run.objects.get(pk=run_id)
        event = run.event

        cache_context = {}

        # Check if event has custom SMTP host user configured
        host_user = get_event_config(
            event.id,
            "mail_server_host_user",
            context=cache_context,
            bypass_cache=True,
        )

        if not host_user:
            return None

        # Return SMTP configuration
        return {
            "host": get_event_config(
                event.id,
                "mail_server_host",
                context=cache_context,
                bypass_cache=True,
            ),
            "port": get_event_config(
                event.id,
                "mail_server_port",
                context=cache_context,
                bypass_cache=True,
            ),
            "username": host_user,
            "password": decrypt_secret(
                event.association_id,
                get_event_config(
                    event.id,
                    "mail_server_host_password",
                    context=cache_context,
                    bypass_cache=True,
                ),
            ),
            "use_tls": get_event_config(
                event.id,
                "mail_server_use_tls",
                context=cache_context,
                bypass_cache=True,
            ),
        }

    except ObjectDoesNotExist:
        logger.warning("Run with id=%s not found", run_id)
        return None


def _get_association_smtp_config(association_id: int) -> dict | None:
    """Get association-level SMTP configuration.

    Args:
        association_id: Association ID to fetch configuration for

    Returns:
        Dict with SMTP config or None if not configured
    """
    try:
        association = Association.objects.get(pk=association_id)

        # Check if association has custom SMTP host user configured
        host_user = association.get_config("mail_server_host_user", bypass_cache=True)

        if not host_user:
            return None

        # Return SMTP configuration
        return {
            "host": association.get_config("mail_server_host", bypass_cache=True),
            "port": association.get_config("mail_server_port", bypass_cache=True),
            "username": host_user,
            "password": decrypt_association_secret(association_id, "mail_server_host_password", bypass_cache=True),
            "use_tls": association.get_config("mail_server_use_tls", bypass_cache=True),
        }

    except ObjectDoesNotExist:
        logger.warning("Association with id=%s not found", association_id)
        return None


def _is_ses_configured() -> bool:
    """Check if Amazon SES is configured in settings.

    Returns:
        True if all required SES settings are present, False otherwise
    """
    return all(
        [
            getattr(settings, "AWS_SES_ACCESS_KEY_ID", None),
            getattr(settings, "AWS_SES_SECRET_ACCESS_KEY", None),
            getattr(settings, "AWS_SES_REGION_NAME", None),
        ]
    )
