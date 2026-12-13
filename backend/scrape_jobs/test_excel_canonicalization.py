import importlib

from accounts.models import Student, StudentSkill, User
from django.apps import apps as django_apps
from django.test import SimpleTestCase, TestCase
from job_listings.models import JobListing, JobSkill
from resources.models import LearningResource

from .catalogue import DATA_DIR, file_snapshot
from .models import Skill, SkillAlias, SkillRelationship, SkillSource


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


class ExcelMergeMigrationTests(TestCase):
    """The data migration preserves the strongest duplicate references."""

    def setUp(self):
        self.excel = Skill.objects.create(
            skill_name="Excel", skill_category="Data Analytics")
        self.microsoft_excel = Skill.objects.create(skill_name="Microsoft Excel")
        self.power_bi = Skill.objects.create(skill_name="Power BI")

        self.listing = JobListing.objects.create(
            job_title="Data Analyst", source_type=JobListing.SourceType.SCRAPED,
            source_url="https://example.test/excel-merge")
        JobSkill.objects.create(
            job=self.listing, skill=self.excel,
            matched_text="Excel", match_method=JobSkill.MatchMethod.DIRECT_CANONICAL,
            requirement_status=JobSkill.RequirementStatus.PREFERRED,
            required_level="BEGINNER",
            required_level_source=JobSkill.RequiredLevelSource.EXPLICIT_TEXT,
            required_level_evidence="Basic Excel",
        )
        JobSkill.objects.create(
            job=self.listing, skill=self.microsoft_excel,
            matched_text="Microsoft Excel", match_method=JobSkill.MatchMethod.MANUAL,
            importance_level=JobSkill.ImportanceLevel.HIGH,
            requirement_status=JobSkill.RequirementStatus.REQUIRED,
            required_level="ADVANCED",
            required_level_source=JobSkill.RequiredLevelSource.MANUAL,
        )

        user = User.objects.create_user(
            email="excel-merge@student.test", password="test-password")
        self.student = Student.objects.create(user=user, student_name="Student")
        StudentSkill.objects.create(
            student=self.student, skill=self.excel, skill_level="BEGINNER")
        StudentSkill.objects.create(
            student=self.student, skill=self.microsoft_excel,
            skill_level="ADVANCED")

        resource_url = "https://example.test/learn-excel"
        LearningResource.objects.create(
            skill=self.excel, title="Excel", platform="Example",
            url=resource_url, type="Course", is_active=False)
        LearningResource.objects.create(
            skill=self.microsoft_excel, title="Microsoft Excel",
            platform="Example", url=resource_url, type="Course", is_active=True)

        SkillAlias.objects.create(
            skill=self.microsoft_excel, alias_name="MS Excel",
            source=SkillAlias.Source.INTERNAL)
        SkillSource.objects.create(
            skill=self.excel, source=SkillSource.Source.INTERNAL,
            external_label="Spreadsheet", source_version="")
        SkillSource.objects.create(
            skill=self.microsoft_excel, source=SkillSource.Source.INTERNAL,
            external_label="Spreadsheet", source_version="legacy-evidence")
        SkillRelationship.objects.create(
            from_skill=self.excel, to_skill=self.power_bi,
            relationship_type=SkillRelationship.Type.RELATED_TECHNOLOGY,
            source="")
        SkillRelationship.objects.create(
            from_skill=self.microsoft_excel, to_skill=self.power_bi,
            relationship_type=SkillRelationship.Type.RELATED_TECHNOLOGY,
            source="INTERNAL")

    @staticmethod
    def run_migration():
        migration = importlib.import_module(
            "scrape_jobs.migrations.0032_merge_microsoft_excel_into_excel")
        migration.merge_excel_skills(django_apps, None)

    def test_duplicate_rows_merge_without_losing_stronger_evidence(self):
        self.run_migration()

        self.assertFalse(Skill.objects.filter(
            skill_name="Microsoft Excel").exists())
        self.assertEqual(
            SkillAlias.objects.get(alias_name="Microsoft Excel").skill,
            self.excel)
        self.assertEqual(
            SkillAlias.objects.get(alias_name="MS Excel").skill,
            self.excel)

        job_skill = JobSkill.objects.get(job=self.listing, skill=self.excel)
        self.assertEqual(job_skill.match_method, JobSkill.MatchMethod.MANUAL)
        self.assertEqual(job_skill.required_level, "ADVANCED")
        self.assertEqual(
            job_skill.required_level_source,
            JobSkill.RequiredLevelSource.MANUAL)
        self.assertEqual(job_skill.requirement_status,
                         JobSkill.RequirementStatus.REQUIRED)

        student_skill = StudentSkill.objects.get(
            student=self.student, skill=self.excel)
        self.assertEqual(student_skill.skill_level, "ADVANCED")

        resource = LearningResource.objects.get(
            skill=self.excel, url="https://example.test/learn-excel")
        self.assertTrue(resource.is_active)

        source = SkillSource.objects.get(
            skill=self.excel, source=SkillSource.Source.INTERNAL,
            external_label="Spreadsheet")
        self.assertEqual(source.source_version, "legacy-evidence")

        relationship = SkillRelationship.objects.get(
            from_skill=self.excel, to_skill=self.power_bi,
            relationship_type=SkillRelationship.Type.RELATED_TECHNOLOGY)
        self.assertEqual(relationship.source, "INTERNAL")

    def test_running_the_merge_again_is_idempotent(self):
        self.run_migration()
        self.run_migration()

        self.assertEqual(Skill.objects.filter(skill_name="Excel").count(), 1)
        self.assertEqual(SkillAlias.objects.filter(
            alias_name="Microsoft Excel", skill=self.excel).count(), 1)
