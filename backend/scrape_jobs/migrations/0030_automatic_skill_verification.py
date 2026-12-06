from django.db import migrations, models
from django.db.models.functions import Lower


class Migration(migrations.Migration):

    dependencies = [
        ("scrape_jobs", "0029_ai_coding_assistants"),
    ]

    operations = [
        migrations.AddField(
            model_name="skill",
            name="managed_by",
            field=models.CharField(
                choices=[
                    ("SEED", "Versioned catalogue seed"),
                    ("AUTO_VERIFIER", "Automated external verification"),
                ],
                db_default="SEED",
                default="SEED",
                db_index=True,
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="skill",
            constraint=models.UniqueConstraint(
                Lower("skill_name"), name="unique_skill_name_casefold"),
        ),
        migrations.AlterField(
            model_name="skillsource",
            name="source",
            field=models.CharField(
                choices=[
                    ("INTERNAL", "Curated internally"),
                    ("MTO", "MIND Tech Skills & Concepts Ontology"),
                    ("ONET", "O*NET Software Skills"),
                    ("LIGHTCAST", "Lightcast Open Skills"),
                    ("DATAMATA", "Datamata Skill Demand Index"),
                    ("MALAYSIA_JD", "Observed in the Malaysian corpus"),
                    ("TECH_JOBS", "Tech Jobs Dataset (corroboration)"),
                    ("QARERA_2026", "Qarera 2026 demand index (corroboration)"),
                    ("STACKOVERFLOW", "Stack Overflow tag and wiki"),
                ],
                db_index=True,
                max_length=20,
            ),
        ),
        migrations.CreateModel(
            name="SkillVerificationEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name="ID")),
                ("candidate_name", models.CharField(max_length=100)),
                ("normalized_name", models.CharField(db_index=True, max_length=120)),
                ("surface_form", models.CharField(blank=True, max_length=120)),
                ("evidence_text", models.CharField(blank=True, max_length=500)),
                ("description_hash", models.CharField(blank=True, db_index=True,
                                                       max_length=64)),
                ("decision", models.CharField(
                    choices=[
                        ("VERIFIED_CREATED", "Verified and created"),
                        ("VERIFIED_EXISTING", "Verified; already existed"),
                        ("REJECTED", "Not verified"),
                        ("SOURCE_ERROR", "Verification source unavailable"),
                    ], db_index=True, max_length=24)),
                ("decision_reason", models.CharField(blank=True, max_length=255)),
                ("stackoverflow_tag", models.CharField(blank=True, max_length=100)),
                ("question_count", models.PositiveIntegerField(blank=True, null=True)),
                ("wiki_excerpt", models.TextField(blank=True)),
                ("model_name", models.CharField(blank=True, max_length=100)),
                ("prompt_version", models.CharField(blank=True, max_length=40)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
    ]
