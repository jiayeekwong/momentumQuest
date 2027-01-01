"""What each request reads from the database, not only what it answers.

The database is hosted and its free plan meters every byte it sends. These
tests pin the reads that once used the whole monthly allowance, and check that
reading less still gives the same answer.
"""

import hashlib
import os
import subprocess
import sys
from datetime import date, timedelta

from django.conf import settings
from django.core.cache import caches
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import (
    AdminProfile, Company, Department, Student, StudentSkill, User,
)
from dashboard.models import Announcement
from job_listings.models import JobApplication, JobListing, JobSkill, SavedJob
from resources.models import CourseCatalogue, LearningResource
from resources.relevance import related_resources
from scrape_jobs.job_feed import region_of
from scrape_jobs.models import Skill, SkillAlias, SkillExtractionItem
from scrape_jobs.skill_extractor import build_skill_terms

FEED = "/api/scrape-jobs/scraped/"
LOCMEM = {**settings.CACHES, "reference": {
    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    "LOCATION": "test-reference"}}


def sql_of(queries):
    return "\n".join(row["sql"] for row in queries.captured_queries)


def make_student(email):
    user = User.objects.create_user(
        email=email, password="Strong-Pass-1!", role="STUDENT", is_active=True)
    student, _ = Student.objects.get_or_create(
        user=user, defaults={
            "student_name": email,
            "department": Department.objects.first()
            or Department.objects.create(name="Computing")})
    return user, student


def make_advert(number, skills=(), **values):
    advert = JobListing.objects.create(**{
        "job_title": f"Engineer {number}", "source_type": "SCRAPED",
        "source_url": f"https://my.jobstreet.com/job/{number}",
        "company_name": "Acme", "location": "Kuala Lumpur",
        "description": "A long description.", **values})
    for skill, status in skills:
        JobSkill.objects.create(job=advert, skill=skill,
                                requirement_status=status)
    return advert


