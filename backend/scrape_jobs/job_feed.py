"""The scraped job feed, one page at a time.

The feed used to be sent whole: about 2,200 open adverts with every column and
every skill link, roughly 12 MB out of the database for each visit and each
search. The page then ranked, filtered and counted them in the browser.

Showing a page at a time means those three steps have to happen here, over all
the adverts and not just the ones on the page, or the best match could sit on
page forty and the location menu would list only the places seen so far.
"""

import re
from collections import OrderedDict

from django.db.models import (
    Case, Count, F, FloatField, Func, OuterRef, Prefetch, Q, Subquery, Sum,
    Value, When,
)
from django.db.models.functions import Coalesce, NullIf, TruncDate
from rest_framework.pagination import PageNumberPagination

from job_listings.matching import (
    MIN_SKILLS_FOR_PERCENTAGE, REQUIREMENT_STATUS_WEIGHT,
)
from job_listings.models import JobSkill

from .models import Skill

#: Columns a card never shows. The description alone is nine tenths of a row;
#: the detail endpoint sends it for the one advert that is open.
UNLISTED_COLUMNS = (
    "description", "classification_evidence", "matched_alias",
    "normalized_job_title",
)

_TRAILING_BRACKET = re.compile(r"\s*\([^)]*\)\s*$")

IS_SOFT_SKILL = (Q(skill__skill_category__iexact="soft skill")
                 | Q(skill__skill_type__iexact="soft skill"))


class JobFeedPagination(PageNumberPagination):
    """Pages when ``?page=`` is given, and a plain list when it is not.

    Callers written before paging read a bare array, so they keep getting one.
    """

    page_size = 30
    page_size_query_param = "page_size"
    max_page_size = 100

    def paginate_queryset(self, queryset, request, view=None):
        if self.page_query_param not in request.query_params:
            return None
        return super().paginate_queryset(queryset, request, view=view)


def job_skills_for_cards():
    """The skill links a card needs, without the evidence behind each one."""
    return Prefetch(
        "job_skills",
        queryset=JobSkill.objects
        .only("id", "job_id", "skill_id", "requirement_status")
        .prefetch_related(Prefetch("skill", queryset=Skill.objects.only(
            "id", "skill_name", "skill_category", "skill_type"))),
    )


def order_by_match(listings, held_skill_ids):
    """Best match first, then short adverts the student fits, then the rest.

    The same arithmetic as job_listings.matching.match_score, which still
    produces the number on the card. This only decides the order, so that page
    one holds the best matches of the whole feed.

    An advert listing too few skills for a percentage is unscored here too, so
    it cannot come first. It still goes above a 0% match when the student has
    one of its skills.

    Equal scores are settled by how many listed skills the student has, 8 of 8
    being better evidence than 3 of 3, and then by the date on the card. The
    jobs page sorts the cards it has loaded by the same rule.
    """
    weight = Case(
        *[When(requirement_status=status, then=Value(value))
          for status, value in REQUIREMENT_STATUS_WEIGHT.items()],
        default=Value(1.0), output_field=FloatField())
    held = Case(
        When(skill_id__in=held_skill_ids or {0}, then=weight),
        default=Value(0.0), output_field=FloatField())
    score = (
        JobSkill.objects
        .filter(job=OuterRef("pk")).exclude(IS_SOFT_SKILL)
        .order_by().values("job")
        # round(double precision) rounds halves to even, as Python does.
        .annotate(score=Func(Sum(held) / Sum(weight) * Value(100.0),
                             function="ROUND", output_field=FloatField()),
                  listed=Count("id"))
        .filter(listed__gte=MIN_SKILLS_FOR_PERCENTAGE)
        .values("score")
    )
    skills_held = (
        JobSkill.objects
        .filter(job=OuterRef("pk"), skill_id__in=held_skill_ids or {0})
        .exclude(IS_SOFT_SKILL)
        .order_by().values("job")
        .annotate(held=Count("id")).values("held")
    )
    return (listings
            .annotate(
                match_rank=NullIf(Subquery(score, output_field=FloatField()),
                                  Value(0.0)),
                skills_held=Coalesce(Subquery(skills_held), 0),
                card_date=Coalesce("posted_date", TruncDate("posted_time")))
            .order_by(F("match_rank").desc(nulls_last=True), "-skills_held",
                      "-card_date", "-posted_time", "-id"))


def region_of(location):
    """The state an advert sits in: "Bangsar, Kuala Lumpur (Hybrid)" is
    "Kuala Lumpur". Kept in step with regionOf on the jobs page."""
    place = _TRAILING_BRACKET.sub("", location or "Malaysia").strip()
    return place.rsplit(",", 1)[-1].strip()


def count_locations(listings):
    """``[(location, adverts)]`` for the whole result set."""
    return list(listings.order_by().values_list("location")
                .annotate(adverts=Count("id", distinct=True)))


def region_menu(location_counts):
    """Regions present in the results, busiest first."""
    regions = OrderedDict()
    for location, adverts in sorted(location_counts):
        label = region_of(location)
        if not label:
            continue
        row = regions.setdefault(label.casefold(),
                                 {"label": label, "count": 0})
        row["count"] += adverts
    return sorted(regions.values(),
                  key=lambda row: (-row["count"], row["label"]))


def in_region(listings, location_counts, region):
    wanted = region.strip().casefold()
    return listings.filter(location__in=[
        location for location, _ in location_counts
        if region_of(location).casefold() == wanted])
