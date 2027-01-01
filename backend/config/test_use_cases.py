"""Basic operations of each use case, and the flows that join them.

These back the unit and integration tables in the project report. Operations
already covered by a module's own tests are not repeated here; every request
goes through the real endpoint. Gemini and Stack Overflow are never called.
"""

import json
import re
import shutil
import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import (
    AdminInvitation, AdminProfile, Company, Department, Student, StudentSkill,
    StudentTargetRole, User,
)
from dashboard.models import Announcement
from job_listings.models import JobApplication, JobListing, JobSkill
from resources.models import (
    Course, LearningResource, TrainingProgramme,
)
from scrape_jobs.gemini_skill_extractor import TechnicalSkillMention
from scrape_jobs.models import MarketRole, Skill

PASSWORD = "Strong-Pass-1!"
NEW_PASSWORD = "Another-Pass-2!"
JOBS = "/api/job-listings/jobs/"
APPLICATIONS = "/api/job-listings/applications/"
TRAINING = "/api/resources/training/"
COURSES = "/api/resources/courses/"
INVITATIONS = "/api/auth/admin-invitations/"
COMPANY_ANNOUNCEMENTS = "/api/dashboard/company/announcements/"
EXTRACT_SYNOPSIS = "resources.serializers.extract_synopsis_skills"


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="MomentumQuest <system@example.edu>",
    FRONTEND_URL="https://momentumquest.example.edu",
)
class UseCaseTestCase(APITestCase):

    def setUp(self):
        # The domain check looks the address up in DNS.
        domain = patch("accounts.serializers.validate_real_email_domain")
        domain.start()
        self.addCleanup(domain.stop)
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        private = override_settings(PRIVATE_MEDIA_ROOT=root)
        private.enable()
        self.addCleanup(private.disable)

        self.department, _ = Department.objects.get_or_create(
            code="SE", defaults={"name": "Software Engineering"})
        self.python = Skill.objects.create(skill_name="Python")
        self.sql = Skill.objects.create(skill_name="SQL")
        self.role = MarketRole.objects.create(
            name="Backend Developer", broad_area="Software & Applications")

        self.student_user = self.user("student@example.edu", "STUDENT")
        self.student = Student.objects.create(
            user=self.student_user, student_name="Student",
            department=self.department)
        self.company_user = self.user("company@example.edu", "COMPANY")
        self.company = Company.objects.create(
            user=self.company_user, company_name="Acme")
        self.other_company_user = self.user("rival@example.edu", "COMPANY")
        Company.objects.create(
            user=self.other_company_user, company_name="Rival")
        self.admin = self.user("admin@example.edu", "ADMIN", is_staff=True)
        AdminProfile.objects.create(
            user=self.admin, admin_name="Admin", department=self.department)
        self.superadmin = self.user(
            "super@example.edu", "ADMIN", is_staff=True, is_superuser=True)
        AdminProfile.objects.create(user=self.superadmin, admin_name="Super")
        mail.outbox = []

    @staticmethod
    def user(email, role, **extra):
        return User.objects.create_user(
            email=email, password=PASSWORD, role=role, is_active=True,
            email_verified=True, **extra)

    def call(self, method, url, data=None, user=None, status=200, **kwargs):
        self.client.force_authenticate(user)
        kwargs.setdefault("format", "json")
        with self.captureOnCommitCallbacks(execute=True):
            response = getattr(self.client, method)(url, data, **kwargs)
        self.assertEqual(
            response.status_code, status, getattr(response, "data", None))
        return response

    def register(self, role="STUDENT", email="new@example.edu", status=201,
                 **extra):
        payload = {
            "email": email, "password": PASSWORD, "confirm_password": PASSWORD,
            "role": role, "name": "New User",
            "privacy_notice_accepted": True,
        }
        if role == "STUDENT":
            payload.update(department=self.department.name,
                           matric_number="S1", document_verification_consent=True)
        payload.update(extra)
        return self.call("post", "/api/auth/register/", payload, status=status)

    def login(self, email="student@example.edu", password=PASSWORD, status=200):
        return self.call("post", "/api/auth/login/",
                         {"email": email, "password": password}, status=status)

    def link(self):
        """uid and token from the newest emailed link."""
        found = re.search(r"uid=([^&\s]+)&token=(\S+)", mail.outbox[-1].body)
        return {"uid": found.group(1), "token": found.group(2)}

    def invitation_token(self):
        return re.search(r"token=(\S+)", mail.outbox[-1].body).group(1)

    def job(self, **extra):
        values = {
            "job_title": "Backend Developer", "company": self.company,
            "source_type": "COMPANY", "status": "ACTIVE",
            "market_role": self.role, "description": "Build APIs.",
        }
        values.update(extra)
        job = JobListing.objects.create(**values)
        JobSkill.objects.create(job=job, skill=self.python)
        return job

    def scraped_job(self, **extra):
        return self.job(**{
            "company": None, "company_name": "Scraped Co",
            "source_type": "SCRAPED", "posted_date": timezone.localdate(),
            "source_url": "https://example.test/jobs/1", **extra})

    def apply(self, job, status=201):
        with patch("job_listings.cv_parser.extract_text_from_pdf",
                   return_value="Skills\nPython\n"):
            parsed = self.call(
                "post", "/api/job-listings/cv/parse/",
                {"file": self.pdf(), "cv_processing_ack": True},
                user=self.student_user, format="multipart")
        return self.call("post", APPLICATIONS, {
            "job": job.pk, "needs_work_permit": False,
            "cv_parse_receipt": parsed.data["cv_parse_receipt"],
            "applicant_snapshot": {
                "skills": [{"skill_id": self.python.pk}],
                "education": ["BSc Computer Science"],
                "experience": ["Intern"]},
        }, user=self.student_user, status=status)

    def upload_certificate(self, skill):
        return self.call("post", "/api/resources/certificates/", {
            "skills": json.dumps([{"skill_id": skill.pk}]),
            "source": "Coursera", "certificate_name": "Certificate",
            "document_consent_ack": True, "file": self.pdf(),
        }, user=self.student_user, status=201, format="multipart")

    @staticmethod
    def pdf():
        return SimpleUploadedFile("file.pdf", b"%PDF-1.4\n" + b"0" * 512,
                                  content_type="application/pdf")

    def public_job_ids(self, query=""):
        rows = self.call("get", "/api/job-listings/public/" + query,
                         user=self.student_user).json()
        return [row["id"] for row in rows]

    def feed(self, user):
        rows = self.call("get", "/api/dashboard/notifications/", user=user)
        return [row["title"] for row in rows.json()["results"]]

    def announcements(self, user):
        rows = self.call("get", "/api/dashboard/announcements/", user=user)
        return [row["title"] for row in rows.json()]

    def mail_to(self, user):
        return [m for m in mail.outbox if user.email in m.to]


