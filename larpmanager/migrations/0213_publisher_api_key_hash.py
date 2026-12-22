import hashlib
from typing import Any

from django.db import migrations, models

import larpmanager.models.member


def hash_keys(apps: Any, schema_editor: Any) -> None:
    """Replace the plain text keys with their SHA-256 hash."""
    api_key_model = apps.get_model("larpmanager", "PublisherApiKey")
    for api_key in api_key_model._base_manager.all():
        api_key.key_hash = hashlib.sha256(api_key.key_hash.encode()).hexdigest()
        api_key.save(update_fields=["key_hash"])


class Migration(migrations.Migration):

    dependencies = [
        ("larpmanager", "0212_remove_unused_models"),
    ]

    operations = [
        migrations.RenameField(
            model_name="publisherapikey",
            old_name="key",
            new_name="key_hash",
        ),
        # Irreversible: the plain text keys cannot be recovered
        migrations.RunPython(hash_keys),
        migrations.AlterField(
            model_name="member",
            name="language",
            field=models.CharField(
                choices=[
                    ("en", "English"),
                    ("it", "Italiano"),
                    ("es", "Espa\u00f1ol"),
                    ("de", "Deutsch"),
                    ("fr", "Fran\u00e7ais"),
                    ("cs", "\u010ce\u0161tina"),
                    ("pl", "Polski"),
                    ("nl", "Nederlands"),
                    ("nb", "Norsk"),
                    ("sv", "Svenska"),
                    ("fi", "suomi"),
                    ("pt", "Portugu\u00eas"),
                    ("el", "\u0395\u03bb\u03bb\u03b7\u03bd\u03b9\u03ba\u03ac"),
                    ("da", "Dansk"),
                ],
                default=larpmanager.models.member.default_member_language,
                help_text="Preferred navigation language",
                max_length=3,
                null=True,
                verbose_name="Navigation language",
            ),
        ),
    ]
