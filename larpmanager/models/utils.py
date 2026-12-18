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
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import random
import re
import secrets
import shutil
import string
from datetime import timedelta
from decimal import Decimal
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from cryptography.fernet import Fernet
from django.conf import settings as conf_settings
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import FileField, QuerySet, Sum
from django.utils import timezone
from django.utils.deconstruct import deconstructible
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from larpmanager.cache.basic import get_run_basic_cache
from larpmanager.utils.io.media import (
    BACKUP_DIR,
    copy_stored_file,
    delete_empty_dirs,
    delete_old_cached_media,
    delete_old_stored_backups,
    organization_path,
    s3_enabled,
    strip_organization_prefix,
)
from larpmanager.utils.security import normalize_filename

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    from larpmanager.models.association import Association

logger = logging.getLogger(__name__)


def generate_id(id_length: Any) -> Any:
    """Generate a cryptographically secure random alphanumeric ID string."""
    return "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(id_length))


_UPLOAD_ID_PREFIX = re.compile(r"^[a-z0-9]{16}_")


_UPLOAD_STEM_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


def upload_storage_name(folder: str, filename: str) -> str:
    """Return a random storage path for an uploaded file, keeping a sanitized stem and lowercase extension.

    The extension must have been checked by the form validators; the stem is kept only for display.
    """
    path = Path(normalize_filename(filename))
    stem = _UPLOAD_STEM_UNSAFE.sub("-", path.stem).strip("-")[:80] or "file"
    extension = _UPLOAD_STEM_UNSAFE.sub("", path.suffix.lower())
    name = f"{generate_id(16)}_{stem}"
    if extension:
        name = f"{name}.{extension}"
    return f"{folder}/{name}"


def display_filename(stored_path: str) -> str:
    """Return the original filename for a stored path, stripping the random id prefix.

    Uploaded files are stored as "<16-char generate_id>_<original filename>" to avoid
    collisions; this strips that prefix back off for display to the user.
    """
    name = Path(stored_path).name
    return _UPLOAD_ID_PREFIX.sub("", name)


def decimal_to_str(decimal_value: Decimal) -> str:
    """Convert decimal to string with .00 removed."""
    # Convert decimal to string representation
    string_representation = str(decimal_value)
    # Remove trailing .00 for cleaner display of whole numbers
    return string_representation.replace(".00", "")


def get_option_form_text(option: dict, currency_symbol: str | None = None, event_association: Any = None) -> str:
    """Generate form display text for an option dict or ORM object.

    Args:
        option: Option dict or ORM object with name and price fields
        currency_symbol: Currency symbol to append to price (optional)
        event_association: Association object to get currency from (optional)

    Returns:
        Formatted text with name and optional price

    """
    # Get name and price from dict or ORM object
    name = option["name"] if isinstance(option, dict) else option.name
    price = option.get("price", 0) if isinstance(option, dict) else option.price

    formatted_text = name

    # Append formatted price with currency symbol if applicable
    if price and ((isinstance(price, Decimal) and price > 0) or (isinstance(price, (int, float)) and price > 0)):
        if not currency_symbol and event_association:
            currency_symbol = event_association.get_currency_symbol()
        if currency_symbol:
            formatted_text += f" ({decimal_to_str(price)}{currency_symbol})"

    return formatted_text


def slug_url_validator(val: Any) -> None:
    """Validate that string contains only lowercase alphanumeric characters."""
    if not val.islower() or not val.isalnum():
        raise ValidationError(_("Only lowercase characters and numbers are allowed, no spaces or symbols"))


def remove_non_ascii(text: str) -> str:
    """Remove non-ASCII characters from text."""
    # Define ASCII boundary (characters 0-127)
    max_ascii = 128

    # Filter characters using generator expression for memory efficiency
    return "".join(char for char in text if ord(char) < max_ascii)


def my_uuid_miny() -> Any:
    """Generate tiny UUID with letter prefix and 4 characters."""
    return random.choice(string.ascii_letters) + my_uuid(4)  # noqa: S311


def my_uuid_short() -> Any:
    """Generate short UUID string of 12 characters."""
    return my_uuid(12)


def my_uuid(length: int | None = 32) -> str:
    """Generate a UUID of specified length."""
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def download_d(session: Any) -> Any:
    """Alias for download function."""
    return download(session)


