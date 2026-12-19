"""The admin curriculum gap: high-demand skills no course teaches."""

from datetime import date, timedelta

from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from accounts.models import AdminProfile, User
from job_listings.models import JobListing, JobSkill
from resources.models import Course, CourseSkill
from scrape_jobs.models import Skill

from .curriculum_gap import build_curriculum_gap


TODAY = date(2026, 12, 18)


def advert(n, days_ago, skills):
    """skills: {Skill: requirement_status}."""
    job = JobListing.objects.create(
        job_title=f"Engineer {n}",
        source_type=JobListing.SourceType.SCRAPED,
        source_url=f"https://example.test/jobs/{n}",
        posted_date=TODAY - timedelta(days=days_ago))
    for skill, status in skills.items():
        JobSkill.objects.create(job=job, skill=skill, requirement_status=status)
    return job


def course(code, *skills):
    row = Course.objects.create(course_code=code, title=f"Course {code}",
                                skill=skills[0])
    for i, skill in enumerate(skills):
        CourseSkill.objects.create(course=row, skill=skill, is_primary=i == 0)
    return row


@override_settings(CURRICULUM_GAP_WINDOW_DAYS=90,
                   CURRICULUM_GAP_HIGH_DEMAND_PCT=20,
                   CURRICULUM_GAP_LOW_DEMAND_PCT=10)
class CurriculumGapTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        def skill(name, **extra):
            return Skill.objects.create(skill_name=name, is_active=True, **extra)

        cls.python = skill("Python")
        cls.aws = skill("AWS")
        cls.docker = skill("Docker")
        cls.rust = skill("Rust")
        cls.communication = skill("Communication", skill_category="Soft Skill")
        cls.held = Skill.objects.create(
            skill_name="Held Name", is_active=False,
            catalogue_status=Skill.CatalogueStatus.REVIEW_REQUIRED)

        R, P = "REQUIRED", "PREFERRED"
        # Ten adverts in the window.
        for n in range(10):
            skills = {cls.communication: R}
            if n < 6:
                skills[cls.python] = R
            if n < 4:
                skills[cls.aws] = R
            if n < 6:
                skills[cls.docker] = P      # 6 x 0.5 = 30%
            if n == 0:
                skills[cls.rust] = R        # 10%: not "low"
            advert(n, days_ago=n, skills=skills)
        # Outside the window: must not count at all.
        advert(99, days_ago=120, skills={cls.aws: R, cls.rust: R})

        course("WIX1002", cls.python, cls.rust)
        course("WIA2001", cls.held)

    def gap(self):
        return build_curriculum_gap(today=TODAY)

    def names(self, rows):
        return [row["skill"] for row in rows]

    def test_only_adverts_inside_the_window_count(self):
        self.assertEqual(self.gap()["advert_count"], 10)

    def test_a_high_demand_skill_no_course_teaches_is_a_gap(self):
        result = self.gap()

        self.assertEqual(self.names(result["gaps"]), ["AWS", "Docker"])
        self.assertEqual(result["gaps"][0]["demand_percentage"], 40.0)

    def test_preferred_counts_half(self):
        docker = next(r for r in self.gap()["gaps"] if r["skill"] == "Docker")

        self.assertEqual(docker["demand_percentage"], 30.0)
        self.assertEqual(docker["advert_count"], 6)

    def test_a_taught_high_demand_skill_is_covered_with_its_courses(self):
        covered = self.gap()["covered"]

        self.assertEqual(self.names(covered), ["Python"])
        self.assertEqual(covered[0]["courses"], ["WIX1002 Course WIX1002"])

    def test_soft_skills_are_left_out(self):
        result = self.gap()

        self.assertNotIn("Communication",
                         self.names(result["gaps"]) + self.names(result["covered"]))

    def test_a_taught_skill_below_the_low_threshold_is_listed(self):
        with self.settings(CURRICULUM_GAP_LOW_DEMAND_PCT=15):
            low = self.gap()["low_demand_taught"]

        self.assertEqual(self.names(low), ["Rust"])

    def test_a_skill_held_for_review_is_reported_not_counted(self):
        result = self.gap()

        self.assertEqual(result["pending_review_skills"], ["Held Name"])
        self.assertEqual(result["summary"]["taught_skills"], 2)

    def test_the_summary_gives_coverage(self):
        summary = self.gap()["summary"]

        self.assertEqual(summary["high_demand_skills"], 3)
        self.assertEqual(summary["covered"], 1)
        self.assertEqual(summary["gaps"], 2)
        self.assertEqual(summary["coverage_percentage"], 33.3)

    def test_no_adverts_means_no_coverage_figure(self):
        JobListing.objects.all().delete()

        summary = self.gap()["summary"]

        self.assertEqual(summary["high_demand_skills"], 0)
        self.assertIsNone(summary["coverage_percentage"])


class CurriculumGapEndpointTests(APITestCase):

    def test_admins_can_read_it(self):
        admin = User.objects.create_user(
            email="gap-admin@example.edu", password="Sufficient-Pass-1",
            role=User.Role.ADMIN, is_staff=True, is_active=True,
            email_verified=True)
        AdminProfile.objects.create(user=admin, admin_name="Admin")
        self.client.force_authenticate(user=admin)

        response = self.client.get("/api/dashboard/admin/curriculum-gap/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("gaps", response.data)

    def test_students_cannot(self):
        student = User.objects.create_user(
            email="gap-student@example.edu", password="Sufficient-Pass-1",
            role=User.Role.STUDENT, is_active=True, email_verified=True)
        self.client.force_authenticate(user=student)

        response = self.client.get("/api/dashboard/admin/curriculum-gap/")

        self.assertEqual(response.status_code, 403)
