"""Use one complete canonical skill for LLM terminology.

The former ``LLM`` catalogue row is retained for history, but retired from
selection.  Existing advert links are never removed: equivalent links to
``Large Language Models`` are added where they do not already exist.
"""

from django.db import migrations


CANONICAL = "Large Language Models"
LEGACY = "LLM"
ALIASES = ("LLM", "Large Language Model")


def canonicalise_llm(apps, schema_editor):
    Skill = apps.get_model("scrape_jobs", "Skill")
    SkillAlias = apps.get_model("scrape_jobs", "SkillAlias")
    JobSkill = apps.get_model("job_listings", "JobSkill")

    canonical = Skill.objects.filter(skill_name__iexact=CANONICAL).first()
    legacy = Skill.objects.filter(skill_name__iexact=LEGACY).first()
    if canonical is None:
        # A fresh installation may have only the legacy seed row.  Rename it
        # in place so no skill record is discarded and its stable id survives.
        if legacy is None:
            return
        Skill.objects.filter(pk=legacy.pk).update(
            skill_name=CANONICAL,
            catalogue_status="ACTIVE_INTERNAL",
            is_active=True,
        )
        canonical = Skill.objects.get(pk=legacy.pk)
        legacy = None

    # Add canonical links for every historical LLM link.  The original row is
    # deliberately kept, satisfying the additive-only data policy.
    if legacy is not None and legacy.pk != canonical.pk:
        for link in JobSkill.objects.filter(skill_id=legacy.pk).iterator():
            values = {
                field.name: getattr(link, field.name)
                for field in link._meta.fields
                if field.name not in {"id", "job", "skill"}
            }
            JobSkill.objects.get_or_create(
                job_id=link.job_id, skill_id=canonical.pk, defaults=values
            )
        Skill.objects.filter(pk=legacy.pk).update(
            is_active=False, catalogue_status="DEPRECATED"
        )

    # Resolve both the abbreviation and singular wording to the complete
    # canonical name.  Existing alias rows are updated, never duplicated.
    for alias_name in ALIASES:
        alias = SkillAlias.objects.filter(alias_name__iexact=alias_name).first()
        if alias is None:
            SkillAlias.objects.create(
                alias_name=alias_name,
                skill_id=canonical.pk,
                source="INTERNAL",
                requires_context=False,
                is_active=True,
            )
        else:
            SkillAlias.objects.filter(pk=alias.pk).update(
                skill_id=canonical.pk,
                source="INTERNAL",
                requires_context=False,
                is_active=True,
            )

    # The canonical spelling is not an alias; resolver checks canonical names
    # first, but disabling this row keeps the catalogue unambiguous.
    SkillAlias.objects.filter(alias_name__iexact=CANONICAL).update(is_active=False)


class Migration(migrations.Migration):
    dependencies = [
        ("scrape_jobs", "0033_merge_wifi_wlan_into_wireless_networking"),
        ("job_listings", "0030_one_application_per_cv_parse"),
    ]

    operations = [
        migrations.RunPython(canonicalise_llm, migrations.RunPython.noop),
    ]
