from django.db import migrations, models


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
        migrations.AlterField(
            model_name='member',
            name='gender',
            field=models.CharField(choices=[('m', 'Male'), ('f', 'Female'), ('d', 'Diverse'), ('i', 'Inter'), ('u', 'Open'), ('x', 'No gender entry')], default=None, help_text='Enter your legal gender as it appears on official documents. It will only be used for internal bureaucratic purposes, and will NEVER be displayed to other participants.', max_length=1, null=True, verbose_name='Legal Gender'),
        ),
    ]
