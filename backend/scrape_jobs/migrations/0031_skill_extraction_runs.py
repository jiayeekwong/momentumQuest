import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("job_listings", "0034_jobskill_required_level_evidence"),
        ("scrape_jobs", "0030_automatic_skill_verification"),
    ]

    operations = [
        migrations.CreateModel(
            name="SkillExtractionRun",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False,
                                        primary_key=True, serialize=False)),
                ("kind", models.CharField(
                    choices=[("BACKFILL", "Database backfill"),
                             ("SCRAPE", "Scrape ingestion")],
                    default="BACKFILL", max_length=12)),
                ("status", models.CharField(
                    choices=[("PENDING", "Pending"), ("RUNNING", "Running"),
                             ("COMPLETED", "Completed"),
                             ("PARTIAL", "Completed with failures"),
                             ("FAILED", "Failed")],
                    db_index=True, default="PENDING", max_length=12)),
                ("model_name", models.CharField(max_length=100)),
                ("prompt_version", models.CharField(max_length=40)),
                ("batch_size", models.PositiveSmallIntegerField(default=5)),
                ("total_items", models.PositiveIntegerField(default=0)),
                ("succeeded_items", models.PositiveIntegerField(default=0)),
                ("retryable_items", models.PositiveIntegerField(default=0)),
                ("failed_items", models.PositiveIntegerField(default=0)),
                ("started_at", models.DateTimeField(auto_now_add=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"ordering": ["-started_at"]},
        ),
        migrations.CreateModel(
            name="SkillExtractionItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name="ID")),
                ("description_hash", models.CharField(db_index=True,
                                                       max_length=64)),
                ("status", models.CharField(
                    choices=[("PENDING", "Pending"),
                             ("PROCESSING", "Processing"),
                             ("SUCCEEDED", "Succeeded"),
                             ("RETRYABLE", "Retryable failure"),
                             ("FAILED", "Permanent failure")],
                    db_index=True, default="PENDING", max_length=12)),
                ("attempts", models.PositiveSmallIntegerField(default=0)),
                ("error_code", models.CharField(blank=True, max_length=40)),
                ("error_message", models.CharField(blank=True, max_length=255)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("job", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="skill_extraction_items",
                    to="job_listings.joblisting")),
                ("run", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="items", to="scrape_jobs.skillextractionrun")),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.AddConstraint(
            model_name="skillextractionitem",
            constraint=models.UniqueConstraint(
                fields=("run", "job"), name="unique_skill_extraction_run_job"),
        ),
        migrations.AddIndex(
            model_name="skillextractionitem",
            index=models.Index(fields=["run", "status"],
                               name="skill_extract_run_status"),
        ),
    ]
