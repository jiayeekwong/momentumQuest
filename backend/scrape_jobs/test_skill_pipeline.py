from unittest.mock import Mock, patch

from django.test import TestCase, override_settings

from .catalogue import skill_rows
from .gemini_skill_extractor import GeminiSkillExtractor, TechnicalSkillMention
from .models import (
    Skill, SkillAlias, SkillSource, SkillVerificationEvent,
)
from .skill_pipeline import extract_description_skills
from .skill_taxonomy import (
    SkillResolver, SkillTaxonomyService, SkillVerificationRejected,
)
from .stackoverflow_verifier import StackOverflowVerification


class AutomaticSkillTaxonomyTests(TestCase):
    def accepted(self, tag="langgraph", synonym_from=""):
        return StackOverflowVerification(
            accepted=True,
            reason="Exact Stack Overflow tag and wiki verified.",
            tag=tag,
            question_count=125,
            wiki_excerpt="A technical framework used to build stateful agent workflows.",
            synonym_from=synonym_from,
        )

    def service(self, result):
        verifier = Mock()
        verifier.verify.return_value = result
        return SkillTaxonomyService(
            resolver=SkillResolver(), verifier=verifier), verifier

    def test_local_canonical_and_alias_resolve_without_external_call(self):
        python = Skill.objects.create(skill_name="Python")
        SkillAlias.objects.create(skill=python, alias_name="Py")
        service, verifier = self.service(self.accepted())

        canonical = service.resolve_or_verify("python")
        alias = service.resolve_or_verify("py")

        self.assertEqual(canonical.skill, python)
        self.assertEqual(canonical.match_method, "DIRECT_CANONICAL")
        self.assertEqual(alias.skill, python)
        self.assertEqual(alias.match_method, "ALIAS")
        verifier.verify.assert_not_called()

    def test_verified_unknown_is_published_immediately_with_provenance(self):
        service, _ = self.service(self.accepted())

        resolved = service.resolve_or_verify(
            "LangGraph", surface="LangGraph", evidence="Experience with LangGraph",
            description="Experience with LangGraph is required.",
            skill_type="Framework", category="Artificial Intelligence",
            tag_hint="langgraph", model_name="gemini-test",
            prompt_version="skills-test")

        skill = resolved.skill
        self.assertTrue(resolved.created)
        self.assertTrue(skill.is_active)
        self.assertEqual(skill.catalogue_status,
                         Skill.CatalogueStatus.MARKET_EXTENSION)
        self.assertEqual(skill.managed_by, Skill.ManagedBy.AUTO_VERIFIER)
        self.assertTrue(SkillSource.objects.filter(
            skill=skill, source=SkillSource.Source.STACKOVERFLOW,
            external_label="langgraph").exists())
        event = SkillVerificationEvent.objects.get()
        self.assertEqual(event.decision,
                         SkillVerificationEvent.Decision.VERIFIED_CREATED)
        self.assertEqual(len(event.description_hash), 64)

    def test_unverified_unknown_creates_only_an_audit_event(self):
        rejected = StackOverflowVerification(
            accepted=False,
            reason="No exact Stack Overflow tag or official synonym exists.")
        service, _ = self.service(rejected)

        with self.assertRaises(SkillVerificationRejected):
            service.resolve_or_verify("Imaginary Cloud Magic")

        self.assertFalse(Skill.objects.filter(
            skill_name="Imaginary Cloud Magic").exists())
        self.assertEqual(
            SkillVerificationEvent.objects.get().decision,
            SkillVerificationEvent.Decision.REJECTED)

    def test_generic_soft_skill_is_rejected_even_if_old_taxonomy_contains_it(self):
        Skill.objects.create(skill_name="Communication")
        service, verifier = self.service(self.accepted(tag="communication"))

        with self.assertRaises(SkillVerificationRejected):
            service.resolve_or_verify("Communication")

        verifier.verify.assert_not_called()

    def test_source_outage_does_not_create_or_quarantine_a_skill(self):
        unavailable = StackOverflowVerification(
            accepted=False, reason="Source unavailable.", source_error=True)
        service, _ = self.service(unavailable)

        with self.assertRaises(SkillVerificationRejected) as raised:
            service.resolve_or_verify("New Framework")

        self.assertTrue(raised.exception.temporary)
        self.assertFalse(Skill.objects.filter(skill_name="New Framework").exists())
        self.assertEqual(
            SkillVerificationEvent.objects.get().decision,
            SkillVerificationEvent.Decision.SOURCE_ERROR)

    def test_auto_verified_rows_do_not_enter_the_seed_snapshot(self):
        Skill.objects.create(skill_name="Seed Skill")
        Skill.objects.create(
            skill_name="Runtime Skill", managed_by=Skill.ManagedBy.AUTO_VERIFIER,
            catalogue_status=Skill.CatalogueStatus.MARKET_EXTENSION)

        names = {row["skill_name"] for row in skill_rows()}

        self.assertIn("Seed Skill", names)
        self.assertNotIn("Runtime Skill", names)

    def test_seed_pruning_preserves_auto_verified_skill_and_provenance(self):
        from .management.commands.import_skills import Command

        runtime = Skill.objects.create(
            skill_name="Runtime Only Framework",
            managed_by=Skill.ManagedBy.AUTO_VERIFIER,
            catalogue_status=Skill.CatalogueStatus.MARKET_EXTENSION)
        source = SkillSource.objects.create(
            skill=runtime, source=SkillSource.Source.STACKOVERFLOW,
            external_label="runtime-only-framework")

        Command()._prune_everything()

        self.assertTrue(Skill.objects.filter(pk=runtime.pk).exists())
        self.assertTrue(SkillSource.objects.filter(pk=source.pk).exists())


