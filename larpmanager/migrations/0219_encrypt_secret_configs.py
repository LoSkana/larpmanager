from cryptography.fernet import Fernet, InvalidToken
from django.db import migrations, models

ASSOCIATION_SECRETS = ["mail_server_host_password", "app_integration_secret", "ildb_api_key"]
EVENT_SECRETS = ["mail_server_host_password"]


def _iter_secrets(apps):
    """Yield the config model, id and value of each secret config, with its organization id."""
    for model_name, association_field, names in (
        ("AssociationConfig", "association_id", ASSOCIATION_SECRETS),
        ("EventConfig", "event__association_id", EVENT_SECRETS),
    ):
        model = apps.get_model("larpmanager", model_name)
        rows = model.objects.filter(name__in=names)
        for pk, value, association_id in list(rows.values_list("pk", "value", association_field)):
            # Blank and "None" values count as not set
            if value.strip() and value != "None":
                yield model, pk, value, association_id


def _decrypt(key, value):
    """Return the decrypted value, or None if it is not encrypted with the key."""
    try:
        return Fernet(bytes(key)).decrypt(value.encode()).decode()
    except InvalidToken:
        return None


def encrypt_secrets(apps, schema_editor):
    """Encrypt the secret configs with the key of their organization."""
    association = apps.get_model("larpmanager", "Association")
    for model, pk, value, association_id in _iter_secrets(apps):
        key = association.objects.values_list("key", flat=True).get(pk=association_id)
        if not key:
            key = Fernet.generate_key()
            association.objects.filter(pk=association_id).update(key=key)
        if _decrypt(key, value) is None:
            model.objects.filter(pk=pk).update(value=Fernet(bytes(key)).encrypt(value.encode()).decode())


def decrypt_secrets(apps, schema_editor):
    """Store the secret configs in clear again."""
    association = apps.get_model("larpmanager", "Association")
    for model, pk, value, association_id in _iter_secrets(apps):
        key = association.objects.values_list("key", flat=True).get(pk=association_id)
        decrypted = _decrypt(key, value) if key else None
        if decrypted is not None:
            model.objects.filter(pk=pk).update(value=decrypted)


class Migration(migrations.Migration):
    dependencies = [
        ("larpmanager", "0218_sensitive_mail"),
    ]

    operations = [
        migrations.RunPython(encrypt_secrets, decrypt_secrets),
        migrations.RemoveConstraint(model_name="contact", name="unique_contact_with_optional"),
        migrations.RemoveConstraint(model_name="contact", name="unique_contact_without_optional"),
        migrations.AddConstraint(
            model_name="contact",
            constraint=models.UniqueConstraint(
                fields=("me", "you", "association", "deleted"), name="unique_contact_with_optional"
            ),
        ),
        migrations.AddConstraint(
            model_name="contact",
            constraint=models.UniqueConstraint(
                condition=models.Q(("deleted", None)),
                fields=("me", "you", "association"),
                name="unique_contact_without_optional",
            ),
        ),
    ]
