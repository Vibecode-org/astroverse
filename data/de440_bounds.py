"""Conservative ICRF/SSB position boxes for the five opted-in DE440s centers.

A type-2 SPK record stores one Chebyshev polynomial per coordinate. Bound
the *entire* record, including both endpoints, by interval evaluation of
jplephem 2.23's Clenshaw recurrence. For normalized argument |s| <= 1,
if |w1| <= a and |w2| <= b then |c + (2*s*w1 - w2)| <= |c| + (2*a+b).
The final component c0 + (s*w1 - w2) lies in c0 ± (a+b). Round every
bounding operation outward. Monotonicity of IEEE arithmetic then encloses
both the exact polynomial and its binary64 evaluation, including cancellation.
The record argument is formed from a positive-duration divmod remainder.
The supported interval lies strictly inside each segment.

For a bucket take the union over all intersecting records, independently for
each chain link. Convert link bounds to AU, add componentwise, then convert
back to km with outward rounding, following Skyfield 1.53's position path.
Different link durations and correlated extrema can enlarge the enclosure.
These are candidate bounds in model coordinates; absolute uncertainty is null.
"""
from contextlib import closing
import hashlib
import math
from pathlib import Path
from time import perf_counter

from data.ephemeris import KERNEL_PATH, TDB_START, TDB_STOP
from data.source_registry import KERNEL_SHA256


ALGORITHM = 'de440s-spk2-clenshaw-interval/1'
BUCKET_DAYS = 8
_CHAINS = {
    10: ((0, 10),),
    399: ((0, 3), (3, 399)),
    301: ((0, 3), (3, 301)),
    199: ((0, 1), (1, 199)),
    299: ((0, 2), (2, 299)),
}

# Queries use float(t.tdb) for indexing, while Skyfield passes t.whole and
# t.tdb_fraction separately to the solver. The scalar JD has <41 us spacing
# over this contract. All kernel record edges and durations are integral
# seconds. jplephem's split-time record arithmetic is below 2**34 seconds
# here (<2 us per binary64 operation). One second on each edge also covers
# rounding in the builder's mapping of JD to record number.
_TIME_GUARD_DAYS = 1 / 86400


# One cached slab per chain link, including when a bucket covers many records.
_RECORDS_PER_SLAB = 64