@override_settings(
    GEMINI_SKILL_EXTRACTION_ENABLED=True,
    GEMINI_SKILL_MODEL="gemini-test",
    GEMINI_SKILL_PROMPT_VERSION="skills-test",
)
class GeminiSkillPipelineTests(TestCase):
    def test_gemini_uses_structured_output_without_storing_the_description(self):
        interaction = Mock()
        interaction.output_text = (
            '{"skills":[{"canonical_name":"Python",'
            '"surface_form":"Python","evidence":"Python",'
            '"skill_type":"Programming language","category":"Languages",'
            '"stackoverflow_tag":"python","required_level":"ADVANCED",'
            '"required_level_evidence":"Strong Python experience"}]}'
        )
        client = Mock()
        client.interactions.create.return_value = interaction

        mentions = GeminiSkillExtractor(client=client).extract(
            "Strong Python experience is required for this role.")

        self.assertEqual([row.canonical_name for row in mentions], ["Python"])
        self.assertEqual(mentions[0].required_level, "ADVANCED")
        self.assertEqual(
            mentions[0].required_level_evidence, "Strong Python experience")
        kwargs = client.interactions.create.call_args.kwargs
        self.assertFalse(kwargs["store"])
        self.assertEqual(kwargs["response_format"]["mime_type"],
                         "application/json")
        self.assertIn("schema", kwargs["response_format"])

    def test_mismatched_level_is_left_unstated(self):
        interaction = Mock()
        interaction.output_text = (
            '{"skills":[{"canonical_name":"Python",'
            '"surface_form":"Python","evidence":"Python",'
            '"skill_type":"Programming language","category":"Languages",'
            '"stackoverflow_tag":"python","required_level":"ADVANCED",'
            '"required_level_evidence":"proficient in Python"}]}'
        )
        client = Mock()
        client.interactions.create.return_value = interaction

        mentions = GeminiSkillExtractor(client=client).extract(
            "Candidates must be proficient in Python.")

        self.assertEqual(mentions[0].required_level, "")
        self.assertEqual(mentions[0].required_level_evidence, "")

    def test_known_and_verified_new_skills_are_both_returned(self):
        Skill.objects.create(skill_name="Python", skill_category="Languages")
        extractor = Mock()
        extractor.extract.return_value = [
            TechnicalSkillMention(
                canonical_name="Python", surface_form="Python",
                evidence="Python", skill_type="Programming language",
                required_level="ADVANCED",
                required_level_evidence="Advanced Python"),
            TechnicalSkillMention(
                canonical_name="LangGraph", surface_form="LangGraph",
                evidence="LangGraph", skill_type="Framework",
                category="Artificial Intelligence", stackoverflow_tag="langgraph"),
        ]
        verifier = Mock()
        verifier.verify.return_value = StackOverflowVerification(
            accepted=True,
            reason="Exact Stack Overflow tag and wiki verified.",
            tag="langgraph", question_count=50,
            wiki_excerpt="A technical framework for graph-based agent workflows.")
        taxonomy = SkillTaxonomyService(
            resolver=SkillResolver(), verifier=verifier)

        outcome = extract_description_skills(
            "Python and LangGraph are required for this engineering role.",
            extractor=extractor, taxonomy_service=taxonomy)

        self.assertEqual(
            {row.skill_name for row in outcome.skills},
            {"Python", "LangGraph"})
        new = next(row for row in outcome.skills
                   if row.skill_name == "LangGraph")
        self.assertTrue(new.taxonomy_added)
        self.assertEqual(new.match_method, "GEMINI_STACKOVERFLOW")
        self.assertEqual(outcome.unverified, [])

    def test_rejected_candidate_is_reported_but_not_returned_as_a_skill(self):
        extractor = Mock()
        extractor.extract.return_value = [TechnicalSkillMention(
            canonical_name="Team player", surface_form="team player",
            evidence="team player")]
        verifier = Mock()
        verifier.verify.return_value = StackOverflowVerification(
            False, "No exact Stack Overflow tag or official synonym exists.")

        outcome = extract_description_skills(
            "We need a collaborative team player for this position.",
            extractor=extractor,
            taxonomy_service=SkillTaxonomyService(
                resolver=SkillResolver(), verifier=verifier))

        self.assertEqual(outcome.skills, [])
        self.assertEqual(outcome.unverified[0].skill_name, "Team player")
        self.assertFalse(Skill.objects.filter(skill_name="Team player").exists())


