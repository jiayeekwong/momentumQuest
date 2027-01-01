"""Role-scoped events that dashboard users would want to know about.

Derived, not stored. There is no Notification table and no per-row read flag,
because every event here is already recorded somewhere with a timestamp:

    application status decided  -> JobApplication.status_changed_at
    certificate decided         -> Certificate.verified_at
    transcript reviewed         -> TranscriptUpload.reviewed_at
    announcement published      -> Announcement.publish_time
    company submission decided  -> reviewed_at on the submission

Adding a Notification row per event would duplicate all of that and introduce a
second source of truth that can disagree with the first -- a notification
saying "shortlisted" beside an application that has since been rejected.
Reading the underlying records means the list cannot go stale.

The cost is that "unread" cannot be a server-side flag. The client keeps a
per-account timestamp for when it last opened the panel and counts what is
newer. That read state is local to the browser; the event list itself remains
authoritative and is filtered for the signed-in role by the API view.
"""

from itertools import chain

FEED_LIMIT = 20


def _iso(value):
    return value.isoformat() if value else None


def application_events(student):
    from job_listings.models import JobApplication, JobApplicationStatusEvent

    decided = (
        JobApplicationStatusEvent.objects
        .filter(application__student=student)
        .exclude(to_status="PENDING")
        .select_related("application__job", "application__job__company")
        .defer("application__job__description",
               "application__applicant_snapshot", "application__cover_note")
        .order_by("-changed_at")[:FEED_LIMIT]
    )

    for event in decided:
        application = event.application
        employer = (application.job.company.company_name
                    if application.job.company_id else application.job.company_name)
        yield {
            "kind": "APPLICATION",
            "at": _iso(event.changed_at),
            "title": f"Application {event.get_to_status_display().lower()}",
            "detail": f"{application.job.job_title}"
                      + (f" at {employer}" if employer else ""),
            "status": event.to_status,
            "href": "/applications",
        }

    # Compatibility for records inserted by an older import or trusted code
    # without the event writer. The migration backfills production rows; this
    # branch also keeps fixtures and one-off operational imports truthful.
    legacy = (
        JobApplication.objects
        .filter(
            student=student,
            status_changed_at__isnull=False,
            status_events__isnull=True,
        )
        .exclude(status=JobApplication.Status.PENDING)
        .select_related('job', 'job__company')
        .defer('job__description', 'applicant_snapshot', 'cover_note')
        .order_by('-status_changed_at')[:FEED_LIMIT]
    )
    for application in legacy:
        employer = (application.job.company.company_name
                    if application.job.company_id else application.job.company_name)
        yield {
            "kind": "APPLICATION",
            "at": _iso(application.status_changed_at),
            "title": f"Application {application.get_status_display().lower()}",
            "detail": f"{application.job.job_title}"
                      + (f" at {employer}" if employer else ""),
            "status": application.status,
            "href": "/applications",
        }


def certificate_events(student):
    from resources.models import Certificate

    decided = (
        Certificate.objects
        .filter(student=student, verified_at__isnull=False)
        .exclude(verified_status=Certificate.VerifiedStatus.PENDING)
        .prefetch_related("skill_evidence__skill")
        .order_by("-verified_at")[:FEED_LIMIT]
    )

    for certificate in decided:
        approved = certificate.verified_status == Certificate.VerifiedStatus.APPROVED
        # Names what was actually granted, which is not always what was
        # claimed: an approved document can carry refused claims, and telling
        # the student every claim succeeded would be wrong.
        granted = [row.skill.skill_name for row in certificate.skill_evidence.all()
                   if row.review_status == "APPROVED"]
        skill = ", ".join(granted) if granted else (
            certificate.certificate_name or "your certificate")
        yield {
            "kind": "CERTIFICATE",
            "at": _iso(certificate.verified_at),
            "title": "Certificate approved" if approved else "Certificate not approved",
            # The student's plain-language reason, never the internal notes.
            "detail": (f"{skill} has been verified."
                       if approved else certificate.rejection_message or
                       f"{skill} could not be verified."),
            "status": certificate.verified_status,
            "href": "/profile",
        }


def transcript_events(student):
    from resources.models import TranscriptUpload

    decided = (
        TranscriptUpload.objects
        .filter(student=student, reviewed_at__isnull=False)
        .order_by("-reviewed_at")[:FEED_LIMIT]
    )

    for transcript in decided:
        verified = transcript.verification_status in (
            TranscriptUpload.VerificationStatus.AUTO_VERIFIED,
            TranscriptUpload.VerificationStatus.MANUALLY_VERIFIED,
        )
        yield {
            "kind": "TRANSCRIPT",
            "at": _iso(transcript.reviewed_at),
            "title": "Transcript approved" if verified else "Transcript not approved",
            "detail": (f"{transcript.skills_added} skill(s) added to your profile."
                       if verified
                       else transcript.rejection_reason or
                       "Your transcript could not be verified."),
            "status": transcript.verification_status,
            "href": "/profile",
        }


def announcement_events(*, audiences=None, user=None, href="/dashboard"):
    from .models import Announcement

    announcements = (
        Announcement.objects
        .filter(
            approval_status=Announcement.ApprovalStatus.APPROVED,
            publish_time__isnull=False,
        )
    )
    if audiences is not None:
        announcements = announcements.filter(audience__in=audiences)
    if user is not None:
        from .audiences import visible_announcements_for
        announcements = visible_announcements_for(user, announcements)

    # Headlines only: the panel polls, and message is the whole announcement.
    headlines = announcements.only("id", "title", "publish_time")
    for announcement in headlines.order_by("-publish_time")[:FEED_LIMIT]:
        yield {
            "kind": "ANNOUNCEMENT",
            "at": _iso(announcement.publish_time),
            "title": announcement.title,
            "detail": "",
            "status": None,
            "href": href,
        }


def build_feed(student):
    """The student's most recent events, newest first."""
    from .models import Announcement

    events = chain(
        application_events(student),
        certificate_events(student),
        transcript_events(student),
        announcement_events(
            audiences=[
                Announcement.AudienceChoice.EVERYONE,
                Announcement.AudienceChoice.STUDENTS,
            ],
            user=student.user,
            href="/dashboard",
        ),
    )
    # Sorted on the ISO strings, which order correctly because they are all
    # produced by the same isoformat call with a timezone.
    return sorted(
        (event for event in events if event["at"]),
        key=lambda event: event["at"],
        reverse=True,
    )[:FEED_LIMIT]


def build_company_feed(user):
    """Decisions on the company's submissions and announcements, newest first."""
    from .models import Announcement
    from .review_decisions import company_decision_events

    events = chain(
        company_decision_events(user),
        announcement_events(
            audiences=[
                Announcement.AudienceChoice.EVERYONE,
                Announcement.AudienceChoice.COMPANIES,
            ],
            href="/company-dashboard",
        ),
    )
    return sorted(
        events, key=lambda event: event["at"], reverse=True)[:FEED_LIMIT]


def build_admin_feed(user):
    """Submissions awaiting this administrator's review, then announcements.

    Pending reviews come first regardless of age: they need action, and an
    old one is more overdue, not less relevant. Each leaves the feed as soon
    as it is approved or rejected, because the feed is re-derived on read.
    """
    from .review_alerts import pending_review_events

    pending = sorted(
        (event for event in pending_review_events(user) if event["at"]),
        key=lambda event: event["at"], reverse=True)
    published = list(announcement_events(href="/admin-dashboard"))
    return (pending + published)[:max(FEED_LIMIT, len(pending))]
