"""Atomic persistence for validated job-skill extraction outcomes."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from django.db import transaction

from job_listings.models import JobSkill

from .models import Skill
from .skill_taxonomy import SkillTaxonomyService, normalise_skill_name


@dataclass
class SkillSyncResult:
    changed: bool = False
    added: list[str] = field(default_factory=list)
    preserved: list[str] = field(default_factory=list)


def preview_job_skills(job, outcome) -> SkillSyncResult:
    """Report the additive sync result without writing any database rows."""
    if outcome.retryable:
        raise ValueError(
            "A retryable verification failure cannot be previewed as success.")

    existing = {
        relation.skill_id: relation
        for relation in JobSkill.objects.filter(job=job).select_related("skill")
    }
    resolved = {
        suggestion.skill_id: suggestion
        for suggestion in outcome.skills
        if suggestion.skill_id is not None
    }
    fresh_ids = set(resolved) - set(existing)
    preserved_ids = set(existing) - set(resolved)

    pending_names = {}
    for suggestion in outcome.skills:
        if suggestion.skill_id is not None:
            continue
        key = normalise_skill_name(suggestion.skill_name)
        if key:
            pending_names.setdefault(key, suggestion.skill_name)

    added = [resolved[skill_id].skill_name for skill_id in fresh_ids]
    added.extend(pending_names.values())
    return SkillSyncResult(
        changed=bool(added),
        added=added,
        preserved=[
            existing[skill_id].skill.skill_name
            for skill_id in preserved_ids
        ],
    )


@transaction.atomic
def sync_job_skills(job, outcome) -> SkillSyncResult:
    """Append newly extracted links without changing existing evidence.

    Extraction is deliberately monotonic.  A model omission, exclusion, prompt
    change, or provider degradation must never make previously stored evidence
    disappear or rewrite it.  Existing JobSkill rows therefore remain byte-for-
    byte unchanged; only missing ``(job, skill)`` links may be inserted.
    """
    if outcome.retryable:
        raise ValueError(
            "A retryable verification failure cannot be persisted partially.")

    # Novel candidates have already passed literal grounding and Stack Overflow
    # checks, but do not enter the taxonomy until this outer
    # transaction can create their JobSkill link too. Any later failure rolls
    # back the taxonomy row, source, audit event, and link as one unit.
    taxonomy = None
    materialized = []
    for suggestion in outcome.skills:
        if suggestion.skill_id is not None:
            materialized.append(suggestion)
            continue
        if suggestion.prepared_resolution is None:
            raise ValueError(
                "A skill suggestion without an id needs a prepared taxonomy "
                "admission.")
        taxonomy = taxonomy or SkillTaxonomyService()
        resolved = taxonomy.persist_prepared(suggestion.prepared_resolution)
        materialized.append(replace(
            suggestion,
            skill_id=resolved.skill.id,
            skill_name=resolved.skill.skill_name,
            skill_category=resolved.skill.skill_category,
            skill_type=(resolved.skill.skill_type or suggestion.skill_type),
            match_method=resolved.match_method,
            taxonomy_added=resolved.created,
            prepared_resolution=None,
        ))

    skills_by_id = Skill.objects.in_bulk(
        suggestion.skill_id for suggestion in materialized)
    matched = {
        suggestion.skill_id: {
            "skill": skill,
            "matched_text": suggestion.evidence or suggestion.skill_name,
            "relationship_evidence": suggestion.relationship_evidence,
            "match_method": suggestion.match_method,
            "requirement_status": suggestion.requirement_status,
            "required_level": suggestion.required_level or None,
            "required_level_evidence": suggestion.required_level_evidence,
        }
        for suggestion in materialized
        if (skill := skills_by_id.get(suggestion.skill_id)) is not None
    }

    existing = {
        relation.skill_id: relation
        for relation in JobSkill.objects.filter(job=job).select_related("skill")
    }
    fresh_ids = set(matched) - set(existing)
    preserved_ids = set(existing) - set(matched)
    result = SkillSyncResult(
        changed=bool(fresh_ids),
        added=[matched[skill_id]["skill"].skill_name for skill_id in fresh_ids],
        preserved=[
            existing[skill_id].skill.skill_name
            for skill_id in preserved_ids
        ],
    )

    JobSkill.objects.bulk_create([
        JobSkill(
            job=job,
            skill=matched[skill_id]["skill"],
            importance_level=JobSkill.ImportanceLevel.MEDIUM,
            matched_text=matched[skill_id]["matched_text"][:120],
            match_method=matched[skill_id]["match_method"],
            requirement_status=matched[skill_id]["requirement_status"],
            relationship_evidence=(
                matched[skill_id]["relationship_evidence"][:500]),
            required_level=matched[skill_id]["required_level"],
            required_level_source=(
                JobSkill.RequiredLevelSource.EXPLICIT_TEXT
                if matched[skill_id]["required_level"] else
                JobSkill.RequiredLevelSource.NOT_STATED),
            required_level_evidence=(
                matched[skill_id]["required_level_evidence"]
                if matched[skill_id]["required_level"] else ""),
        )
        for skill_id in fresh_ids
    ], ignore_conflicts=True)

    return result