class _SegmentBounds:
    """Read at most 64 SPK records at once, retaining their enclosures in AU."""

    def __init__(self, segment):
        if segment.data_type != 2 or segment.frame != 1:
            raise ValueError('expected DE440s type-2 J2000/ICRF segment')
        self.segment = segment
        # SPK type 2 directory (also read by jplephem.Segment._data).
        # read_array takes inclusive one-based DAF word addresses. An explicit
        # slab read also avoids jplephem's whole-file fallback if mmap fails.
        init, step, size, count = segment.daf.read_array(segment.end_i - 3, segment.end_i)
        self.epoch = 2451545.0 + init / 86400.0
        self.duration = step / 86400.0
        self.size, self.count = int(size), int(count)
        if (self.duration <= 0 or self.size != size or self.count != count
                or self.size < 5 or (self.size - 2) % 3
                or self.count * self.size != segment.end_i - 3 - segment.start_i
                or not segment.start_jd < TDB_START - _TIME_GUARD_DAYS
                or not TDB_STOP + _TIME_GUARD_DAYS < segment.end_jd):
            raise ValueError('DE440s record coverage mismatch')
        first, last = self.records(TDB_START, TDB_STOP)
        if not 0 <= first <= last < self.count:
            raise ValueError('DE440s record range outside stored array')
        self.slab_start = None

    def _load(self, start):
        import numpy as np
        from skyfield.constants import AU_KM

        count = min(_RECORDS_PER_SLAB, self.count - start)
        word = self.segment.start_i + start * self.size
        raw = self.segment.daf.read_array(word, word + count * self.size - 1)
        # After MID/RADIUS come X, Y, Z series in ascending coefficient order.
        xyz = raw.reshape(count, self.size)[:, 2:].reshape(count, 3, -1)
        coefficients = xyz.transpose(1, 0, 2)
        a = b = 0.0
        for k in range(coefficients.shape[2] - 1, 0, -1):
            # Doubling is exact for these finite coefficients. Each add and
            # subtract is bounded in the same grouping as jplephem.generate().
            inner = np.nextafter(2 * a + b, np.inf)
            a, b = np.nextafter(np.abs(coefficients[:, :, k]) + inner, np.inf), a
        radius = np.nextafter(a + b, np.inf)
        constant = coefficients[:, :, 0]
        lo = np.nextafter(constant - radius, -np.inf)
        hi = np.nextafter(constant + radius, np.inf)
        self.lo = np.nextafter(lo / AU_KM, -np.inf)
        self.hi = np.nextafter(hi / AU_KM, np.inf)
        if not (np.isfinite(self.lo).all() and np.isfinite(self.hi).all()):
            raise ValueError('nonfinite DE440s record enclosure')
        self.slab_start = start

    def records(self, start, stop):
        first = math.floor((start - _TIME_GUARD_DAYS - self.epoch) / self.duration)
        last = math.floor((stop + _TIME_GUARD_DAYS - self.epoch) / self.duration)
        return first, last

    def union(self, start, stop):
        import numpy as np

        first, last = self.records(start, stop)
        lower, upper = np.inf, -np.inf
        while first <= last:
            slab = first // _RECORDS_PER_SLAB * _RECORDS_PER_SLAB
            if self.slab_start != slab:
                self._load(slab)
            end = min(last + 1, slab + _RECORDS_PER_SLAB)
            active = slice(first - slab, end - slab)
            lower = np.minimum(lower, self.lo[:, active].min(axis=1))
            upper = np.maximum(upper, self.hi[:, active].max(axis=1))
            first = end
        return lower, upper


def iter_bounds(*, path=KERNEL_PATH, bucket_days=BUCKET_DAYS, metrics=None):
    """Yield (bucket number, NAIF target, xmin/xmax/ymin/ymax/zmin/zmax in km)."""
    import numpy as np
    from jplephem.daf import DAF
    from jplephem.spk import SPK
    from skyfield.constants import AU_KM

    if type(bucket_days) is not int or bucket_days < 1:
        raise ValueError('positive integer bucket_days required')
    # Hash and parse the same open file, even across an atomic replacement.
    with Path(path).open('rb') as stream:
        started = perf_counter()
        if hashlib.file_digest(stream, 'sha256').hexdigest() != KERNEL_SHA256:
            raise ValueError('DE440s checksum mismatch')
        if metrics is not None:
            metrics['bsp_sha256_seconds'] = perf_counter() - started
        started = perf_counter()
        stream.seek(0)
        with closing(SPK(DAF(stream))) as kernel:
            pairs = {pair for chain in _CHAINS.values() for pair in chain}
            segments = {pair: _SegmentBounds(kernel[pair]) for pair in pairs}
            elapsed = perf_counter() - started
            for bucket in range(math.ceil((TDB_STOP - TDB_START) / bucket_days)):
                started = perf_counter()
                start = TDB_START + bucket * bucket_days
                stop = min(start + bucket_days, TDB_STOP)
                links = {pair: segment.union(start, stop) for pair, segment in segments.items()}
                rows = []
                for target, chain in _CHAINS.items():
                    lo = hi = 0.0
                    for pair in chain:
                        lower, upper = links[pair]
                        lo = np.nextafter(lo + lower, -np.inf)
                        hi = np.nextafter(hi + upper, np.inf)
                    lower_km = np.nextafter(lo * AU_KM, -np.inf)
                    upper_km = np.nextafter(hi * AU_KM, np.inf)
                    box = tuple(float(v) for axis in zip(lower_km, upper_km) for v in axis)
                    rows.append((bucket, target, box))
                elapsed += perf_counter() - started
                yield from rows
            if metrics is not None:
                metrics['coefficients_seconds'] = elapsed
