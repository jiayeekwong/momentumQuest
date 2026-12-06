"""Resolve skill names locally, or admit them after Stack Overflow evidence."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote

from django.db import IntegrityError, transaction

from .models import Skill, SkillAlias, SkillSource, SkillVerificationEvent
from .stackoverflow_verifier import (
    StackOverflowSkillVerifier, StackOverflowVerification,
)


def normalise_skill_name(value: str) -> str:
    value = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", value).strip().casefold()


# Stack Overflow can have a technical tag whose spelling overlaps an employer's
# soft-skill phrase (for example, communication between processes). An exact
# tag therefore does not turn these generic people competencies into computing
# skills. A technical compound such as "network communication" remains eligible.
NON_TECHNICAL_SKILL_NAMES = {
    "adaptability", "analytical skills", "attention to detail",
    "collaboration", "communication", "creativity", "critical thinking",
    "interpersonal skills", "leadership", "organizational skills",
    "presentation skills", "problem solving", "team player", "teamwork",
    "time management", "work ethic",
}


@dataclass(frozen=True)
class ResolvedSkill:
    skill: Skill
    match_method: str
    created: bool = False
    matched_text: str = ""


class SkillVerificationRejected(ValueError):
    def __init__(self, message: str, *, temporary: bool = False):
        super().__init__(message)
        self.temporary = temporary


class SkillResolver:
    """A request-local canonical and alias index of selectable skills."""

    def __init__(self):
        skills = list(Skill.objects.selectable())
        self._canonical = {
            normalise_skill_name(skill.skill_name): skill for skill in skills
        }
        allowed_ids = {skill.id for skill in skills}
        self._aliases = {}
        for alias in (SkillAlias.objects.filter(
                is_active=True, skill_id__in=allowed_ids).select_related("skill")):
            key = normalise_skill_name(alias.alias_name)
            # Case-only duplicate aliases in the seed point to the same skill.
            # Never let a later row override a canonical name or a genuinely
            # different mapping if malformed data appears.
            if key and key not in self._canonical and key not in self._aliases:
                self._aliases[key] = alias

    def resolve(self, value: str, *, context: str = "") -> ResolvedSkill | None:
        key = normalise_skill_name(value)
        if not key:
            return None
        skill = self._canonical.get(key)
        if skill is not None:
            return ResolvedSkill(
                skill=skill, match_method="DIRECT_CANONICAL",
                matched_text=str(value).strip())
        alias = self._aliases.get(key)
        if alias is None:
            return None
        if alias.requires_context:
            from .skill_extractor import term_is_accepted_in_context
            if not term_is_accepted_in_context(context, alias.alias_name):
                return None
        method = "CONTEXTUAL_ALIAS" if alias.requires_context else "ALIAS"
        return ResolvedSkill(
            skill=alias.skill, match_method=method,
            matched_text=str(value).strip())

    def register(self, skill: Skill):
        """Make a newly admitted skill visible to the rest of this batch."""
        self._canonical[normalise_skill_name(skill.skill_name)] = skill


class SkillTaxonomyService:
    def __init__(self, *, resolver=None, verifier=None):
        self.resolver = resolver or SkillResolver()
        self.verifier = verifier or StackOverflowSkillVerifier()

    @staticmethod
    def _description_hash(description: str) -> str:
        if not description:
            return ""
        return hashlib.sha256(description.encode("utf-8")).hexdigest()

    @staticmethod
    def _audit(*, name: str, surface: str, evidence: str, description: str,
               decision: str, reason: str,
               verification: StackOverflowVerification,
               model_name: str = "", prompt_version: str = ""):
        SkillVerificationEvent.objects.create(
            candidate_name=name[:100],
            normalized_name=normalise_skill_name(name)[:120],
            surface_form=surface[:120],
            evidence_text=evidence[:500],
            description_hash=SkillTaxonomyService._description_hash(description),
            decision=decision,
            decision_reason=reason[:255],
            stackoverflow_tag=verification.tag[:100],
            question_count=verification.question_count,
            wiki_excerpt=verification.wiki_excerpt[:1000],
            model_name=model_name[:100],
            prompt_version=prompt_version[:40],
        )

    def resolve_or_verify(
            self, name: str, *, surface: str = "", evidence: str = "",
            description: str = "", skill_type: str = "", category: str = "",
            tag_hint: str = "", model_name: str = "",
            prompt_version: str = "") -> ResolvedSkill:
        name = str(name or "").strip()[:100]
        if not name:
            raise SkillVerificationRejected("Skill name is required.")

        if normalise_skill_name(name) in NON_TECHNICAL_SKILL_NAMES:
            reason = "The candidate is a generic soft skill, not a technical skill."
            verification = StackOverflowVerification(False, reason)
            self._audit(
                name=name, surface=surface, evidence=evidence,
                description=description,
                decision=SkillVerificationEvent.Decision.REJECTED,
                reason=reason, verification=verification,
                model_name=model_name, prompt_version=prompt_version)
            raise SkillVerificationRejected(reason)

        resolved = self.resolver.resolve(name, context=description)
        if resolved is None and surface:
            resolved = self.resolver.resolve(surface, context=description)
        if resolved is not None:
            return resolved

        verification = self.verifier.verify(
            name, surface=surface, tag_hint=tag_hint)
        if not verification.accepted:
            decision = (SkillVerificationEvent.Decision.SOURCE_ERROR
                        if verification.source_error
                        else SkillVerificationEvent.Decision.REJECTED)
            self._audit(
                name=name, surface=surface, evidence=evidence,
                description=description, decision=decision,
                reason=verification.reason, verification=verification,
                model_name=model_name, prompt_version=prompt_version)
            raise SkillVerificationRejected(
                verification.reason, temporary=verification.source_error)

        try:
            # Verification has completed before opening the transaction. The
            # taxonomy row, its provenance and its successful audit decision
            # then commit together; no network wait holds a database lock.
            with transaction.atomic():
                skill, created = self._persist_verified_skill(
                    name=name, skill_type=skill_type, category=category,
                    verification=verification)
                self._audit(
                    name=name, surface=surface, evidence=evidence,
                    description=description,
                    decision=(SkillVerificationEvent.Decision.VERIFIED_CREATED
                              if created else
                              SkillVerificationEvent.Decision.VERIFIED_EXISTING),
                    reason=verification.reason, verification=verification,
                    model_name=model_name, prompt_version=prompt_version)
        except SkillVerificationRejected as exc:
            self._audit(
                name=name, surface=surface, evidence=evidence,
                description=description,
                decision=SkillVerificationEvent.Decision.REJECTED,
                reason=str(exc), verification=verification,
                model_name=model_name, prompt_version=prompt_version)
            raise

        self.resolver.register(skill)
        return ResolvedSkill(
            skill=skill, match_method="GEMINI_STACKOVERFLOW",
            created=created, matched_text=surface or name)

    @transaction.atomic
    def _persist_verified_skill(
            self, *, name: str, skill_type: str, category: str,
            verification: StackOverflowVerification) -> tuple[Skill, bool]:
        existing = (Skill.objects.select_for_update()
                    .filter(skill_name__iexact=name).first())
        created = False
        if existing is not None:
            if existing.catalogue_status == Skill.CatalogueStatus.DEPRECATED:
                raise SkillVerificationRejected(
                    "The matching local taxonomy skill is deprecated.")
            if (not existing.is_active and existing.catalogue_status !=
                    Skill.CatalogueStatus.REVIEW_REQUIRED):
                raise SkillVerificationRejected(
                    "The matching local taxonomy skill is inactive.")
            if existing.catalogue_status == Skill.CatalogueStatus.REVIEW_REQUIRED:
                existing.is_active = True
                existing.catalogue_status = Skill.CatalogueStatus.MARKET_EXTENSION
                existing.managed_by = Skill.ManagedBy.AUTO_VERIFIER
                existing.skill_type = skill_type[:60]
                existing.skill_category = category[:100]
                existing.save(update_fields=[
                    "is_active", "catalogue_status", "managed_by",
                    "skill_type", "skill_category",
                ])
            skill = existing
        else:
            try:
                # The nested atomic block is a savepoint. If another request
                # wins the case-insensitive unique constraint, the outer
                # transaction remains usable and can read its row.
                with transaction.atomic():
                    skill = Skill.objects.create(
                        skill_name=name,
                        skill_category=category[:100],
                        skill_type=skill_type[:60],
                        catalogue_status=Skill.CatalogueStatus.MARKET_EXTENSION,
                        managed_by=Skill.ManagedBy.AUTO_VERIFIER,
                        is_active=True,
                    )
                created = True
            except IntegrityError:
                skill = (Skill.objects.select_for_update()
                         .filter(skill_name__iexact=name).first())
                if skill is None:
                    raise

        SkillSource.objects.get_or_create(
            skill=skill,
            source=SkillSource.Source.STACKOVERFLOW,
            external_label=verification.tag,
            defaults={
                "external_id": verification.tag,
                "source_version": f"questions={verification.question_count or 0}",
                "source_url": (
                    "https://stackoverflow.com/questions/tagged/" +
                    quote(verification.tag, safe="")
                ),
                "source_type": "tag-wiki",
            },
        )

        # Persist only an official Stack Overflow synonym. A model-proposed
        # spelling is lookup input, not enough evidence to become a global
        # alias on its own.
        synonym = verification.synonym_from.strip()[:100]
        if synonym and normalise_skill_name(synonym) != normalise_skill_name(
                skill.skill_name):
            SkillAlias.objects.get_or_create(
                alias_name=synonym,
                defaults={
                    "skill": skill,
                    "source": SkillAlias.Source.STACKOVERFLOW,
                    "is_active": True,
                    "requires_context": False,
                },
            )
        return skill, created
