"""Validate the circular subset and reject unsupported equinoctial records."""
import math
import unittest

from data.spk_type17 import CircularEquinoctial


class CircularEquinoctialTests(unittest.TestCase):
    words = [0, 100, 0, 0, 0, 0, 0, 0, math.pi/2, 0, 0, math.pi/2]

    def test_circle_in_the_equatorial_frame(self):
        record = CircularEquinoctial(self.words)
        for t, expected in ((0, (0, 100, 0)), (1, (-100, 0, 0)), (-1, (100, 0, 0))):
            actual = record.position_km(t)
            self.assertLess(math.dist(actual, expected), 1e-10)
            self.assertTrue(all(abs(value) < record.component_limit_km() for value in actual))

    def test_invalid_or_other_type17_records(self):
        for invalid in (self.words[:-1], *(self.words[:index] + [value] + self.words[index+1:]
                                          for index, value in ((1, -1), (2, .5), (5, .2), (8, math.nan), (11, 2)))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                CircularEquinoctial(invalid)
