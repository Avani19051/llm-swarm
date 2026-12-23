"""The calculator must get sums right and must never run a model's text as code."""
import unittest

from tests import helpers  # noqa: F401  (puts the project folder on the path)
from calculator import calc_ask, fill


class FillTest(unittest.TestCase):
    def test_plain_sum(self):
        text, count, errors = fill("Total: {{2 + 3 * 4}}")
        self.assertEqual(text, "Total: 14")
        self.assertEqual((count, errors), (1, []))

    def test_named_results_can_be_reused(self):
        text, _, errors = fill("Fare {{fare = 30 + 4 * 20}}, driver gets {{driver = fare * 0.8}}")
        self.assertEqual(text, "Fare 110, driver gets 88")
        self.assertEqual(errors, [])

    def test_decimals_and_thousands_separator(self):
        self.assertEqual(fill("{{1234567 / 2}}")[0], "617,283.50")

    def test_commas_inside_numbers_are_ignored(self):
        self.assertEqual(fill("{{1,500 * 2}}")[0], "3,000")

    def test_unicode_operators_and_rupee_sign(self):
        self.assertEqual(fill("{{₹40 × 3 − 20 ÷ 4}}")[0], "115")

    def test_comparisons_become_yes_or_no(self):
        self.assertEqual(fill("{{profit = 50 - 80}} ok? {{profit >= 0}}")[0], "-30 ok? NO")
        self.assertEqual(fill("{{5 > 2}}")[0], "yes")

    def test_double_equals_is_not_a_name(self):
        text, _, errors = fill("{{x == 3}}")
        self.assertIn("[CHECK:", text)
        self.assertEqual(len(errors), 1)

    def test_unknown_name_is_flagged_not_guessed(self):
        text, _, errors = fill("{{price * 2}}")
        self.assertEqual(text, "[CHECK: price * 2]")
        self.assertIn("price is not defined", errors[0])

    def test_divide_by_zero_is_flagged(self):
        self.assertEqual(fill("{{1 / 0}}")[0], "[CHECK: 1 / 0]")

    def test_text_without_sums_is_unchanged(self):
        self.assertEqual(fill("No maths here."), ("No maths here.", 0, []))


class SafetyTest(unittest.TestCase):
    """Anything that isn't plain arithmetic must be refused, not run."""

    def test_refuses_code(self):
        for attack in ("__import__('os').system('echo hi')", "open('x').read()",
                       "[1, 2]", "(lambda: 1)()", "'a' * 3", "2 ** 999999", "x.y"):
            with self.subTest(attack=attack):
                text, _, errors = fill("{{" + attack + "}}")
                self.assertTrue(text.startswith("[CHECK:"), text)
                self.assertEqual(len(errors), 1)


class CalcAskTest(unittest.TestCase):
    def test_asks_again_when_sums_are_unreadable(self):
        agent = helpers.Scripted(["Cost {{3 apples}}", "Cost {{3 * 2}}"])
        self.assertEqual(calc_ask(agent, "SYS", "task"), "Cost 6")
        self.assertEqual(len(agent.prompts), 2)
        self.assertIn("could not read these sums", agent.prompts[1][1])

    def test_keeps_first_reply_if_the_retry_is_no_better(self):
        agent = helpers.Scripted(["{{bad sum}}", "{{still bad}}"])
        self.assertEqual(calc_ask(agent, "SYS", "task"), "[CHECK: bad sum]")


if __name__ == "__main__":
    unittest.main()
