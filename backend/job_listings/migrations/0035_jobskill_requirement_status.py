from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("job_listings", "0034_jobskill_required_level_evidence"),
    ]

    operations = [
        migrations.AddField(
            model_name="jobskill",
            name="requirement_status",
            field=models.CharField(
                choices=[
                    ("REQUIRED", "Required"),
                    ("PREFERRED", "Preferred"),
                    ("ROLE_IMPLIED", "Implied by role responsibility"),
                ],
                db_default="REQUIRED",
                default="REQUIRED",
                max_length=20,
            ),
        ),
    ]
