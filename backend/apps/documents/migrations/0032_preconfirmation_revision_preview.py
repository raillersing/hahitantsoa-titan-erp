from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("documents", "0031_preconfirmation_revision_closure")]

    operations = [
        migrations.AddField(
            model_name="preconfirmationcontractrevision",
            name="proposed_terms",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="preconfirmationcontractrevision",
            name="preview_html",
            field=models.TextField(blank=True, default=""),
        ),
    ]
