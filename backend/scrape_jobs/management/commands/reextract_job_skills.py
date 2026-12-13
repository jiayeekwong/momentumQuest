"""Re-run skill extraction over stored adverts.

Needed whenever the extractor's rules change: JobSkill rows are the cached
result of running it once at scrape time, so a correction to the rules leaves
every existing advert holding the old answer. The skill gap, the match score
and the demand percentages are all computed from those rows, so a stale one
is not cosmetic.

Extraction is additive-only: if a later model run omits an existing skill, the
stored link is preserved. This prevents provider outages, prompt changes, or
false omissions from deleting previously accepted evidence.

    python manage.py reextract_job_skills [--dry-run] [--show N]

Works in committed chunks with the skill vocabulary built once for the run.
Both matter only at scale and only against a hosted database: rebuilding the
vocabulary per advert is two full-table queries each, and a single
transaction across several thousand adverts stays open long enough for the
server to close the connection under it -- discarding every advert already
done.
"""

import collections
import hashlib
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from job_listings.models import JobListing, JobSkill
from scrape_jobs.gemini_skill_extractor import importance_for_requirement
from scrape_jobs.skill_extractor import build_skill_terms
from scrape_jobs.skill_pipeline import SkillExtractionUnavailable, extract_description_skills
from scrape_jobs.skill_persistence import sync_job_skills
from scrape_jobs.models import Skill, SkillExtractionItem, SkillExtractionRun
from scrape_jobs.skill_taxonomy import SkillTaxonomyService