def download(url: str) -> str:
    """Extract media path from URL if present, otherwise return original URL."""
    s = url
    # Find the last occurrence of "/media/" in the URL
    p = s.rfind("/media/")
    # If "/media/" is found, extract the path from that point
    if p >= 0:
        url = s[p:]
    return url


def safe_image_url(image_file: Any) -> str:
    """Return the url of an image or of its generated version, empty if the source file is missing."""
    try:
        return image_file.url if image_file else ""
    except (OSError, ValueError):
        return ""


def safe_image_size(image_file: Any) -> tuple[int | None, int | None]:
    """Return width and height of an image or of its generated version, None if the source file is missing."""
    try:
        return (image_file.width, image_file.height) if image_file else (None, None)
    except (OSError, ValueError):
        return None, None


def show_thumb(height: int, image_url: str) -> SafeString:
    """Generate HTML img tag for thumbnail display."""
    return format_html('<img height="{}" src="{}" />', height, image_url)


def get_attr(obj: object, attr_name: str) -> str | None:
    """Get attribute value from object, returning None if missing or empty string if falsy.

    Args:
        obj: Object to get attribute from
        attr_name: Name of the attribute to retrieve

    Returns:
        Attribute value if truthy, empty string if falsy, None if missing

    """
    # Check if object has the requested attribute
    if not hasattr(obj, attr_name):
        return None

    # Get the attribute value
    attr_value = getattr(obj, attr_name)

    # Return value if truthy, otherwise empty string
    if attr_value:
        return attr_value
    return ""


def get_sum(queryset: QuerySet) -> Decimal | int:
    """Sum the 'value' field from a queryset, returning 0 if empty or None."""
    aggregation_result = queryset.aggregate(Sum("value"))
    # Return 0 if result is None, missing key, or has None value
    if not aggregation_result or "value__sum" not in aggregation_result or not aggregation_result["value__sum"]:
        return 0
    return aggregation_result["value__sum"]


# Instance attribute listing the files replaced by new uploads, deleted after save
REPLACED_MEDIA_FILES_ATTR = "_replaced_media_files"

# Days a backup of a replaced upload is kept before being deleted
MEDIA_BKP_RETENTION_DAYS = 365

# Days a local copy of a remote file, used by the PDF generation, is kept before being downloaded again
MEDIA_CACHE_RETENTION_DAYS = 30


