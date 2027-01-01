"""Job matching score, shared by the student and the company view.

    Technical Job Match Percentage =
        (weight of requested skills the student holds
         / weight of all requested skills) x 100

A skill is either held or not. Proficiency is deliberately not part of the
score: very few adverts state a level, and an exam grade does not measure how
well a student can use a skill.

Soft skills are reported separately and do not enter this technical score.
Required competencies carry full relationship weight, preferred ones half,
and responsibility-implied competencies one quarter.

This module is the single definition of that formula, for both the student
and the employer view.
"""

# Requirement relationships influence the recommendation without pretending
# that an optional or responsibility-implied competency is mandatory. These
# values are relative rather than percentages: required skills count fully,
# preferred skills half as much, and role-implied skills one quarter as much.
REQUIREMENT_STATUS_WEIGHT = {
    'REQUIRED': 1.0,
    'PREFERRED': 0.5,
    'ROLE_IMPLIED': 0.25,
}


# What an employer asks an applicant to bring, which is what a skill gap is
# measured against. A role-implied skill appears only in the duties: it still
# counts a little towards a match, but it is not a qualification the student
# can be said to lack.
QUALIFICATION_STATUSES = ('REQUIRED', 'PREFERRED')


def requirement_status_weight(status):
    """Relative influence of a required, preferred, or implied competency."""
    return REQUIREMENT_STATUS_WEIGHT.get(status, 1.0)


def is_soft_skill(skill):
    """Whether a taxonomy row belongs outside the technical match score."""
    category = str(getattr(skill, 'skill_category', '') or '').strip().casefold()
    skill_type = str(getattr(skill, 'skill_type', '') or '').strip().casefold()
    return category == 'soft skill' or skill_type == 'soft skill'


def student_skill_ids(student):
    """Ids of the skills one student holds, in a single query."""
    if student is None:
        return set()
    return {row.skill_id for row in student.student_skills.all()}


def snapshot_skill_ids(application):
    """Skill ids held when the application was submitted.

    Keyed on the "skills" key being *absent*, not on the list being empty. A
    student who submitted no skills submitted no skills: scoring them against
    their live profile would report a match built from information they chose
    not to send, and would drift every time they edited their profile.

    A CV can claim a skill the profile did not hold; ``held`` is false for
    those and they earn nothing. Snapshots written before ``held`` existed
    said the same thing with a null ``skill_level``.

    The live-profile fallback survives only for rows written before snapshots
    existed, which have no "skills" key at all and no better answer available.
    """
    snapshot = application.applicant_snapshot or {}

    if "skills" in snapshot:
        return {
            entry["skill_id"]
            for entry in (snapshot.get("skills") or [])
            if entry.get("skill_id") is not None
            and entry.get("held", entry.get("skill_level") is not None)
        }

    return student_skill_ids(application.student)


#: Fewest technical skills an advert must list before a student is shown a
#: percentage. An advert naming only Microsoft Office told every student who
#: had it that they were a 100% match for an HR post.
MIN_SKILLS_FOR_PERCENTAGE = 3


def technical_requirements(job):
    """The advert's skill links that count towards the technical score."""
    return [row for row in job.job_skills.all()
            if not is_soft_skill(row.skill)]


def match_score(job, held_skill_ids):
    """Percentage match between a listing and the skills a student holds.

    Returns None when the advert lists no technical skills. A listing with
    nothing to compare against has no meaningful score, and reporting 0 would
    read as "you match none of it" rather than "we do not know" -- the
    student-facing UI relies on that distinction to show nothing at all.

    ``job.job_skills`` should be prefetched by the caller; this function does
    not query when it has been.
    """
    requested = technical_requirements(job)
    if not requested:
        return None

    total = sum(
        requirement_status_weight(row.requirement_status) for row in requested)
    matched = sum(
        requirement_status_weight(row.requirement_status)
        for row in requested if row.skill_id in held_skill_ids)
    return round(matched / total * 100)


class MatchScoreMixin:
    """Adds a per-request ``match_score`` and ``skill_match`` to a job serializer.

    ``match_score`` is null when the advert lists too few technical skills for
    a percentage to mean anything; ``skill_match`` still says how many of them
    the student has. An employer reading an application is not affected: they
    chose the skills, and that view calls match_score() directly.

    The student's skills are read once per serialization rather than once per
    listing, so scoring a page of jobs stays at one extra query.
    """

    def held_skill_ids(self):
        if not hasattr(self, '_held_skill_ids_cache'):
            self._held_skill_ids_cache = student_skill_ids(
                self.request_student()
            )
        return self._held_skill_ids_cache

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
        if len(technical_requirements(obj)) < MIN_SKILLS_FOR_PERCENTAGE:
            return None
        return match_score(obj, self.held_skill_ids())

    def get_skill_match(self, obj):
        if self.request_student() is None:
            return None
        requested = technical_requirements(obj)
        if not requested:
            return None
        held = self.held_skill_ids()
        return {
            'held': sum(row.skill_id in held for row in requested),
            'listed': len(requested),
        }
