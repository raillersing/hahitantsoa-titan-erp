from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("material_package", "0004_dossier_package_selection")]

    operations = [
        migrations.AddField(
            model_name="dossierpackageselection",
            name="package_name",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
    ]
