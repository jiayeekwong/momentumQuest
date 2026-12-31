"""The scoring must be right before any score it gives can be believed."""

from django.test import SimpleTestCase

from scrape_jobs.testing.evaluate_gemini_skills import (
    collapse, plain_key, score, split_skills, totals,
)


def skills(**named):
    return collapse([(name, status) for name, status in named.items()], plain_key)


class ScoringTests(SimpleTestCase):

    def test_correct_extra_and_missed_are_counted(self):
        result = score(
            skills(Java="REQUIRED", SQL="REQUIRED", Docker="PREFERRED"),
            skills(Java="REQUIRED", SQL="PREFERRED", Git="REQUIRED"))
        self.assertEqual(result.correct, ["java", "sql"])
        self.assertEqual(result.extra, ["git"])
        self.assertEqual(result.missed, ["docker"])
        self.assertEqual(result.status_right, ["java"])

        total = totals([result])
        self.assertAlmostEqual(total["precision"], 2 / 3)
        self.assertAlmostEqual(total["recall"], 2 / 3)
        self.assertAlmostEqual(total["f1"], 2 / 3)
        self.assertAlmostEqual(total["status_accuracy"], 1 / 2)

    def test_an_advert_without_skills_is_not_a_zero(self):
        total = totals([score({}, {})])
        self.assertIsNone(total["precision"])
        self.assertIsNone(total["recall"])

    def test_inventing_a_skill_for_an_empty_advert_lowers_precision(self):
        total = totals([score(skills(Java="REQUIRED"), skills(Java="REQUIRED")),
                        score({}, skills(SQL="REQUIRED"))])
        self.assertEqual(total["precision"], 0.5)
        self.assertEqual(total["recall"], 1.0)

    def test_a_repeated_skill_counts_once_with_its_strongest_status(self):
        kept = collapse([("Node.js", "PREFERRED"), ("NodeJS", "REQUIRED")],
                        plain_key)
        self.assertEqual(kept, {"nodejs": ("NodeJS", "REQUIRED")})

    def test_similar_language_names_stay_apart(self):
        self.assertEqual(len({plain_key(n) for n in ("C", "C++", "C#")}), 3)

    def test_cells_are_split_on_semicolons_and_new_lines(self):
        self.assertEqual(split_skills(" Java; UI/UX Design;\nCI/CD; "),
                         ["Java", "UI/UX Design", "CI/CD"])
        self.assertEqual(split_skills(None), [])
