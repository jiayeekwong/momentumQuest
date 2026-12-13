import importlib

from accounts.models import Student, StudentSkill, User
from django.apps import apps as django_apps
from django.test import SimpleTestCase, TestCase
from job_listings.models import JobListing, JobSkill

from .catalogue import DATA_DIR, file_snapshot
from .models import Skill, SkillAlias, SkillSource


class WirelessNetworkingSeedTests(SimpleTestCase):
    """The checked-in catalogue must reproduce the canonical merge."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.snapshot = file_snapshot(DATA_DIR)
        cls.skills = {row["skill_name"] for row in cls.snapshot["skills"]}
        cls.aliases = {
            row["alias_name"]: row["skill_name"]
            for row in cls.snapshot["aliases"]
        }

    def test_wireless_networking_is_the_only_canonical_spelling(self):
        self.assertIn("Wireless Networking", self.skills)
        self.assertNotIn("WiFi", self.skills)
        self.assertNotIn("WLAN", self.skills)

    def test_common_spellings_are_aliases(self):
        for alias in ("WiFi", "Wi-Fi", "WLAN", "Wireless LAN"):
            self.assertEqual(self.aliases[alias], "Wireless Networking")

    def test_wifi_and_wlan_provenance_is_preserved(self):
        sources = [
            row for row in self.snapshot["sources"]
            if row["skill_name"] == "Wireless Networking"
        ]
        self.assertEqual(
            {(row["source"], row["external_label"]) for row in sources},
            {
                ("MALAYSIA_JD", "WiFi"),
                ("MALAYSIA_JD", "WLAN"),
                ("TECH_JOBS", "WiFi"),
                ("TECH_JOBS", "WLAN"),
            },
        )


class WirelessNetworkingMergeMigrationTests(TestCase):
    """Existing WiFi/WLAN data is consolidated without losing evidence."""

    def setUp(self):
        self.wifi = Skill.objects.create(skill_name="WiFi")
        self.wlan = Skill.objects.create(skill_name="WLAN")

        listing = JobListing.objects.create(
            job_title="Network Engineer",
            source_type=JobListing.SourceType.SCRAPED,
            source_url="https://example.test/wireless-networking-merge",
        )
        JobSkill.objects.create(
            job=listing,
            skill=self.wifi,
            matched_text="WiFi",
            match_method=JobSkill.MatchMethod.DIRECT_CANONICAL,
            requirement_status=JobSkill.RequirementStatus.PREFERRED,
            required_level="BEGINNER",
            required_level_source=JobSkill.RequiredLevelSource.EXPLICIT_TEXT,
        )
        JobSkill.objects.create(
            job=listing,
            skill=self.wlan,
            matched_text="WLAN",
            match_method=JobSkill.MatchMethod.MANUAL,
            requirement_status=JobSkill.RequirementStatus.REQUIRED,
            required_level="ADVANCED",
            required_level_source=JobSkill.RequiredLevelSource.MANUAL,
        )
        self.listing = listing

        user = User.objects.create_user(
            email="wireless-merge@student.test", password="test-password"
        )
        student = Student.objects.create(user=user, student_name="Student")
        StudentSkill.objects.create(
            student=student, skill=self.wifi, skill_level="BEGINNER"
        )
        StudentSkill.objects.create(
            student=student, skill=self.wlan, skill_level="ADVANCED"
        )
        self.student = student

        SkillAlias.objects.create(
            skill=self.wifi, alias_name="Wi-Fi", source=SkillAlias.Source.INTERNAL
        )
        SkillAlias.objects.create(
            skill=self.wlan,
            alias_name="Wireless LAN",
            source=SkillAlias.Source.INTERNAL,
        )
        SkillSource.objects.create(
            skill=self.wifi,
            source=SkillSource.Source.MALAYSIA_JD,
            external_label="WiFi",
        )
        SkillSource.objects.create(
            skill=self.wlan,
            source=SkillSource.Source.MALAYSIA_JD,
            external_label="WLAN",
        )

    @staticmethod
    def run_migration():
        migration = importlib.import_module(
            "scrape_jobs.migrations.0033_merge_wifi_wlan_into_wireless_networking"
        )
        migration.merge_wireless_networking_skills(django_apps, None)

    def test_rows_and_evidence_are_merged(self):
        self.run_migration()

        canonical = Skill.objects.get(skill_name="Wireless Networking")
        self.assertEqual(canonical.pk, self.wifi.pk)
        self.assertFalse(Skill.objects.filter(skill_name="WiFi").exists())
        self.assertFalse(Skill.objects.filter(skill_name="WLAN").exists())
        self.assertEqual(canonical.skill_category, "Networking")
        self.assertEqual(canonical.skill_type, "Protocol")
        self.assertEqual(canonical.technical_domain, "Networking")

        job_skill = JobSkill.objects.get(job=self.listing, skill=canonical)
        self.assertEqual(job_skill.match_method, JobSkill.MatchMethod.MANUAL)
        self.assertEqual(job_skill.required_level, "ADVANCED")
        self.assertEqual(
            job_skill.requirement_status, JobSkill.RequirementStatus.REQUIRED
        )
        self.assertEqual(
            StudentSkill.objects.get(
                student=self.student, skill=canonical
            ).skill_level,
            "ADVANCED",
        )

        for alias in ("WiFi", "Wi-Fi", "WLAN", "Wireless LAN"):
            self.assertEqual(
                SkillAlias.objects.get(alias_name=alias).skill_id, canonical.pk
            )
        self.assertEqual(
            set(canonical.sources.values_list("external_label", flat=True)),
            {"WiFi", "WLAN"},
        )

    def test_merge_is_idempotent(self):
        self.run_migration()
        self.run_migration()

        canonical = Skill.objects.get(skill_name="Wireless Networking")
        self.assertEqual(Skill.objects.filter(pk=canonical.pk).count(), 1)
        for alias in ("WiFi", "Wi-Fi", "WLAN", "Wireless LAN"):
            self.assertEqual(
                SkillAlias.objects.filter(
                    alias_name=alias, skill=canonical
                ).count(),
                1,
            )
