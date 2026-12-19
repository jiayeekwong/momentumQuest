"""Turn a pasted course synopsis into the names of the skills it teaches.

Gemini proposes the skills; the catalogue decides what they are called. A
name that is already a catalogue skill or an active alias of one comes back
as that skill's own name, so the curriculum gap compares a course with the
market by the same skill rows the adverts point at. Any other name is
returned as Gemini spelled it, and the course serializer then holds it for
review exactly as it would a name an administrator typed.

Nobody reviews these skills before they are saved (the design agreed for the
curriculum gap), so the only filters are the ones in the extractor: the
synopsis has to actually contain what the model quotes.
"""

from scrape_jobs.gemini_skill_extractor import (  # noqa: F401 (re-exported)
    GeminiExtractionError,
    SynopsisSkillExtractor,
    description_to_plain_text,
)
from scrape_jobs.skill_taxonomy import SkillResolver


def extract_synopsis_skill_names(synopsis, extractor=None):
    """Skill names for a synopsis, catalogue spelling first, in model order.

    Raises GeminiExtractionError when Gemini cannot be reached or returns
    something unusable; the caller decides what the administrator sees.
    """
    mentions = (extractor or SynopsisSkillExtractor()).extract(synopsis)
    if not mentions:
        return []

    resolver = SkillResolver()
    context = description_to_plain_text(synopsis)
    names = []
    seen = set()
    for mention in mentions:
        resolved = (resolver.resolve(mention.canonical_name, context=context)
                    or resolver.resolve(mention.surface_form, context=context))
        name = resolved.skill.skill_name if resolved else mention.canonical_name
        if name.casefold() not in seen:
            seen.add(name.casefold())
            names.append(name)
    return names
