"""Collapse the duplicate Microsoft Excel skill into canonical Excel.

The catalogue contained both ``Excel`` and ``Microsoft Excel`` as selectable
skills.  Gemini quite reasonably canonicalises the product to ``Excel``, so a
backfill saw the same competency as one removed link and one added link.  That
also split demand, student proficiency, and learning evidence between two
primary keys.

Keep ``Excel`` as the canonical row because it carries the populated Data
Analytics classification.  ``Microsoft Excel`` remains searchable as an
active internal alias.  Existing references are moved rather than cascaded
away; where both rows already exist for the same owner, the stronger evidence
is retained before the duplicate is deleted.

The merge is intentionally irreversible.  Once two records for the same
competency have been combined, there is no truthful way to infer which primary
key each historical reference used before the repair.
"""

from django.db import migrations
from django.db.models import Q

CANONICAL_NAME = "Excel"
DUPLICATE_NAME = "Microsoft Excel"

LEVEL_RANK = {"": 0, None: 0, "BEGINNER": 1, "INTERMEDIATE": 2, "ADVANCED": 3}
IMPORTANCE_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
REQUIREMENT_RANK = {"ROLE_IMPLIED": 1, "PREFERRED": 2, "REQUIRED": 3}
PRIORITY_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
REVIEW_RANK = {"REJECTED": 1, "PENDING": 2, "SELF_DECLARED": 3, "APPROVED": 4}


def _move_unique(model, duplicate_id, canonical_id, key_fields, merge):
    """Repoint rows with a uniqueness-aware collision merge."""
    for row in list(model.objects.filter(skill_id=duplicate_id).order_by("pk")):
        lookup = {"skill_id": canonical_id}
        lookup.update({field: getattr(row, field) for field in key_fields})
        existing = model.objects.filter(**lookup).first()
        if existing is None:
            model.objects.filter(pk=row.pk).update(skill_id=canonical_id)
            continue
        merge(model, existing, row)
        model.objects.filter(pk=row.pk).delete()


def _keep_stronger_row(fields, score):
    def merge(model, existing, duplicate):
        winner = duplicate if score(duplicate) > score(existing) else existing
        if winner.pk == duplicate.pk:
            model.objects.filter(pk=existing.pk).update(**{
                field: getattr(duplicate, field) for field in fields
            })
    return merge


def _merge_job_skill(model, existing, duplicate):
    fields = [
        "matched_text", "match_method", "importance_level",
        "requirement_status", "required_level", "required_level_source",
        "required_level_evidence",
    ]

    def score(row):
        manual_match = row.match_method == "MANUAL"
        manual_level = row.required_level_source == "MANUAL"
        return (
            int(manual_match or manual_level),
            int(manual_match) + int(manual_level),
            REQUIREMENT_RANK.get(row.requirement_status, 0),
            LEVEL_RANK.get(row.required_level, 0),
            IMPORTANCE_RANK.get(row.importance_level, 0),
            int(bool(row.required_level_evidence)),
            int(bool(row.matched_text)),
        )

    winner = duplicate if score(duplicate) > score(existing) else existing
    loser = existing if winner.pk == duplicate.pk else duplicate
    values = {field: getattr(winner, field) for field in fields}
    if not values["matched_text"]:
        values["matched_text"] = loser.matched_text
    if (not values["required_level_evidence"]
            and values["required_level"] == loser.required_level):
        values["required_level_evidence"] = loser.required_level_evidence
    model.objects.filter(pk=existing.pk).update(**values)


def _merge_student_skill(model, existing, duplicate):
    if LEVEL_RANK.get(duplicate.skill_level, 0) > LEVEL_RANK.get(existing.skill_level, 0):
        model.objects.filter(pk=existing.pk).update(
            skill_level=duplicate.skill_level)


def _merge_skill_gap(model, existing, duplicate):
    priority = max(
        (existing.priority_level, duplicate.priority_level),
        key=lambda value: PRIORITY_RANK.get(value, 0),
    )
    is_open = existing.status == "OPEN" or duplicate.status == "OPEN"
    identified = min(existing.identified_time, duplicate.identified_time)
    updated = max(existing.updated_time, duplicate.updated_time)
    closed_values = [value for value in (existing.closed_time, duplicate.closed_time)
                     if value is not None]
    model.objects.filter(pk=existing.pk).update(
        demand_percentage=max(existing.demand_percentage,
                              duplicate.demand_percentage),
        priority_level=priority,
        status="OPEN" if is_open else "CLOSED",
        identified_time=identified,
        updated_time=updated,
        closed_time=None if is_open else (max(closed_values) if closed_values else None),
    )


