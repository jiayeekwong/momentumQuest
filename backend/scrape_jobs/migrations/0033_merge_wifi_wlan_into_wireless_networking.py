"""Merge WiFi and WLAN into the canonical Wireless Networking skill.

WiFi and WLAN describe the same underlying competency, and keeping them as
separate catalogue rows splits job demand and learner evidence.  Preserve the
familiar spellings as aliases while moving every existing reference to one
descriptive canonical row.
"""

import importlib

from django.db import migrations
from django.db.models import Q


CANONICAL_NAME = "Wireless Networking"
DUPLICATE_NAMES = ("WiFi", "WLAN")
ALIAS_NAMES = ("WiFi", "Wi-Fi", "WLAN", "Wireless LAN")


def _merge_duplicate(apps, canonical, duplicate):
    """Move one duplicate using the collision policies introduced in 0032."""
    helpers = importlib.import_module(
        "scrape_jobs.migrations.0032_merge_microsoft_excel_into_excel"
    )

    JobSkill = apps.get_model("job_listings", "JobSkill")
    SkillGap = apps.get_model("accounts", "SkillGap")
    StudentSkill = apps.get_model("accounts", "StudentSkill")
    StudentSkillEvent = apps.get_model("accounts", "StudentSkillEvent")

    LearningResource = apps.get_model("resources", "LearningResource")
    RejectedResourceMapping = apps.get_model("resources", "RejectedResourceMapping")
    Course = apps.get_model("resources", "Course")
    CourseSkill = apps.get_model("resources", "CourseSkill")
    TrainingProgramme = apps.get_model("resources", "TrainingProgramme")
    TrainingProgrammeSkill = apps.get_model("resources", "TrainingProgrammeSkill")
    CertificateSkillEvidence = apps.get_model("resources", "CertificateSkillEvidence")
    ResumeSkillEvidence = apps.get_model("resources", "ResumeSkillEvidence")
    SubjectSkillMapping = apps.get_model("resources", "SubjectSkillMapping")
    TranscriptSkillEvidence = apps.get_model("resources", "TranscriptSkillEvidence")

    Skill = apps.get_model("scrape_jobs", "Skill")
    SkillAlias = apps.get_model("scrape_jobs", "SkillAlias")
    SkillSource = apps.get_model("scrape_jobs", "SkillSource")
    SkillRelationship = apps.get_model("scrape_jobs", "SkillRelationship")

    helpers._move_unique(  # noqa: SLF001 - shared migration policy
        JobSkill, duplicate.pk, canonical.pk, ["job_id"], helpers._merge_job_skill
    )
    helpers._move_unique(
        SkillGap, duplicate.pk, canonical.pk, ["student_id", "target_id"],
        helpers._merge_skill_gap,
    )
    helpers._move_unique(
        StudentSkill, duplicate.pk, canonical.pk, ["student_id"],
        helpers._merge_student_skill,
    )
    helpers._move_unique(
        LearningResource, duplicate.pk, canonical.pk, ["url"], helpers._merge_active
    )
    helpers._move_unique(
        RejectedResourceMapping, duplicate.pk, canonical.pk, ["url"],
        helpers._merge_rejection,
    )
    helpers._move_unique(
        CourseSkill, duplicate.pk, canonical.pk, ["course_id"],
        helpers._merge_primary_link,
    )
    helpers._move_unique(
        TrainingProgrammeSkill, duplicate.pk, canonical.pk, ["programme_id"],
        helpers._merge_primary_link,
    )
    helpers._move_unique(
        CertificateSkillEvidence, duplicate.pk, canonical.pk, ["certificate_id"],
        helpers._merge_certificate_evidence,
    )
    helpers._move_unique(
        ResumeSkillEvidence, duplicate.pk, canonical.pk, ["resume_import_id"],
        helpers._keep_stronger_row(
            ["claimed_level"],
            lambda row: helpers.LEVEL_RANK.get(row.claimed_level, 0),
        ),
    )
    helpers._move_unique(
        SubjectSkillMapping, duplicate.pk, canonical.pk, ["subject_code"],
        helpers._merge_subject_mapping,
    )
    helpers._move_unique(
        TranscriptSkillEvidence, duplicate.pk, canonical.pk, ["transcript_id"],
        helpers._keep_stronger_row(
            ["skill_level"],
            lambda row: helpers.LEVEL_RANK.get(row.skill_level, 0),
        ),
    )

    StudentSkillEvent.objects.filter(skill_id=duplicate.pk).update(
        skill_id=canonical.pk
    )
    Course.objects.filter(skill_id=duplicate.pk).update(skill_id=canonical.pk)
    TrainingProgramme.objects.filter(skill_id=duplicate.pk).update(
        skill_id=canonical.pk
    )

    for alias in list(SkillAlias.objects.filter(skill_id=duplicate.pk)):
        if alias.alias_name.casefold() in {
            CANONICAL_NAME.casefold(),
            *(name.casefold() for name in DUPLICATE_NAMES),
        }:
            SkillAlias.objects.filter(pk=alias.pk).delete()
        else:
            SkillAlias.objects.filter(pk=alias.pk).update(skill_id=canonical.pk)

    helpers._move_unique(
        SkillSource, duplicate.pk, canonical.pk, ["source", "external_label"],
        helpers._merge_source,
    )

    relations = list(
        SkillRelationship.objects.filter(
            Q(from_skill_id=duplicate.pk) | Q(to_skill_id=duplicate.pk)
        )
    )
    for relation in relations:
        from_id = canonical.pk if relation.from_skill_id == duplicate.pk else relation.from_skill_id
        to_id = canonical.pk if relation.to_skill_id == duplicate.pk else relation.to_skill_id
        if from_id == to_id:
            SkillRelationship.objects.filter(pk=relation.pk).delete()
            continue
        existing = SkillRelationship.objects.filter(
            from_skill_id=from_id,
            to_skill_id=to_id,
            relationship_type=relation.relationship_type,
        ).exclude(pk=relation.pk).first()
        if existing is not None:
            if not existing.source and relation.source:
                SkillRelationship.objects.filter(pk=existing.pk).update(
                    source=relation.source
                )
            SkillRelationship.objects.filter(pk=relation.pk).delete()
        else:
            SkillRelationship.objects.filter(pk=relation.pk).update(
                from_skill_id=from_id, to_skill_id=to_id
            )

    Skill.objects.filter(pk=duplicate.pk).delete()


