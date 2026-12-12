"""Type 21 data and multi-asset chains versus frozen CSPICE center vectors."""
from contextlib import closing
from copy import copy
import json
import math
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from data.de440_bounds import _SegmentBounds
from data.spk_provider import SPKChain, SPKKernel


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'data' / 'ephemeris'


def _tdb(jd):
    whole = math.floor(jd)
    return SimpleNamespace(whole=whole, tdb_fraction=jd-whole)


class DifferenceLinesTests(unittest.TestCase):
    def setUp(self):
        self.de440s = SPKKernel(ASSETS / 'de440s.bsp')
        self.addCleanup(self.de440s.close)

    def test_published_body_centers_against_cspice(self):
        references = json.loads((ROOT / 'tests' / 'fixtures' / 'pilot_cspice_vectors.json').read_text())
        for basename in ('pilot', 'pilot-add-hygiea', 'pilot-update-ceres', 'pilot-add-belt'):
            manifest = json.loads((ASSETS / f'{basename}.json').read_text())
            for row in manifest['records']:
                body, model = row['body'], row['model']
                start, stop = row['coverage'][0]
                asset = model['asset']
                with self.subTest(asset=asset), closing(SPKKernel(ASSETS / asset, model['sha256'])) as kernel:
                    chain = SPKChain((self.de440s, kernel), body['chain'], start, stop)
                    edges = range(int(start + .5), int(stop + .5), 8)
                    edges = [jd - .5 for jd in edges] + [stop]
                    shared = {}
                    bounds = chain.bounds(edges, shared)
                    self.assertEqual(bounds.tolist(), chain.bounds(edges, shared).tolist())
                    for jd, expected in references[asset]:
                        actual = chain.position_km(_tdb(jd), {})
                        self.assertLessEqual(math.dist(actual, expected), 1e-6)
                        lo, hi = bounds[int((jd-start)//8)]
                        self.assertTrue(all(a <= p <= b for a, p, b in zip(lo, expected, hi)))
                    for date in (math.nextafter(start, -math.inf), stop):
                        with self.assertRaisesRegex(ValueError, 'outside declared SPK chain'):
                            chain.position_km(_tdb(date), {})
                    for bad_edges in ([start], [start - 1, start + 1], [start, stop + 1],
                                      [start, start + 2, start + 1, stop]):
                        with self.assertRaisesRegex(ValueError, 'SPK bounds edges'):
                            chain.bounds(bad_edges, {})

    def test_bad_type21_directory_and_records_are_rejected(self):
        path = ASSETS / 'pilot-ceres.bsp'
        raw = path.read_bytes()
        start, stop = 2451544.5, 2462502.5
        pairs = [(0, 10), (10, 20000001)]
        with closing(SPKKernel(path)) as good:
            segment = next(segment for segment in good.links[pairs[-1]]
                           if segment.start_jd == start)
            dimension, count = map(int, segment.daf.read_array(segment.end_i - 1, segment.end_i))
            width = 4 * dimension + 11
            cases = [
                (segment.end_i - 1, math.nan, 'segment directory'),
                (segment.end_i, count + 1, 'segment directory'),
                (segment.start_i + width * count, -1e20, 'record coverage'),
                (segment.start_i + width - 4, 25.5, 'integration order'),
                (segment.start_i + 1, 0., 'zero SPK'),
                (segment.start_i + 2, math.nan, 'nonfinite SPK'),
                (segment.start_i + 1, 1e-300, 'nonfinite SPK type 21 difference line enclosure'),
            ]
        with TemporaryDirectory() as directory:
            malformed = Path(directory) / 'bad.bsp'
            for word, value, message in cases:
                with self.subTest(word=word, value=value):
                    data = bytearray(raw)
                    struct.pack_into('<d', data, (word-1)*8, value)
                    malformed.write_bytes(data)
                    with closing(SPKKernel(malformed)) as kernel, self.assertRaisesRegex(ValueError, message):
                        chain = SPKChain((self.de440s, kernel), pairs, start, stop)
                        chain.bounds([start, start + 8], {})

    def test_asset_chain_validates_interval_and_link_ownership(self):
        with closing(SPKKernel(ASSETS / 'pilot-ceres.bsp')) as kernel:
            kernels = (self.de440s, kernel)
            pairs = [(0, 10), (10, 20000001)]
            for start, stop, message in [(1., 0., 'invalid SPK chain interval'),
                                         (2451543.5, 2451544.6, 'incomplete SPK chain coverage')]:
                with self.assertRaisesRegex(ValueError, message):
                    SPKChain(kernels, pairs, start, stop)
            with self.assertRaisesRegex(ValueError, 'incomplete SPK chain coverage'):
                SPKChain(kernels[::-1], pairs, 2451544.5, 2462502.5)

    def test_split_tdb_respects_half_open_coverage_below_scalar_jd_precision(self):
        start, stop, delta = 2451544.5, 2462502.5, 10e-6 / 86400
        with closing(SPKKernel(ASSETS / 'pilot-ceres.bsp')) as kernel:
            chain = SPKChain((self.de440s, kernel), [(0, 10), (10, 20000001)], start, stop)
            for whole, fraction in ((int(start), .5 + delta), (int(stop), .5 - delta)):
                self.assertEqual(whole + fraction, whole + .5)
                self.assertEqual(len(chain.position_km(SimpleNamespace(whole=whole, tdb_fraction=fraction), {})), 3)
            for whole, fraction in ((int(start), .5 - delta), (int(stop), .5 + delta)):
                self.assertEqual(whole + fraction, whole + .5)
                with self.assertRaisesRegex(ValueError, 'outside declared SPK chain'):
                    chain.position_km(SimpleNamespace(whole=whole, tdb_fraction=fraction), {})


class SPKChainIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.kernel = SPKKernel(ASSETS / 'de440s.bsp')
        self.addCleanup(self.kernel.close)
        self.pair = (0, 10)
        self.segment, = self.kernel.links[self.pair]
        self.start, self.stop = 2451544.5, 2451552.5

    def test_kernel_rejects_incorrect_pin_or_missing_header(self):
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            SPKKernel(ASSETS / 'de440s.bsp', '0' * 64)
        with TemporaryDirectory() as directory:
            invalid = Path(directory) / 'not-an-spk.bsp'
            invalid.write_bytes(b'not an SPK file')
            with self.assertRaisesRegex(ValueError, 'file starts'):
                SPKKernel(invalid)

    def test_nested_segments_do_not_shorten_the_covered_interval(self):
        def restrict(start, end):
            segment = copy(self.segment)
            segment.start_second = (start - 2451545.) * 86400
            segment.end_second = (end - 2451545.) * 86400
            return segment

        first = restrict(self.start, self.start + 5)
        nested = restrict(self.start + 1, self.start + 2)
        last = restrict(self.start + 5, self.stop)
        self.kernel.links[self.pair] = [first, nested, last]
        chain = self.kernel.chain([self.pair], self.start, self.stop)
        jd = self.start + 4
        expected = self.segment.compute(jd)
        actual = self.kernel.position_km(chain, _tdb(jd), {})
        self.assertLess(math.dist(expected, actual), 1e-7)
        absent = self.stop + 1
        with self.assertRaisesRegex(ValueError, 'outside pinned SPK segment'):
            self.kernel.position_km(chain, _tdb(absent), {})
        with self.assertRaisesRegex(ValueError, 'missing SPK bound'):
            self.kernel.bounds(chain, [absent, absent + 1], {})

    def test_chebyshev_enclosures_reject_malformed_records(self):
        segment = self.segment
        chain = self.kernel.chain([self.pair], self.start, self.stop)
        directory = segment.end_i - 3
        original = segment.daf.read_array

        def change_directory(word, value):
            def read(start, stop):
                data = original(start, stop).copy()
                if start == directory:
                    data[word] = value
                return data
            return read

        with patch.object(segment.daf, 'read_array', side_effect=change_directory(1, 0.)):
            with self.assertRaisesRegex(ValueError, 'invalid SPK Chebyshev record coverage'):
                self.kernel.bounds(chain, [self.start, self.stop], {})
            with self.assertRaisesRegex(ValueError, 'DE440s record coverage mismatch'):
                _SegmentBounds(segment)
        with patch.object(segment.daf, 'read_array', side_effect=change_directory(0, 0.)):
            with self.assertRaisesRegex(ValueError, 'DE440s record range outside stored array'):
                _SegmentBounds(segment)

        def corrupt_coefficient(start, stop):
            values = original(start, stop).copy()
            if start != directory:
                values[2] = math.nan
            return values

        with patch.object(segment.daf, 'read_array', side_effect=corrupt_coefficient):
            with self.assertRaisesRegex(ValueError, 'nonfinite SPK record bounds'):
                self.kernel.bounds(chain, [self.start, self.stop], {})
            with self.assertRaisesRegex(ValueError, 'nonfinite DE440s record enclosure'):
                _SegmentBounds(segment).union(self.start, self.stop)
        with self.assertRaisesRegex(ValueError, 'expected DE440s type-2 J2000/ICRF segment'):
            _SegmentBounds(SimpleNamespace(data_type=2, frame=123))