@override_settings(
    GEMINI_SKILL_EXTRACTION_ENABLED=True,
    GEMINI_API_KEY="test-key",
    GEMINI_SKILL_MODEL="gemini-test",
    GEMINI_SKILL_PROMPT_VERSION="skills-test",
)
class ScrapedJobGeminiIntegrationTests(TestCase):
    @patch("scrape_jobs.skill_taxonomy.StackOverflowSkillVerifier.verify")
    @patch("scrape_jobs.gemini_skill_extractor.GeminiSkillExtractor.extract")
    def test_scraped_job_ingestion_uses_the_same_gemini_taxonomy_pipeline(
            self, extract, verify):
        from job_listings.models import JobSkill
        from .services import save_scraped_job

        Skill.objects.create(skill_name="Python")
        extract.return_value = [
            TechnicalSkillMention(
                canonical_name="Python", surface_form="Python",
                evidence="Python", skill_type="Programming language",
                required_level="ADVANCED",
                required_level_evidence="Advanced Python"),
            TechnicalSkillMention(
                canonical_name="LangGraph", surface_form="LangGraph",
                evidence="LangGraph", skill_type="Framework",
                stackoverflow_tag="langgraph"),
        ]
        verify.return_value = StackOverflowVerification(
            True, "Exact Stack Overflow tag and wiki verified.",
            tag="langgraph", question_count=50,
            wiki_excerpt="A technical framework for graph-based agent workflows.")

        listing, created = save_scraped_job({
            "job_title": "AI Engineer",
            "source_url": "https://example.test/gemini-ingestion",
            "description": "Advanced Python and LangGraph are required.",
        })

        self.assertTrue(created)
        self.assertEqual(
            set(JobSkill.objects.filter(job=listing).values_list(
                "skill__skill_name", flat=True)),
            {"Python", "LangGraph"})
        link = JobSkill.objects.get(
            job=listing, skill__skill_name="LangGraph")
        self.assertEqual(link.match_method, "GEMINI_STACKOVERFLOW")
        python_link = JobSkill.objects.get(
            job=listing, skill__skill_name="Python")
        self.assertEqual(python_link.required_level, "ADVANCED")
        self.assertEqual(
            python_link.required_level_evidence, "Advanced Python")
