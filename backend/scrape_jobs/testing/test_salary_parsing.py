"""Unit tests for reading salary figures from a scraped job advert."""

from django.test import SimpleTestCase

from scrape_jobs.scraper import parse_salary


class ParseSalaryTests(SimpleTestCase):

    def check(self, cases):
        for text, expected in cases:
            with self.subTest(salary_text=text):
                self.assertEqual(parse_salary(text), expected)

    def test_monthly_salary_is_read_correctly(self):
        self.check([
            ("RM 5,000 – RM 7,000 per month", (5000, 7000)),
            ("RM 4,500.50 per month", (4500.50, None)),
            ("RM 3,000.00 - RM 4,000.00 per month", (3000, 4000)),
            ("RM5K - RM7K", (5000, 7000)),
            ("RM 5 - 7K", (5000, 7000)),
            ("RM 4.5K", (4500, None)),
            ("Up to RM 5,000 per month", (None, 5000)),
            ("RM 5,000 + 13th month", (5000, None)),
        ])

    def test_hourly_and_yearly_pay_is_not_saved_as_monthly(self):
        self.check([
            ("RM 25 – RM 30 per hour", (None, None)),
            ("RM 60,000 - RM 80,000 per year", (None, None)),
        ])

    def test_advert_without_a_salary_figure_is_left_blank(self):
        self.check([
            ("Competitive salary", (None, None)),
            ("", (None, None)),
            (None, (None, None)),
        ])
