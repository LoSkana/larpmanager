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
"""S3 storage of the uploaded media files, enabled for the whole installation with LM_S3_BUCKET."""

from __future__ import annotations

from typing import Any

from django.conf import settings as conf_settings
from django.utils.encoding import filepath_to_uri
from storages.backends.s3 import S3Storage
from storages.utils import clean_name


class MediaS3Storage(S3Storage):
    """S3 storage whose file URLs stay under MEDIA_URL.

    The bucket is private: url() returns the stable "/media/<name>" address, which the
    media view answers with a redirect to a short-lived presigned URL. Rendered pages,
    caches and mails therefore never contain an expiring link.
    """

    def url(self, name: str, parameters: Any = None, expire: Any = None, http_method: Any = None) -> str:  # noqa: ARG002
        """Return the stable media URL of the file."""
        return f"{conf_settings.MEDIA_URL}{filepath_to_uri(clean_name(name).lstrip('/'))}"

    def presigned_url(self, name: str, expire: int | None = None, parameters: dict | None = None) -> str:
        """Return a presigned GET URL of the file, valid for expire seconds, with extra request parameters."""
        return super().url(name, parameters=parameters, expire=expire or conf_settings.LM_S3_URL_EXPIRE)
