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

"""Storage of the static files, served under a name holding the hash of their content."""

from typing import Any

from django.contrib.staticfiles.storage import ManifestStaticFilesStorage


class HashedStaticFilesStorage(ManifestStaticFilesStorage):
    """Add the content hash to the names of the static files, so that browsers never use an outdated copy.

    A file that is missing, or not collected yet, keeps its plain name instead of raising an error:
    vendor files may refer to others not distributed with them.
    """

    def hashed_name(self, name: str, content: Any = None, filename: str | None = None) -> str:
        """Return the name with the content hash, or the plain name if the file does not exist."""
        try:
            return super().hashed_name(name, content, filename)
        except ValueError:
            return name

    def stored_name(self, name: str) -> str:
        """Return the name found in the manifest, or the plain name if it is not there."""
        try:
            return super().stored_name(name)
        except ValueError:
            return name
