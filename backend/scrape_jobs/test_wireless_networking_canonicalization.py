from django.test import SimpleTestCase, TransactionTestCase

from .catalogue import DATA_DIR, file_snapshot
from .migration_testing import HistoricalSchemaMixin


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


class WirelessNetworkingMergeMigrationTests(HistoricalSchemaMixin, TransactionTestCase):
    """Existing WiFi/WLAN data is consolidated without losing evidence."""

    MIGRATION = "0033_merge_wifi_wlan_into_wireless_networking"

    def setUp(self):
        super().setUp()
        self.wifi = self.model("scrape_jobs", "Skill").objects.create(skill_name="WiFi")
        self.wlan = self.model("scrape_jobs", "Skill").objects.create(skill_name="WLAN")

        listing = self.model("job_listings", "JobListing").objects.create(
            job_title="Network Engineer",
            source_type="SCRAPED",
            source_url="https://example.test/wireless-networking-merge",
        )
        self.model("job_listings", "JobSkill").objects.create(
            job=listing,
            skill=self.wifi,
            matched_text="WiFi",
            match_method="DIRECT_CANONICAL",
            requirement_status="PREFERRED",
            required_level="BEGINNER",
            required_level_source="EXPLICIT_TEXT",
        )
        self.model("job_listings", "JobSkill").objects.create(
            job=listing,
            skill=self.wlan,
            matched_text="WLAN",
            match_method="MANUAL",
            requirement_status="REQUIRED",
            required_level="ADVANCED",
            required_level_source="MANUAL",
        )
        self.listing = listing

        user = self.model("accounts", "User").objects.create(
            email="wireless-merge@student.test", password="test-password"
        )
        student = self.model("accounts", "Student").objects.create(user=user, student_name="Student")
        self.model("accounts", "StudentSkill").objects.create(
            student=student, skill=self.wifi, skill_level="BEGINNER"
        )
        self.model("accounts", "StudentSkill").objects.create(
            student=student, skill=self.wlan, skill_level="ADVANCED"
        )
        self.student = student

        self.model("scrape_jobs", "SkillAlias").objects.create(
            skill=self.wifi, alias_name="Wi-Fi", source="INTERNAL"
        )
        self.model("scrape_jobs", "SkillAlias").objects.create(
            skill=self.wlan,
            alias_name="Wireless LAN",
            source="INTERNAL",
        )
        self.model("scrape_jobs", "SkillSource").objects.create(
            skill=self.wifi,
            source="MALAYSIA_JD",
            external_label="WiFi",
        )
        self.model("scrape_jobs", "SkillSource").objects.create(
            skill=self.wlan,
            source="MALAYSIA_JD",
            external_label="WLAN",
        )

    def run_migration(self):
        self.migration_module().merge_wireless_networking_skills(self.apps, None)

    def test_rows_and_evidence_are_merged(self):
        self.run_migration()

        canonical = self.model("scrape_jobs", "Skill").objects.get(skill_name="Wireless Networking")
        self.assertEqual(canonical.pk, self.wifi.pk)
        self.assertFalse(self.model("scrape_jobs", "Skill").objects.filter(skill_name="WiFi").exists())
        self.assertFalse(self.model("scrape_jobs", "Skill").objects.filter(skill_name="WLAN").exists())
        self.assertEqual(canonical.skill_category, "Networking")
        self.assertEqual(canonical.skill_type, "Protocol")
        self.assertEqual(canonical.technical_domain, "Networking")

        job_skill = self.model("job_listings", "JobSkill").objects.get(job=self.listing, skill=canonical)
        self.assertEqual(job_skill.match_method, "MANUAL")
        self.assertEqual(job_skill.required_level, "ADVANCED")
        self.assertEqual(
            job_skill.requirement_status, "REQUIRED"
        )
        self.assertEqual(
            self.model("accounts", "StudentSkill").objects.get(
                student=self.student, skill=canonical
            ).skill_level,
            "ADVANCED",
        )

        for alias in ("WiFi", "Wi-Fi", "WLAN", "Wireless LAN"):
            self.assertEqual(
                self.model("scrape_jobs", "SkillAlias").objects.get(alias_name=alias).skill_id, canonical.pk
            )
        self.assertEqual(
            set(canonical.sources.values_list("external_label", flat=True)),
            {"WiFi", "WLAN"},
        )

    def test_merge_is_idempotent(self):
        self.run_migration()
        self.run_migration()

        canonical = self.model("scrape_jobs", "Skill").objects.get(skill_name="Wireless Networking")
        self.assertEqual(self.model("scrape_jobs", "Skill").objects.filter(pk=canonical.pk).count(), 1)
        for alias in ("WiFi", "Wi-Fi", "WLAN", "Wireless LAN"):
            self.assertEqual(
                self.model("scrape_jobs", "SkillAlias").objects.filter(
                    alias_name=alias, skill=canonical
                ).count(),
                1,
            )
