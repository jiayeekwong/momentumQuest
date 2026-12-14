"""Tell administrators that a company submission is waiting for their review.

Two channels, one rule for who is told:

* The notification bell (``pending_review_events``) is derived on every read,
  like the rest of dashboard/notifications.py, so an item disappears as soon
  as any administrator approves or rejects it.
* Email (``email_admins_of_pending_*``) is sent once, when a company submits
  or resubmits, from ``transaction.on_commit`` so a rolled-back submission
  never produces mail.

Who is told matches who can act. A training programme is reviewable by the
administrators of its department and by superusers (AdminTrainingListView); an
announcement by any administrator (AdminAnnouncementSubmissionListView).
Telling an administrator about something they cannot open would only send
them to a page that does not list it.

Mail is best-effort. The submission has already succeeded, and a provider
outage must not turn it into a failed request for the company.
"""

import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db.models import Q

from accounts.models import User
from resources.models import TrainingProgramme

from .models import Announcement


logger = logging.getLogger(__name__)

APPROVALS_PATH = "/approvals"


def _iso(value):
    return value.isoformat() if value else None


# --------------------------------------------------------------- who may act

def _admin_users():
    """Active platform administrators -- the is_platform_admin definition."""
    return User.objects.filter(
        role=User.Role.ADMIN, is_staff=True, is_active=True)


def _training_reviewers(department_id):
    reviewers = Q(is_superuser=True)
    if department_id:
        reviewers |= Q(admin_profile__department_id=department_id)
    return _admin_users().filter(reviewers)


def _can_review_training(user):
    """The department filter AdminTrainingListView applies, as a queryset."""
    rows = TrainingProgramme.objects.filter(
        approval_status=TrainingProgramme.ApprovalStatus.PENDING)
    if user.is_superuser:
        return rows
    department_id = getattr(
        getattr(user, "admin_profile", None), "department_id", None)
    return rows.filter(department_id=department_id) if department_id else rows.none()


# ---------------------------------------------------------------------- bell

def pending_review_events(user):
    """Submissions this administrator can approve or reject, newest first."""
    programmes = (
        _can_review_training(user)
        .select_related("company", "department")
        .order_by("-submission_time")[:20]
    )
    for programme in programmes:
        company = programme.company.company_name if programme.company_id else "A company"
        yield {
            "kind": "REVIEW",
            "at": _iso(programme.submission_time),
            "title": f"Training programme awaiting review: {programme.title}",
            "detail": (f"Submitted by {company}"
                       + (f" for {programme.department.name}"
                          if programme.department_id else "")),
            "status": programme.approval_status,
            "href": APPROVALS_PATH,
        }

    announcements = (
        Announcement.objects
        .filter(approval_status=Announcement.ApprovalStatus.PENDING,
                submitted_by__role=User.Role.COMPANY)
        .select_related("submitted_by__company_profile")
        .order_by("-submitted_at")[:20]
    )
    for announcement in announcements:
        yield {
            "kind": "REVIEW",
            "at": _iso(announcement.submitted_at),
            "title": f"Announcement awaiting review: {announcement.title}",
            "detail": f"Submitted by {_company_name(announcement.submitted_by)}",
            "status": announcement.approval_status,
            "href": APPROVALS_PATH,
        }


def _company_name(user):
    profile = getattr(user, "company_profile", None) if user else None
    return getattr(profile, "company_name", None) or "A company"


# --------------------------------------------------------------------- email

def _send(recipients, subject, text, log_ref):
    """One message per administrator, so no address is shown to another."""
    addresses = sorted({email for email in recipients if email})
    if not addresses:
        logger.warning("%s is awaiting review but no administrator has an "
                       "email address to tell.", log_ref)
        return 0

    messages = [
        EmailMultiAlternatives(
            subject=subject, body=text,
            from_email=settings.DEFAULT_FROM_EMAIL, to=[address])
        for address in addresses
    ]
    try:
        sent = get_connection().send_messages(messages)
    except Exception:
        # No addresses in the log, matching announcement_email.py.
        logger.exception("Could not email administrators about %s", log_ref)
        return 0

    if sent != len(messages):
        logger.error("%s review email accepted %s of %s messages",
                     log_ref, sent, len(messages))
    return sent


def _approvals_url():
    return f"{settings.FRONTEND_URL.rstrip('/')}{APPROVALS_PATH}"


def email_admins_of_pending_training(programme_id, *, resubmitted=False):
    """Email the administrators who can review this training programme."""
    programme = (TrainingProgramme.objects
                 .select_related("company", "department")
                 .filter(pk=programme_id).first())
    if (programme is None
            or programme.approval_status != TrainingProgramme.ApprovalStatus.PENDING):
        return 0

    company = programme.company.company_name if programme.company_id else "A company"
    department = programme.department.name if programme.department_id else "Not set"
    action = "updated and resubmitted" if resubmitted else "submitted"
    text = (
        f"{company} has {action} a training programme that needs your review "
        f"before students can see it.\n\n"
        f"Programme  : {programme.title}\n"
        f"Company    : {company}\n"
        f"Department : {department}\n\n"
        f"Review it in MomentumQuest: {_approvals_url()}\n"
    )
    recipients = _training_reviewers(programme.department_id).values_list(
        "email", flat=True)
    return _send(
        recipients,
        f"Training programme awaiting review: {programme.title}",
        text,
        f"Training programme {programme.pk}",
    )


def email_admins_of_pending_announcement(announcement_id, *, resubmitted=False):
    """Email every administrator: any of them can review an announcement."""
    announcement = (Announcement.objects
                    .select_related("submitted_by__company_profile")
                    .filter(pk=announcement_id).first())
    if (announcement is None
            or announcement.approval_status != Announcement.ApprovalStatus.PENDING):
        return 0

    company = _company_name(announcement.submitted_by)
    action = "updated and resubmitted" if resubmitted else "submitted"
    text = (
        f"{company} has {action} an announcement that needs your review "
        f"before students can see it.\n\n"
        f"Announcement : {announcement.title}\n"
        f"Company      : {company}\n\n"
        f"Review it in MomentumQuest: {_approvals_url()}\n"
    )
    return _send(
        _admin_users().values_list("email", flat=True),
        f"Announcement awaiting review: {announcement.title}",
        text,
        f"Announcement {announcement.pk}",
    )
