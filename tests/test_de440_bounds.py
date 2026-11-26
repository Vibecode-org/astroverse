"""DE440s coefficient enclosures checked against direct, unfiltered positions."""
from datetime import timedelta
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from data.de440_bounds import BUCKET_DAYS, iter_bounds
from data.ephemeris import Ephemeris, TDB_START, TDB_STOP, UTC_START, UTC_STOP
from data.source_registry import BASE_REGISTRY


TARGETS = (10, 399, 301, 199, 299)


class DE440BoundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Ephemeris(registry=BASE_REGISTRY)
        cls.addClassCleanup(cls.engine.close)
        cls.rows = list(iter_bounds())
        cls.boxes = {(bucket, target): box for bucket, target, box in cls.rows}

    def assert_in_box(self, jd, target, position):
        bucket = math.floor((jd - TDB_START) / BUCKET_DAYS)
        box = self.boxes[bucket, target]
        for i, value in enumerate(position):
            self.assertLessEqual(box[2*i], value, (jd, target, i))
            self.assertLessEqual(value, box[2*i+1], (jd, target, i))

    def test_one_finite_ordered_box_per_bucket_and_opted_in_center(self):
        count = math.ceil((TDB_STOP - TDB_START) / BUCKET_DAYS)
        self.assertEqual(len(self.rows), 5 * count)
        self.assertEqual(set(self.boxes), {(i, target) for i in range(count) for target in TARGETS})
        for _, _, box in self.rows:
            self.assertEqual(len(box), 6)
            self.assertTrue(all(math.isfinite(v) for v in box))
            self.assertTrue(all(lo <= hi for lo, hi in zip(box[::2], box[1::2])))

    def test_every_bucket_and_every_spk_record_boundary_against_skyfield(self):
        # Construct dates independently of the bound generator. Distinct inner
        # dates also exercise the last short bucket. Include both neighbors of
        # every active segment's true record seams (links have different spans).
        dates = {TDB_START, math.nextafter(TDB_STOP, -math.inf)}
        for start in np.arange(TDB_START, TDB_STOP, BUCKET_DAYS):
            width = min(TDB_STOP - start, BUCKET_DAYS)
            dates.update((start, start + width * .173, start + width * .815))
            dates.add(math.nextafter(start, math.inf))
            if start != TDB_START:
                dates.add(math.nextafter(start, -math.inf))
        segments = self.engine.kernel.spk.segments
        for segment in segments:
            if segment.target not in (*TARGETS, 1, 2, 3):
                continue
            epoch, width, _ = segment.load_array()
            n = math.floor((TDB_START - epoch) / width) + 1
            for jd in np.arange(epoch + n * width, TDB_STOP, width):
                dates.update((math.nextafter(jd, -math.inf), jd, math.nextafter(jd, math.inf)))

        dates = np.array(sorted(dates))
        for offset in range(0, len(dates), 256):
            block = dates[offset:offset + 256]
            times = self.engine.timescale.tdb_jd(block)
            for target in TARGETS:
                for jd, xyz in zip(block, self.engine.kernel[target].at(times).position.km.T):
                    self.assert_in_box(jd, target, xyz)

    def test_utc_split_dates_and_serialized_tdb_on_both_sides_of_a_seam(self):
        seam = TDB_START + 400 * BUCKET_DAYS
        utc = self.engine.timescale.tdb_jd(seam).utc_datetime()
        dates = [UTC_START, UTC_STOP - timedelta(microseconds=1),
                 *(utc + timedelta(microseconds=delta) for delta in (-100, -1, 0, 1, 100))]
        for at in dates:
            frame = self.engine.evaluate(at=at.isoformat())
            for row in frame['objects']:
                self.assert_in_box(frame['jd_tdb'], row['target'], row['position'])
        self.assertEqual(self.engine.evaluate(at=utc.isoformat())['jd_tdb'], seam)

    def test_independent_horizons_fixture_vectors_fall_inside_candidate_boxes(self):
        path = Path(__file__).parent / 'fixtures/horizons_centers.json'
        samples = json.loads(path.read_text())['samples']
        self.assertEqual(sum(len(body['rows']) for body in samples), 100)
        for body in samples:
            for row in body['rows']:
                self.assert_in_box(row['jd_tdb'], body['target'], row['position'])

    def test_single_large_bucket_still_reads_bounded_coefficient_blocks(self):
        from jplephem.daf import DAF

        read = DAF.read_array
        largest_read = 0

        def measured(daf, start, end):
            nonlocal largest_read
            largest_read = max(largest_read, end - start + 1)
            return read(daf, start, end)

        metrics = {}
        with patch.object(DAF, 'read_array', measured), patch.object(
                DAF, 'map_array', side_effect=AssertionError('whole-kernel mapping')):
            rows = list(iter_bounds(bucket_days=int(TDB_STOP - TDB_START), metrics=metrics))
        # The largest of the eight pinned links occupies 44 doubles per record.
        self.assertLessEqual(largest_read, 44 * 64)
        self.assertGreater(largest_read, 44)
        self.assertEqual([(b, t) for b, t, _ in rows], [(0, t) for t in TARGETS])
        self.assertGreater(metrics['bsp_sha256_seconds'], 0)
        self.assertGreater(metrics['coefficients_seconds'], 0)
        for _, target, full in rows:
            for (bucket, body), box in self.boxes.items():
                if body == target:
                    self.assertTrue(all(a <= b for a, b in zip(full[::2], box[::2])), bucket)
                    self.assertTrue(all(a >= b for a, b in zip(full[1::2], box[1::2])), bucket)

    def test_corrupt_asset_and_invalid_bucket_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'modified.bsp'
            path.write_bytes(b'not the pinned asset')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                next(iter_bounds(path=path))
        for width in (0, -1, 1.5, True):
            with self.assertRaisesRegex(ValueError, 'bucket_days'):
                next(iter_bounds(bucket_days=width))
