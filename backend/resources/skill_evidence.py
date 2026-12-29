"""Deriving StudentSkill from the evidence that currently backs it.

StudentSkill is a *materialized result*, not a place things are written to.
A student holds a skill exactly when at least one live source supports it:

    a live certificate declaration
    an accepted transcript                     -> StudentSkill
    the active resume declaration
    (any future accepted evidence)

``apply_skills`` remains as the add-only path used while a transcript is
processed. It cannot remove a skill, so it is not suitable when the last
source behind one goes away.

This module is the authority. It reads every live source, takes the union,
and writes -- or deletes -- accordingly. It must run after anything that can
change what evidence exists:

    certificate declaration, withdrawal or deletion
    transcript verification, rejection, withdrawal or deletion
    resume confirmation, replacement or withdrawal

A recalculation never consults the existing StudentSkill row to decide whether
to keep it, deliberately: that is exactly how a skill outlives its evidence.
"""

import logging

from django.db import transaction

from accounts.models import StudentSkill, StudentSkillEvent

logger = logging.getLogger(__name__)


def certificate_skill_ids(student, skills=None):
    """Skill ids from live certificate claims.

    Self-declarations count immediately. Legacy approved records continue to
    count as well.
    """
    from django.db.models import Q

    from .models import Certificate, CertificateSkillEvidence

    Review = CertificateSkillEvidence.ReviewStatus
    Status = Certificate.VerifiedStatus
    rows = (CertificateSkillEvidence.objects
            .filter(certificate__student=student)
            .filter(
                Q(review_status=Review.SELF_DECLARED,
                  certificate__verified_status=Status.SELF_DECLARED)
                | Q(review_status=Review.APPROVED,
                    certificate__verified_status=Status.APPROVED))
            # A document whose upload consent has been withdrawn is no longer
            # something this platform may act on, whatever it once proved.
            .exclude(certificate__upload_consent__withdrawn_at__isnull=False))
    if skills is not None:
        rows = rows.filter(skill_id__in=[s.id for s in skills])
    return set(rows.values_list("skill_id", flat=True))


def transcript_skill_ids(student, skills=None):
    """Skill ids from transcripts whose issuer was accepted.

    Read from TranscriptSkillEvidence, which records which transcript granted
    which skill, joined against the transcript's *current*
    verification status. That join is what makes withdrawal work: a transcript
    later rejected stops contributing without anything having to remember what
    it once granted, and a deleted transcript takes its evidence with it by
    cascade.

    A transcript still pending review contributes nothing, including the
    legacy uploads that applied skills before issuer verification existed.
    Those skills were never backed by a checked document, so they are not
    evidence now.
    """
    from .models import TranscriptSkillEvidence, TranscriptUpload

    rows = (TranscriptSkillEvidence.objects
            .filter(transcript__student=student,
                    transcript__verification_status__in=TranscriptUpload.VERIFIED_STATUSES)
            .exclude(transcript__upload_consent__withdrawn_at__isnull=False))
    if skills is not None:
        rows = rows.filter(skill_id__in=[s.id for s in skills])
    return set(rows.values_list("skill_id", flat=True))


def resume_skill_ids(student, skills=None):
    """Skill ids from the student's current confirmed resume.

    Resume claims are deliberately self-declared. The parser recognises a
    catalogue term; it does not verify that the student has the skill. A
    superseded or withdrawn import contributes nothing.
    """
    from .models import ResumeImport, ResumeSkillEvidence

    rows = (
        ResumeSkillEvidence.objects
        .filter(
            resume_import__student=student,
            resume_import__status=ResumeImport.Status.ACTIVE,
        )
        .exclude(resume_import__upload_consent__withdrawn_at__isnull=False)
    )
    if skills is not None:
        rows = rows.filter(skill_id__in=[skill.id for skill in skills])
    return set(rows.values_list("skill_id", flat=True))


def live_skill_ids(student, skills=None):
    """Skill ids at least one live source currently supports."""
    return (certificate_skill_ids(student, skills)
            | transcript_skill_ids(student, skills)
            | resume_skill_ids(student, skills))


