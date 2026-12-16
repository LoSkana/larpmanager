"""Give unguessable names to the generated files already stored in the media folder."""

import re
import secrets
import shutil
import uuid
from pathlib import Path

from django.conf import settings
from django.db import migrations, models

# Receipt named only after the accounting item id
OLD_RECEIPT_RE = re.compile(r"^(?P<item_id>\d+)\.pdf$")

# Backup already carrying its random suffix (16 random bytes, hex encoded)
SECURE_BACKUP_RE = re.compile(r"_[0-9a-f]{32}\.zip$")

# Volunteer registry already named after a random uuid
SECURE_REGISTRY_RE = re.compile(r"^[0-9a-f]{32}\.pdf$")


def secure_receipts(email_content_model, receipts_dir: Path) -> None:
    """Rename <item_id>.pdf receipts to <item_id>_<uuid>.pdf, updating the emails attaching them."""
    if not receipts_dir.is_dir():
        return
    for old_path in sorted(receipts_dir.glob("*/*.pdf")):
        match = OLD_RECEIPT_RE.match(old_path.name)
        if not match:
            continue
        new_path = old_path.with_name(f"{match.group('item_id')}_{uuid.uuid4().hex}.pdf")
        old_path.rename(new_path)
        email_content_model.objects.filter(attachment_path=str(old_path)).update(attachment_path=str(new_path))


def secure_backups(backup_dir: Path) -> None:
    """Add a random suffix to backups that do not carry one yet."""
    if not backup_dir.is_dir():
        return
    for old_path in sorted(backup_dir.rglob("*.zip")):
        if SECURE_BACKUP_RE.search(old_path.name):
            continue
        old_path.rename(old_path.with_name(f"{old_path.stem}_{secrets.token_hex(16)}.zip"))


def remove_registries(registry_dir: Path) -> None:
    """Delete volunteer registries named after the organization slug: they are regenerated on request."""
    if not registry_dir.is_dir():
        return
    for old_path in sorted(registry_dir.glob("*.pdf")):
        if not SECURE_REGISTRY_RE.match(old_path.name):
            old_path.unlink(missing_ok=True)


def move_replaced_uploads(old_dir: Path, new_dir: Path) -> None:
    """Move the copies of replaced uploads out of MEDIA_ROOT, so they are no longer served."""
    if not old_dir.is_dir():
        return
    for old_path in sorted(path for path in old_dir.rglob("*") if path.is_file()):
        new_path = new_dir / old_path.relative_to(old_dir)
        new_path.parent.mkdir(mode=0o770, parents=True, exist_ok=True)
        shutil.move(old_path, new_path)
    shutil.rmtree(old_dir)


def secure_media_paths(apps, schema_editor):
    """Rename receipts and backups, delete old volunteer registries, move replaced uploads out of media."""
    media_root = Path(settings.MEDIA_ROOT)
    secure_receipts(apps.get_model("larpmanager", "EmailContent"), media_root / "receipts")
    secure_backups(media_root / "backup")
    remove_registries(media_root / "volunteer_registry")
    bkp_root = getattr(settings, "MEDIA_BKP_ROOT", None) or media_root.resolve().parent / "media_bkp"
    move_replaced_uploads(media_root / "bkp", Path(bkp_root))


class Migration(migrations.Migration):

    dependencies = [
        ('larpmanager', '0208_larpmanagerblog_publication_date'),
    ]

    operations = [
        migrations.AlterField(
            model_name='associationtext',
            name='typ',
            field=models.CharField(choices=[('p', 'Profile'), ('h', 'Calendar'), ('u', 'Registration email'), ('m', 'Membership request'), ('s', 'Association Statute'), ('l', 'Legal notice'), ('f', 'Footer'), ('t', 'Terms and Conditions'), ('r', 'Receipt'), ('g', 'Mail signature'), ('y', 'Privacy'), ('pa', 'Payments'), ('lo', 'Login page'), ('ac', 'Account sign up page'), ('rm', 'Membership request reminder email'), ('rf', 'Membership fee reminder email'), ('rp', 'Payment reminder email'), ('rr', 'Profile completion reminder email'), ('rc', 'Character creation reminder email')], help_text='Type of text', max_length=2, verbose_name='Type'),
        ),
        migrations.RunPython(secure_media_paths, migrations.RunPython.noop),
    ]
