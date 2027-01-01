"""Re-run skill extraction over stored adverts.

Needed whenever the extractor's rules change: JobSkill rows are the cached
result of running it once at scrape time, so a correction to the rules leaves
every existing advert holding the old answer. The skill gap, the match score
and the demand percentages are all computed from those rows, so a stale one
is not cosmetic.

Extraction is additive-only: if a later model run omits an existing skill, the
stored link is preserved, and a link that already exists is left exactly as it
is -- evidence and all. This prevents provider outages, prompt changes,
or weaker answers from deleting or rewriting previously accepted evidence.

    python manage.py reextract_job_skills [--dry-run] [--show N]
    python manage.py reextract_job_skills --missing-only [--added-since DATE]

Works in committed chunks with the skill vocabulary built once for the run.
Both matter only at scale and only against a hosted database: rebuilding the
vocabulary per advert is two full-table queries each, and a single
transaction across several thousand adverts stays open long enough for the
server to close the connection under it -- discarding every advert already
done.
"""

import collections
import datetime
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import CharField, Func
from django.utils import timezone

from job_listings.models import JobListing, JobSkill
from scrape_jobs.gemini_skill_extractor import importance_for_requirement
from scrape_jobs.skill_extractor import build_skill_terms
from scrape_jobs.skill_pipeline import SkillExtractionUnavailable, extract_description_skills
from scrape_jobs.skill_persistence import materialize_admissible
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
            "--missing-only", action="store_true",
            help=("Only read adverts that have no skills yet, such as those "
                  "saved by scrape_jobs --defer-skill-extraction."))
        parser.add_argument(
            "--added-since", type=datetime.date.fromisoformat, default=None,
            metavar="YYYY-MM-DD",
            help=("Only read adverts first saved on or after this date, such "
                  "as the day the latest scrape started."))
        parser.add_argument(
            "--resume-run", type=uuid.UUID, default=None,
            help="Resume pending or retryable items from an extraction run.")

    def handle(self, *args, **options):
        run = None
        if options.get("resume_run") and (
                options["missing_only"] or options["added_since"]):
            raise CommandError(
                "--resume-run continues the adverts its run already chose, so "
                "it cannot be combined with --missing-only or --added-since.")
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
            if options["missing_only"]:
                listings = listings.filter(job_skills__isnull=True)
            if options["added_since"]:
                listings = listings.filter(
                    posted_time__date__gte=options["added_since"])
            ids = list(listings.values_list("id", flat=True))
            run = SkillExtractionRun.objects.create(
                kind=SkillExtractionRun.Kind.BACKFILL,
                status=SkillExtractionRun.Status.RUNNING,
                model_name=settings.GEMINI_SKILL_MODEL,
                prompt_version=settings.GEMINI_SKILL_PROMPT_VERSION,
                batch_size=self.CHUNK,
                total_items=len(ids),
            )
            # Hashed by the database, which already holds the text. Fetching
            # every description only to hash it moved about 35 MB per run.
            hashes = (JobListing.objects.filter(id__in=ids)
                      .annotate(description_hash=Func(
                          "description", output_field=CharField(),
                          template="encode(sha256(convert_to("
                                   "%(expressions)s, 'UTF8')), 'hex')"))
                      .values_list("id", "description_hash"))
            SkillExtractionItem.objects.bulk_create([
                SkillExtractionItem(run=run, job_id=job_id,
                                    description_hash=description_hash)
                for job_id, description_hash in hashes
            ], ignore_conflicts=True)
        self.stdout.write(f"Run {run.pk}: {len(ids)} advert(s) to read.")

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

        touched, kept, preserved, added = stats
        self.stdout.write(self.style.SUCCESS(
            "%d advert(s) changed: %d existing skill link(s) preserved, "
            "%d added (additive-only)%s"
            % (touched, kept, sum(added.values()),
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
        """Add newly extracted skill links in chunks.

        One transaction per chunk rather than one for the whole command: a run
        over several thousand adverts takes minutes, and a connection dropped
        in the ninth minute used to discard the eight that worked.
        """
        preserved = collections.Counter()
        added = collections.Counter()
        touched = 0
        kept = 0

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
            for listing in JobListing.objects.filter(id__in=batch).only(
                    "id", "job_title", "description"):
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
                if run is not None:
                    SkillExtractionItem.objects.filter(
                        run=run, job=listing).update(
                            status=(SkillExtractionItem.Status.RETRYABLE
                                    if outcome.retryable else
                                    SkillExtractionItem.Status.SUCCEEDED),
                            completed_at=timezone.now())

            with transaction.atomic():
                # Verified new skills enter the taxonomy in the transaction
                # that links them. A candidate Stack Overflow could not check
                # is simply absent here; its advert is already RETRYABLE.
                for _listing, _text, outcome in prepared:
                    outcome.skills = materialize_admissible(
                        outcome.skills, taxonomy_service)
                skills_by_id = Skill.objects.in_bulk({
                    row.skill_id for _listing, _text, outcome in prepared
                    for row in outcome.skills})

                # The chunk's existing links in one query rather than one per
                # advert. Another few thousand round trips otherwise, for rows
                # that could be asked for together.
                existing_by_job = {}
                for relation in (JobSkill.objects.filter(job_id__in=batch)
                                 .select_related("skill")
                                 .only("job_id", "skill_id",
                                       "skill__skill_name")):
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
                            "importance_level": importance_for_requirement(
                                getattr(suggestion, "requirement_type", "")),
                        }
                        for suggestion in outcome.skills
                        if (skill := skills_by_id.get(
                            suggestion.skill_id)) is not None
                    }

                    existing = existing_by_job.get(listing.id, {})
                    kept += len(existing)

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
                        ) for skill_id, evidence in matched_by_id.items()
                         if skill_id in fresh],
                        ignore_conflicts=True)

                    if changed:
                        touched += 1

        return touched, kept, preserved, added
