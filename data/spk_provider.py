"""Explicit JPL geometric SPK chains and conservative record bounds in km."""
from collections import defaultdict
import hashlib
import math
import os
from pathlib import Path

import numpy as np
from jplephem.daf import DAF
from jplephem.spk import SPK

from data.spk_type17 import CircularEquinoctial
from data.spk_type21 import DifferenceLines


J2000 = 2451545.0
SECONDS_PER_DAY = 86400
_BLOCK_RECORDS = 4096


def _seconds(jd):
    return (jd - J2000) * SECONDS_PER_DAY


def _file_identity(stream):
    stat = os.fstat(stream.fileno())
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _chain_pairs(pairs):
    pairs = tuple(map(tuple, pairs))
    if (not pairs or not all(len(pair) == 2 for pair in pairs) or pairs[0][0] != 0
            or any(a[1] != b[0] for a, b in zip(pairs, pairs[1:]))
            or len({target for _, target in pairs}) != len(pairs)
            or any(target <= 0 for _, target in pairs)):
        raise ValueError('invalid SPK chain from SSB')
    return pairs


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
    def __init__(self, path, sha256=None, *, verified_file=None):
        stream = Path(path).open('rb')
        try:
            self.file_identity = _file_identity(stream)
            if sha256 is not None and verified_file != self.file_identity:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                if digest != sha256 or self.file_identity != _file_identity(stream):
                    raise ValueError(f'{Path(path).name} checksum mismatch')
            stream.seek(0)
            self.kernel = SPK(DAF(stream))
        except Exception:
            stream.close()
            raise
        self.links = defaultdict(list)
        self.adapters = {}
        for segment in self.kernel.segments:
            self.links[segment.center, segment.target].append(segment)

    def close(self):
        self.kernel.close()

    def file_is_unchanged(self):
        return self.file_identity == _file_identity(self.kernel.daf.file)

    def _require_unchanged(self):
        if not self.file_is_unchanged():
            raise OSError('Pinned SPK file changed after verification')

    def chain(self, pairs, start, stop):
        pairs = _chain_pairs(pairs)
        for pair in pairs:
            self._validate_link(pair, start, stop)
        return pairs

    def _validate_link(self, pair, start, stop):
        end, limit = _seconds(start), _seconds(stop)
        segments = [segment for segment in self.links.get(pair, ())
                    if segment.end_second >= end and segment.start_second <= limit]
        if any(segment.frame != 1 or segment.data_type not in (2, 3, 17, 21)
               for segment in segments):
            raise ValueError('unsupported SPK segment frame or type')
        for segment in segments:
            if segment.data_type in (17, 21):
                self._adapter(segment)
        for segment in sorted(segments, key=lambda segment: segment.start_second):
            if segment.end_second < end:
                continue
            if segment.start_second > end:
                break
            end = segment.end_second
            if end >= limit:
                return
        raise ValueError(f'incomplete SPK chain coverage at {pair}')

    def _adapter(self, segment):
        adapter = self.adapters.get(segment)
        if adapter is None:
            if segment.data_type == 21:
                adapter = DifferenceLines(segment)
            else:
                adapter = CircularEquinoctial(segment.daf.read_array(segment.start_i, segment.end_i))
            self.adapters[segment] = adapter
        return adapter

    def _position_link(self, pair, t, link_cache):
        key = (self, pair)
        if key not in link_cache:
            self._require_unchanged()
            whole_et = _seconds(float(t.whole))
            fraction_et = float(t.tdb_fraction) * SECONDS_PER_DAY
            segment = next((segment for segment in reversed(self.links[pair])
                            if math.fsum((whole_et, fraction_et, -segment.start_second)) >= 0
                            and math.fsum((whole_et, fraction_et, -segment.end_second)) <= 0), None)
            if segment is None:
                raise ValueError('requested time outside pinned SPK segment')
            if segment.data_type in (17, 21):
                position = self._adapter(segment).position_km(whole_et + fraction_et)
            else:
                position = segment.compute(t.whole, t.tdb_fraction)[:3]
            self._require_unchanged()
            link_cache[key] = position
        return link_cache[key]

    def position_km(self, chain, t, link_cache):
        value = np.zeros(3)
        for pair in chain:
            value += self._position_link(pair, t, link_cache)
        return value.tolist()

    def _link_bounds(self, pair, et):
        # Scalar JD has 40.3 us spacing over the contract. The runtime uses
        # split time. A one-second margin also covers record-index arithmetic.
        lower, upper = et[:-1] - 1., et[1:] + 1.
        bounds = np.full((len(lower), 2, 3), np.inf)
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
                limit = self._adapter(segment).component_limit_km()
                bounds[mask, 0] = np.minimum(bounds[mask, 0], -limit)
                bounds[mask, 1] = np.maximum(bounds[mask, 1], limit)
            else:
                boxes = (self._adapter(segment).bounds(start[mask], stop[mask])
                         if segment.data_type == 21 else _chebyshev_boxes(segment, start[mask], stop[mask]))
                bounds[mask, 0] = np.minimum(bounds[mask, 0], boxes[:, 0])
                bounds[mask, 1] = np.maximum(bounds[mask, 1], boxes[:, 1])
        if not np.isfinite(bounds).all():
            raise ValueError('missing SPK bound in requested interval')
        return bounds

    def bounds(self, chain, edges, link_cache):
        et = _seconds(np.asarray(edges, dtype=np.float64))
        result = np.zeros((len(et)-1, 2, 3))
        for pair in chain:
            key = (self, pair)
            if key not in link_cache:
                link_cache[key] = self._link_bounds(pair, et)
            bounds = link_cache[key]
            result[:, 0] = np.nextafter(result[:, 0] + bounds[:, 0], -np.inf)
            result[:, 1] = np.nextafter(result[:, 1] + bounds[:, 1], np.inf)
        return result


