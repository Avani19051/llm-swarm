"""The scorer for eval/compare.py must read answers the way a person would."""
import unittest

from tests import helpers  # noqa: F401
from eval.compare import is_right, read_answer
from eval.tasks import TASKS


class ReadAnswerTest(unittest.TestCase):
    def test_reads_the_final_answer_line(self):
        self.assertEqual(read_answer("Step 1: 40\nStep 2: 60\nFINAL ANSWER: 48"), 48)

    def test_ignores_commas_and_units(self):
        self.assertEqual(read_answer("Final answer: Rs 15,900 per month"), 15900)

    def test_negative_answers(self):
        self.assertEqual(read_answer("FINAL ANSWER: -2"), -2)

    def test_uses_the_last_final_answer_line(self):
        self.assertEqual(read_answer("FINAL ANSWER: 10\nCorrection.\nFINAL ANSWER: 12"), 12)

    def test_falls_back_to_the_last_number(self):
        self.assertEqual(read_answer("The total comes to 9,204."), 9204)

    def test_no_number(self):
        self.assertIsNone(read_answer("I can't work this out."))


class IsRightTest(unittest.TestCase):
    def test_within_one_percent(self):
        self.assertTrue(is_right(15900, 15899.87))
        self.assertFalse(is_right(16200, 15899.87))

    def test_small_answers_get_half_a_unit(self):
        self.assertTrue(is_right(18.4, 18))
        self.assertFalse(is_right(19, 18))

    def test_missing_answer_is_wrong(self):
        self.assertFalse(is_right(None, 5))


class TaskListTest(unittest.TestCase):
    def test_ids_are_unique_and_answers_are_numbers(self):
        ids = [t["id"] for t in TASKS]
        self.assertEqual(len(ids), len(set(ids)))
        for t in TASKS:
            self.assertIsInstance(t["answer"], (int, float), t["id"])

    def test_known_answers(self):
        by_id = {t["id"]: t["answer"] for t in TASKS}
        self.assertAlmostEqual(by_id["average-speed"], 48)
        self.assertAlmostEqual(by_id["tank"], 18)
        self.assertAlmostEqual(by_id["markup-loss"], -2)
        self.assertAlmostEqual(by_id["fest-budget"], 27000)


if __name__ == "__main__":
    unittest.main()
