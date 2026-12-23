import re

from django.db import migrations, models

# Path of a password reset link: user id, then a base36 timestamp and a 32 digits hash
RESET_LINK = re.compile(r"/reset/[A-Za-z0-9_\-]+/[a-z0-9]+-[0-9a-f]{32}")


def erase_reset_links(apps, schema_editor):
    """Erase the password reset links from the archived mails and drop their queued reminders."""
    email_content = apps.get_model("larpmanager", "EmailContent")
    for pk, body in email_content.objects.filter(body__contains="/reset/").values_list("pk", "body").iterator():
        erased = RESET_LINK.sub("/reset/-", body)
        if erased != body:
            email_content.objects.filter(pk=pk).update(body=erased)

    apps.get_model("larpmanager", "NotificationQueue").objects.filter(notification_type="password_reminder").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("larpmanager", "0217_question_status_locked"),
    ]

    operations = [
        migrations.AddField(
            model_name="emailcontent",
            name="sensitive",
            field=models.BooleanField(default=False, verbose_name="Sensitive"),
        ),
        # The erased links cannot be recovered
        migrations.RunPython(erase_reset_links, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="membership",
            name="password_reset",
        ),
        migrations.AlterField(
            model_name="notificationqueue",
            name="notification_type",
            field=models.CharField(
                choices=[
                    ("registration_new", "New Registration"),
                    ("registration_update", "Updated Registration"),
                    ("registration_cancel", "Cancelled Registration"),
                    ("registration_request_new", "New Signup Request"),
                    ("payment_money", "Money Payment"),
                    ("payment_credit", "Credit Payment"),
                    ("payment_token", "Token Payment"),
                    ("invoice_approval", "Invoice Awaiting Approval"),
                    ("character_option_full", "Character Option Full"),
                    ("help_question", "Help Question"),
                    ("refund_request", "Refund Request"),
                    ("invoice_approval_exe", "Invoice Approval (Executive)"),
                ],
                max_length=30,
            ),
        ),
    ]