class AccountUnitTests(UseCaseTestCase):
    """UC-1 Sign Up, UC-2 Login, UC-3 Reset Password, UC-4 Token Validation."""

    def test_student_sign_up(self):
        self.register()
        user = User.objects.get(email="new@example.edu")
        self.assertFalse(user.is_active)
        self.assertEqual(user.student_profile.department, self.department)
        self.assertEqual(len(self.mail_to(user)), 1)

    def test_company_sign_up(self):
        self.register("COMPANY")
        user = User.objects.get(email="new@example.edu")
        self.assertEqual(user.company_profile.company_name, "New User")
        self.assertEqual(len(self.mail_to(user)), 1)

    def test_sign_up_with_weak_or_mismatched_password(self):
        for password, confirm in (("weakpass", "weakpass"),
                                  (PASSWORD, NEW_PASSWORD)):
            self.register(password=password, confirm_password=confirm,
                          status=400)
        self.assertFalse(User.objects.filter(email="new@example.edu").exists())

    def test_sign_up_with_registered_email(self):
        response = self.register(email="student@example.edu", status=400)
        self.assertIn("email", response.data)

    def test_login_with_correct_details(self):
        response = self.login()
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)

    def test_login_with_wrong_password(self):
        self.assertNotIn("access", self.login(password="Wrong-1!", status=401).data)

    def test_login_before_verifying_email(self):
        self.register()
        response = self.login("new@example.edu", status=401)
        self.assertIn("verify your email", str(response.data))

    def test_request_password_reset(self):
        self.call("post", "/api/auth/password-reset/",
                  {"email": "student@example.edu"})
        [message] = self.mail_to(self.student_user)
        self.assertIn("/reset-password?uid=", message.body)

    def test_request_reset_for_unregistered_email(self):
        known = self.call("post", "/api/auth/password-reset/",
                          {"email": "student@example.edu"})
        mail.outbox = []
        unknown = self.call("post", "/api/auth/password-reset/",
                            {"email": "nobody@example.edu"})
        self.assertEqual(known.data, unknown.data)
        self.assertEqual(mail.outbox, [])

    def _reset(self, status=200, **extra):
        return self.call("post", "/api/auth/password-reset/confirm/", {
            **self.link(), "password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD, **extra}, status=status)

    def test_set_new_password(self):
        self.call("post", "/api/auth/password-reset/",
                  {"email": "student@example.edu"})
        self._reset(password="weakpass", confirm_password="weakpass", status=400)
        self._reset()
        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password(NEW_PASSWORD))

    def test_reset_link_works_once(self):
        self.call("post", "/api/auth/password-reset/",
                  {"email": "student@example.edu"})
        self._reset()
        self._reset(status=400)

    def test_verify_email(self):
        self.register()
        self.call("post", "/api/auth/verify-email/", self.link())
        user = User.objects.get(email="new@example.edu")
        self.assertTrue(user.is_active and user.email_verified)

    def test_verify_email_with_invalid_or_expired_link(self):
        self.register()
        link = self.link()
        self.call("post", "/api/auth/verify-email/",
                  {**link, "token": "wrong"}, status=400)
        later = default_token_generator._now() + timedelta(days=2)
        with patch.object(default_token_generator, "_now", return_value=later):
            self.call("post", "/api/auth/verify-email/", link, status=400)
        self.assertFalse(User.objects.get(email="new@example.edu").is_active)

    def test_refresh_token(self):
        refresh = self.login().data["refresh"]
        response = self.call("post", "/api/auth/token/refresh/",
                             {"refresh": refresh})
        self.assertIn("access", response.data)
        self.call("post", "/api/auth/token/refresh/",
                  {"refresh": "invalid"}, status=401)

    def test_open_page_with_invalid_token(self):
        self.client.force_authenticate(None)
        for header in ({}, {"HTTP_AUTHORIZATION": "Bearer invalid"}):
            self.assertEqual(
                self.client.get("/api/auth/profile/", **header).status_code, 401)


class StudentUnitTests(UseCaseTestCase):
    """UC-5, UC-8, UC-14, UC-16 and UC-17."""

    @patch("scrape_jobs.gemini_skill_extractor.GeminiSkillExtractor.extract",
           return_value=[])
    def test_scraping_the_same_job_again_updates_it(self, _extract):
        from scrape_jobs.services import save_scraped_job
        advert = {"job_title": "Data Analyst", "description": "Reports.",
                  "source_url": "https://example.test/job/9"}
        _, created = save_scraped_job(advert)
        listing, created_again = save_scraped_job(
            {**advert, "description": "Dashboards."})
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(JobListing.objects.count(), 1)
        self.assertIn("Dashboards", listing.description)

    def test_view_announcements_for_own_role(self):
        for audience in ("STUDENTS", "COMPANIES", "EVERYONE"):
            Announcement.objects.create(
                title=audience, message="Text", audience=audience,
                submitted_by=self.superadmin, approval_status="APPROVED",
                publish_time=timezone.now())
        self.assertCountEqual(self.announcements(self.student_user),
                              ["STUDENTS", "EVERYONE"])
        self.assertCountEqual(self.announcements(self.company_user),
                              ["COMPANIES", "EVERYONE"])

    def test_selected_resource_has_its_provider_link(self):
        resource = LearningResource.objects.create(
            title="Learn SQL", platform="Coursera", skill=self.sql,
            url="https://www.coursera.org/learn/sql")
        rows = self.call("get", f"/api/dashboard/skill-resources/?skill={self.sql.pk}",
                         user=self.student_user).json()
        self.assertIn(resource.url, json.dumps(rows))

    def test_view_job_details(self):
        job = self.scraped_job()
        data = self.call("get", f"/api/scrape-jobs/scraped/{job.pk}/",
                         user=self.student_user).data
        self.assertEqual(data["job_title"], "Backend Developer")
        self.assertEqual(data["source_url"], job.source_url)

    def test_apply_to_the_same_job_twice(self):
        job = self.job()
        self.apply(job)
        self.assertIn("already applied", str(self.apply(job, status=400).data))
        self.assertEqual(JobApplication.objects.count(), 1)


class CompanyUnitTests(UseCaseTestCase):
    """UC-19 to UC-24."""

    def test_add_job_listing(self):
        self.call("post", JOBS, {
            "job_title": "Data Engineer", "description": "Python and SQL.",
            "required_skills": ["Python", "SQL"],
        }, user=self.company_user, status=201)
        job = JobListing.objects.get()
        self.assertEqual((job.company, job.status), (self.company, "ACTIVE"))
        self.assertEqual(job.job_skills.count(), 2)

    def test_add_job_listing_without_title(self):
        response = self.call("post", JOBS, {"description": "Python."},
                             user=self.company_user, status=400)
        self.assertIn("job_title", response.data)
        self.assertFalse(JobListing.objects.exists())

    def test_edit_job_listing(self):
        job = self.job()
        self.call("patch", f"{JOBS}{job.pk}/", {"job_title": "Senior Developer"},
                  user=self.company_user)
        job.refresh_from_db()
        self.assertEqual(job.job_title, "Senior Developer")
        self.assertEqual(job.job_skills.count(), 1)

    def test_close_and_reopen_job_listing(self):
        job = self.job()
        for status in ("CLOSED", "ACTIVE"):
            self.call("patch", f"{JOBS}{job.pk}/", {"status": status},
                      user=self.company_user)
            job.refresh_from_db()
            self.assertEqual(job.status, status)

    def test_other_company_cannot_edit_job_listing(self):
        job = self.job()
        self.call("patch", f"{JOBS}{job.pk}/", {"job_title": "Changed"},
                  user=self.other_company_user, status=404)
        job.refresh_from_db()
        self.assertEqual(job.job_title, "Backend Developer")

    def test_delete_job_listing(self):
        job = self.job()
        self.call("delete", f"{JOBS}{job.pk}/", user=self.company_user, status=204)
        self.assertFalse(JobListing.objects.exists())

    def test_other_company_cannot_delete_job_listing(self):
        job = self.job()
        self.call("delete", f"{JOBS}{job.pk}/", user=self.other_company_user,
                  status=404)
        self.assertTrue(JobListing.objects.filter(pk=job.pk).exists())

    def test_view_received_applications(self):
        JobApplication.objects.create(student=self.student, job=self.job())
        url = "/api/job-listings/company/applications/"
        self.assertEqual(
            len(self.call("get", url, user=self.company_user).data), 1)
        self.assertEqual(
            len(self.call("get", url, user=self.other_company_user).data), 0)

    def test_change_application_status(self):
        application = JobApplication.objects.create(
            student=self.student, job=self.job())
        for status in ("SHORTLISTED", "REJECTED"):
            self.call("patch", f"{APPLICATIONS}{application.pk}/status/",
                      {"status": status}, user=self.company_user)
            application.refresh_from_db()
            self.assertEqual(application.status, status)

    def test_post_training_programme(self):
        self.call("post", TRAINING, {
            "title": "Cloud Bootcamp", "department": self.department.name,
        }, user=self.company_user, status=201)
        programme = TrainingProgramme.objects.get()
        self.assertEqual(programme.company, self.company)
        self.assertEqual(programme.approval_status, "PENDING")

    def test_post_training_programme_without_title_or_department(self):
        for payload, field in (({"title": "Cloud Bootcamp"}, "department"),
                               ({"department": self.department.name}, "title")):
            response = self.call("post", TRAINING, payload,
                                 user=self.company_user, status=400)
            self.assertIn(field, response.data)
        self.assertFalse(TrainingProgramme.objects.exists())

    def test_submit_announcement_without_title(self):
        response = self.call(
            "post", COMPANY_ANNOUNCEMENTS, {"message": "Join us"},
            user=self.company_user, status=400)
        self.assertIn("title", response.data)
        self.assertFalse(Announcement.objects.exists())

    def test_withdraw_announcement(self):
        row = Announcement.objects.create(
            title="Fair", message="Join us", submitted_by=self.company_user,
            audience="STUDENTS", approval_status="PENDING")
        self.call("delete", f"{COMPANY_ANNOUNCEMENTS}{row.pk}/",
                  user=self.company_user, status=204)
        row.refresh_from_db()
        self.assertEqual(row.approval_status, "WITHDRAWN")


class AdminUnitTests(UseCaseTestCase):
    """UC-25 to UC-29."""

    def programme(self):
        return TrainingProgramme.objects.create(
            company=self.company, department=self.department, title="Bootcamp")

    def test_view_pending_training_programmes(self):
        self.programme()
        rows = self.call("get", TRAINING + "admin/?status=PENDING",
                         user=self.admin).json()
        self.assertEqual([row["title"] for row in rows], ["Bootcamp"])

    def test_reject_training_programme_without_reason(self):
        programme = self.programme()
        self.call("patch", f"{TRAINING}admin/{programme.pk}/review/",
                  {"approval_status": "REJECTED"}, user=self.admin, status=400)
        programme.refresh_from_db()
        self.assertEqual(programme.approval_status, "PENDING")

    def test_post_announcement(self):
        self.call("post", "/api/dashboard/announcements/create/", {
            "title": "Briefing", "message": "Friday", "audience": "EVERYONE",
        }, user=self.superadmin, status=201)
        row = Announcement.objects.get()
        self.assertEqual(row.approval_status, "APPROVED")
        self.assertIsNotNone(row.publish_time)

    def test_post_announcement_without_title(self):
        response = self.call("post", "/api/dashboard/announcements/create/",
                             {"message": "Friday", "audience": "EVERYONE"},
                             user=self.superadmin, status=400)
        self.assertIn("title", response.data)
        self.assertFalse(Announcement.objects.exists())

    def test_delete_announcement(self):
        row = Announcement.objects.create(
            title="Old", message="Text", submitted_by=self.admin,
            audience="EVERYONE", approval_status="APPROVED",
            publish_time=timezone.now())
        self.call("delete", f"/api/dashboard/announcements/{row.pk}/",
                  user=self.admin, status=204)
        self.assertFalse(Announcement.objects.exists())

    def course(self):
        return Course.objects.create(
            course_code="WIX1002", title="Programming", skill=self.python,
            synopsis="Python basics.")

    def test_view_and_search_courses(self):
        self.course()
        Course.objects.create(course_code="WIA2001", title="Databases",
                              skill=self.sql, synopsis="SQL.")
        self.assertEqual(
            len(self.call("get", COURSES, user=self.admin).data), 2)
        found = self.call("get", COURSES + "?search=WIX1002", user=self.admin)
        self.assertEqual([row["title"] for row in found.data], ["Programming"])

    def test_add_course_with_existing_code_or_no_synopsis(self):
        self.course()
        duplicate = self.call("post", COURSES, {
            "course_code": "WIX1002", "title": "Another", "synopsis": "SQL.",
        }, user=self.admin, status=400)
        self.assertEqual(str(duplicate.data["course_code"][0]),
                         "WIX1002 is already used by Programming.")
        missing = self.call("post", COURSES, {
            "course_code": "WIX9999", "title": "Another"},
            user=self.admin, status=400)
        self.assertIn("synopsis", missing.data)
        self.assertEqual(Course.objects.count(), 1)

    def test_edit_course(self):
        course = self.course()
        self.call("patch", f"{COURSES}{course.pk}/",
                  {"title": "Fundamentals of Programming"}, user=self.admin)
        course.refresh_from_db()
        self.assertEqual(course.title, "Fundamentals of Programming")

    def test_delete_course(self):
        course = self.course()
        self.call("delete", f"{COURSES}{course.pk}/", user=self.admin, status=204)
        self.assertFalse(Course.objects.exists())

    def test_only_admin_can_manage_courses(self):
        course = self.course()
        for user in (self.student_user, self.company_user):
            self.call("delete", f"{COURSES}{course.pk}/", user=user, status=403)
        self.assertTrue(Course.objects.exists())

    def invite(self):
        self.call("post", INVITATIONS, {
            "email": "invited@example.edu", "role": "DEPARTMENT_ADMIN",
            "department": self.department.name,
        }, user=self.superadmin, status=201)
        return AdminInvitation.objects.get()

    def accept(self, token, status=201):
        return self.call("post", INVITATIONS + "accept/", {
            "token": token, "name": "Invited", "admin_name": "Invited",
            "password": PASSWORD, "confirm_password": PASSWORD}, status=status)

    def test_revoke_invitation(self):
        invitation = self.invite()
        self.call("post", f"{INVITATIONS}{invitation.pk}/revoke/",
                  user=self.superadmin)
        self.accept(self.invitation_token(), status=400)
        self.assertFalse(User.objects.filter(email=invitation.email).exists())

    def test_resend_invitation(self):
        invitation = self.invite()
        first = self.invitation_token()
        self.call("post", f"{INVITATIONS}{invitation.pk}/resend/",
                  user=self.superadmin)
        self.assertEqual(len(mail.outbox), 2)
        self.accept(first, status=400)
        self.accept(self.invitation_token())

    def test_used_or_expired_invitation(self):
        invitation = self.invite()
        token = self.invitation_token()
        AdminInvitation.objects.update(
            expires_at=timezone.now() - timedelta(minutes=1))
        self.accept(token, status=400)
        AdminInvitation.objects.update(
            status="PENDING", expires_at=timezone.now() + timedelta(hours=1))
        self.accept(token)
        self.accept(token, status=400)
        self.assertEqual(User.objects.filter(email=invitation.email).count(), 1)


class UseCaseIntegrationTests(UseCaseTestCase):
    """Complete flows that cross use cases and user roles."""

    def profile_with(self, access):
        self.client.force_authenticate(None)
        return self.client.get("/api/auth/profile/",
                               HTTP_AUTHORIZATION=f"Bearer {access}")

    def review_training(self, programme, **payload):
        self.call("patch", f"{TRAINING}admin/{programme.pk}/review/", payload,
                  user=self.admin)

    def test_sign_up_verify_login(self):
        self.register()
        self.login("new@example.edu", status=401)
        self.call("post", "/api/auth/verify-email/", self.link())
        access = self.login("new@example.edu").data["access"]
        response = self.profile_with(access)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["email"], "new@example.edu")

    def test_reset_password_then_login(self):
        self.call("post", "/api/auth/password-reset/",
                  {"email": "student@example.edu"})
        self.call("post", "/api/auth/password-reset/confirm/", {
            **self.link(), "password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD})
        self.login(status=401)
        self.login(password=NEW_PASSWORD)

    def test_each_role_opens_only_its_own_dashboard(self):
        users = {"student": self.student_user, "company": self.company_user,
                 "admin": self.admin}
        for page in users:
            for role, user in users.items():
                self.call("get", f"/api/dashboard/{page}/", user=user,
                          status=200 if page == role else 403)

    def test_invited_admin_logs_in(self):
        self.call("post", INVITATIONS, {
            "email": "invited@example.edu", "role": "DEPARTMENT_ADMIN",
            "department": self.department.name,
        }, user=self.superadmin, status=201)
        self.call("post", INVITATIONS + "accept/", {
            "token": self.invitation_token(), "name": "Invited",
            "admin_name": "Invited", "password": PASSWORD,
            "confirm_password": PASSWORD}, status=201)
        access = self.login("invited@example.edu").data["access"]
        self.client.force_authenticate(None)
        bearer = {"HTTP_AUTHORIZATION": f"Bearer {access}"}
        self.assertEqual(
            self.client.get("/api/dashboard/admin/", **bearer).status_code, 200)
        self.assertEqual(self.client.get(INVITATIONS, **bearer).status_code, 403)

    @patch("scrape_jobs.gemini_skill_extractor.GeminiSkillExtractor.extract")
    def test_scraped_job_reaches_trend_search_and_skill_gap(self, extract):
        from scrape_jobs.services import save_scraped_job
        extract.return_value = [TechnicalSkillMention(
            canonical_name="Python", surface_form="Python", evidence="Python",
            skill_type="Programming language")]
        listing, _ = save_scraped_job({
            "job_title": "Backend Developer", "description": "Python required.",
            "posted_date": timezone.localdate(),
            "source_url": "https://example.test/job/7"})
        self.assertEqual(listing.market_role, self.role)
        StudentTargetRole.objects.create(
            student=self.student, market_role=self.role)

        found = self.call("get", "/api/scrape-jobs/scraped/?search=Backend",
                          user=self.student_user).json()
        found = found["results"] if isinstance(found, dict) else found
        self.assertEqual([row["id"] for row in found], [listing.pk])
        demand = self.call("get", "/api/dashboard/market-demand/",
                           user=self.student_user).json()
        self.assertEqual(demand["total_postings"], 1)
        self.assertEqual(demand["top_market_roles"][0]["name"], self.role.name)
        gap = self.call("get", "/api/dashboard/skill-gap/",
                        user=self.student_user).data
        self.assertEqual([s["skill"] for s in gap["missing_skills"]], ["Python"])

    def test_target_job_title_drives_skill_gap(self):
        self.scraped_job()
        self.call("patch", "/api/auth/profile/",
                  {"target_roles": [self.role.name]}, user=self.student_user)
        gap = self.call("get", "/api/dashboard/skill-gap/",
                        user=self.student_user).data
        self.assertEqual(gap["target_role"], self.role.name)
        self.assertEqual([s["skill"] for s in gap["missing_skills"]], ["Python"])

    def test_certificate_closes_skill_gap(self):
        self.scraped_job()
        StudentTargetRole.objects.create(
            student=self.student, market_role=self.role)
        url = "/api/dashboard/skill-gap/"
        before = self.call("get", url, user=self.student_user).data
        self.upload_certificate(self.python)
        after = self.call("get", url, user=self.student_user).data
        self.assertEqual(
            (before["match_percentage"], after["match_percentage"]), (0, 100))
        self.assertEqual(after["missing_skills"], [])

    def test_posted_job_appears_in_student_search(self):
        self.call("post", JOBS, {
            "job_title": "Data Engineer", "description": "Python.",
            "required_skills": ["Python"],
        }, user=self.company_user, status=201)
        job = JobListing.objects.get()
        self.assertEqual(self.public_job_ids("?search=Data"), [job.pk])
        self.assertEqual(self.public_job_ids("?search=Nurse"), [])

    def test_edited_job_is_updated_for_students(self):
        job = self.job()
        self.call("patch", f"{JOBS}{job.pk}/", {"job_title": "Cloud Engineer"},
                  user=self.company_user)
        self.assertEqual(self.public_job_ids("?search=Cloud"), [job.pk])

    def test_closed_or_deleted_job_leaves_student_search(self):
        closed, deleted = self.job(), self.job()
        self.call("patch", f"{JOBS}{closed.pk}/", {"status": "CLOSED"},
                  user=self.company_user)
        self.call("delete", f"{JOBS}{deleted.pk}/", user=self.company_user,
                  status=204)
        self.assertEqual(self.public_job_ids(), [])
        self.apply(closed, status=400)

    def test_application_from_submission_to_acceptance(self):
        StudentSkill.objects.create(student=self.student, skill=self.python)
        self.apply(self.job())
        [received] = self.call(
            "get", "/api/job-listings/company/applications/",
            user=self.company_user).data
        for status in ("SHORTLISTED", "ACCEPTED"):
            self.call("patch", f"{APPLICATIONS}{received['id']}/status/",
                      {"status": status}, user=self.company_user)
        [mine] = self.call("get", APPLICATIONS, user=self.student_user).data
        self.assertEqual(mine["status"], "ACCEPTED")
        self.assertCountEqual(self.feed(self.student_user),
                              ["Application shortlisted", "Application accepted"])

    def test_training_programme_from_submission_to_student(self):
        self.call("post", TRAINING, {
            "title": "Bootcamp", "department": self.department.name,
        }, user=self.company_user, status=201)
        self.assertEqual(len(self.mail_to(self.admin)), 1)
        self.assertTrue(any("Bootcamp" in t for t in self.feed(self.admin)))
        approved = TRAINING + "approved/"
        self.assertEqual(
            len(self.call("get", approved, user=self.student_user).data), 0)
        self.review_training(TrainingProgramme.objects.get(),
                             approval_status="APPROVED", visibility="DEPARTMENT")
        [row] = self.call("get", approved, user=self.student_user).data
        self.assertEqual(row["title"], "Bootcamp")
        self.assertEqual(self.feed(self.company_user),
                         ["Training programme approved: Bootcamp"])
        self.assertEqual(len(self.mail_to(self.company_user)), 1)

    def test_rejected_training_programme_is_resubmitted(self):
        programme = TrainingProgramme.objects.create(
            company=self.company, department=self.department, title="Bootcamp")
        self.review_training(programme, approval_status="REJECTED",
                             rejection_reason="Add the dates.")
        self.assertIn("Add the dates.", self.mail_to(self.company_user)[0].body)
        self.call("patch", f"{TRAINING}{programme.pk}/",
                  {"description": "1 to 5 March"}, user=self.company_user)
        programme.refresh_from_db()
        self.assertEqual(programme.approval_status, "PENDING")
        self.assertEqual(len(self.mail_to(self.admin)), 1)

    def test_company_announcement_from_submission_to_student(self):
        self.call("post", COMPANY_ANNOUNCEMENTS,
                  {"title": "Career Fair", "message": "Join us"},
                  user=self.company_user, status=201)
        self.assertEqual(len(self.mail_to(self.admin)), 1)
        self.assertEqual(self.announcements(self.student_user), [])
        row = Announcement.objects.get()
        self.call("patch",
                  f"/api/dashboard/admin/announcement-submissions/{row.pk}/review/",
                  {"approval_status": "APPROVED"}, user=self.admin)
        self.assertEqual(self.announcements(self.student_user), ["Career Fair"])
        self.assertIn("Career Fair", self.feed(self.student_user))
        self.assertEqual(len(self.mail_to(self.student_user)), 1)
        self.assertEqual(len(self.mail_to(self.company_user)), 1)

    def test_admin_announcement_reaches_chosen_audience(self):
        self.call("post", "/api/dashboard/announcements/create/", {
            "title": "For companies", "message": "Text", "audience": "COMPANIES",
        }, user=self.superadmin, status=201)
        self.assertEqual(self.announcements(self.company_user), ["For companies"])
        self.assertEqual(self.announcements(self.student_user), [])
        self.assertEqual(len(self.mail_to(self.company_user)), 1)
        self.assertEqual(self.mail_to(self.student_user), [])
