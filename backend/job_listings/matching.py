"""Job matching score, shared by the student and the company view.

    Technical Job Match Percentage =
        (weighted matched skill score / weighted requested skill score) x 100

    Proficiency value: Beginner = 1, Intermediate = 2, Advanced = 3.
    An advert that does not state a level is evaluated by skill presence only.

      * student has the skill and level >= required level -> full score
      * student has the skill but level <  required level -> partial score,
        based on the student's level
      * student does not have the skill                   -> 0

The three clauses collapse to ``min(student value, required value)``, which is
how they are implemented -- capping at the required value is exactly "full
score when you meet it, your own value when you fall short".

Soft skills are reported separately and do not enter this technical score.
Required competencies carry full relationship weight, preferred ones half,
and responsibility-implied competencies one quarter.

This module is the single definition of that formula. It previously existed
only as an employer-side serializer method that counted skill names and
ignored proficiency entirely, plus a separate client-side reimplementation in
the student jobs page; the two could not agree, and neither matched the spec.
"""

from accounts.models import StudentSkill

# Built from the model's own choices so the scale cannot drift from the levels
# a StudentSkill or a JobSkill can actually hold.
PROFICIENCY_VALUE = {
    StudentSkill.SkillLevel.BEGINNER: 1,
    StudentSkill.SkillLevel.INTERMEDIATE: 2,
    StudentSkill.SkillLevel.ADVANCED: 3,
}

# Requirement relationships influence the recommendation without pretending
# that an optional or responsibility-implied competency is mandatory. These
# values are relative rather than percentages: required skills count fully,
# preferred skills half as much, and role-implied skills one quarter as much.
REQUIREMENT_STATUS_WEIGHT = {
    'REQUIRED': 1.0,
    'PREFERRED': 0.5,
    'ROLE_IMPLIED': 0.25,
}


def proficiency_value(level):
    """Numeric weight for a proficiency level; unknown values score lowest."""
    return PROFICIENCY_VALUE.get(level, 0)


def effective_required_level(level):
    """Return an explicitly stated level without inventing a default.

    Null is preserved in the database as evidence that the advert did not
    state a level, and is also preserved here so callers cannot accidentally
    present an assumption as an employer requirement.
    """
    return level


def requirement_weight(level):
    """Weight a stated level, or one presence point when it is unstated."""
    return proficiency_value(level) if level else 1


def requirement_status_weight(status):
    """Relative influence of a required, preferred, or implied competency."""
    return REQUIREMENT_STATUS_WEIGHT.get(status, 1.0)


def is_soft_skill(skill):
    """Whether a taxonomy row belongs outside the technical match score."""
    category = str(getattr(skill, 'skill_category', '') or '').strip().casefold()
    skill_type = str(getattr(skill, 'skill_type', '') or '').strip().casefold()
    return category == 'soft skill' or skill_type == 'soft skill'


def skill_score(required_level, student_level):
    """Score one required skill for a student.

    ``student_level`` is None when the student does not hold the skill.
    """
    if student_level is None:
        return 0
    if not required_level:
        return 1
    return min(
        proficiency_value(student_level),
        proficiency_value(required_level),
    )


def student_skill_levels(student):
    """{skill_id: level} for one student, in a single query."""
    if student is None:
        return {}
    return {
        row.skill_id: row.skill_level
        for row in student.student_skills.all()
    }


def snapshot_skill_levels(application):
    """{skill_id: level} as recorded when the application was submitted.

    Keyed on the "skills" key being *absent*, not on the list being empty. A
    student who submitted no skills submitted no skills: scoring them against
    their live profile would report a match built from information they chose
    not to send, and would drift every time they edited their profile.

    The fallback survives only for rows written before snapshots existed,
    which have no "skills" key at all and no better answer available.
    """
    snapshot = application.applicant_snapshot or {}

    if "skills" in snapshot:
        return {
            entry["skill_id"]: entry.get("skill_level")
            for entry in (snapshot.get("skills") or [])
            if entry.get("skill_id") is not None
        }

    return student_skill_levels(application.student)


def match_score(job, student_levels):
    """Percentage match between a listing and a student's skill levels.

    Returns None when the advert lists no skills. A listing with nothing to
    compare against has no meaningful score, and reporting 0 would read as
    "you match none of it" rather than "we do not know" -- the student-facing
    UI relies on that distinction to show nothing at all.

    ``job.job_skills`` should be prefetched by the caller; this function does
    not query when it has been.
    """
    required = [
        row for row in job.job_skills.all()
        if not is_soft_skill(row.skill)
    ]
    if not required:
        return None

    total_required = sum(
        requirement_weight(row.required_level)
        * requirement_status_weight(row.requirement_status)
        for row in required
    )

    total_matched = sum(
        skill_score(row.required_level, student_levels.get(row.skill_id))
        * requirement_status_weight(row.requirement_status)
        for row in required
    )
    return round(total_matched / total_required * 100)


class MatchScoreMixin:
    """Adds a per-request ``match_score`` to a job serializer.

    The student's levels are read once per serialization rather than once per
    listing, so scoring a page of jobs stays at one extra query.
    """

    def student_levels(self):
        if not hasattr(self, '_student_levels_cache'):
            self._student_levels_cache = student_skill_levels(
                self.request_student()
            )
        return self._student_levels_cache

    def request_student(self):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return None
        return getattr(user, 'student_profile', None)

    def get_match_score(self, obj):
        # Anonymous visitors and company accounts get null, not 0: there is no
        # student to compare the advert against.
        if self.request_student() is None:
            return None
        return match_score(obj, self.student_levels())
