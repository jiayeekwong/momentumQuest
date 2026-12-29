from django.test import SimpleTestCase, TransactionTestCase

from .catalogue import DATA_DIR, file_snapshot
from .migration_testing import HistoricalSchemaMixin


class ExcelCanonicalSeedTests(SimpleTestCase):
    """A fresh catalogue rebuild must reproduce the canonical decision."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.snapshot = file_snapshot(DATA_DIR)
        cls.skills = {row["skill_name"] for row in cls.snapshot["skills"]}
        cls.aliases = {
            row["alias_name"]: row["skill_name"]
            for row in cls.snapshot["aliases"]
        }

    def test_excel_is_the_only_canonical_spelling(self):
        self.assertIn("Excel", self.skills)
        self.assertNotIn("Microsoft Excel", self.skills)

    def test_microsoft_excel_is_an_active_internal_alias(self):
        row = next(
            row for row in self.snapshot["aliases"]
            if row["alias_name"] == "Microsoft Excel"
        )

        self.assertEqual(row["skill_name"], "Excel")
        self.assertEqual(row["source"], "INTERNAL")
        self.assertEqual(row["requires_context"], "false")
        self.assertEqual(row["is_active"], "true")

    def test_old_product_provenance_now_belongs_to_excel(self):
        row = next(
            row for row in self.snapshot["sources"]
            if row["external_label"] == "Microsoft Excel"
        )

        self.assertEqual(row["skill_name"], "Excel")


class ExcelMergeMigrationTests(HistoricalSchemaMixin, TransactionTestCase):
    """The data migration preserves the strongest duplicate references."""

    MIGRATION = "0032_merge_microsoft_excel_into_excel"

    def setUp(self):
        super().setUp()
        self.excel = self.model("scrape_jobs", "Skill").objects.create(
            skill_name="Excel", skill_category="Data Analytics")
        self.microsoft_excel = self.model("scrape_jobs", "Skill").objects.create(skill_name="Microsoft Excel")
        self.power_bi = self.model("scrape_jobs", "Skill").objects.create(skill_name="Power BI")

        self.listing = self.model("job_listings", "JobListing").objects.create(
            job_title="Data Analyst", source_type="SCRAPED",
            source_url="https://example.test/excel-merge")
        self.model("job_listings", "JobSkill").objects.create(
            job=self.listing, skill=self.excel,
            matched_text="Excel", match_method="DIRECT_CANONICAL",
            requirement_status="PREFERRED",
            required_level="BEGINNER",
            required_level_source="EXPLICIT_TEXT",
            required_level_evidence="Basic Excel",
        )
        self.model("job_listings", "JobSkill").objects.create(
            job=self.listing, skill=self.microsoft_excel,
            matched_text="Microsoft Excel", match_method="MANUAL",
            importance_level="HIGH",
            requirement_status="REQUIRED",
            required_level="ADVANCED",
            required_level_source="MANUAL",
        )

        user = self.model("accounts", "User").objects.create(
            email="excel-merge@student.test", password="test-password")
        self.student = self.model("accounts", "Student").objects.create(user=user, student_name="Student")
        self.model("accounts", "StudentSkill").objects.create(
            student=self.student, skill=self.excel, skill_level="BEGINNER")
        self.model("accounts", "StudentSkill").objects.create(
            student=self.student, skill=self.microsoft_excel,
            skill_level="ADVANCED")

        resource_url = "https://example.test/learn-excel"
        self.model("resources", "LearningResource").objects.create(
            skill=self.excel, title="Excel", platform="Example",
            url=resource_url, type="Course", is_active=False)
        self.model("resources", "LearningResource").objects.create(
            skill=self.microsoft_excel, title="Microsoft Excel",
            platform="Example", url=resource_url, type="Course", is_active=True)

        self.model("scrape_jobs", "SkillAlias").objects.create(
            skill=self.microsoft_excel, alias_name="MS Excel",
            source="INTERNAL")
        self.model("scrape_jobs", "SkillSource").objects.create(
            skill=self.excel, source="INTERNAL",
            external_label="Spreadsheet", source_version="")
        self.model("scrape_jobs", "SkillSource").objects.create(
            skill=self.microsoft_excel, source="INTERNAL",
            external_label="Spreadsheet", source_version="legacy-evidence")
        self.model("scrape_jobs", "SkillRelationship").objects.create(
            from_skill=self.excel, to_skill=self.power_bi,
            relationship_type="RELATED_TECHNOLOGY",
            source="")
        self.model("scrape_jobs", "SkillRelationship").objects.create(
            from_skill=self.microsoft_excel, to_skill=self.power_bi,
            relationship_type="RELATED_TECHNOLOGY",
            source="INTERNAL")

    def run_migration(self):
        self.migration_module().merge_excel_skills(self.apps, None)

    def test_duplicate_rows_merge_without_losing_stronger_evidence(self):
        self.run_migration()

        self.assertFalse(self.model("scrape_jobs", "Skill").objects.filter(
            skill_name="Microsoft Excel").exists())
        self.assertEqual(
            self.model("scrape_jobs", "SkillAlias").objects.get(alias_name="Microsoft Excel").skill,
            self.excel)
        self.assertEqual(
            self.model("scrape_jobs", "SkillAlias").objects.get(alias_name="MS Excel").skill,
            self.excel)

        job_skill = self.model("job_listings", "JobSkill").objects.get(job=self.listing, skill=self.excel)
        self.assertEqual(job_skill.match_method, "MANUAL")
        self.assertEqual(job_skill.required_level, "ADVANCED")
        self.assertEqual(
            job_skill.required_level_source,
            "MANUAL")
        self.assertEqual(job_skill.requirement_status,
                         "REQUIRED")

        student_skill = self.model("accounts", "StudentSkill").objects.get(
            student=self.student, skill=self.excel)
        self.assertEqual(student_skill.skill_level, "ADVANCED")

        resource = self.model("resources", "LearningResource").objects.get(
            skill=self.excel, url="https://example.test/learn-excel")
        self.assertTrue(resource.is_active)

        source = self.model("scrape_jobs", "SkillSource").objects.get(
            skill=self.excel, source="INTERNAL",
            external_label="Spreadsheet")
        self.assertEqual(source.source_version, "legacy-evidence")

        relationship = self.model("scrape_jobs", "SkillRelationship").objects.get(
            from_skill=self.excel, to_skill=self.power_bi,
            relationship_type="RELATED_TECHNOLOGY")
        self.assertEqual(relationship.source, "INTERNAL")

    def test_running_the_merge_again_is_idempotent(self):
        self.run_migration()
        self.run_migration()

        self.assertEqual(self.model("scrape_jobs", "Skill").objects.filter(skill_name="Excel").count(), 1)
        self.assertEqual(self.model("scrape_jobs", "SkillAlias").objects.filter(
            alias_name="Microsoft Excel", skill=self.excel).count(), 1)
