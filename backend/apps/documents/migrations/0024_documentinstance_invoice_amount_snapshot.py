from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("documents", "0023_documentinstance_event_period_snapshot")]

    operations = [
        migrations.AddField(
            model_name="documentinstance",
            name="invoice_amount_snapshot",
            field=models.DecimalField(decimal_places=2, editable=False, max_digits=14, null=True),
        ),
    ]
