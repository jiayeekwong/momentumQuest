from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import AdminProfile, Company, Department, User
from resources.models import TrainingProgramme

from .models import Announcement
from .review_alerts import (
    email_admins_of_pending_announcement,
    email_admins_of_pending_training,
)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="MomentumQuest <system@example.edu>",
    FRONTEND_URL="https://momentumquest.example.edu",
)
class AdminReviewAlertTests(TestCase):
    """Admins hear about submissions they can review, by bell and by email."""

    @classmethod
    def setUpTestData(cls):
        cls.computing = Department.objects.create(code="CS", name="Computing")
        cls.business = Department.objects.create(code="BUS", name="Business")

        cls.company_user = User.objects.create_user(
            email="alerts@company.test", password="Strong1!",
            role=User.Role.COMPANY, email_verified=True)
        cls.company = Company.objects.create(
            user=cls.company_user, company_name="Alert Co")

        def admin(email, department=None, superuser=False):
            user = User.objects.create_user(
                email=email, password="Strong1!", role=User.Role.ADMIN,
                is_staff=True, is_superuser=superuser, email_verified=True)
            AdminProfile.objects.create(
                user=user, admin_name=email, department=department)
            return user

        cls.cs_admin = admin("cs@admin.test", cls.computing)
        cls.bus_admin = admin("bus@admin.test", cls.business)
        cls.super_admin = admin("super@admin.test", superuser=True)
        cls.inactive_admin = admin("gone@admin.test", cls.computing)
        cls.inactive_admin.is_active = False
        cls.inactive_admin.save(update_fields=["is_active"])

    def setUp(self):
        self.client = APIClient()
        mail.outbox = []

    def _programme(self, department):
        return TrainingProgramme.objects.create(
            company=self.company, department=department,
            title="Cloud Bootcamp")

    def _feed(self, user):
        self.client.force_authenticate(user)
        response = self.client.get("/api/dashboard/notifications/")
        self.assertEqual(response.status_code, 200, response.data)
        return [row for row in response.json()["results"]
                if row["kind"] == "REVIEW"]

    # ------------------------------------------------------------------ bell

    def test_training_is_shown_only_to_admins_who_can_review_it(self):
        self._programme(self.computing)

        self.assertEqual(len(self._feed(self.cs_admin)), 1)
        self.assertEqual(len(self._feed(self.super_admin)), 1)
        self.assertEqual(self._feed(self.bus_admin), [])

    def test_a_reviewed_programme_leaves_the_bell(self):
        programme = self._programme(self.computing)
        programme.approval_status = TrainingProgramme.ApprovalStatus.APPROVED
        programme.save()

        self.assertEqual(self._feed(self.cs_admin), [])

    def test_pending_reviews_come_before_published_announcements(self):
        self._programme(self.computing)
        Announcement.objects.create(title="Published later", message="Hi")

        self.client.force_authenticate(self.cs_admin)
        feed = self.client.get("/api/dashboard/notifications/").json()["results"]

        self.assertEqual([row["kind"] for row in feed], ["REVIEW", "ANNOUNCEMENT"])

    # ----------------------------------------------------------------- email

    def test_training_email_goes_to_department_admins_and_superusers(self):
        programme = self._programme(self.computing)

        sent = email_admins_of_pending_training(programme.pk)

        self.assertEqual(sent, 2)
        self.assertEqual(
            sorted(address for message in mail.outbox for address in message.to),
            ["cs@admin.test", "super@admin.test"])
        self.assertIn("Cloud Bootcamp", mail.outbox[0].subject)
        self.assertIn("https://momentumquest.example.edu/approvals",
                      mail.outbox[0].body)

    def test_announcement_email_goes_to_every_active_admin_separately(self):
        announcement = Announcement.objects.create(
            title="Career Fair", message="Join us",
            submitted_by=self.company_user,
            approval_status=Announcement.ApprovalStatus.PENDING)

        sent = email_admins_of_pending_announcement(announcement.pk)

        self.assertEqual(sent, 3)
        self.assertTrue(all(len(message.to) == 1 for message in mail.outbox))
        self.assertNotIn("gone@admin.test",
                         [message.to[0] for message in mail.outbox])

    def test_nothing_is_sent_once_the_item_is_no_longer_pending(self):
        programme = self._programme(self.computing)
        programme.approval_status = TrainingProgramme.ApprovalStatus.REJECTED
        programme.save()

        self.assertEqual(email_admins_of_pending_training(programme.pk), 0)
        self.assertEqual(mail.outbox, [])

    def test_company_submission_emails_admins_after_commit(self):
        self.client.force_authenticate(self.company_user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                "/api/dashboard/company/announcements/",
                {"title": "Graduate day", "message": "<p>Come along.</p>",
                 "categories": ["Career Event"]},
                format="json")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(mail.outbox), 3)
        self.assertIn("Graduate day", mail.outbox[0].subject)

    def test_company_resubmission_says_so(self):
        announcement = Announcement.objects.create(
            title="Career Fair", message="Join us",
            submitted_by=self.company_user,
            approval_status=Announcement.ApprovalStatus.REJECTED)
        self.client.force_authenticate(self.company_user)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(
                f"/api/dashboard/company/announcements/{announcement.pk}/",
                {"title": "Career Fair (revised)"}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(mail.outbox)
        self.assertIn("resubmitted", mail.outbox[0].body)
