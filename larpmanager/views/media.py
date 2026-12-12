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
"""Serve the uploaded media files when they are stored on S3."""

from __future__ import annotations

import mimetypes
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from django.core.files.storage import default_storage
from django.http import FileResponse, Http404, HttpResponseRedirect

from larpmanager.utils.io.media import S3_CACHE_DIR, local_media_path

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse

# Browsers may reuse the redirect for a while, well within the lifetime of the presigned URL
MEDIA_REDIRECT_MAX_AGE = 300

# Stylesheets and fonts are served from the site's own origin instead of redirecting to the
# bucket: the Content-Security-Policy allows them only from 'self' (and fonts would need CORS).
SAME_ORIGIN_EXTENSIONS = {".css", ".woff", ".woff2", ".ttf", ".otf", ".eot"}
SAME_ORIGIN_MAX_AGE = 3600


def media_file(request: HttpRequest, name: str) -> HttpResponse:  # noqa: ARG001
    """Serve a media file: from the local media root if present, else by redirect to S3.

    Generated files (PDFs, QR codes, caches) stay in the local media root, uploads live in the
    private bucket and are answered with a redirect to a short-lived presigned URL. Like the
    local media folder served by the web server, the files are reachable by whoever knows the name.
    """
    if not name or ".." in name.split("/") or name.startswith(S3_CACHE_DIR + "/"):
        msg = "File not found"
        raise Http404(msg)

    local_path = local_media_path(name)
    if local_path:
        content_type, _encoding = mimetypes.guess_type(local_path.name)
        return FileResponse(local_path.open("rb"), content_type=content_type or "application/octet-stream")

    presigned_url = getattr(default_storage, "presigned_url", None)
    if presigned_url is None:
        msg = "File not found"
        raise Http404(msg)

    if PurePosixPath(name).suffix.lower() in SAME_ORIGIN_EXTENSIONS:
        if not default_storage.exists(name):
            msg = "File not found"
            raise Http404(msg)
        content_type, _encoding = mimetypes.guess_type(name)
        response = FileResponse(
            default_storage.open(name, "rb"), content_type=content_type or "application/octet-stream"
        )
        response["Cache-Control"] = f"public, max-age={SAME_ORIGIN_MAX_AGE}"
        return response

    response = HttpResponseRedirect(presigned_url(name))
    response["Cache-Control"] = f"private, max-age={MEDIA_REDIRECT_MAX_AGE}"
    return response