class JobFeedTests(APITestCase):

    def setUp(self):
        self.user, self.student = make_student("feed@example.com")
        self.client.force_authenticate(self.user)
        self.skills = [
            Skill.objects.create(skill_name=f"Feed Skill {n}",
                                 skill_category="Programming")
            for n in range(6)]
        self.soft = Skill.objects.create(skill_name="Feed Talking",
                                         skill_category="Soft Skill")
        for skill in self.skills[:3]:
            StudentSkill.objects.create(student=self.student, skill=skill)
        statuses = ("REQUIRED", "PREFERRED", "ROLE_IMPLIED")
        for n in range(45):
            wanted = [(skill, statuses[(n + i) % 3])
                      for i, skill in enumerate(self.skills)
                      if (n >> i) & 1]
            if n % 9 == 0:
                wanted.append((self.soft, "REQUIRED"))
            make_advert(n, wanted)

    def test_no_list_reads_the_description(self):
        for query in ("", "?page=1", "?page=1&rank=match", "?search=Acme"):
            with self.subTest(query), CaptureQueriesContext(
                    connection) as queries:
                self.assertEqual(self.client.get(FEED + query).status_code, 200)
            sql = sql_of(queries)
            self.assertNotIn('"job_listings_joblisting"."description"', sql)
            self.assertNotIn('"relationship_evidence"', sql)

    def test_the_detail_page_still_carries_it(self):
        advert = JobListing.objects.first()
        self.assertEqual(
            self.client.get(f"{FEED}{advert.pk}/").json()["description"],
            "A long description.")

    def test_without_a_page_the_answer_is_still_a_plain_list(self):
        self.assertEqual(len(self.client.get(FEED).json()), 45)

    def test_a_page_is_bounded_whatever_is_asked_for(self):
        self.assertEqual(
            len(self.client.get(FEED + "?page=1").json()["results"]), 30)
        for n in range(100, 170):
            make_advert(n)
        page = self.client.get(FEED + "?page=1&page_size=5000").json()
        self.assertEqual(len(page["results"]), 100)
        self.assertEqual(page["count"], 115)

    def test_pages_follow_the_order_the_browser_used_to_sort_into(self):
        """Best score first, then most skills held, ties newest first."""
        everything = self.client.get(FEED).json()
        expected = sorted(everything, key=lambda row: (
            -(row["match_score"] or 0),
            -(row["skill_match"] or {"held": 0})["held"]))

        paged = []
        for page in (1, 2, 3):
            paged += self.client.get(
                f"{FEED}?rank=match&page_size=20&page={page}").json()["results"]
        self.assertEqual([(row["id"], row["match_score"]) for row in paged],
                         [(row["id"], row["match_score"]) for row in expected])
        self.assertIn(None, [row["match_score"] for row in paged])

    def test_an_advert_with_few_skills_cannot_come_first(self):
        """Holding the only skill an advert lists is not the best match."""
        short = make_advert(200, [(self.skills[0], "REQUIRED")])
        rows = self.client.get(
            FEED + "?rank=match&page=1&page_size=100").json()["results"]
        listed = {row["id"]: row for row in rows}[short.pk]
        self.assertIsNone(listed["match_score"])
        self.assertEqual(listed["skill_match"], {"held": 1, "listed": 1})
        self.assertGreater(rows[0]["match_score"], 0)

    def test_a_short_advert_that_fits_goes_above_a_zero_match(self):
        """Having the skills an advert lists beats having none of them."""
        held, missing = self.skills[:3], self.skills[3:]
        # Created oldest first, so the newest-first tie-break alone would put
        # them in the opposite order.
        low = make_advert(201, [(s, "REQUIRED") for s in (held[0], *missing)])
        fits = make_advert(202, [(s, "REQUIRED") for s in held[:2]])
        zero = make_advert(203, [(s, "REQUIRED") for s in missing])
        does_not_fit = make_advert(204, [(missing[0], "REQUIRED")])
        soft_only = make_advert(205, [(self.soft, "REQUIRED")])
        StudentSkill.objects.create(student=self.student, skill=self.soft)

        rows = self.client.get(
            FEED + "?rank=match&page=1&page_size=100").json()["results"]
        ours = {low.pk, fits.pk, zero.pk, does_not_fit.pk, soft_only.pk}
        self.assertEqual(
            [row["id"] for row in rows if row["id"] in ours],
            [low.pk, fits.pk, soft_only.pk, does_not_fit.pk, zero.pk])

    def test_equal_scores_go_by_skills_held_then_the_date_on_the_card(self):
        for skill in self.skills[3:]:
            StudentSkill.objects.create(student=self.student, skill=skill)
        today = timezone.localdate()

        def full_match(number, count, days_ago):
            return make_advert(
                number, [(s, "REQUIRED") for s in self.skills[:count]],
                posted_date=(None if days_ago is None
                             else today - timedelta(days=days_ago)))

        recent = full_match(301, 3, 2)
        most_skills = full_match(302, 5, 20)
        undated = full_match(303, 3, None)
        # Saved last, yet posted longest ago of the three-skill adverts.
        old = full_match(304, 3, 10)

        rows = self.client.get(
            FEED + "?rank=match&page=1&page_size=100").json()["results"]
        ours = {recent.pk, most_skills.pk, undated.pk, old.pk}
        shown = [row for row in rows if row["id"] in ours]
        self.assertEqual({row["match_score"] for row in shown}, {100})
        self.assertEqual([row["id"] for row in shown],
                         [most_skills.pk, undated.pk, recent.pk, old.pk])

    def test_a_student_with_no_skills_is_still_answered(self):
        user, _ = make_student("empty@example.com")
        self.client.force_authenticate(user)
        page = self.client.get(FEED + "?page=1&rank=match").json()
        self.assertEqual(page["count"], 45)
        self.assertEqual(page["results"][0]["match_score"], 0)

    def test_a_visitor_is_answered_without_a_score(self):
        self.client.force_authenticate(None)
        page = self.client.get(FEED + "?page=1&rank=match").json()
        self.assertEqual(page["count"], 45)
        self.assertEqual(page["saved_count"], 0)

    def test_a_company_account_is_answered_too(self):
        user = User.objects.create_user(
            email="feedco@example.com", password="Strong-Pass-1!",
            role="COMPANY", is_active=True)
        self.client.force_authenticate(user)
        page = self.client.get(FEED + "?page=1&rank=match").json()
        self.assertEqual(page["count"], 45)
        self.assertIsNone(page["results"][0]["match_score"])

    def test_the_saved_count_is_the_students_own_and_covers_every_page(self):
        _, other = make_student("other@example.com")
        adverts = list(JobListing.objects.order_by("posted_time")[:3])
        for advert in adverts[:2]:
            SavedJob.objects.create(student=self.student, job=advert)
        SavedJob.objects.create(student=other, job=adverts[2])

        page = self.client.get(FEED + "?page=1&page_size=5").json()
        self.assertEqual(page["saved_count"], 2)
        saved = self.client.get(FEED + "?page=1&saved=true").json()
        self.assertEqual({row["id"] for row in saved["results"]},
                         {advert.pk for advert in adverts[:2]})
        self.assertEqual(saved["saved_count"], 2)

    def test_the_region_menu_counts_every_result_and_filters_by_it(self):
        make_advert(900, location="Bangsar South, Kuala Lumpur (Hybrid)")
        make_advert(901, location="George Town, Penang")
        make_advert(902, location="Penang (Remote)")

        page = self.client.get(FEED + "?page=1&page_size=5").json()
        self.assertEqual(page["regions"], [
            {"label": "Kuala Lumpur", "count": 46},
            {"label": "Penang", "count": 2}])

        penang = self.client.get(FEED + "?page=1&region=penang").json()
        self.assertEqual(penang["count"], 2)
        # The menu must not collapse to the region that was chosen.
        self.assertEqual(len(penang["regions"]), 2)

    def test_regions_are_read_as_the_page_reads_them(self):
        for location, region in (
                ("Bangsar South, Kuala Lumpur (Hybrid)", "Kuala Lumpur"),
                ("Penang", "Penang"), ("", "Malaysia"),
                ("Petaling Jaya, Selangor", "Selangor")):
            self.assertEqual(region_of(location), region)


