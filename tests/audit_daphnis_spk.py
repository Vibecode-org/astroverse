"""Compare the published SAT393 arcs with CSPICE and overlapping Horizons vectors.

Install SpiceyPy 8.4.0 in a separate audit environment before running this CLI.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

import spiceypy as spice


SHA256 = '8b21b3b68e5603006b67cb02197d789afa2e04925c3495363ac16fe180be2e08'
EPOCH = 2451545.0
SECONDS_PER_DAY = 86400


def scan(kernel):
    if hashlib.sha256(kernel.read_bytes()).hexdigest() != SHA256:
        raise ValueError('expected the pinned SAT393 Daphnis file')
    handle = spice.dafopr(str(kernel))
    try:
        spice.dafbfs(handle)
        arcs = []
        while spice.daffna():
            descriptor = spice.dafgs(5)
            target, center, frame, kind, start, end, _, _ = spice.spkuds(descriptor)
            if (target, center, frame, kind) != (635, 699, 1, 17):
                raise ValueError('unexpected SAT393 descriptor')
            arcs.append((descriptor, start, end))
        if len(arcs) != 3:
            raise ValueError('expected three SAT393 arcs')
        joins = []
        for (left, _, end), (right, start, _) in zip(arcs[:-1], arcs[1:], strict=True):
            if start != end:
                raise ValueError('expected a shared boundary')
            _, before, _ = spice.spkpvn(handle, left, start)
            _, after, _ = spice.spkpvn(handle, right, start)
            joins.append({'jd_tdb': EPOCH + start / SECONDS_PER_DAY,
                          'position_difference_km': math.dist(before[:3], after[:3]),
                          'velocity_difference_km_per_s': math.dist(before[3:], after[3:])})
        return joins
    finally:
        spice.dafcls(handle)


def compare(kernel, horizons_file):
    response = horizons_file.read_bytes()
    header, table = response.decode().split('$$SOE', 1)
    if not all(label in header for label in (
        'Target body name: Daphnis (635)', 'Center body name: Saturn (699)',
        'source: sat415_merged_DE437', 'Reference frame : ICRF',
        'Output units    : KM-S', 'GEOMETRIC cartesian states',
    )):
        raise ValueError('expected Horizons SAT415 geometric Saturn-relative vectors')
    spice.furnsh(str(kernel))
    try:
        comparisons = []
        for row in csv.reader(table.split('$$EOE', 1)[0].strip().splitlines()):
            jd_tdb = float(row[0])
            seconds = (jd_tdb - EPOCH) * SECONDS_PER_DAY
            position, _ = spice.spkpos('635', seconds, 'J2000', 'NONE', '699')
            comparisons.append({'jd_tdb': jd_tdb,
                                'residual_km': math.dist(position, map(float, row[2:5]))})
    finally:
        spice.unload(str(kernel))
    return {'response_sha256': hashlib.sha256(response).hexdigest(), 'samples': comparisons}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kernel', type=Path)
    parser.add_argument('--horizons-vectors', type=Path)
    args = parser.parse_args()
    report = {'asset_sha256': SHA256, 'spiceypy': spice.__version__, 'cspice': spice.tkvrsn('TOOLKIT'),
              'same_epoch_descriptor_discontinuities': scan(args.kernel)}
    if args.horizons_vectors is not None:
        report['sat415_horizons_comparison'] = compare(args.kernel, args.horizons_vectors)
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
