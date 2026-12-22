from __future__ import annotations

import unittest

from project_validator.facts.numbers import not_numbers, number


class NumberTests(unittest.TestCase):
    def test_a_threshold_is_a_number_as_written(self) -> None:
        for value, expected in (("80", 80.0), (" 0.8 ", 0.8), ("90%", 90.0), (75, 75.0), (0.5, 0.5)):
            with self.subTest(value=value):
                self.assertEqual(number(value), expected)

    def test_what_is_no_number_is_none(self) -> None:
        for value in ("$MIN", "", "${coverage.min}", True, False, None, "80 %%"):
            with self.subTest(value=value):
                self.assertIsNone(number(value))

    def test_thresholds_that_are_no_number_say_what_is_not_known(self) -> None:
        self.assertEqual(
            not_numbers("it gates", ["--min=$MIN", "x: y"]), "whether it gates: --min=$MIN, x: y, not a number"
        )
        self.assertEqual(not_numbers("it gates", []), "")


if __name__ == "__main__":
    unittest.main()