class RelatedResourceTransferTests(TestCase):

    def setUp(self):
        self.skill = Skill.objects.create(skill_name="Zigbee")
        SkillAlias.objects.create(skill=self.skill, alias_name="Zig Radio")
        rows = [(f"Zigbee course {n}", "", "AB"[n % 2]) for n in range(7)]
        rows += [(f"Zig Radio basics {n}", "", "B") for n in range(2)]
        rows += [(f"Radio {n}", "Skills you'll gain: Zigbee, RF. More", "A")
                 for n in range(3)]
        rows += [(f"Home {n}", "Uses zigbee in passing.", "C")
                 for n in range(3)]
        rows += [("Unrelated", "", "C")]
        for n, (title, card, platform) in enumerate(rows):
            url = f"https://courses.example/{n}"
            CourseCatalogue.objects.create(
                url=url, title=title, card_text=card, platform=platform)
            LearningResource.objects.create(
                skill=self.skill, url=url, title=title, platform=platform)

    def test_a_short_list_is_the_start_of_the_full_one(self):
        full, total = related_resources(self.skill, limit=None,
                                        authority={"Zigbee": "B"})
        for limit in (1, 5, 9, 10, 14, 50):
            with self.subTest(limit=limit):
                rows, count = related_resources(
                    self.skill, limit=limit, authority={"Zigbee": "B"})
                self.assertEqual([row.pk for row in rows],
                                 [row.pk for row in full[:limit]])
                self.assertEqual(count, total)

    def test_card_text_is_left_alone_when_titles_fill_the_list(self):
        with CaptureQueriesContext(connection) as queries:
            related_resources(self.skill, limit=5)
        self.assertNotIn("card_text", sql_of(queries))


@override_settings(CACHES=LOCMEM)
class ReferenceCacheTests(APITestCase):

    def setUp(self):
        caches["reference"].clear()
        self.addCleanup(caches["reference"].clear)

    def test_the_skill_picker_is_read_once(self):
        Skill.objects.create(skill_name="Cached Skill")
        first = self.client.get("/api/scrape-jobs/skills/").json()
        with self.assertNumQueries(0):
            second = self.client.get("/api/scrape-jobs/skills/").json()
        self.assertEqual(first, second)
        self.assertIn("Cached Skill", [row["skill_name"] for row in second])

    def test_a_search_is_never_answered_from_the_full_list(self):
        Skill.objects.create(skill_name="Alpha Tool")
        Skill.objects.create(skill_name="Beta Tool")
        self.client.get("/api/scrape-jobs/skills/")
        rows = self.client.get("/api/scrape-jobs/skills/?search=alpha").json()
        self.assertEqual([row["skill_name"] for row in rows], ["Alpha Tool"])


class VocabularyTests(TestCase):

    def test_aliases_do_not_bring_their_skill_along(self):
        skill = Skill.objects.create(skill_name="Vocab Skill")
        SkillAlias.objects.create(skill=skill, alias_name="VS One")
        SkillAlias.objects.create(skill=skill, alias_name="VS Two",
                                  requires_context=True)
        retired = Skill.objects.create(skill_name="Retired", is_active=False)
        SkillAlias.objects.create(skill=retired, alias_name="Old Name")

        with self.assertNumQueries(2):
            terms = build_skill_terms()
        self.assertEqual(sorted(terms[skill]), sorted([
            ("Vocab Skill", "DIRECT_CANONICAL"), ("VS One", "ALIAS"),
            ("VS Two", "CONTEXTUAL_ALIAS")]))
        self.assertNotIn(retired, terms)
        # Everything a caller reads from a matched skill is already here.
        with self.assertNumQueries(0):
            for row in terms:
                (row.id, row.skill_name, row.skill_category, row.skill_type)


