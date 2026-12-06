from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("job_listings", "0032_application_contact_and_status_history"),
    ]

    operations = [
        migrations.AlterField(
            model_name="jobskill",
            name="match_method",
            field=models.CharField(
                blank=True,
                choices=[
                    ("DIRECT_CANONICAL", "Canonical name matched"),
                    ("ALIAS", "Alias matched"),
                    ("CONTEXTUAL_ALIAS", "Alias matched, context checked"),
                    ("MANUAL", "Entered by hand"),
                    ("GEMINI_STACKOVERFLOW",
                     "Gemini extraction, Stack Overflow verified"),
                ],
                db_default="",
                max_length=20,
            ),
        ),
    ]
