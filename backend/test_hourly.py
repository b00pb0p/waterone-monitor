"""Run with: cd backend && python -m unittest test_hourly"""
import unittest

from hourly import flag_placeholders, zero_placeholders


def day(*values):
    return dict(enumerate(values))


class Placeholders(unittest.TestCase):
    def test_half_of_an_odd_maximum(self):
        self.assertEqual(zero_placeholders(day(57.5, 115.0, 57.5, 4.0), 119.0), day(0.0, 115.0, 0.0, 4.0))

    def test_half_of_an_even_maximum_needs_the_flag(self):
        hours = day(57.0, 114.0, 4.0)
        self.assertEqual(zero_placeholders(hours, 118.0), hours)
        self.assertEqual(zero_placeholders(hours, 118.0, {0}), day(0.0, 114.0, 4.0))

    def test_flagged_reading_that_is_real_is_kept(self):
        hours = day(57.0, 114.0, 4.0)
        self.assertEqual(zero_placeholders(hours, 175.0, {0}), hours)

    def test_mismatch_that_placeholders_do_not_explain_is_left_alone(self):
        for total in (100.0, 130.0, 500.0, None):
            hours = day(57.5, 115.0, 4.0)
            self.assertEqual(zero_placeholders(hours, total), hours)

    def test_flags_use_the_whole_charts_maximum(self):
        recs = [{"gallons": g} for g in (0.0, 57.0, 60.0)]
        self.assertEqual([r["maybe_placeholder"] for r in flag_placeholders(recs, 114.0)], [False, True, False])


if __name__ == "__main__":
    unittest.main()
