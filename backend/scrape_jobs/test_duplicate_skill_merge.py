import importlib

from django.apps import apps
from django.test import SimpleTestCase, TestCase

from accounts.models import Student, StudentSkill, User
from job_listings.models import JobListing, JobSkill

from .catalogue import DATA_DIR, file_snapshot
from .models import Skill, SkillAlias, SkillRelationship, SkillSource

migration = importlib.import_module(
    "scrape_jobs.migrations.0035_merge_duplicate_skills")


class DuplicateSkillSeedTests(SimpleTestCase):
    """A fresh catalogue rebuild must reproduce the reviewed merges."""

    def test_only_the_reviewed_name_is_a_skill(self):
        snapshot = file_snapshot(DATA_DIR)
        skills = {row["skill_name"] for row in snapshot["skills"]}
        aliases = {row["alias_name"]: row for row in snapshot["aliases"]}

        for name, duplicates in migration.MERGES.items():
            self.assertIn(name, skills)
            for old in duplicates:
                with self.subTest(old=old):
                    self.assertNotIn(old, skills)
                    self.assertEqual(aliases[old]["skill_name"], name)
                    self.assertEqual(aliases[old]["is_active"], "true")

    def test_no_name_is_both_merged_and_kept(self):
        merged = [old.casefold() for group in migration.MERGES.values()
                  for old in group]
        self.assertEqual(len(merged), len(set(merged)))
        self.assertFalse(
            set(merged) & {name.casefold() for name in migration.MERGES})


class DuplicateSkillMergeTests(TestCase):
    def setUp(self):
        # The migrations already seeded some names, so start from empty.
        Skill.objects.all().delete()
        self.rest = Skill.objects.create(skill_name="REST API")
        self.restful = Skill.objects.create(
            skill_name="RESTful API", managed_by="AUTO_VERIFIER")
        self.restfuls = Skill.objects.create(
            skill_name="RESTful APIs", managed_by="AUTO_VERIFIER")
        self.other = Skill.objects.create(
            skill_name="Angular", managed_by="AUTO_VERIFIER")
        self.job = JobListing.objects.create(
            job_title="Backend Engineer", source_type="SCRAPED",
            source_url="https://example.test/merge-1")

    def link(self, skill, status, job=None, **values):
        return JobSkill.objects.create(
            job=job or self.job, skill=skill, requirement_status=status,
            **values)

    def merge(self):
        migration.merge_duplicates(apps, None)

    def test_an_advert_keeps_its_strongest_link(self):
        self.link(self.rest, "ROLE_IMPLIED")
        strongest = self.link(self.restful, "REQUIRED",
                              relationship_evidence="Must know RESTful API")
        self.link(self.restfuls, "PREFERRED")

        self.merge()

        kept = self.job.job_skills.get()
        self.assertEqual(kept.pk, strongest.pk)
        self.assertEqual(kept.skill_id, self.rest.pk)
        self.assertEqual(kept.requirement_status, "REQUIRED")
        self.assertEqual(kept.relationship_evidence, "Must know RESTful API")

    def test_a_link_to_only_the_duplicate_is_moved(self):
        self.link(self.restful, "PREFERRED")
        self.merge()
        self.assertEqual(self.job.job_skills.get().skill_id, self.rest.pk)

    def test_unrelated_skills_are_untouched(self):
        link = self.link(self.other, "REQUIRED")
        self.merge()
        self.other.refresh_from_db()
        link.refresh_from_db()
        self.assertEqual(self.other.managed_by, "AUTO_VERIFIER")
        self.assertEqual(link.skill_id, self.other.pk)

    def test_a_student_keeps_the_skill_once(self):
        user = User.objects.create_user(
            email="merge@student.test", password="Sufficient-Pass-1",
            role=User.Role.STUDENT)
        student = Student.objects.create(user=user, student_name="Student")
        for skill in (self.rest, self.restful, self.other):
            StudentSkill.objects.create(student=student, skill=skill)

        self.merge()

        self.assertCountEqual(
            StudentSkill.objects.filter(student=student)
            .values_list("skill_id", flat=True),
            [self.rest.pk, self.other.pk])

    def test_old_names_become_aliases_and_the_catalogue_follows(self):
        SkillAlias.objects.create(
            skill=self.rest, alias_name="restful api", source="MTO",
            is_active=False)
        SkillSource.objects.create(
            skill=self.restful, source="STACKOVERFLOW", external_label="rest")
        SkillRelationship.objects.create(
            from_skill=self.restful, to_skill=self.other,
            relationship_type="SUPPORTED_LANGUAGE")

        self.merge()

        self.assertFalse(Skill.objects.filter(
            skill_name__in=["RESTful API", "RESTful APIs"]).exists())
        alias = SkillAlias.objects.get(alias_name__iexact="RESTful API")
        self.assertEqual(alias.skill_id, self.rest.pk)
        self.assertTrue(alias.is_active)
        self.assertTrue(SkillAlias.objects.get(alias_name="REST").requires_context)
        self.assertEqual(
            SkillSource.objects.get(external_label="rest").skill_id,
            self.rest.pk)
        self.assertEqual(
            SkillRelationship.objects.get().from_skill_id, self.rest.pk)

    def test_a_lone_duplicate_takes_the_reviewed_name(self):
        gcp = Skill.objects.create(skill_name="GCP", managed_by="AUTO_VERIFIER")
        self.merge()
        gcp.refresh_from_db()
        self.assertEqual(gcp.skill_name, "Google Cloud Platform")
        self.assertEqual(gcp.managed_by, "SEED")

    def test_running_twice_changes_nothing_more(self):
        self.link(self.restful, "REQUIRED")
        self.merge()
        before = (list(JobSkill.objects.values()),
                  sorted(SkillAlias.objects.values_list("alias_name", "skill_id")))
        self.merge()
        self.assertEqual(before, (
            list(JobSkill.objects.values()),
            sorted(SkillAlias.objects.values_list("alias_name", "skill_id"))))

    def test_an_empty_catalogue_is_left_for_the_seed_files(self):
        Skill.objects.all().delete()
        self.merge()
        self.assertFalse(Skill.objects.exists())