def _merge_active(model, existing, duplicate):
    model.objects.filter(pk=existing.pk).update(
        is_active=existing.is_active or duplicate.is_active)


def _merge_rejection(model, existing, duplicate):
    reasons = []
    for reason in (existing.reason, duplicate.reason):
        if reason and reason not in reasons:
            reasons.append(reason)
    model.objects.filter(pk=existing.pk).update(reason="; ".join(reasons)[:255])


def _merge_primary_link(model, existing, duplicate):
    model.objects.filter(pk=existing.pk).update(
        is_primary=existing.is_primary or duplicate.is_primary)


def _certificate_score(row):
    return (
        REVIEW_RANK.get(row.review_status, 0),
        LEVEL_RANK.get(row.approved_level, 0),
        LEVEL_RANK.get(row.claimed_level, 0),
        int(bool(row.review_note)),
    )


def _merge_certificate_evidence(model, existing, duplicate):
    fields = [
        "claimed_level", "approved_level", "review_status", "review_note",
        "reviewed_at",
    ]
    winner = duplicate if _certificate_score(duplicate) > _certificate_score(existing) else existing
    model.objects.filter(pk=existing.pk).update(**{
        field: getattr(winner, field) for field in fields
    })


def _merge_subject_mapping(model, existing, duplicate):
    model.objects.filter(pk=existing.pk).update(
        is_active=existing.is_active or duplicate.is_active,
        subject_name=existing.subject_name or duplicate.subject_name,
    )


def _merge_source(model, existing, duplicate):
    fields = ["external_id", "source_version", "source_url", "source_type"]
    values = {
        field: getattr(existing, field) or getattr(duplicate, field)
        for field in fields
    }
    model.objects.filter(pk=existing.pk).update(**values)


