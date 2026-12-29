"""Atomic persistence for validated job-skill extraction outcomes."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace

from django.db import transaction

from job_listings.models import JobSkill

from .models import Skill
from .skill_taxonomy import (
    SkillTaxonomyService, SkillVerificationRejected, normalise_skill_name,
)

logger = logging.getLogger(__name__)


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


def materialize_suggestion(suggestion, taxonomy):
    """Return the suggestion with a real skill id, admitting it if novel.

    Call inside the transaction that creates the JobSkill link, so a failure
    there cannot leave an orphaned taxonomy row behind.
    """
    if suggestion.skill_id is not None:
        return suggestion
    if suggestion.prepared_resolution is None:
        raise ValueError(
            "A skill suggestion without an id needs a prepared taxonomy "
            "admission.")
    resolved = taxonomy.persist_prepared(suggestion.prepared_resolution)
    return replace(
        suggestion,
        skill_id=resolved.skill.id,
        skill_name=resolved.skill.skill_name,
        skill_category=resolved.skill.skill_category,
        skill_type=(resolved.skill.skill_type or suggestion.skill_type),
        match_method=resolved.match_method,
        taxonomy_added=resolved.created,
        prepared_resolution=None,
    )


def materialize_admissible(suggestions, taxonomy=None):
    """Materialize suggestions for a bulk run, skipping refused skills.

    One the taxonomy refuses (deprecated or inactive locally) is left out
    rather than raised: it must not cost the advert or stop the run. Call
    inside the transaction that creates the links.
    """
    materialized = []
    for suggestion in suggestions:
        if suggestion.skill_id is None:
            taxonomy = taxonomy or SkillTaxonomyService()
        try:
            materialized.append(materialize_suggestion(suggestion, taxonomy))
        except SkillVerificationRejected as exc:
            logger.info("Skill %s not admitted: %s",
                        suggestion.skill_name, exc)
    return materialized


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
        if suggestion.skill_id is None:
            taxonomy = taxonomy or SkillTaxonomyService()
        materialized.append(materialize_suggestion(suggestion, taxonomy))

    skills_by_id = Skill.objects.in_bulk(
        suggestion.skill_id for suggestion in materialized)
    matched = {
        suggestion.skill_id: {
            "skill": skill,
            "matched_text": suggestion.evidence or suggestion.skill_name,
            "relationship_evidence": suggestion.relationship_evidence,
            "match_method": suggestion.match_method,
            "requirement_status": suggestion.requirement_status,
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
        )
        for skill_id in fresh_ids
    ], ignore_conflicts=True)

    return result