class Command(BaseCommand):
    help = "Re-extract skills for stored job listings"

    #: Adverts per transaction. Small enough that a dropped connection costs
    #: seconds of work rather than the whole run, large enough that the commits
    #: are not themselves the cost.
    # Keep batches small so the operator gets frequent, useful progress
    # checkpoints and a provider timeout never hides a large amount of work.
    CHUNK = 5

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--show", type=int, default=15,
                            help="How many of the largest changes to print.")
        parser.add_argument(
            "--scraped-only", action="store_true", default=True,
            help="Leave company-posted listings alone (default).")
        parser.add_argument(
            "--resume-run", type=uuid.UUID, default=None,
            help="Resume pending or retryable items from an extraction run.")

    def handle(self, *args, **options):
        run = None
        if options.get("resume_run"):
            try:
                run = SkillExtractionRun.objects.get(pk=options["resume_run"])
            except SkillExtractionRun.DoesNotExist as exc:
                raise CommandError("Extraction run not found.") from exc
            # A process can be terminated after checkpointing an item as
            # PROCESSING. Reclassify those abandoned checkpoints so resume
            # never silently skips them.
            run.items.filter(
                status=SkillExtractionItem.Status.PROCESSING
            ).update(status=SkillExtractionItem.Status.RETRYABLE)
            ids = list(run.items.filter(
                status__in=(SkillExtractionItem.Status.PENDING,
                            SkillExtractionItem.Status.RETRYABLE)
            ).values_list("job_id", flat=True))
            run.status = SkillExtractionRun.Status.RUNNING
            run.completed_at = None
            run.save(update_fields=["status", "completed_at"])
        else:
            listings = JobListing.objects.all()
            if options["scraped_only"]:
                listings = listings.filter(
                    source_type=JobListing.SourceType.SCRAPED)
            ids = list(listings.values_list("id", flat=True))
            run = SkillExtractionRun.objects.create(
                kind=SkillExtractionRun.Kind.BACKFILL,
                status=SkillExtractionRun.Status.RUNNING,
                model_name=settings.GEMINI_SKILL_MODEL,
                prompt_version=settings.GEMINI_SKILL_PROMPT_VERSION,
                batch_size=self.CHUNK,
                total_items=len(ids),
            )
            jobs = JobListing.objects.filter(id__in=ids).only(
                "id", "description")
            SkillExtractionItem.objects.bulk_create([
                SkillExtractionItem(
                    run=run, job=job,
                    description_hash=hashlib.sha256(
                        (job.description or "").encode("utf-8")
                    ).hexdigest(),
                ) for job in jobs
            ], ignore_conflicts=True)

        # Once for the run, not once per advert. Re-reading the skill and alias
        # tables for each listing is two full-table queries apiece: unnoticeable
        # against a local socket, and eight thousand round trips across the
        # internet for a table of four thousand adverts -- which is how this
        # command came to hold one transaction open long enough for a hosted
        # database to close the connection under it.
        terms = build_skill_terms()

        # Ids first, then chunks. Iterating a queryset while committing would
        # mean committing under a server-side cursor, which closes it.
        taxonomy_service = None
        if (settings.GEMINI_SKILL_EXTRACTION_ENABLED and
                settings.GEMINI_API_KEY):
            taxonomy_service = SkillTaxonomyService()

        if options["dry_run"]:
            with transaction.atomic():
                stats = self._reextract(ids, terms, taxonomy_service, run=run)
                transaction.set_rollback(True)
        else:
            stats = self._reextract(ids, terms, taxonomy_service, run=run)

        touched, preserved, added, level_changes = stats
        self.stdout.write(self.style.SUCCESS(
            "%d advert(s) changed: %d skill link(s) preserved, %d added, "
            "%d proficiency value(s) changed%s"
            % (touched, sum(preserved.values()), sum(added.values()),
               level_changes,
               "  (dry run, rolled back)" if options["dry_run"] else "")))

        show = options["show"]
        if preserved:
            self.stdout.write("\nPreserved despite model omission:")
            for name, count in preserved.most_common(show):
                self.stdout.write("    =%-4d %s" % (count, name))
        if added:
            self.stdout.write("\nAdded most often:")
            for name, count in added.most_common(show):
                self.stdout.write("    +%-4d %s" % (count, name))

        run.succeeded_items = run.items.filter(
            status=SkillExtractionItem.Status.SUCCEEDED).count()
        run.retryable_items = run.items.filter(
            status=SkillExtractionItem.Status.RETRYABLE).count()
        run.failed_items = run.items.filter(
            status=SkillExtractionItem.Status.FAILED).count()
        run.status = (SkillExtractionRun.Status.PARTIAL
                      if run.retryable_items or run.failed_items
                      else SkillExtractionRun.Status.COMPLETED)
        run.completed_at = timezone.now()
        run.save(update_fields=["succeeded_items", "retryable_items",
                                "failed_items", "status", "completed_at"])

    def _reextract(self, ids, terms, taxonomy_service=None, *, run=None):
        """Re-extract skills and explicit proficiency cues in chunks.

        One transaction per chunk rather than one for the whole command: a run
        over several thousand adverts takes minutes, and a connection dropped
        in the ninth minute used to discard the eight that worked.
        """
        preserved = collections.Counter()
        added = collections.Counter()
        touched = 0
        level_changes = 0

        for start in range(0, len(ids), self.CHUNK):
            batch = ids[start:start + self.CHUNK]
            self.stdout.write(
                f"Batch {start // self.CHUNK + 1}/"
                f"{(len(ids) + self.CHUNK - 1) // self.CHUNK}: "
                f"extracting {len(batch)} advert(s) with Gemini...",
                ending="\n",
            )
            self.stdout.flush()

            # Gemini and Stack Overflow are network calls, so complete them
            # before opening the chunk's write transaction. A slow upstream
            # must not hold locks on two hundred adverts. The configured
            # legacy fallback reuses the already-built term index.
            prepared = []
            skill_ids = set()
            for listing in JobListing.objects.filter(id__in=batch):
                if run is not None:
                    SkillExtractionItem.objects.filter(
                        run=run, job=listing).update(
                            status=SkillExtractionItem.Status.PROCESSING,
                            attempts=1, started_at=timezone.now())
                skill_text = (
                    f"{listing.job_title} {listing.description or ''}")
                try:
                    outcome = extract_description_skills(
                        skill_text, legacy_terms=terms,
                        taxonomy_service=taxonomy_service)
                except SkillExtractionUnavailable as exc:
                    if run is not None:
                        SkillExtractionItem.objects.filter(
                            run=run, job=listing).update(
                                status=SkillExtractionItem.Status.RETRYABLE,
                                error_code="provider_error",
                                error_message=str(exc)[:255],
                                completed_at=timezone.now())
                    continue
                prepared.append((listing, skill_text, outcome))
                if any(row.skill_id is None for row in outcome.skills):
                    # Materialise verified novel skills through the same
                    # additive persistence path used by the API.
                    sync_job_skills(listing, outcome)
                skill_ids.update(
                    row.skill_id for row in outcome.skills
                    if row.skill_id is not None)
                if run is not None:
                    SkillExtractionItem.objects.filter(
                        run=run, job=listing).update(
                            status=(SkillExtractionItem.Status.RETRYABLE
                                    if outcome.retryable else
                                    SkillExtractionItem.Status.SUCCEEDED),
                            completed_at=timezone.now())
            skills_by_id = Skill.objects.in_bulk(skill_ids)

            with transaction.atomic():
                # The chunk's existing links in one query rather than one per
                # advert. Another few thousand round trips otherwise, for rows
                # that could be asked for together.
                existing_by_job = {}
                for relation in (JobSkill.objects.filter(job_id__in=batch)
                                 .select_related("skill")):
                    existing_by_job.setdefault(
                        relation.job_id, {})[relation.skill_id] = relation

                for listing, skill_text, outcome in prepared:
                    matched_by_id = {
                        suggestion.skill_id: {
                            "skill": skill,
                            "matched_text": (
                                suggestion.evidence or suggestion.skill_name),
                            "match_method": suggestion.match_method,
                            "requirement_status": suggestion.requirement_status,
                            "relationship_evidence": suggestion.relationship_evidence,
                            "required_level": suggestion.required_level or None,
                            "required_level_evidence": (
                                suggestion.required_level_evidence),
                            "importance_level": importance_for_requirement(
                                getattr(suggestion, "requirement_type", "")),
                        }
                        for suggestion in outcome.skills
                        if (skill := skills_by_id.get(
                            suggestion.skill_id)) is not None
                    }

                    existing = existing_by_job.get(listing.id, {})

                    stale = set(existing) - set(matched_by_id)
                    fresh = set(matched_by_id) - set(existing)
                    changed = bool(fresh)
                    for skill_id in stale:
                        preserved[existing[skill_id].skill.skill_name] += 1
                    for skill_id in fresh:
                        added[matched_by_id[skill_id]["skill"].skill_name] += 1

                    JobSkill.objects.bulk_create(
                        [JobSkill(
                            job=listing,
                            skill=evidence["skill"],
                            importance_level=evidence["importance_level"],
                            matched_text=evidence["matched_text"][:120],
                            match_method=evidence["match_method"],
                            requirement_status=evidence["requirement_status"],
                            relationship_evidence=evidence["relationship_evidence"][:500],
                            required_level=evidence["required_level"],
                            required_level_source=(
                                JobSkill.RequiredLevelSource.EXPLICIT_TEXT
                                if evidence["required_level"] else
                                JobSkill.RequiredLevelSource.NOT_STATED),
                            required_level_evidence=(
                                evidence["required_level_evidence"]
                                if evidence["required_level"] else ""),
                        ) for skill_id, evidence in matched_by_id.items()
                         if skill_id in fresh],
                        ignore_conflicts=True)

                    for skill_id in set(existing) & set(matched_by_id):
                        relation = existing[skill_id]
                        evidence = matched_by_id[skill_id]
                        update_fields = []
                        matched_text = evidence["matched_text"][:120]
                        if relation.matched_text != matched_text:
                            relation.matched_text = matched_text
                            update_fields.append("matched_text")
                        if relation.match_method != evidence["match_method"]:
                            relation.match_method = evidence["match_method"]
                            update_fields.append("match_method")

                        if (relation.required_level_source !=
                                JobSkill.RequiredLevelSource.MANUAL):
                            level = evidence["required_level"]
                            source = (
                                JobSkill.RequiredLevelSource.EXPLICIT_TEXT
                                if level else
                                JobSkill.RequiredLevelSource.NOT_STATED)
                            if relation.required_level != level:
                                relation.required_level = level
                                update_fields.append("required_level")
                                level_changes += 1
                            if relation.required_level_source != source:
                                relation.required_level_source = source
                                update_fields.append("required_level_source")
                            level_evidence = (
                                evidence["required_level_evidence"]
                                if level else "")
                            if relation.required_level_evidence != level_evidence:
                                relation.required_level_evidence = level_evidence
                                update_fields.append("required_level_evidence")

                        if update_fields:
                            relation.save(update_fields=update_fields)
                            changed = True

                    if changed:
                        touched += 1

        return touched, preserved, added, level_changes
