from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hahitantsoa", "0023_hahitantsoacommercialterms_contract_validity_days")]

    operations = [
        migrations.AddField(
            model_name="hahitantsoaeventdraft",
            name="proforma_requested_at",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
    ]
