"""Analytic two-body checks, independent of the catalog and ephemeris data."""

import math
import unittest

from data.kepler import position_km


AU = 149_597_870.7
EPOCH = 2_451_545.0
BASE = dict(jd_tdb=EPOCH, epoch=EPOCH, a=1, e=0, i=0, om=0, w=0, ma=0, n=2)


def evaluate(**overrides):
    return position_km(**(BASE | overrides))


class KeplerTest(unittest.TestCase):
    def assert_xyz(self, actual, expected, tolerance_km=1e-6):
        self.assertIsInstance(actual, tuple)
        self.assertLessEqual(math.dist(actual, expected), tolerance_km)

    def test_published_mean_motion_forward_backward_and_after_many_turns(self):
        # The supplied rate deliberately differs from the terrestrial rate at 1 au.
        self.assert_xyz(evaluate(), (AU, 0, 0))
        for days in (45, -135, 45 + 180 * 10_000):
            self.assert_xyz(evaluate(jd_tdb=EPOCH + days), (0, AU, 0))
        self.assert_xyz(evaluate(epoch=EPOCH + 45), (0, -AU, 0))
        self.assert_xyz(evaluate(ma=450, jd_tdb=EPOCH - 45), (AU, 0, 0))

    def test_ellipse_focus_at_sun_and_analytic_quadrature(self):
        # E = ±pi/2 gives M = ±(pi/2 - e) and a point on the minor axis.
        for e in (0.25, 0.9, math.nextafter(1.0, 0.0)):
            with self.subTest(e=e):
                self.assert_xyz(evaluate(a=2, e=e), (2 * AU * (1 - e), 0, 0))
                self.assert_xyz(evaluate(a=2, e=e, ma=180), (-2 * AU * (1 + e), 0, 0))
                for sign in (-1, 1):
                    mean = sign * math.degrees(math.pi / 2 - e)
                    self.assert_xyz(evaluate(a=2, e=e, ma=mean),
                                    (-2 * e * AU, sign * 2 * AU * math.sqrt(1 - e**2), 0))

    def test_ecliptic_orientation_and_retrograde_orbits(self):
        self.assert_xyz(evaluate(e=0.5, om=90), (0, AU / 2, 0))
        self.assert_xyz(evaluate(ma=90, i=90), (0, 0, AU))
        self.assert_xyz(evaluate(ma=90, i=180), (0, -AU, 0))
        self.assert_xyz(evaluate(om=45, i=60, w=90),
                        (-AU * math.sqrt(2) / 4, AU * math.sqrt(2) / 4, AU * math.sqrt(3) / 2))

    def test_nearly_parabolic_perihelion_retains_small_coordinates(self):
        e = math.nextafter(1.0, 0.0)
        # For E = 1e-8 radians all terms beyond these round away in binary64.
        angle = 1e-8
        mean = (1 - e) * angle + angle**3 / 6
        expected = (AU * (1 - e - angle**2 / 2), AU * math.sqrt(2 * (1 - e)) * angle, 0)
        self.assert_xyz(evaluate(e=e, ma=math.degrees(mean)), expected, tolerance_km=1e-21)
        self.assert_xyz(evaluate(e=e, ma=1e-200), (AU * (1 - e), 0, 0), tolerance_km=1e-21)

    def test_invalid_or_unrepresentable_elements(self):
        for key in BASE:
            for value in (None, False, '1', math.inf, -math.inf, math.nan):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    evaluate(**{key: value})
        for bad in (dict(a=0), dict(a=-1), dict(e=-0.1), dict(e=1), dict(e=1.1),
                    dict(i=-1), dict(i=181), dict(n=0), dict(n=-1), dict(a=1e308),
                    dict(jd_tdb=1e308, epoch=-1e308), dict(a=10**400), dict(a=1e300, e=0.9, ma=180)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(**bad)