class CompanyListingTests(APITestCase):

    def test_counting_applicants_does_not_fetch_them(self):
        user = User.objects.create_user(
            email="co@example.com", password="Strong-Pass-1!",
            role="COMPANY", is_active=True)
        company, _ = Company.objects.get_or_create(
            user=user, defaults={"company_name": "Co"})
        busy, quiet = (JobListing.objects.create(
            job_title=title, company=company, description="Text",
            closing_date=date(2099, 1, 1)) for title in ("Busy", "Quiet"))
        for n in range(3):
            _, student = make_student(f"applicant{n}@example.com")
            JobApplication.objects.create(
                student=student, job=busy, applicant_snapshot={"skills": []})

        self.client.force_authenticate(user)
        for url in ("/api/job-listings/jobs/", "/api/job-listings/public/"):
            with self.subTest(url), CaptureQueriesContext(
                    connection) as queries:
                rows = self.client.get(url).json()
            self.assertEqual(
                {row["job_title"]: row["applicants_count"] for row in rows},
                {"Busy": 3, "Quiet": 0})
            self.assertNotIn("applicant_snapshot", sql_of(queries))
        detail = self.client.get(f"/api/job-listings/jobs/{busy.pk}/").json()
        self.assertEqual(detail["applicants_count"], 3)


class PendingReviewBadgeTests(APITestCase):
    URL = "/api/dashboard/admin/pending-reviews/"

    def test_it_agrees_with_the_dashboard(self):
        company = User.objects.create_user(
            email="sub@example.com", password="Strong-Pass-1!",
            role="COMPANY", is_active=True)
        Announcement.objects.create(
            title="Hello", message="Text", submitted_by=company,
            audience=Announcement.AudienceChoice.STUDENTS,
            approval_status=Announcement.ApprovalStatus.PENDING)
        for superuser in (True, False):
            admin = User.objects.create_user(
                email=f"admin{superuser}@example.com",
                password="Strong-Pass-1!", role="ADMIN", is_active=True,
                is_staff=True, is_superuser=superuser)
            AdminProfile.objects.get_or_create(
                user=admin, defaults={"admin_name": "A"})
            self.client.force_authenticate(admin)
            badge = self.client.get(self.URL).json()
            stats = self.client.get("/api/dashboard/admin/").json()["stats"]
            self.assertEqual(badge["pending_reviews"], 1)
            self.assertEqual(badge, {key: stats[key] for key in badge})

    def test_only_administrators_may_read_it(self):
        user, _ = make_student("nosy@example.com")
        self.client.force_authenticate(user)
        self.assertEqual(self.client.get(self.URL).status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(self.URL).status_code, (401, 403))


class BatchCommandTransferTests(TestCase):

    def test_the_stored_hash_is_the_one_python_computed(self):
        texts = ["", "Plain", "Naïve – 职位 🚀\nline \\ two"]
        for n, text in enumerate(texts):
            make_advert(n, description=text)
        with open(os.devnull, "w") as quiet:
            call_command("reextract_job_skills", stdout=quiet)
        stored = {item.job.description: item.description_hash
                  for item in SkillExtractionItem.objects.select_related("job")}
        for text, digest in stored.items():
            self.assertEqual(
                digest, hashlib.sha256(text.encode("utf-8")).hexdigest())
        self.assertEqual(len(stored), 3)


class LiveServiceGuardTests(SimpleTestCase):

    def test_the_suite_has_no_live_extraction_services(self):
        self.assertEqual(settings.GEMINI_API_KEY, "")
        self.assertFalse(settings.GEMINI_SKILL_EXTRACTION_ENABLED)
        self.assertFalse(settings.STACKOVERFLOW_SKILL_VERIFICATION_ENABLED)


class TestDatabaseGuardTests(SimpleTestCase):

    def load_settings(self, **extra):
        env = {**os.environ, "DB_HOST": "ep-example.neon.tech",
               "TEST_DB_HOST": "", "ALLOW_REMOTE_TEST_DB": "", **extra}
        return subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.argv = ['manage.py', 'test'];"
             "from config import settings;"
             "print(settings.DATABASES['default']['HOST'])"],
            cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)

    def test_the_suite_refuses_to_run_on_neon(self):
        result = self.load_settings()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("TEST_DB_HOST", result.stderr)

    def test_a_local_test_server_is_used_instead(self):
        result = self.load_settings(TEST_DB_HOST="localhost")
        self.assertEqual(result.stdout.strip(), "localhost", result.stderr)

    def test_it_can_be_overridden_on_purpose(self):
        result = self.load_settings(ALLOW_REMOTE_TEST_DB="true")
        self.assertEqual(result.stdout.strip(), "ep-example.neon.tech",
                         result.stderr)
