import django.db.models.deletion
import django.utils.timezone
import model_clone.mixin
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("larpmanager", "0215_easyverein"),
    ]

    operations = [
        migrations.CreateModel(
            name="EasyvereinRegistration",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("deleted", models.DateTimeField(db_index=True, editable=False, null=True)),
                ("deleted_by_cascade", models.BooleanField(default=False, editable=False)),
                ("created", models.DateTimeField(default=django.utils.timezone.now, editable=False)),
                ("updated", models.DateTimeField(auto_now=True)),
                ("state", models.JSONField(default=dict)),
                ("mails", models.JSONField(default=list)),
                ("closed", models.BooleanField(default=False)),
                (
                    "registration",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="easyverein",
                        to="larpmanager.registration",
                    ),
                ),
            ],
            options={
                "ordering": ["-updated"],
            },
            bases=(model_clone.mixin.CloneMixin, models.Model),
        ),
    ]
