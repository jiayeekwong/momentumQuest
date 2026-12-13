"""Orchestrate Gemini extraction, local resolution, and SO verification."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from django.conf import settings

from .gemini_skill_extractor import (
    GeminiExtractionError, GeminiSkillExtractor, description_to_plain_text,
)
from .skill_taxonomy import (
    NON_TECHNICAL_SKILL_NAMES, SkillTaxonomyService,
    SkillVerificationRejected, normalise_skill_name,
)

logger = logging.getLogger(__name__)


class SkillExtractionUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class SkillSuggestion:
    skill_id: int | None
    skill_name: str
    skill_category: str
    skill_type: str = ""
    evidence: str = ""
    match_method: str = ""
    taxonomy_added: bool = False
    required_level: str = ""
    required_level_evidence: str = ""
    requirement_status: str = "REQUIRED"
    relationship_evidence: str = ""
    prepared_resolution: object | None = None

    @property
    def requirement_type(self) -> str:
        """Compatibility alias for older API consumers."""
        return self.requirement_status


@dataclass(frozen=True)
class UnverifiedCandidate:
    skill_name: str
    reason: str
    temporary: bool = False


@dataclass
class SkillExtractionOutcome:
    skills: list[SkillSuggestion] = field(default_factory=list)
    unverified: list[UnverifiedCandidate] = field(default_factory=list)
    mode: str = "gemini"
    degraded: bool = False
    degraded_reason: str = ""
    retryable: bool = False


def _legacy_outcome(description: str, *, degraded: bool = False,
                    reason: str = "", terms_by_skill=None) -> SkillExtractionOutcome:
    from .skill_extractor import (
        extract_skill_matches, infer_required_level_with_evidence,
    )

    matches = extract_skill_matches(description, terms_by_skill=terms_by_skill)

    def suggestion(skill, matched_text, method):
        level, level_evidence = infer_required_level_with_evidence(
            description,
            [(matched_text, method), (skill.skill_name, "DIRECT_CANONICAL")],
        )
        return SkillSuggestion(
            skill_id=skill.id,
            skill_name=skill.skill_name,
            skill_category=skill.skill_category,
            skill_type=skill.skill_type,
            evidence=matched_text,
            match_method=method,
            required_level=level or "",
            required_level_evidence=level_evidence,
        )

    return SkillExtractionOutcome(
        skills=[
            suggestion(skill, matched_text, method)
            for skill, matched_text, method in matches
            if normalise_skill_name(skill.skill_name)
            not in NON_TECHNICAL_SKILL_NAMES
        ],
        mode="legacy",
        degraded=degraded,
        degraded_reason=reason,
    )


def extract_description_skills(
        description: str, *, extractor=None,
        taxonomy_service=None, legacy_terms=None) -> SkillExtractionOutcome:
    """Run the configured extraction pipeline without retaining description."""
    if not settings.GEMINI_SKILL_EXTRACTION_ENABLED:
        return _legacy_outcome(description, terms_by_skill=legacy_terms)

    extractor = extractor or GeminiSkillExtractor()
    try:
        mentions = extractor.extract(description)
    except GeminiExtractionError as exc:
        logger.warning("Gemini skill extraction degraded: %s", exc)
        if settings.SKILL_EXTRACTION_LEGACY_FALLBACK:
            return _legacy_outcome(
                description, degraded=True, reason=str(exc),
                terms_by_skill=legacy_terms)
        raise SkillExtractionUnavailable(str(exc)) from exc

    plain = description_to_plain_text(description)
    taxonomy = taxonomy_service or SkillTaxonomyService()
    outcome = SkillExtractionOutcome()
    seen_skill_ids = set()

    for mention in mentions:
        try:
            prepared = taxonomy.prepare_resolve_or_verify(
                mention.canonical_name,
                surface=mention.surface_form,
                evidence=mention.evidence,
                relationship_evidence=mention.relationship_evidence,
                description=plain,
                skill_type=mention.skill_type,
                category=mention.category,
                tag_hint=mention.stackoverflow_tag,
                model_name=settings.GEMINI_SKILL_MODEL,
                prompt_version=settings.GEMINI_SKILL_PROMPT_VERSION,
                requirement_status=mention.requirement_status,
                require_applicant_context=True,
            )
        except SkillVerificationRejected as exc:
            outcome.unverified.append(UnverifiedCandidate(
                skill_name=mention.canonical_name,
                reason=str(exc),
                temporary=exc.temporary,
            ))
            if exc.temporary:
                outcome.retryable = True
            continue

        resolved = prepared.resolved
        skill_id = resolved.skill.id if resolved is not None else None
        if skill_id is not None and skill_id in seen_skill_ids:
            continue
        if skill_id is not None:
            seen_skill_ids.add(skill_id)
        skill_name = (resolved.skill.skill_name
                      if resolved is not None else mention.canonical_name)
        skill_category = (resolved.skill.skill_category if resolved is not None
                          else mention.category)
        match_method = (resolved.match_method if resolved is not None
                        else "GEMINI_STACKOVERFLOW")
        outcome.skills.append(SkillSuggestion(
            skill_id=skill_id,
            skill_name=skill_name,
            skill_category=skill_category,
            skill_type=(resolved.skill.skill_type if resolved is not None
                        else mention.skill_type),
            evidence=mention.evidence,
            match_method=match_method,
            taxonomy_added=False,
            required_level=mention.required_level,
            required_level_evidence=mention.required_level_evidence,
            requirement_status=mention.requirement_status,
            relationship_evidence=mention.relationship_evidence,
            prepared_resolution=prepared if resolved is None else None,
        ))
    return outcome
