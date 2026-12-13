from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("job_listings", "0036_jobskill_relationship_evidence"),
    ]

    operations = [
        migrations.AddField(
            model_name="scrapelog",
            name="collection_month",
            field=models.DateField(
                blank=True,
                db_index=True,
                help_text=(
                    "First day of the month this run is intended to cover. "
                    "Leave blank to use the actual run month. This never "
                    "changes advert posting dates or the real execution "
                    "timestamp."
                ),
                null=True,
            ),
        ),
    ]
