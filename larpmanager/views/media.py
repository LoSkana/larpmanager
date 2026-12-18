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
from typing import TYPE_CHECKING, Any

from django.core.files.storage import default_storage
from django.http import FileResponse, Http404, HttpResponseRedirect

from larpmanager.utils.io.media import S3_CACHE_DIR, is_backup_name, local_media_path

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse

# Browsers may reuse the redirect for a while, well within the lifetime of the presigned URL
MEDIA_REDIRECT_MAX_AGE = 300

# Stylesheets and fonts are served from the site's own origin instead of redirecting to the
# bucket: the Content-Security-Policy allows them only from 'self' (and fonts would need CORS).
SAME_ORIGIN_EXTENSIONS = {".css", ".woff", ".woff2", ".ttf", ".otf", ".eot"}
SAME_ORIGIN_MAX_AGE = 3600

# Uploaded files the browser may render inline, as the $media_disposition map of the web server;
# anything else is downloaded (stylesheets and fonts are still loaded by the pages)
INLINE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".bmp",
    ".ico",
    ".pdf",
    ".mp3",
    ".mp4",
    ".webm",
    ".ogg",
    ".wav",
    ".ttf",
    ".otf",
    ".woff",
    ".woff2",
}

# Uploaded files must never run scripts on the organization domain
MEDIA_CSP = "sandbox; default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'"


def _is_inline(name: str) -> bool:
    """Return whether the file may be shown inline by the browser."""
    return PurePosixPath(name).suffix.lower() in INLINE_EXTENSIONS


def _file_response(file: Any, name: str, max_age: int | None = None) -> FileResponse:
    """Return a streamed media file with the security headers of uploaded files."""
    content_type, _encoding = mimetypes.guess_type(name)
    response = FileResponse(
        file,
        content_type=content_type or "application/octet-stream",
        as_attachment=not _is_inline(name),
        filename=PurePosixPath(name).name,
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = MEDIA_CSP
    if max_age:
        response["Cache-Control"] = f"public, max-age={max_age}"
    return response


def media_file(request: HttpRequest, name: str) -> HttpResponse:  # noqa: ARG001
    """Serve a media file: from the local media root if present, else by redirect to S3.

    Generated files (PDFs, QR codes, caches) stay in the local media root, uploads live in the
    private bucket and are answered with a redirect to a short-lived presigned URL. Like the
    local media folder served by the web server, the files are reachable by whoever knows the name,
    with the same security headers.
    """
    parts = name.split("/")
    # Parent references, the local cache and the copies of replaced files are never served
    if not name or ".." in parts or parts[0] == S3_CACHE_DIR or is_backup_name(name):
        msg = "File not found"
        raise Http404(msg)

    local_path = local_media_path(name)
    if local_path:
        return _file_response(local_path.open("rb"), local_path.name)

    presigned_url = getattr(default_storage, "presigned_url", None)
    if presigned_url is None:
        msg = "File not found"
        raise Http404(msg)

    if PurePosixPath(name).suffix.lower() in SAME_ORIGIN_EXTENSIONS:
        if not default_storage.exists(name):
            msg = "File not found"
            raise Http404(msg)
        return _file_response(default_storage.open(name, "rb"), name, SAME_ORIGIN_MAX_AGE)

    # Files not shown inline are downloaded also from the bucket
    parameters = None if _is_inline(name) else {"ResponseContentDisposition": "attachment"}
    response = HttpResponseRedirect(presigned_url(name, parameters=parameters))
    response["Cache-Control"] = f"private, max-age={MEDIA_REDIRECT_MAX_AGE}"
    return response
