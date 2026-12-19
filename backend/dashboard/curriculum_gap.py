"""Curriculum-vs-industry skill gap: what the market asks for that no course teaches.

Two sides, joined by catalogue skill:

  market      -- scraped adverts from the last N days (posted_date, or the
                 day the row was stored when the portal gave none -- the same
                 rule as the market demand chart). A skill's demand is the
                 weighted share of those adverts that ask for it: required
                 counts 1, preferred 0.5, role-implied 0.25
                 (job_listings.matching.REQUIREMENT_STATUS_WEIGHT).
  curriculum  -- every skill linked to a Course in Manage Courses, through
                 CourseSkill, or Course.skill for a course saved before
                 CourseSkill existed. SubjectSkillMapping, the seeded
                 transcript baseline, is deliberately not read: this view
                 reports on the curriculum the administrator maintains.

Soft skills are left out on both sides, as they are from the match score:
"Communication" alone is in over a third of adverts, and no course teaches it
by name. Inactive skills -- including names held for review because the
catalogue did not know them -- are left out too, and are listed separately so
the administrator can see why a course skill is not counted.
"""

from datetime import timedelta
from types import SimpleNamespace

from django.conf import settings
from django.db.models import (
    Case, Count, DateField, FloatField, Sum, Value, When,
)
from django.db.models.functions import Cast, Coalesce
from django.utils import timezone

from job_listings.matching import REQUIREMENT_STATUS_WEIGHT, is_soft_skill
from job_listings.models import JobListing, JobSkill
from resources.models import Course


def _course_label(course):
    return f"{course.course_code} {course.title}" if course.course_code else course.title


def _taught_skills():
    """({skill_id: Skill}, {skill_id: [course label]}, [pending skill names])."""
    skills = {}
    courses_by_skill = {}
    pending = set()
    for course in (Course.objects.select_related("skill")
                   .prefetch_related("skill_links__skill")):
        linked = [link.skill for link in course.skill_links.all()]
        if not linked and course.skill_id:
            linked = [course.skill]
        for skill in linked:
            if not skill.is_active:
                pending.add(skill.skill_name)
                continue
            if is_soft_skill(skill):
                continue
            skills[skill.id] = skill
            label = _course_label(course)
            labels = courses_by_skill.setdefault(skill.id, [])
            if label not in labels:
                labels.append(label)
    return skills, courses_by_skill, sorted(pending, key=str.casefold)


def _weight_expression():
    whens = [When(requirement_status=status, then=Value(weight))
             for status, weight in REQUIREMENT_STATUS_WEIGHT.items()]
    return Case(*whens, default=Value(1.0), output_field=FloatField())


def build_curriculum_gap(today=None):
    window_days = settings.CURRICULUM_GAP_WINDOW_DAYS
    high = settings.CURRICULUM_GAP_HIGH_DEMAND_PCT
    low = settings.CURRICULUM_GAP_LOW_DEMAND_PCT
    today = today or timezone.localdate()
    window_start = today - timedelta(days=window_days)

    adverts = (JobListing.objects
               .filter(source_type=JobListing.SourceType.SCRAPED)
               .annotate(market_date=Coalesce(
                   "posted_date",
                   Cast("posted_time", output_field=DateField())))
               .filter(market_date__gte=window_start, market_date__lte=today))
    advert_count = adverts.count()

    demand = {}
    if advert_count:
        rows = (JobSkill.objects
                .filter(job__in=adverts.values("pk"), skill__is_active=True)
                .values("skill_id", "skill__skill_name",
                        "skill__skill_category", "skill__skill_type")
                .annotate(weighted=Sum(_weight_expression()),
                          adverts=Count("job_id", distinct=True)))
        for row in rows:
            if is_soft_skill(SimpleNamespace(
                    skill_category=row["skill__skill_category"],
                    skill_type=row["skill__skill_type"])):
                continue
            demand[row["skill_id"]] = {
                "skill": row["skill__skill_name"],
                "category": row["skill__skill_category"] or "",
                "demand_percentage": round(
                    row["weighted"] / advert_count * 100, 1),
                "advert_count": row["adverts"],
            }

    taught, courses_by_skill, pending = _taught_skills()

    def entry(skill_id, fallback_skill=None):
        row = demand.get(skill_id)
        if row is None:
            row = {"skill": fallback_skill.skill_name,
                   "category": fallback_skill.skill_category or "",
                   "demand_percentage": 0.0, "advert_count": 0}
        return {**row, "courses": courses_by_skill.get(skill_id, [])}

    by_demand = lambda item: (-item["demand_percentage"], item["skill"].casefold())

    high_demand_ids = [sid for sid, row in demand.items()
                       if row["demand_percentage"] >= high]
    gaps = sorted((entry(sid) for sid in high_demand_ids if sid not in taught),
                  key=by_demand)
    covered = sorted((entry(sid) for sid in high_demand_ids if sid in taught),
                     key=by_demand)
    low_demand_taught = sorted(
        (entry(sid, skill) for sid, skill in taught.items()
         if demand.get(sid, {}).get("demand_percentage", 0.0) < low),
        key=lambda item: (item["demand_percentage"], item["skill"].casefold()))

    high_count = len(high_demand_ids)
    return {
        "window_days": window_days,
        "window_start": window_start.isoformat(),
        "window_end": today.isoformat(),
        "advert_count": advert_count,
        "high_demand_threshold": high,
        "low_demand_threshold": low,
        "summary": {
            "courses": Course.objects.count(),
            "courses_with_synopsis": Course.objects.exclude(synopsis="").count(),
            "taught_skills": len(taught),
            "high_demand_skills": high_count,
            "covered": len(covered),
            "gaps": len(gaps),
            "coverage_percentage": (
                round(len(covered) / high_count * 100, 1) if high_count else None),
        },
        "gaps": gaps,
        "covered": covered,
        "low_demand_taught": low_demand_taught,
        "pending_review_skills": pending,
    }
