from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import AdminProfile, Company, Department, Student, User
from resources.models import TrainingProgramme

from .models import Announcement


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="MomentumQuest <system@example.edu>",
    FRONTEND_URL="https://momentumquest.example.edu",
)
class CompanyReviewDecisionTests(TestCase):
    """A company hears what was decided, by bell and by email."""

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="CS", name="Computing")

        cls.admin = User.objects.create_user(
            email="admin@admin.test", password="Strong1!",
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
            email_verified=True)
        AdminProfile.objects.create(user=cls.admin, admin_name="Admin")

        cls.student = User.objects.create_user(
            email="student@student.test", password="Strong1!",
            role=User.Role.STUDENT, email_verified=True)
        Student.objects.create(user=cls.student, student_name="Student")

        cls.company_user = cls._company("owner@company.test", "Owner Co")
        cls.other_company = cls._company("other@company.test", "Other Co")

    @staticmethod
    def _company(email, name):
        user = User.objects.create_user(
            email=email, password="Strong1!", role=User.Role.COMPANY,
            email_verified=True)
        Company.objects.create(user=user, company_name=name)
        return user

    def setUp(self):
        self.client = APIClient()
        mail.outbox = []
        self.programme = TrainingProgramme.objects.create(
            company=self.company_user.company_profile,
            department=self.department, title="Cloud Bootcamp")
        self.announcement = Announcement.objects.create(
            title="Career Fair", message="Join us",
            submitted_by=self.company_user,
            audience=Announcement.AudienceChoice.STUDENTS,
            approval_status=Announcement.ApprovalStatus.PENDING)

    def _patch(self, user, url, payload):
        self.client.force_authenticate(user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(url, payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)

    def _review_training(self, **payload):
        self._patch(
            self.admin,
            f"/api/resources/training/admin/{self.programme.pk}/review/",
            payload)

    def _review_announcement(self, **payload):
        self._patch(
            self.admin,
            f"/api/dashboard/admin/announcement-submissions/{self.announcement.pk}/review/",
            payload)

    def _feed(self, user):
        self.client.force_authenticate(user)
        response = self.client.get("/api/dashboard/notifications/")
        self.assertEqual(response.status_code, 200, response.data)
        return response.json()["results"]

    def _mail_to(self, user):
        return [m for m in mail.outbox if m.to == [user.email]]

    def test_nothing_is_reported_before_a_decision(self):
        self.assertEqual(self._feed(self.company_user), [])

    def test_approved_training_reaches_the_company(self):
        self._review_training(
            approval_status="APPROVED", visibility="DEPARTMENT")

        [event] = self._feed(self.company_user)
        self.assertEqual(
            event["title"], "Training programme approved: Cloud Bootcamp")
        self.assertIn("Computing students", event["detail"])
        self.assertEqual(event["href"], "/post-training")

        [message] = mail.outbox
        self.assertEqual(message.to, [self.company_user.email])
        self.assertIn("approved: Cloud Bootcamp", message.subject)
        self.assertIn("https://momentumquest.example.edu/post-training",
                      message.body)

    def test_rejected_training_reaches_the_company_with_the_reason(self):
        self._review_training(
            approval_status="REJECTED", rejection_reason="Dates are missing.")

        [event] = self._feed(self.company_user)
        self.assertEqual(
            event["title"], "Training programme rejected: Cloud Bootcamp")
        self.assertIn("Dates are missing.", event["detail"])

        [message] = mail.outbox
        self.assertIn("not approved", message.subject)
        self.assertIn("Dates are missing.", message.body)

    def test_approved_announcement_reaches_the_company_and_the_students(self):
        self._review_announcement(approval_status="APPROVED")

        [event] = self._feed(self.company_user)
        self.assertEqual(event["title"], "Announcement approved: Career Fair")
        self.assertEqual(event["href"], "/company-announcements")
        self.assertEqual(
            [row["title"] for row in self._feed(self.student)], ["Career Fair"])

        [to_company] = self._mail_to(self.company_user)
        self.assertIn("approved: Career Fair", to_company.subject)
        self.assertEqual(len(self._mail_to(self.student)), 1)

    def test_rejected_announcement_reaches_only_the_company(self):
        self._review_announcement(
            approval_status="REJECTED", rejection_reason="Add a venue.")

        [event] = self._feed(self.company_user)
        self.assertEqual(event["title"], "Announcement rejected: Career Fair")
        self.assertIn("Add a venue.", event["detail"])
        self.assertEqual(self._feed(self.student), [])

        [message] = mail.outbox
        self.assertEqual(message.to, [self.company_user.email])
        self.assertIn("Add a venue.", message.body)

    def test_another_company_is_told_nothing(self):
        self._review_training(approval_status="APPROVED", visibility="EVERYONE")
        self._review_announcement(approval_status="APPROVED")

        self.assertEqual(self._feed(self.other_company), [])
        self.assertEqual(self._mail_to(self.other_company), [])

    def test_resubmitting_clears_the_old_decision_and_alerts_the_admin(self):
        self._review_announcement(
            approval_status="REJECTED", rejection_reason="Add a venue.")
        mail.outbox = []

        self._patch(
            self.company_user,
            f"/api/dashboard/company/announcements/{self.announcement.pk}/",
            {"message": "<p>Join us in Hall A.</p>"})

        self.assertEqual(self._feed(self.company_user), [])
        self.assertIn("Announcement awaiting review: Career Fair",
                      [row["title"] for row in self._feed(self.admin)])
        self.assertEqual(len(self._mail_to(self.admin)), 1)

    def test_a_mail_failure_does_not_undo_the_review(self):
        with patch("dashboard.review_decisions.send_mail",
                   side_effect=RuntimeError("mail down")), \
                self.assertLogs("dashboard.review_decisions", "ERROR"):
            self._review_training(
                approval_status="APPROVED", visibility="EVERYONE")

        self.programme.refresh_from_db()
        self.assertEqual(self.programme.approval_status, "APPROVED")

    def test_company_training_submission_alerts_the_admin(self):
        self.client.force_authenticate(self.company_user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post("/api/resources/training/", {
                "title": "Data Camp", "description": "<p>Learn data.</p>",
                "programme_duration": "2 weeks",
                "department": self.department.name,
            }, format="json")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn("Training programme awaiting review: Data Camp",
                      [row["title"] for row in self._feed(self.admin)])
        self.assertEqual(len(self._mail_to(self.admin)), 1)
