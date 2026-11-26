"""Circular equatorial SPK type 17 records (NAIF equinoctial elements)."""
import math


class CircularEquinoctial:
    def __init__(self, words):
        if len(words) != 12 or not all(map(math.isfinite, words)):
            raise ValueError('invalid type 17 record')
        (epoch, axis, h, k, longitude, p, q, _, rate, _, ra, dec) = map(float, words)
        if axis <= 0 or any((h, k, p, q)) or not -math.pi/2 <= dec <= math.pi/2:
            raise ValueError('expected circular equatorial type 17 orbit')
        self.epoch, self.axis, self.longitude, self.rate = epoch, axis, longitude, rate
        self.x = (-math.sin(ra), math.cos(ra), 0.)
        self.y = (-math.sin(dec) * math.cos(ra), -math.sin(dec) * math.sin(ra), math.cos(dec))

    def position_km(self, tdb_seconds):
        # With zero eccentricity and inclination, equinoctial longitude is
        # the circular phase in the frame aligned to the record's pole.
        longitude = self.longitude + self.rate * (tdb_seconds - self.epoch)
        c, s = math.cos(longitude), math.sin(longitude)
        return tuple(self.axis * (c * x + s * y) for x, y in zip(self.x, self.y))

    def component_limit_km(self):
        # Each component of each basis vector has magnitude <= 1. Two rounded
        # products and a sum cannot exceed this outward-rounded bound.
        return math.nextafter(2 * self.axis, math.inf)
