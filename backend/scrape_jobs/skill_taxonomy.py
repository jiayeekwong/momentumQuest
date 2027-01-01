"""Resolve skill names locally, or admit them after Stack Overflow evidence."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from django.db import IntegrityError, transaction

from .models import Skill, SkillAlias, SkillSource, SkillVerificationEvent
from .stackoverflow_verifier import (
    StackOverflowSkillVerifier,
    StackOverflowVerification,
)


def normalise_skill_name(value: str) -> str:
    value = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", value).strip().casefold()


# Stack Overflow can have a technical tag whose spelling overlaps an employer's
# soft-skill phrase (for example, communication between processes). These names
# may resolve to an existing curated soft skill, but may never be admitted as a
# new skill merely because a similarly named technical tag exists.
NON_TECHNICAL_SKILL_NAMES = {
    "adaptability", "analytical skills", "attention to detail",
    "collaboration", "communication", "creativity", "critical thinking",
    "interpersonal skills", "leadership", "organizational skills",
    "presentation skills", "problem solving", "team player", "teamwork",
    "time management", "work ethic",
}


COMMON_WORDS_FILE = Path(__file__).resolve().parent / "data" / "common_words.txt"


@lru_cache(maxsize=1)
def common_words():
    """Everyday words that are not a skill on their own.

    Stack Overflow has a tag for many of them -- "email" is one -- so a tag
    alone must not admit the word. Once admitted it matches every advert and
    resume that says it: each resume's "Email:" line became a skill.
    """
    lines = COMMON_WORDS_FILE.read_text(encoding="utf-8").splitlines()
    return frozenset(
        normalise_skill_name(line) for line in lines
        if line.strip() and not line.startswith("#"))


@dataclass(frozen=True)
class ResolvedSkill:
    skill: Skill
    match_method: str
    created: bool = False
    matched_text: str = ""


@dataclass(frozen=True)
class PreparedSkillResolution:
    """A locally resolved skill or a verified admission not yet persisted.

    External verification happens before the database transaction.  Novel
    taxonomy rows are materialised later, in the same transaction that creates
    their JobSkill link, so a partially processed advert cannot leave an
    orphaned runtime skill behind.
    """

    resolved: ResolvedSkill | None = None
    name: str = ""
    surface: str = ""
    evidence: str = ""
    relationship_evidence: str = ""
    description: str = ""
    skill_type: str = ""
    category: str = ""
    model_name: str = ""
    prompt_version: str = ""
    verification: StackOverflowVerification | None = None


class SkillVerificationRejected(ValueError):
    def __init__(self, message: str, *, temporary: bool = False):
        super().__init__(message)
        self.temporary = temporary


class SkillResolver:
    """A request-local canonical and alias index of selectable skills."""

    def __init__(self):
        skills = list(Skill.objects.selectable().only(
            "id", "skill_name", "skill_category", "skill_type"))
        self._canonical = {
            normalise_skill_name(skill.skill_name): skill for skill in skills
        }
        by_id = {skill.id: skill for skill in skills}
        self._aliases = {}
        # Each alias takes the skill already loaded above, rather than having
        # the whole skill row sent again beside every alias.
        for alias in (SkillAlias.objects
                      .filter(is_active=True, skill_id__in=by_id)
                      .only("id", "alias_name", "requires_context",
                            "skill_id")):
            alias.skill = by_id[alias.skill_id]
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
    def __init__(self, *, resolver=None, verifier=None,
                 defer_audits: bool = False):
        self.resolver = resolver or SkillResolver()
        self.verifier = verifier or StackOverflowSkillVerifier()
        self.defer_audits = defer_audits
        self._pending_audits = []
        # Five adverts commonly repeat the same new technology. Verification
        # is a property of the candidate, not the advert, so call the external
        # source once per service lifetime while still writing an audit event
        # for every occurrence that needs an explanation.
        self._verification_cache = {}

    @staticmethod
    def _description_hash(description: str) -> str:
        if not description:
            return ""
        return hashlib.sha256(description.encode("utf-8")).hexdigest()

    @staticmethod
    def _write_audit(*, name: str, surface: str, evidence: str,
                     description: str, decision: str, reason: str,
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

    def _audit(self, **values):
        """Write now, or queue until a long external-call phase has ended."""
        if self.defer_audits:
            self._pending_audits.append(values)
            return
        self._write_audit(**values)

    def flush_pending_audits(self):
        """Persist queued audit rows after the caller has reconnected."""
        pending, self._pending_audits = self._pending_audits, []
        try:
            for index, values in enumerate(pending):
                self._write_audit(**values)
        except Exception:
            # Retain this row and everything after it so a resumable command
            # does not silently lose provenance when the database is briefly
            # unavailable again.
            self._pending_audits[0:0] = pending[index:]
            raise

    def discard_pending_audits(self):
        """Drop queued rows for a dry run, which must perform no writes."""
        self._pending_audits.clear()

    @staticmethod
    def _combined_evidence(mention: str, relationship: str) -> str:
        mention = str(mention or "").strip()
        relationship = str(relationship or "").strip()
        if not relationship or relationship.casefold() == mention.casefold():
            return mention
        return f"Mention: {mention} | Relationship: {relationship}"

    @staticmethod
    def _validate_grounded_evidence(
            *, surface: str, evidence: str, relationship_evidence: str,
            description: str) -> None:
        """Reject novel skills whose model evidence is not literally grounded.

        ``requirement_status`` is intentionally not interpreted here. Gemini
        owns the semantic relationship decision; this deterministic guard only
        prevents a novel taxonomy row from being admitted with hallucinated or
        cross-job evidence.
        """
        surface_folded = str(surface or "").strip().casefold()
        evidence_folded = str(evidence or "").strip().casefold()
        relationship_folded = str(
            relationship_evidence or evidence or "").strip().casefold()
        description_folded = str(description or "").casefold()
        if not surface_folded or surface_folded not in description_folded:
            raise SkillVerificationRejected(
                "The proposed surface form is absent from the job description.")
        if (not evidence_folded
                or evidence_folded not in description_folded
                or surface_folded not in evidence_folded):
            raise SkillVerificationRejected(
                "Novel skills require an exact evidence quote containing the "
                "surface form.")

        if (not relationship_folded
                or relationship_folded not in description_folded):
            raise SkillVerificationRejected(
                "Novel skills require exact relationship evidence from the "
                "job description.")

    def prepare_resolve_or_verify(
            self, name: str, *, surface: str = "", evidence: str = "",
            relationship_evidence: str = "", description: str = "",
            skill_type: str = "", category: str = "",
            tag_hint: str = "", model_name: str = "",
            prompt_version: str = "", requirement_status: str = "REQUIRED",
            require_applicant_context: bool = False,
    ) -> PreparedSkillResolution:
        name = str(name or "").strip()[:100]
        if not name:
            raise SkillVerificationRejected("Skill name is required.")

        resolved = self.resolver.resolve(name, context=description)
        if resolved is None and surface:
            resolved = self.resolver.resolve(surface, context=description)
        if resolved is not None:
            return PreparedSkillResolution(resolved=resolved)

        # Stack Overflow is the admission source for new technical skills only.
        # Existing soft skills and domain knowledge resolved above are valid;
        # unknown ones need a suitable non-technical source and are not sent to
        # a technology Q&A site or placed into a review queue.
        normalized = normalise_skill_name(name)
        non_technical_type = str(skill_type or "").strip().casefold() in {
            "soft skill", "domain knowledge",
        }
        everyday_word = normalized in common_words()
        if (normalized in NON_TECHNICAL_SKILL_NAMES or non_technical_type
                or everyday_word):
            reason = (
                "An everyday word cannot become a skill automatically."
                if everyday_word else
                "The non-technical competency is not present in the curated "
                "local taxonomy and cannot be verified with Stack Overflow."
            )
            verification = StackOverflowVerification(False, reason)
            self._audit(
                name=name, surface=surface,
                evidence=self._combined_evidence(
                    evidence, relationship_evidence),
                description=description,
                decision=SkillVerificationEvent.Decision.REJECTED,
                reason=reason, verification=verification,
                model_name=model_name, prompt_version=prompt_version)
            raise SkillVerificationRejected(reason)

        if require_applicant_context:
            self._validate_grounded_evidence(
                surface=surface,
                evidence=evidence,
                relationship_evidence=relationship_evidence,
                description=description,
            )

        verification_key = (
            normalise_skill_name(name),
            normalise_skill_name(surface),
            str(tag_hint or "").strip().casefold(),
        )
        verification = self._verification_cache.get(verification_key)
        if verification is None:
            verification = self.verifier.verify(
                name, surface=surface, tag_hint=tag_hint)
            self._verification_cache[verification_key] = verification
        if not verification.accepted:
            decision = (SkillVerificationEvent.Decision.SOURCE_ERROR
                        if verification.source_error
                        else SkillVerificationEvent.Decision.REJECTED)
            self._audit(
                name=name, surface=surface,
                evidence=self._combined_evidence(
                    evidence, relationship_evidence),
                description=description, decision=decision,
                reason=verification.reason, verification=verification,
                model_name=model_name, prompt_version=prompt_version)
            raise SkillVerificationRejected(
                verification.reason, temporary=verification.source_error)

        return PreparedSkillResolution(
            name=name,
            surface=surface,
            evidence=evidence,
            relationship_evidence=(relationship_evidence or evidence),
            description=description,
            skill_type=skill_type,
            category=category,
            model_name=model_name,
            prompt_version=prompt_version,
            verification=verification,
        )

    def persist_prepared(
            self, prepared: PreparedSkillResolution) -> ResolvedSkill:
        """Materialise a verified admission inside the caller's transaction."""
        if prepared.resolved is not None:
            return prepared.resolved
        verification = prepared.verification
        if verification is None or not verification.accepted:
            raise SkillVerificationRejected(
                "A prepared taxonomy admission must have accepted evidence.")

        try:
            skill, created = self._persist_verified_skill(
                name=prepared.name,
                skill_type=prepared.skill_type,
                category=prepared.category,
                verification=verification,
            )
            self._audit(
                name=prepared.name,
                surface=prepared.surface,
                evidence=self._combined_evidence(
                    prepared.evidence, prepared.relationship_evidence),
                description=prepared.description,
                decision=(SkillVerificationEvent.Decision.VERIFIED_CREATED
                          if created else
                          SkillVerificationEvent.Decision.VERIFIED_EXISTING),
                reason=verification.reason,
                verification=verification,
                model_name=prepared.model_name,
                prompt_version=prepared.prompt_version,
            )
        except SkillVerificationRejected as exc:
            self._audit(
                name=prepared.name,
                surface=prepared.surface,
                evidence=self._combined_evidence(
                    prepared.evidence, prepared.relationship_evidence),
                description=prepared.description,
                decision=SkillVerificationEvent.Decision.REJECTED,
                reason=str(exc),
                verification=verification,
                model_name=prepared.model_name,
                prompt_version=prepared.prompt_version,
            )
            raise

        self.resolver.register(skill)
        return ResolvedSkill(
            skill=skill, match_method="GEMINI_STACKOVERFLOW",
            created=created,
            matched_text=prepared.surface or prepared.name,
        )

    def resolve_or_verify(
            self, name: str, *, surface: str = "", evidence: str = "",
            relationship_evidence: str = "", description: str = "",
            skill_type: str = "", category: str = "",
            tag_hint: str = "", model_name: str = "",
            prompt_version: str = "", requirement_status: str = "REQUIRED",
            require_applicant_context: bool = False,
    ) -> ResolvedSkill:
        """Compatibility API that prepares and immediately persists a skill."""
        prepared = self.prepare_resolve_or_verify(
            name,
            surface=surface,
            evidence=evidence,
            relationship_evidence=relationship_evidence,
            description=description,
            skill_type=skill_type,
            category=category,
            tag_hint=tag_hint,
            model_name=model_name,
            prompt_version=prompt_version,
            requirement_status=requirement_status,
            require_applicant_context=require_applicant_context,
        )
        if prepared.resolved is not None:
            return prepared.resolved
        # Verification has completed before opening the transaction; no
        # network wait holds a database lock.
        with transaction.atomic():
            return self.persist_prepared(prepared)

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
