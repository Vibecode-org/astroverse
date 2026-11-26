"""Independently certify published boxes against the exact DE440s polynomials.

Run python3 -m tests.verify_de440_envelopes /path/to/temporal.sqlite.
This offline check reads DAF type-2 records with struct, locates them by
their stored MID/RADIUS, and uses |T_k(x)| <= 1 over each entire record.
All coefficient, interval and barycentric chain arithmetic uses rationals.
The separate Skyfield tests exercise floating-point solver evaluation.
"""
import argparse
from bisect import bisect_left, bisect_right
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import struct
from contextlib import closing

from data.source_registry import KERNEL_SHA256, MODEL


CORE_TARGETS = [['sun', 10], ['earth', 399], ['moon', 301], ['mercury', 199], ['venus', 299]]


def segment_directory(stream):
    header = stream.read(1024)
    if (header[:8] != b'DAF/SPK ' or header[88:96] != b'LTL-IEEE'
            or struct.unpack_from('<2i', header, 8) != (2, 6)):
        raise ValueError('unexpected pinned DAF layout')
    record, = struct.unpack_from('<i', header, 76)
    segments = {}
    while record:
        stream.seek((record - 1) * 1024)
        data = stream.read(1024)
        following, _, count = struct.unpack_from('<3d', data)
        for i in range(int(count)):
            _, _, target, parent, frame, kind, start, end = struct.unpack_from('<2d6i', data, 24 + 40*i)
            if target in segments or (frame, kind) != (1, 2):
                raise ValueError('unexpected pinned SPK segment')
            segments[target] = (parent, start, end)
        record = int(following)
    return segments


def record_bounds(stream, start, end, interval):
    stream.seek((end - 4) * 8)
    _, _, width, count = struct.unpack('<4d', stream.read(32))
    record = struct.Struct('<' + str(int(width)) + 'd')
    coefficients = (int(width) - 2) // 3
    stream.seek((start - 1) * 8)
    starts, stops, boxes = [], [], []
    for _ in range(int(count)):
        mid, half, *xyz = record.unpack(stream.read(record.size))
        if mid + half < interval[0] or mid - half > interval[1]:
            continue
        start_s, stop_s = Fraction(mid) - Fraction(half), Fraction(mid) + Fraction(half)
        if starts and start_s != stops[-1]:
            raise ValueError('non-contiguous SPK record coverage')
        starts.append(start_s)
        stops.append(stop_s)
        bounds = []
        for axis in range(3):
            c0, *rest = map(Fraction, xyz[axis*coefficients:(axis+1)*coefficients])
            radius = sum(map(abs, rest))
            bounds.extend((c0 - radius, c0 + radius))
        boxes.append(bounds)
    if not starts or starts[0] > interval[0] or stops[-1] < interval[1]:
        raise ValueError('incomplete SPK coverage')
    return starts, stops, boxes


def verify(path, bsp):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db, bsp.open('rb') as stream:
        db.execute('BEGIN')
        metadata = {k: json.loads(v) for k, v in db.execute('SELECT key,value FROM metadata')}
        if (metadata['interval'] != MODEL['tdb_jd_interval']
                or metadata['targets'][:len(CORE_TARGETS)] != CORE_TARGETS):
            raise ValueError('unexpected model interval or body centers')
        sha = hashlib.sha256()
        for block in iter(lambda: stream.read(1024*1024), b''):
            sha.update(block)
        if sha.hexdigest() != KERNEL_SHA256:
            raise ValueError('unexpected BSP checksum')
        stream.seek(0)
        directory = segment_directory(stream)
        start_s, stop_s = [(Fraction(t) - 2451545) * 86400 for t in metadata['interval']]
        bucket_s = metadata['bucket_days'] * 86400
        n_buckets = math.ceil((stop_s - start_s) / bucket_s)
        records = {}
        chains = {}
        for oid, target in CORE_TARGETS:
            chain = []
            while target:
                parent, first, last = directory[target]
                if target not in records:
                    records[target] = record_bounds(stream, first, last, (start_s, stop_s))
                chain.append(target)
                target = parent
            chains[oid] = chain
        count = 0
        for bucket, payload in db.execute('SELECT bucket,payload FROM real_buckets ORDER BY bucket'):
            if bucket != count or bucket >= n_buckets:
                raise ValueError('unexpected SQLite bucket sequence')
            left = start_s + bucket*bucket_s
            right = min(left + bucket_s, stop_s)
            link_boxes = {}
            for target, (starts, stops, bounds) in records.items():
                active = bounds[bisect_left(stops, left):bisect_right(starts, right)]
                link_boxes[target] = [(min if i % 2 == 0 else max)(edge) for i, edge in enumerate(zip(*active))]
            stored = list(struct.iter_unpack('>6d', payload))
            if len(stored) != len(metadata['targets']):
                raise ValueError('unexpected SQLite payload')
            for (oid, chain), box in zip(chains.items(), stored):
                for axis in range(3):
                    lo = sum(link_boxes[target][2*axis] for target in chain)
                    hi = sum(link_boxes[target][2*axis+1] for target in chain)
                    if not Fraction(box[2*axis]) <= lo <= hi <= Fraction(box[2*axis+1]):
                        raise ValueError(f'box misses exact polynomial bound: bucket {bucket}, {oid}, axis {axis}')
            count += 1
        if count != n_buckets:
            raise ValueError('missing SQLite bucket')
        return {'buckets': count, 'body_boxes': count*len(chains), 'coordinate_intervals': count*len(chains)*3,
                'segments': len(records), 'overlapping_spk_records': sum(len(r[0]) for r in records.values())}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('--bsp', type=Path, default=Path(__file__).resolve().parents[1] / MODEL['asset'])
    args = parser.parse_args()
    print(json.dumps(verify(args.path, args.bsp)))
