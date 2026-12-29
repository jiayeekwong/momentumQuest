"""Tell a company what an administrator decided about its submission.

The other half of review_alerts.py, which tells administrators that something
is waiting. Two channels, for training programmes and announcements alike:

* The notification bell (``company_decision_events``) is derived from the
  submission itself on every read. Editing a rejected item sends it back to
  PENDING and clears ``reviewed_at``, so the old decision leaves the bell.
* Email (``email_company_of_*``) is sent once per decision, from
  ``transaction.on_commit``.

Mail is best-effort: the review has already been saved, and a provider outage
must not turn it into a failed request for the administrator.
"""

import logging

from django.conf import settings
from django.core.mail import send_mail

from resources.models import TrainingProgramme

from .models import Announcement


logger = logging.getLogger(__name__)

EVENT_LIMIT = 20
TRAINING_PATH = "/post-training"
ANNOUNCEMENTS_PATH = "/company-announcements"

# WITHDRAWN and PENDING are not decisions about what the company submitted.
TRAINING_DECISIONS = (
    TrainingProgramme.ApprovalStatus.APPROVED,
    TrainingProgramme.ApprovalStatus.REJECTED,
)
ANNOUNCEMENT_DECISIONS = (
    Announcement.ApprovalStatus.APPROVED,
    Announcement.ApprovalStatus.REJECTED,
)


def _training_audience(programme):
    if (programme.visibility == TrainingProgramme.Visibility.DEPARTMENT
            and programme.department_id):
        return f"{programme.department.name} students"
    return "all students"


# ---------------------------------------------------------------------- bell

def _event(noun, item, approved_detail, href):
    approved = item.approval_status == "APPROVED"
    return {
        # Shares the reviewers' kind, which the bell already has an icon for.
        "kind": "REVIEW",
        "at": item.reviewed_at.isoformat(),
        "title": f"{noun} {'approved' if approved else 'rejected'}: {item.title}",
        "detail": (approved_detail if approved
                   else f"Reason: {item.rejection_reason}"
                   if item.rejection_reason
                   else "Open it to edit and resubmit."),
        "status": item.approval_status,
        "href": href,
    }


def company_decision_events(user):
    """Decisions on this company's own submissions."""
    programmes = (
        TrainingProgramme.objects
        .filter(company__user=user, approval_status__in=TRAINING_DECISIONS,
                reviewed_at__isnull=False)
        .select_related("department")
        .order_by("-reviewed_at")[:EVENT_LIMIT]
    )
    for programme in programmes:
        yield _event("Training programme", programme,
                     f"Now visible to {_training_audience(programme)}.",
                     TRAINING_PATH)

    announcements = (
        Announcement.objects
        .filter(submitted_by=user, approval_status__in=ANNOUNCEMENT_DECISIONS,
                reviewed_at__isnull=False)
        .order_by("-reviewed_at")[:EVENT_LIMIT]
    )
    for announcement in announcements:
        yield _event("Announcement", announcement,
                     "Now published to students.", ANNOUNCEMENTS_PATH)


# --------------------------------------------------------------------- email

def _email_decision(noun, item, user, approved_text, path):
    if user is None or not user.is_active or not user.email:
        return 0

    approved = item.approval_status == "APPROVED"
    url = f"{settings.FRONTEND_URL.rstrip('/')}{path}"
    if approved:
        outcome = f"has been approved. {approved_text}"
        action = "View it in MomentumQuest"
    else:
        outcome = (
            "was not approved.\n\n"
            f"Reason: {item.rejection_reason or 'No reason was given.'}\n\n"
            "You can edit it and submit it for review again.")
        action = "Edit it in MomentumQuest"

    try:
        return send_mail(
            subject=(f"{noun} {'approved' if approved else 'not approved'}: "
                     f"{item.title}"),
            message=(f"Your {noun.lower()} \"{item.title}\" {outcome}\n\n"
                     f"{action}: {url}\n"),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
            fail_silently=False,
        )
    except Exception:
        # No address in the log, matching announcement_email.py.
        logger.exception("Could not email the company about the decision on "
                         "%s %s", noun.lower(), item.pk)
        return 0


def email_company_of_training_decision(programme_id):
    programme = (TrainingProgramme.objects
                 .select_related("company__user", "department")
                 .filter(pk=programme_id,
                         approval_status__in=TRAINING_DECISIONS).first())
    if programme is None:
        return 0
    return _email_decision(
        "Training programme", programme, programme.company.user,
        f"It is now visible to {_training_audience(programme)}.",
        TRAINING_PATH)


def email_company_of_announcement_decision(announcement_id):
    announcement = (Announcement.objects
                    .select_related("submitted_by")
                    .filter(pk=announcement_id,
                            approval_status__in=ANNOUNCEMENT_DECISIONS).first())
    if announcement is None:
        return 0
    return _email_decision(
        "Announcement", announcement, announcement.submitted_by,
        "It is now published to students.", ANNOUNCEMENTS_PATH)