@deconstructible
class UploadToPathAndRename:
    """Represents UploadToPathAndRename model."""

    def __init__(self, sub_path: Any) -> None:
        """Initialize upload path handler with sub-directory."""
        self.sub_path = sub_path

    def __call__(self, instance: Any, filename: str) -> str:
        """Generate upload path for file with backup handling.

        Creates a unique filename using UUID and organizes files into directories
        based on instance attributes (event, run, album). When updating existing
        instances, previous files are copied to the backup directory.

        Args:
            instance: Model instance being saved (Event, Run, Album, etc.)
            filename: Original filename from upload

        Returns:
            Generated file path for upload relative to MEDIA_ROOT

        Note:
            Backup files are stored under MEDIA_BKP_ROOT (outside MEDIA_ROOT, so never served)
            with timestamp suffix; the replaced file is deleted once the instance is saved.

        """
        # Normalize Unicode to prevent lookalike attacks
        filename = normalize_filename(filename)

        # Extract file extension and generate unique filename
        ext = filename.split(".")[-1].lower()
        filename = f"{uuid4().hex}.{ext}"
        if instance.pk:
            filename = f"{instance.pk}_{filename}"

        # Build directory path based on instance attributes
        path = self.sub_path
        if hasattr(instance, "event") and instance.event:
            path = str(Path(path) / instance.event.slug)
        if hasattr(instance, "run_id") and instance.run_id:
            run_cache = get_run_basic_cache(instance.run_id)
            path = str(Path(path) / run_cache["slug"] / str(run_cache["number"]))
        if hasattr(instance, "album") and instance.album:
            path = str(Path(path) / instance.album.slug)

        # Construct final file path, below its organization prefix
        new_fn = organization_path(str(Path(path) / filename), instance)

        # Handle backup of existing files for updates
        if instance.pk:
            self._backup_previous_file(instance)

        return new_fn

    def _backup_previous_file(self, instance: Any) -> None:
        """Copy the file currently stored in the database for this field to the backup directory.

        Only the file referenced by this instance's field is backed up, and a file still
        referenced by another instance (e.g. of a copied event) is left in place. The original
        is queued on the instance and deleted by delete_replaced_media_files once the save succeeds.
        """
        field_names = [
            field.attname
            for field in instance._meta.concrete_fields  # noqa: SLF001
            if isinstance(field, FileField) and field.upload_to is self
        ]
        if not field_names:
            return

        base_manager = type(instance)._base_manager  # noqa: SLF001
        previous_values = base_manager.filter(pk=instance.pk).values_list(*field_names).first()
        if not previous_values:
            return

        # Files shared with other instances are neither backed up nor deleted
        previous_values = [
            previous_name
            if previous_name and not base_manager.filter(**{field_name: previous_name}).exclude(pk=instance.pk).exists()
            else None
            for field_name, previous_name in zip(field_names, previous_values, strict=True)
        ]

        if s3_enabled():
            self._backup_stored_files(instance, previous_values)
            return

        media_root = Path(conf_settings.MEDIA_ROOT)
        bkp_root = get_media_bkp_root()
        for previous_name in previous_values:
            if not previous_name:
                continue

            current_fn = media_root / previous_name
            if not current_fn.is_file():
                continue

            # Store the backup with a timestamp suffix, mirroring the original directory
            bkp = bkp_root / Path(previous_name).parent
            bkp.mkdir(mode=0o770, parents=True, exist_ok=True)
            bkp_fn = bkp / f"{instance.pk}_{timezone.now()}{current_fn.suffix.lower()}"
            # Plain copy: the backup time is its modification time, used for retention
            shutil.copy(current_fn, bkp_fn)

            replaced = instance.__dict__.setdefault(REPLACED_MEDIA_FILES_ATTR, [])
            replaced.append(current_fn)

    @staticmethod
    def _backup_stored_files(instance: Any, previous_names: Any) -> None:
        """Copy the previous files of the instance below "<organization>/bkp/" in the storage.

        The originals are queued on the instance and deleted by delete_replaced_media_files
        once the save succeeds.
        """
        for previous_name in previous_names:
            if not previous_name:
                continue
            relative_parent = Path(strip_organization_prefix(previous_name, instance)).parent
            suffix = Path(previous_name).suffix.lower()
            bkp_name = organization_path(
                str(Path(BACKUP_DIR) / relative_parent / f"{instance.pk}_{timezone.now():%Y%m%d%H%M%S%f}{suffix}"),
                instance,
            )
            if copy_stored_file(previous_name, bkp_name):
                replaced = instance.__dict__.setdefault(REPLACED_MEDIA_FILES_ATTR, [])
                replaced.append(previous_name)


def get_media_bkp_root() -> Path:
    """Return the backup directory of replaced uploads, a sibling of MEDIA_ROOT by default."""
    configured = getattr(conf_settings, "MEDIA_BKP_ROOT", None)
    if configured:
        return Path(configured)
    return Path(conf_settings.MEDIA_ROOT).resolve().parent / "media_bkp"


def delete_old_media_backups() -> int:
    """Delete backups of replaced uploads older than MEDIA_BKP_RETENTION_DAYS, then empty folders.

    Backups in the remote storage and stale local copies of remote files are deleted too.

    Returns:
        Number of files deleted

    """
    threshold_time = timezone.now() - timedelta(days=MEDIA_BKP_RETENTION_DAYS)
    deleted = delete_old_cached_media(timezone.now() - timedelta(days=MEDIA_CACHE_RETENTION_DAYS))

    bkp_root = get_media_bkp_root()
    if bkp_root.is_dir():
        threshold = threshold_time.timestamp()
        for file_path in bkp_root.rglob("*"):
            if file_path.is_file() and file_path.stat().st_mtime < threshold:
                file_path.unlink(missing_ok=True)
                deleted += 1
        delete_empty_dirs(bkp_root)

    # Remote backups last, so a storage error does not stop the local cleanup
    try:
        deleted += delete_old_stored_backups(threshold_time)
    except (BotoCoreError, ClientError):
        logger.exception("Failed to delete old media backups from the remote storage")

    return deleted


def delete_replaced_media_files(instance: Any) -> None:
    """Delete the files replaced by new uploads on this instance, after the transaction commits."""
    replaced = instance.__dict__.pop(REPLACED_MEDIA_FILES_ATTR, None)
    if not replaced:
        return

    def _delete() -> None:
        for replaced_file in replaced:
            # Local files are queued as paths, remote files as storage names
            if isinstance(replaced_file, Path):
                replaced_file.unlink(missing_ok=True)
            else:
                default_storage.delete(replaced_file)

    transaction.on_commit(_delete)