def evidenced_skill_ids(student):
    """Skill ids this platform has ever recorded provenance for.

    The removal scope when the caller does not name one. Skills outside it
    predate evidence tracking -- transcripts uploaded before issuer
    verification existed applied skills with nothing recorded about where they
    came from -- and deleting those would be guessing, not recalculating.

    A caller that *knows* which skills an operation affected passes them
    explicitly instead, which is how deleting a certificate still removes the
    skill it was the last support for: the skills are read off the document
    before it goes.
    """
    from .models import (
        CertificateSkillEvidence,
        ResumeSkillEvidence,
        TranscriptSkillEvidence,
    )

    return set(
        CertificateSkillEvidence.objects
        .filter(certificate__student=student)
        .values_list("skill_id", flat=True)
    ) | set(
        TranscriptSkillEvidence.objects
        .filter(transcript__student=student)
        .values_list("skill_id", flat=True)
    ) | set(
        ResumeSkillEvidence.objects
        .filter(resume_import__student=student)
        .values_list("skill_id", flat=True)
    )


@transaction.atomic
def recalculate_student_skills(student, skills=None, refresh_gaps=True):
    """Rebuild ``student``'s skills from live evidence. Returns a summary.

    ``skills`` names the skills a decision touched. It is also the *removal*
    scope: a skill outside it is left as it is. Omit it to rebuild
    the whole profile, in which case removal falls back to the skills with
    recorded provenance -- see evidenced_skill_ids.

    Returns ``{"created": n, "removed": n}``.
    """
    supported = live_skill_ids(student, skills)
    from scrape_jobs.models import Skill
    catalogue_skills = Skill.objects.in_bulk(supported)

    existing = StudentSkill.objects.filter(student=student).select_related('skill')
    if skills is not None:
        existing = existing.filter(skill_id__in=[s.id for s in skills])
        removable = {s.id for s in skills}
    else:
        removable = evidenced_skill_ids(student)
    existing = {row.skill_id: row for row in existing}

    created = removed = 0

    for skill_id in supported - set(existing):
        skill = catalogue_skills[skill_id]
        StudentSkill.objects.create(student=student, skill=skill)
        StudentSkillEvent.record_change(
            student=student,
            skill=skill,
            change_type=StudentSkillEvent.ChangeType.ACQUIRED,
            source=StudentSkillEvent.Source.EVIDENCE_RECALCULATION,
        )
        created += 1

    # A skill with no remaining declared or recognised source must leave the
    # materialized profile; otherwise matching would keep using it.
    orphaned = [skill_id for skill_id in existing
                if skill_id not in supported and skill_id in removable]
    if orphaned:
        for skill_id in orphaned:
            row = existing[skill_id]
            StudentSkillEvent.record_change(
                student=student,
                skill=row.skill,
                change_type=StudentSkillEvent.ChangeType.REMOVED,
                source=StudentSkillEvent.Source.EVIDENCE_RECALCULATION,
            )
        removed = StudentSkill.objects.filter(
            student=student, skill_id__in=orphaned).delete()[0]

    if refresh_gaps and (created or removed):
        _refresh_gaps(student)

    return {"created": created, "removed": removed}


def recalculate_student_skill(student, skill):
    """Rebuild one skill. Returns the StudentSkill row, or None if removed."""
    recalculate_student_skills(student, skills=[skill])
    return StudentSkill.objects.filter(student=student, skill=skill).first()


def _refresh_gaps(student):
    # Imported here, not at module level: dashboard.skill_gap_snapshots
    # reaches dashboard.views, which imports resources.models, and a top-level
    # import would close that cycle.
    from dashboard.skill_gap_snapshots import refresh_skill_gaps

    # Never a reason to fail the decision that triggered it: the skills are
    # already written and are what the live analysis reads.
    try:
        refresh_skill_gaps(student)
    except Exception:
        logger.exception(
            "Skill-gap refresh failed for student %s after a recalculation",
            student.pk,
        )
