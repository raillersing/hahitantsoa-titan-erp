import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("documents", "0028_protect_reviewed_contract_scan")]

    operations = [
        migrations.AddField(
            model_name="documentinstance",
            name="effective_contract_application",
            field=models.ForeignKey(
                blank=True,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="operational_documents",
                to="documents.contractrevisionapplication",
            ),
        ),
    ]
