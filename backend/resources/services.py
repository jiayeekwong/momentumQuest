import logging

from django.db import transaction
from django.utils import timezone

from scrape_jobs.models import Skill
from .models import LearningResource, ResourceScrapeLog

logger = logging.getLogger(__name__)

#: Rows per statement when a mapping is written.
MAPPING_BATCH = 1000


def _batches(items, size=MAPPING_BATCH):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def save_learning_resource(resource_data):
    """Save one learning resource linked to a Skill. Returns (instance, created)."""
    skill_name = resource_data.get("skill_name", "").strip()
    url        = resource_data.get("url", "").strip()
    title      = resource_data.get("title", "").strip()

    title = title[:255]

    if not skill_name or not url or not title:
        return None, False

    try:
        skill = Skill.objects.get(skill_name__iexact=skill_name)
    except Skill.DoesNotExist:
        logger.warning("Skill not found in DB, skipping resource: %s", skill_name)
        return None, False

    instance, created = LearningResource.objects.update_or_create(
        skill=skill,
        url=url,
        defaults={
            "title":     title,
            "platform":  resource_data.get("platform", ""),
            "type":      resource_data.get("type", "Course"),
            "is_active": True,
        },
    )
    return instance, created


def save_learning_resources(resources):
    """Bulk-save resource dicts. Returns (created_count, updated_count)."""
    created_count = 0
    updated_count = 0
    for data in resources:
        instance, created = save_learning_resource(data)
        if created:
            created_count += 1
        elif instance is not None:
            updated_count += 1
    return created_count, updated_count


def deactivate_url_skill_conflicts(platform_name, url_skill_map):
    """
    For each URL in the latest scrape, deactivate any existing record for that
    URL that was previously matched to a *different* skill (e.g. a false 'R'
    match from old substring logic). Only operates on is_active=True records.
    Returns count of deactivated records.
    """
    deactivated = 0
    for url, skill_name in url_skill_map.items():
        try:
            skill = Skill.objects.get(skill_name__iexact=skill_name)
        except Skill.DoesNotExist:
            continue
        n = (
            LearningResource.objects
            .filter(platform=platform_name, url=url, is_active=True)
            .exclude(skill=skill)
            .update(is_active=False)
        )
        deactivated += n
    if deactivated:
        logger.info("%s: deactivated %d wrong-skill duplicates.", platform_name, deactivated)
    return deactivated


def deactivate_stale_resources(platform_name, active_urls):
    """
    Mark resources from a platform as inactive if their URL was not in the
    latest scrape. Only call for platforms that scraped successfully.
    Returns count of deactivated records.
    """
    deactivated = (
        LearningResource.objects
        .filter(platform=platform_name, is_active=True)
        .exclude(url__in=active_urls)
        .update(is_active=False)
    )
    if deactivated:
        logger.info("%s: deactivated %d stale resource(s).", platform_name, deactivated)
    return deactivated


def save_course_catalogue(courses):
    """Upsert scraped catalogue rows. Returns (created, updated).

    Nothing here looks at skills. A course is stored because it exists in the
    category, which is the whole point of separating the two passes.
    """
    from resources.models import CourseCatalogue

    created = updated = 0
    for data in courses:
        url = (data.get("url") or "").strip()
        if not url:
            continue
        # Two vocabularies reach this function. The Coursera scraper predates
        # the provider adapters and speaks platform/card_text; adapters speak
        # provider/description, which is the shape providers.normalize
        # enforces. Accepting both here keeps one persistence path rather than
        # two, and one path is what makes every provider's rows identical
        # downstream.
        platform = data.get("platform") or data.get("provider") or "Coursera"
        card_text = data.get("card_text")
        if card_text is None:
            card_text = data.get("description") or ""
        row = CourseCatalogue.objects.filter(url=url).first()
        # Retrieval provenance accumulates rather than being overwritten: a
        # course found again by a different search has been found by both, and
        # replacing the list would erase the evidence a precision audit reads.
        via = list(data.get("discovered_via") or [])
        if row is not None:
            via = list(dict.fromkeys(list(row.discovered_via or []) + via))
        row, was_created = CourseCatalogue.objects.update_or_create(
            url=url,
            defaults={
                "title":          (data.get("title") or "")[:255],
                "platform":       platform,
                "type":           data.get("type") or "Course",
                "categories":     data.get("categories") or [],
                "discovered_via": via,
                "card_text":      card_text,
                "is_free":        data.get("is_free"),
                "is_active":      bool(data.get("is_active", True)),
            },
        )
        if was_created:
            created += 1
        else:
            updated += 1
    return created, updated


