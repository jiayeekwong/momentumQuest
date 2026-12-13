from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("job_listings", "0035_jobskill_requirement_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="jobskill",
            name="relationship_evidence",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                max_length=500,
            ),
        ),
    ]