def merge_wireless_networking_skills(apps, schema_editor):
    Skill = apps.get_model("scrape_jobs", "Skill")
    SkillAlias = apps.get_model("scrape_jobs", "SkillAlias")

    canonical = Skill.objects.filter(skill_name__iexact=CANONICAL_NAME).first()
    if canonical is None:
        # Prefer the more widely linked WiFi row so its stable primary key is
        # retained on existing installations.
        canonical = Skill.objects.filter(skill_name__iexact="WiFi").first()
        if canonical is None:
            canonical = Skill.objects.filter(skill_name__iexact="WLAN").first()
        if canonical is not None:
            Skill.objects.filter(pk=canonical.pk).update(skill_name=CANONICAL_NAME)
            canonical = Skill.objects.get(pk=canonical.pk)

    # Fresh databases import the versioned CSV catalogue after migrations.
    if canonical is None:
        return

    Skill.objects.filter(pk=canonical.pk).update(
        skill_category="Networking",
        skill_type="Protocol",
        technical_domain="Networking",
        catalogue_status="MARKET_EXTENSION",
        managed_by="SEED",
        is_active=True,
    )

    for duplicate_name in DUPLICATE_NAMES:
        duplicate = Skill.objects.filter(skill_name__iexact=duplicate_name).first()
        if duplicate is not None and duplicate.pk != canonical.pk:
            _merge_duplicate(apps, canonical, duplicate)

    # Canonical spellings must not also exist as aliases.  Recreate the four
    # user-facing terms consistently and idempotently.
    SkillAlias.objects.filter(alias_name__iexact=CANONICAL_NAME).delete()
    for alias_name in ALIAS_NAMES:
        SkillAlias.objects.filter(alias_name__iexact=alias_name).delete()
        SkillAlias.objects.create(
            alias_name=alias_name,
            skill_id=canonical.pk,
            source="INTERNAL",
            requires_context=False,
            is_active=True,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("scrape_jobs", "0032_merge_microsoft_excel_into_excel"),
    ]

    operations = [
        migrations.RunPython(
            merge_wireless_networking_skills, migrations.RunPython.noop
        ),
    ]