def map_catalogue_to_skills(platform_name="Coursera", categories=None):
    """Turn catalogue rows into LearningResource rows, one per (skill, course).

    The second of the two passes. It reads only the database, so it can be re-run
    whenever the Skill table grows or the matching improves, without going back
    to the network -- which is the reason the catalogue exists.

    Matching is over the card's text as well as the title. The old scraper
    matched titles alone, so "Google Data Analytics Professional Certificate"
    was discarded despite its card naming SQL, R and Tableau.

    A course matching several skills produces several rows; that is what
    (skill, url) uniqueness is for. A course matching none produces none and
    stays in the catalogue.

    Returns (created, updated, unmapped_course_count).
    """
    from resources.models import CourseCatalogue, RejectedResourceMapping
    # The advert extractor, not a second matcher. resources.scraper carried its
    # own copy of the boundary logic, and the copy still had the bug the
    # extractor was fixed for: "C#" and "C++" matched nothing, because  after
    # '#' demands a word character; while ".NET" matched *inside* "ASP.NET
    # Core" via its alias, refiling a web-framework course under the platform.
    # A course and an advert are both prose about skills, so they get the same
    # reader -- which also means alias handling, contextual-alias gating and
    # the C#/C++/.NET fixes apply here for free.
    from scrape_jobs.skill_extractor import (build_skill_terms,
                                             extract_skills_from_text)

    # Everything is read once, here, and compared in memory. Left to itself the
    # extractor re-reads the whole skill and alias tables for every text it is
    # given: an estimated half a megabyte per course, which over the whole
    # catalogue is gigabytes of transfer from a hosted database.
    terms = build_skill_terms()
    rows = CourseCatalogue.objects.filter(platform=platform_name, is_active=True)
    courses = list(rows.only("url", "title", "platform", "type", "card_text"))
    # Reviewed refusals, read once. A person looked at one of these pairings
    # and said no; mapping is re-run offline whenever the extractor changes,
    # and without this every one of those decisions would be silently undone.
    rejected = set(RejectedResourceMapping.objects
                   .values_list("skill_id", "url"))
    # Found by the course's URL rather than by platform: (skill, url) is what
    # is unique, so a row another platform label owns must be updated, not
    # collided with.
    existing = {
        (row.skill_id, row.url): row
        for row in (LearningResource.objects
                    .filter(url__in=rows.order_by().values("url"))
                    .order_by())
    }

    to_create, to_change, unchanged_ids, stale_ids = [], [], [], []
    unmapped = refusals = 0
    matched_by_url = {}
    now = timezone.now()
    for course in courses:
        # Title and card text only -- never the phrase that found the course.
        # A search for "Root Cause Analysis" surfacing a Six Sigma course is
        # evidence about the search, not about the course, and filing it under
        # RCA on that basis is the mistake this whole pass exists to avoid.
        haystack = f"{course.title} {course.card_text}"
        matched_ids = {skill.id
                       for skill in extract_skills_from_text(haystack, terms)}
        # A refusal removes the pairing entirely, so the stale-row sweep below
        # also deletes any row an earlier pass created for it.
        refused = {skill_id for skill_id in matched_ids
                   if (skill_id, course.url) in rejected}
        refusals += len(refused)
        matched_ids -= refused
        matched_by_url[course.url] = (course.platform, matched_ids)

        wanted = {"title": course.title, "platform": course.platform,
                  "type": course.type, "is_active": True}
        for skill_id in sorted(matched_ids):
            row = existing.get((skill_id, course.url))
            if row is None:
                to_create.append(LearningResource(
                    skill_id=skill_id, url=course.url, **wanted))
            elif all(getattr(row, name) == value
                     for name, value in wanted.items()):
                unchanged_ids.append(row.id)
            else:
                for name, value in wanted.items():
                    setattr(row, name, value)
                row.scraped_at = now
                to_change.append(row)
        if not matched_ids:
            unmapped += 1

    # Synchronise, do not merely add. An extractor fix that could only ever
    # create rows would never undo a false positive: the 19 "Pivot Tables And
    # Charts" mappings would outlive the guard that stopped producing them.
    # Scoped to each course's own rows, so a resource from a platform that does
    # not go through the catalogue is untouched.
    for (skill_id, url), row in existing.items():
        platform, matched_ids = matched_by_url.get(url, (None, ()))
        if row.platform == platform and skill_id not in matched_ids:
            stale_ids.append(row.id)

    # All or nothing: a connection lost half way leaves the previous mapping.
    with transaction.atomic():
        for batch in _batches(stale_ids):
            LearningResource.objects.filter(id__in=batch).delete()
        LearningResource.objects.bulk_create(to_create, batch_size=MAPPING_BATCH)
        LearningResource.objects.bulk_update(
            to_change, ["title", "platform", "type", "is_active", "scraped_at"],
            batch_size=MAPPING_BATCH)
        # Still confirmed by this pass, and the admin list says when.
        for batch in _batches(unchanged_ids):
            LearningResource.objects.filter(id__in=batch).update(scraped_at=now)

    created = len(to_create)
    updated = len(to_change) + len(unchanged_ids)
    removed = len(stale_ids)

    logger.info(
        "%s: mapped %d new and %d existing resource(s), removed %d that no "
        "longer match, honoured %d reviewed rejection(s); %d course(s) matched "
        "no known skill and stay in the catalogue.",
        platform_name, created, updated, removed, refusals, unmapped,
    )
    return created, updated, unmapped


def create_resource_scrape_log(platforms):
    return ResourceScrapeLog.objects.create(platforms_scraped=platforms)


def finish_resource_scrape_log(log, status, resources_created, resources_updated,
                                resources_deactivated, error_message=""):
    log.finished_at             = timezone.now()
    log.status                  = status
    log.resources_scraped       = resources_created + resources_updated
    log.resources_created       = resources_created
    log.resources_updated       = resources_updated
    log.resources_deactivated   = resources_deactivated
    log.error_message           = error_message
    log.save()
