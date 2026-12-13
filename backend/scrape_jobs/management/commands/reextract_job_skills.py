"""Re-run skill extraction over stored adverts.

Needed whenever the extractor's rules change: JobSkill rows are the cached
result of running it once at scrape time, so a correction to the rules leaves
every existing advert holding the old answer. The skill gap, the match score
and the demand percentages are all computed from those rows, so a stale one
is not cosmetic.

Synchronises rather than adds: a skill the new rules reject is removed, in the
same way save_scraped_job does it, because an extractor fix that could only
ever add skills would never undo a false positive.

    python manage.py reextract_job_skills [--dry-run] [--show N]

Works in committed chunks with the skill vocabulary built once for the run.
Both matter only at scale and only against a hosted database: rebuilding the
vocabulary per advert is two full-table queries each, and a single
transaction across several thousand adverts stays open long enough for the
server to close the connection under it -- discarding every advert already
done.
"""

import collections

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from job_listings.models import JobListing, JobSkill
from scrape_jobs.gemini_skill_extractor import importance_for_requirement
from scrape_jobs.skill_extractor import build_skill_terms
from scrape_jobs.skill_pipeline import extract_description_skills
from scrape_jobs.models import Skill
from scrape_jobs.skill_taxonomy import SkillTaxonomyService


class Command(BaseCommand):
    help = "Re-extract skills for stored job listings"

    #: Adverts per transaction. Small enough that a dropped connection costs
    #: seconds of work rather than the whole run, large enough that the commits
    #: are not themselves the cost.
    CHUNK = 200

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--show", type=int, default=15,
                            help="How many of the largest changes to print.")
        parser.add_argument(
            "--scraped-only", action="store_true", default=True,
            help="Leave company-posted listings alone (default).")

    def handle(self, *args, **options):
        listings = JobListing.objects.all()
        if options["scraped_only"]:
            listings = listings.filter(
                source_type=JobListing.SourceType.SCRAPED)

        # Once for the run, not once per advert. Re-reading the skill and alias
        # tables for each listing is two full-table queries apiece: unnoticeable
        # against a local socket, and eight thousand round trips across the
        # internet for a table of four thousand adverts -- which is how this
        # command came to hold one transaction open long enough for a hosted
        # database to close the connection under it.
        terms = build_skill_terms()

        # Ids first, then chunks. Iterating a queryset while committing would
        # mean committing under a server-side cursor, which closes it.
        ids = list(listings.values_list("id", flat=True))

        taxonomy_service = None
        if (settings.GEMINI_SKILL_EXTRACTION_ENABLED and
                settings.GEMINI_API_KEY):
            taxonomy_service = SkillTaxonomyService()

        if options["dry_run"]:
            with transaction.atomic():
                stats = self._reextract(ids, terms, taxonomy_service)
                transaction.set_rollback(True)
        else:
            stats = self._reextract(ids, terms, taxonomy_service)

        touched, removed, added, level_changes = stats
        self.stdout.write(self.style.SUCCESS(
            "%d advert(s) changed: %d skill link(s) removed, %d added, "
            "%d proficiency value(s) changed%s"
            % (touched, sum(removed.values()), sum(added.values()),
               level_changes,
               "  (dry run, rolled back)" if options["dry_run"] else "")))

        show = options["show"]
        if removed:
            self.stdout.write("\nRemoved most often:")
            for name, count in removed.most_common(show):
                self.stdout.write("    -%-4d %s" % (count, name))
        if added:
            self.stdout.write("\nAdded most often:")
            for name, count in added.most_common(show):
                self.stdout.write("    +%-4d %s" % (count, name))

    def _reextract(self, ids, terms, taxonomy_service=None):
        """Re-extract skills and explicit proficiency cues in chunks.

        One transaction per chunk rather than one for the whole command: a run
        over several thousand adverts takes minutes, and a connection dropped
        in the ninth minute used to discard the eight that worked.
        """
        removed = collections.Counter()
        added = collections.Counter()
        touched = 0
        level_changes = 0

        for start in range(0, len(ids), self.CHUNK):
            batch = ids[start:start + self.CHUNK]

            # Gemini and Stack Overflow are network calls, so complete them
            # before opening the chunk's write transaction. A slow upstream
            # must not hold locks on two hundred adverts. The configured
            # legacy fallback reuses the already-built term index.
            prepared = []
            skill_ids = set()
            for listing in JobListing.objects.filter(id__in=batch):
                skill_text = (
                    f"{listing.job_title} {listing.description or ''}")
                outcome = extract_description_skills(
                    skill_text, legacy_terms=terms,
                    taxonomy_service=taxonomy_service)
                prepared.append((listing, skill_text, outcome))
                skill_ids.update(row.skill_id for row in outcome.skills)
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
                    changed = bool(stale or fresh)
                    for skill_id in stale:
                        removed[existing[skill_id].skill.skill_name] += 1
                    for skill_id in fresh:
                        added[matched_by_id[skill_id]["skill"].skill_name] += 1

                    JobSkill.objects.filter(
                        job=listing, skill_id__in=stale).delete()
                    JobSkill.objects.bulk_create(
                        [JobSkill(
                            job=listing,
                            skill=evidence["skill"],
                            importance_level=evidence["importance_level"],
                            matched_text=evidence["matched_text"][:120],
                            match_method=evidence["match_method"],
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

        return touched, removed, added, level_changes