class SPKChain:
    """An explicit SSB-to-center chain whose links may use separate assets."""

    def __init__(self, kernels, pairs, start, stop):
        if not (math.isfinite(start) and math.isfinite(stop) and start < stop):
            raise ValueError('invalid SPK chain interval')
        self.start, self.stop = start, stop
        self.links = tuple(zip(kernels, _chain_pairs(pairs), strict=True))
        for kernel, pair in self.links:
            kernel._validate_link(pair, start, stop)

    def position_km(self, t, link_cache):
        whole, fraction = float(t.whole), float(t.tdb_fraction)
        if (math.fsum((whole - self.start, fraction)) < 0
                or math.fsum((whole - self.stop, fraction)) >= 0):
            raise ValueError('requested time outside declared SPK chain interval')
        value = np.zeros(3)
        for kernel, pair in self.links:
            value += kernel._position_link(pair, t, link_cache)
        return value.tolist()

    def bounds(self, edges, link_cache):
        edges = tuple(edges)
        if (len(edges) < 2 or not self.start <= edges[0] < edges[-1] <= self.stop
                or not all(a < b for a, b in zip(edges, edges[1:]))):
            raise ValueError('SPK bounds edges outside declared interval or out of order')
        et = _seconds(np.asarray(edges, dtype=np.float64))
        result = np.zeros((len(et) - 1, 2, 3))
        for kernel, pair in self.links:
            key = (kernel, pair, edges)
            if key not in link_cache:
                link_cache[key] = kernel._link_bounds(pair, et)
            bounds = link_cache[key]
            result[:, 0] = np.nextafter(result[:, 0] + bounds[:, 0], -np.inf)
            result[:, 1] = np.nextafter(result[:, 1] + bounds[:, 1], np.inf)
        return result


def spk_chain_aabbs(path, chain, edges):
    kernel = SPKKernel(path)
    try:
        return kernel.bounds(kernel.chain(chain, edges[0], edges[-1]), edges, {})
    finally:
        kernel.close()
