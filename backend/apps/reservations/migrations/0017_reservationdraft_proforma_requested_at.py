from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("reservations", "0016_wizard_proforma_revision_operation")]

    operations = [
        migrations.AddField(
            model_name="reservationdraft",
            name="proforma_requested_at",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
    ]
