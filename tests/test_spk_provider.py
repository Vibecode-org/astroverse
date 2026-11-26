"""Explicit SPK chains, interval bounds and invalid coverage."""
import math
from types import SimpleNamespace
import unittest

from data.ephemeris import KERNEL_PATH, TDB_START
from data.spk_provider import SPKKernel, spk_chain_aabbs


class SPKProviderTests(unittest.TestCase):
    def setUp(self):
        self.kernel = SPKKernel(KERNEL_PATH)
        self.addCleanup(self.kernel.close)

    def test_geometric_chain_matches_direct_links_and_bucket_envelopes(self):
        edges = [TDB_START, TDB_START+8, TDB_START+16]
        chain = self.kernel.chain([[0, 3], [3, 301]], edges[0], edges[-1])
        bounds = spk_chain_aabbs(KERNEL_PATH, chain, edges)
        for bucket, left in enumerate(edges[:-1]):
            for jd in (left, left+1.25, math.nextafter(edges[bucket+1], -math.inf)):
                whole = math.floor(jd)
                time = SimpleNamespace(whole=whole, tdb_fraction=jd-whole)
                cache = {}
                actual = self.kernel.position_km(chain, time, cache)
                expected = sum(self.kernel.kernel[pair].compute(time.whole, time.tdb_fraction)
                               for pair in chain)
                self.assertLess(math.dist(actual, expected), 1e-7)
                lower, upper = bounds[bucket]
                self.assertTrue(all(lo <= value <= hi for lo, value, hi in zip(lower, actual, upper)))
                self.assertEqual(self.kernel.position_km(chain, time, cache), actual)

    def test_missing_or_discontinuous_chains_fail(self):
        for pairs in ([], [(3, 301)], [(0, 4), (3, 301)], [(0, 9999999)]):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.kernel.chain(pairs, TDB_START, TDB_START+8)
        # A later overlapping segment cannot evade validation.
        pair = (0, 3)
        segment = self.kernel.links[pair][0]
        clone = SimpleNamespace(**vars(segment))
        clone.frame = 123
        self.kernel.links[pair].append(clone)
        with self.assertRaisesRegex(ValueError, 'frame'):
            self.kernel.chain([pair], TDB_START, TDB_START+8)
