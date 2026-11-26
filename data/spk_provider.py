"""Explicit JPL geometric SPK chains and conservative record bounds in km."""
from collections import defaultdict
import hashlib
import math
from pathlib import Path

import numpy as np
from jplephem.daf import DAF
from jplephem.spk import SPK

from data.spk_type17 import CircularEquinoctial


J2000 = 2451545.0
SECONDS_PER_DAY = 86400
_BLOCK_RECORDS = 4096


def _seconds(jd):
    return (jd - J2000) * SECONDS_PER_DAY


def _chebyshev_boxes(segment, lower, upper):
    components = 3 if segment.data_type == 2 else 6
    init, step, size, n = segment.daf.read_array(segment.end_i - 3, segment.end_i)
    width, count = int(size), int(n)
    if (not math.isfinite(init) or not math.isfinite(step) or step <= 0
            or width != size or count != n or count < 1 or width < components + 2
            or (width - 2) % components or width * count != segment.end_i - segment.start_i - 3
            or init > segment.start_second or init + step * count < segment.end_second):
        raise ValueError('invalid SPK Chebyshev record coverage')

    # Include both records meeting a guarded edge. On a descriptor seam the
    # neighboring descriptor is evaluated separately and unioned below.
    first = np.floor(np.nextafter((lower - init) / step, -np.inf)).astype(int).clip(0, count - 1)
    last = np.floor(np.nextafter((upper - init) / step, np.inf)).astype(int).clip(0, count - 1)
    base, final = int(first.min()), int(last.max()) + 1
    lo, hi = np.empty((final-base, 3)), np.empty((final-base, 3))
    for block in range(base, final, _BLOCK_RECORDS):
        end = min(block + _BLOCK_RECORDS, final)
        start_word = segment.start_i + block * width
        raw = segment.daf.read_array(start_word, start_word + (end-block)*width - 1)
        coeff = raw.reshape(end-block, width)[:, 2:].reshape(end-block, components, -1)[:, :3]
        # For |s| <= 1 each Clenshaw step encloses the binary64 operations
        # c + (2*s*w1 - w2) with |c| + (2*a+b), rounding bounds outward.
        a = b = 0.
        for k in range(coeff.shape[2] - 1, 0, -1):
            a, b = np.nextafter(np.abs(coeff[:, :, k]) + np.nextafter(2*a + b, np.inf), np.inf), a
        radius = np.nextafter(a+b, np.inf)
        lo[block-base:end-base] = np.nextafter(coeff[:, :, 0] - radius, -np.inf)
        hi[block-base:end-base] = np.nextafter(coeff[:, :, 0] + radius, np.inf)
    if not (np.isfinite(lo).all() and np.isfinite(hi).all()):
        raise ValueError('nonfinite SPK record bounds')
    return np.array([(lo[a-base:b-base+1].min(axis=0), hi[a-base:b-base+1].max(axis=0))
                     for a, b in zip(first, last)])


class SPKKernel:
    def __init__(self, path, sha256=None):
        stream = Path(path).open('rb')
        try:
            if sha256 is not None and hashlib.file_digest(stream, 'sha256').hexdigest() != sha256:
                raise ValueError(f'{Path(path).name} checksum mismatch')
            stream.seek(0)
            self.kernel = SPK(DAF(stream))
        except (OSError, ValueError):
            stream.close()
            raise
        self.links = defaultdict(list)
        self.circular = {}
        for segment in self.kernel.segments:
            self.links[segment.center, segment.target].append(segment)

    def close(self):
        self.kernel.close()

    def chain(self, pairs, start, stop):
        pairs = tuple(map(tuple, pairs))
        if not pairs or pairs[0][0] != 0 or any(a[1] != b[0] for a, b in zip(pairs, pairs[1:])):
            raise ValueError('invalid SPK chain from SSB')
        for pair in pairs:
            end = _seconds(start)
            segments = [segment for segment in self.links.get(pair, ())
                        if segment.end_second >= end and segment.start_second <= _seconds(stop)]
            if any(segment.frame != 1 or (segment.data_type not in (2, 3)
                                        and (segment.data_type, segment.target) != (17, 65304))
                   for segment in segments):
                raise ValueError('unsupported SPK segment frame or type')
            for segment in sorted(segments, key=lambda segment: segment.start_second):
                if segment.end_second < end:
                    continue
                if segment.start_second > end:
                    break
                end = segment.end_second
                if end >= _seconds(stop):
                    break
            if end < _seconds(stop):
                raise ValueError(f'incomplete SPK chain coverage at {pair}')
        return pairs

    def _circular(self, segment):
        record = self.circular.get(segment)
        if record is None:
            record = CircularEquinoctial(segment.daf.read_array(segment.start_i, segment.end_i))
            self.circular[segment] = record
        return record

    def position_km(self, chain, t, link_cache):
        whole_et = _seconds(float(t.whole))
        fraction_et = float(t.tdb_fraction) * SECONDS_PER_DAY
        value = np.zeros(3)
        for pair in chain:
            key = (self, pair)
            link = link_cache.get(key)
            if link is None:
                segment = next((segment for segment in reversed(self.links[pair])
                                if math.fsum((whole_et, fraction_et, -segment.start_second)) >= 0
                                and math.fsum((whole_et, fraction_et, -segment.end_second)) <= 0), None)
                if segment is None:
                    raise ValueError('requested time outside pinned SPK segment')
                link = (self._circular(segment).position_km(whole_et + fraction_et) if segment.data_type == 17
                        else segment.compute(t.whole, t.tdb_fraction)[:3])
                link_cache[key] = link
            value += link
        return value.tolist()

    def bounds(self, chain, edges, link_cache):
        et = _seconds(np.asarray(edges, dtype=np.float64))
        # Scalar JD has 40.3 us spacing over the contract. The runtime uses
        # split time. A one-second margin also covers record-index arithmetic.
        lower, upper = et[:-1] - 1., et[1:] + 1.
        result = np.zeros((len(lower), 2, 3))
        for pair in chain:
            key = (self, pair)
            bounds = link_cache.get(key)
            if bounds is None:
                bounds = np.empty_like(result)
                bounds[:, 0] = np.inf
                bounds[:, 1] = -np.inf
                for segment in self.links[pair]:
                    if segment.end_second < et[0] or segment.start_second > et[-1]:
                        continue
                    start = np.maximum(lower, segment.start_second)
                    stop = np.minimum(upper, segment.end_second)
                    mask = start <= stop
                    if not mask.any():
                        continue
                    if segment.data_type == 17:
                        limit = self._circular(segment).component_limit_km()
                        bounds[mask, 0] = np.minimum(bounds[mask, 0], -limit)
                        bounds[mask, 1] = np.maximum(bounds[mask, 1], limit)
                    else:
                        boxes = _chebyshev_boxes(segment, start[mask], stop[mask])
                        bounds[mask, 0] = np.minimum(bounds[mask, 0], boxes[:, 0])
                        bounds[mask, 1] = np.maximum(bounds[mask, 1], boxes[:, 1])
                if not np.isfinite(bounds).all():
                    raise ValueError('missing SPK bound in requested interval')
                link_cache[key] = bounds
            result[:, 0] = np.nextafter(result[:, 0] + bounds[:, 0], -np.inf)
            result[:, 1] = np.nextafter(result[:, 1] + bounds[:, 1], np.inf)
        return result


def spk_chain_aabbs(path, chain, edges):
    kernel = SPKKernel(path)
    try:
        return kernel.bounds(kernel.chain(chain, edges[0], edges[-1]), edges, {})
    finally:
        kernel.close()