def merge_excel_skills(apps, schema_editor):
    Skill = apps.get_model("scrape_jobs", "Skill")
    SkillAlias = apps.get_model("scrape_jobs", "SkillAlias")
    SkillSource = apps.get_model("scrape_jobs", "SkillSource")
    SkillRelationship = apps.get_model("scrape_jobs", "SkillRelationship")

    canonical = Skill.objects.filter(skill_name__iexact=CANONICAL_NAME).first()
    duplicate = Skill.objects.filter(skill_name__iexact=DUPLICATE_NAME).first()

    if canonical is None and duplicate is not None:
        Skill.objects.filter(pk=duplicate.pk).update(skill_name=CANONICAL_NAME)
        canonical = Skill.objects.get(pk=duplicate.pk)
        duplicate = None

    # A fresh database imports the versioned CSVs after migrations, so neither
    # row exists yet.  The seed changes accompanying this migration own that
    # path.
    if canonical is None:
        return

    if not canonical.skill_category:
        Skill.objects.filter(pk=canonical.pk).update(
            skill_category="Data Analytics")
    if not canonical.is_active:
        Skill.objects.filter(pk=canonical.pk).update(is_active=True)

    if duplicate is not None and duplicate.pk != canonical.pk:
        JobSkill = apps.get_model("job_listings", "JobSkill")
        SkillGap = apps.get_model("accounts", "SkillGap")
        StudentSkill = apps.get_model("accounts", "StudentSkill")
        StudentSkillEvent = apps.get_model("accounts", "StudentSkillEvent")

        LearningResource = apps.get_model("resources", "LearningResource")
        RejectedResourceMapping = apps.get_model(
            "resources", "RejectedResourceMapping")
        Course = apps.get_model("resources", "Course")
        CourseSkill = apps.get_model("resources", "CourseSkill")
        TrainingProgramme = apps.get_model("resources", "TrainingProgramme")
        TrainingProgrammeSkill = apps.get_model(
            "resources", "TrainingProgrammeSkill")
        CertificateSkillEvidence = apps.get_model(
            "resources", "CertificateSkillEvidence")
        ResumeSkillEvidence = apps.get_model("resources", "ResumeSkillEvidence")
        SubjectSkillMapping = apps.get_model("resources", "SubjectSkillMapping")
        TranscriptSkillEvidence = apps.get_model(
            "resources", "TranscriptSkillEvidence")

        _move_unique(JobSkill, duplicate.pk, canonical.pk, ["job_id"],
                     _merge_job_skill)
        _move_unique(SkillGap, duplicate.pk, canonical.pk,
                     ["student_id", "target_id"], _merge_skill_gap)
        _move_unique(StudentSkill, duplicate.pk, canonical.pk, ["student_id"],
                     _merge_student_skill)

        _move_unique(LearningResource, duplicate.pk, canonical.pk, ["url"],
                     _merge_active)
        _move_unique(RejectedResourceMapping, duplicate.pk, canonical.pk,
                     ["url"], _merge_rejection)
        _move_unique(CourseSkill, duplicate.pk, canonical.pk, ["course_id"],
                     _merge_primary_link)
        _move_unique(TrainingProgrammeSkill, duplicate.pk, canonical.pk,
                     ["programme_id"], _merge_primary_link)
        _move_unique(CertificateSkillEvidence, duplicate.pk, canonical.pk,
                     ["certificate_id"], _merge_certificate_evidence)
        _move_unique(
            ResumeSkillEvidence, duplicate.pk, canonical.pk,
            ["resume_import_id"],
            _keep_stronger_row(
                ["claimed_level"],
                lambda row: LEVEL_RANK.get(row.claimed_level, 0),
            ),
        )
        _move_unique(SubjectSkillMapping, duplicate.pk, canonical.pk,
                     ["subject_code"], _merge_subject_mapping)
        _move_unique(
            TranscriptSkillEvidence, duplicate.pk, canonical.pk,
            ["transcript_id"],
            _keep_stronger_row(
                ["skill_level"],
                lambda row: LEVEL_RANK.get(row.skill_level, 0),
            ),
        )

        # These relationships have no skill-based uniqueness constraint.
        StudentSkillEvent.objects.filter(skill_id=duplicate.pk).update(
            skill_id=canonical.pk)
        Course.objects.filter(skill_id=duplicate.pk).update(skill_id=canonical.pk)
        TrainingProgramme.objects.filter(skill_id=duplicate.pk).update(
            skill_id=canonical.pk)

        # Preserve every non-conflicting alias owned by the duplicate.  Names
        # equal to either canonical spelling are recreated deliberately below.
        for alias in list(SkillAlias.objects.filter(skill_id=duplicate.pk)):
            if alias.alias_name.casefold() in {
                    CANONICAL_NAME.casefold(), DUPLICATE_NAME.casefold()}:
                SkillAlias.objects.filter(pk=alias.pk).delete()
            else:
                SkillAlias.objects.filter(pk=alias.pk).update(
                    skill_id=canonical.pk)

        _move_unique(SkillSource, duplicate.pk, canonical.pk,
                     ["source", "external_label"], _merge_source)

        # Rebuild both ends of each graph edge, discarding self-edges and
        # merging an edge that already exists under the canonical id.
        relations = list(SkillRelationship.objects.filter(
            Q(from_skill_id=duplicate.pk) | Q(to_skill_id=duplicate.pk)))
        for relation in relations:
            from_id = (canonical.pk if relation.from_skill_id == duplicate.pk
                       else relation.from_skill_id)
            to_id = (canonical.pk if relation.to_skill_id == duplicate.pk
                     else relation.to_skill_id)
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
                        source=relation.source)
                SkillRelationship.objects.filter(pk=relation.pk).delete()
            else:
                SkillRelationship.objects.filter(pk=relation.pk).update(
                    from_skill_id=from_id, to_skill_id=to_id)

        Skill.objects.filter(pk=duplicate.pk).delete()

    # A canonical name may never also be an alias.  Recreate the product's
    # longer spelling as the one stable route to Excel.
    SkillAlias.objects.filter(alias_name__iexact=CANONICAL_NAME).delete()
    SkillAlias.objects.filter(alias_name__iexact=DUPLICATE_NAME).delete()
    SkillAlias.objects.create(
        alias_name=DUPLICATE_NAME,
        skill_id=canonical.pk,
        source="INTERNAL",
        requires_context=False,
        is_active=True,
    )


class Migration(migrations.Migration):

    dependencies = [  # noqa: RUF012 - Django migration declaration
        ("accounts", "0023_alter_studentskill_skill_level"),
        ("job_listings", "0035_jobskill_requirement_status"),
        ("resources", "0030_alter_resumeskillevidence_claimed_level_and_more"),
        ("scrape_jobs", "0031_skill_extraction_runs"),
    ]

    operations = [  # noqa: RUF012 - Django migration declaration
        migrations.RunPython(merge_excel_skills, migrations.RunPython.noop),
    ]