def _key_id(fernet_key: bytes) -> str:
    """Generate a 12-character hash identifier for a Fernet key."""
    decoded_key = base64.urlsafe_b64decode(fernet_key)
    return hashlib.sha256(decoded_key).hexdigest()[:12]


def get_payment_details_path(association: Association) -> str:
    """Get encrypted payment details file path for association.

    Constructs a secure file path for storing encrypted payment configuration
    data specific to an association. Creates the payment settings directory
    if it doesn't exist and generates a filename using the association's
    slug and encryption key identifier.

    In debug mode or test/CI environment (detected via CI, GITHUB_ACTIONS, or
    PYTEST_CURRENT_TEST environment variables), includes worker ID to avoid
    conflicts when multiple tests run in parallel.

    Args:
        association: Association instance containing slug and key attributes

    Returns:
        str: Full path to the encrypted payment details file

    Example:
        >>> association = Association(slug='my-org', key='secret123')
        >>> path = get_payment_details_path(association)
        >>> path
        '/path/to/payment/settings/my-org.abc123.enc'

    """
    # Ensure payment settings directory exists
    Path(conf_settings.PAYMENT_SETTING_FOLDER).mkdir(mode=0o770, parents=True, exist_ok=True)

    # Generate key identifier for filename security
    key_identifier = _key_id(association.key)

    # In debug mode or test/CI environment, add worker ID to avoid parallel test conflicts
    if (
        conf_settings.DEBUG
        or os.getenv("CI") == "true"
        or os.getenv("GITHUB_ACTIONS") == "true"
        or os.getenv("PYTEST_CURRENT_TEST")
    ):
        # Get pytest-xdist worker ID (e.g., 'gw0', 'gw1') or use UUID if not available
        worker_id = os.environ.get("PYTEST_XDIST_WORKER", "main")
        filename = f"{Path(association.slug).name}.{key_identifier}.{worker_id}.enc"
    else:
        # Create secure filename with association slug and key ID
        filename = f"{Path(association.slug).name}.{key_identifier}.enc"

    # Return full path to encrypted payment file
    return str(Path(conf_settings.PAYMENT_SETTING_FOLDER) / filename)


def save_payment_details(association: Association, payment_details: dict) -> None:
    """Encrypt and save payment details for association.

    Args:
        association: Association instance with encryption key
        payment_details: Dictionary of payment details to encrypt

    Returns:
        None

    Raises:
        json.JSONEncoder: If payment_details cannot be serialized to JSON
        FileNotFoundError: If the target directory doesn't exist
        PermissionError: If insufficient permissions to write the file

    """
    # Create cipher using association's encryption key
    cipher = Fernet(association.key)

    # Convert payment details dictionary to JSON bytes
    data_bytes = json.dumps(payment_details).encode("utf-8")

    # Encrypt the serialized data
    encrypted_data = cipher.encrypt(data_bytes)

    # Get the file path for storing encrypted payment details
    encrypted_file_path = get_payment_details_path(association)

    # Write encrypted data to file, owner and group read/write regardless of umask
    fd = os.open(encrypted_file_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o660)
    with os.fdopen(fd, "wb") as f:
        f.write(encrypted_data)

    # Enforce mode also on pre-existing files; chmod fails if process is not the owner
    try:
        Path(encrypted_file_path).chmod(0o660)
    except PermissionError:
        logger.warning("Cannot set permissions on %s", encrypted_file_path)


def strip_tags(html: str | None) -> str:
    """Strip HTML tags from text content."""
    # Handle None and empty string cases early
    if html is None or html == "":
        return ""

    # Create MLStripper instance and process HTML
    html_stripper = MLStripper()
    html_stripper.feed(html)

    # Return the stripped text content
    return html_stripper.get_data()


class MLStripper(HTMLParser):
    """Represents MLStripper model."""

    def __init__(self) -> None:
        """Initialize the HTML parser with default settings."""
        super().__init__()
        # Reset parser state to initial conditions
        self.reset()
        # Configure parser behavior
        self.strict = False
        self.convert_charrefs = True
        # Initialize text buffer for content extraction
        self.text = StringIO()

    def handle_data(self, d: Any) -> None:
        """Handle data by writing it to the internal text buffer."""
        self.text.write(d)

    def get_data(self) -> Any:
        """Return the accumulated text data."""
        return self.text.getvalue()
