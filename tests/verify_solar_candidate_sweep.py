"""Offline QA against the installed 463-body SQLite/SPK publication."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import resource
from tempfile import TemporaryDirectory
import time

import spiceypy as spice

from data import ephemeris, real_temporal as temporal
from data.source_registry import REGISTRY, SOLAR_REGISTRY_PATH


def descriptors(filename):
    handle = spice.dafopr(str(filename))
    result = defaultdict(list)
    spice.dafbfs(handle)
    while spice.daffna():
        descriptor = spice.dafgs(5)
        interval, identity = spice.dafus(descriptor, 2, 6)
        target, center, frame = map(int, identity[:3])
        assert frame == 1
        result[center, target].append((interval, descriptor))
    return handle, result


def coordinates(handle, links, chain, et):
    vectors = []
    for center, target in chain:
        descriptor = next(desc for (lower, upper), desc in reversed(links[center, target])
                          if lower <= et <= upper)
        frame, vector, actual_center = spice.spkpvn(handle, descriptor, et)
        assert frame == 1 and actual_center == center
        vectors.append(vector[:3])
    return tuple(map(math.fsum, zip(*vectors)))


def verify(scratch, inventory, omitted):
    lower, upper = temporal.MODEL['tdb_jd_interval']
    step = temporal.de440_bounds.BUCKET_DAYS
    buckets = math.ceil((upper-lower) / step)
    core = {10: ((0, 10),), 199: ((0, 1), (1, 199)), 299: ((0, 2), (2, 299)),
            399: ((0, 3), (3, 399)), 301: ((0, 3), (3, 301))}
    start = time.perf_counter()
    index_path = scratch / 'temporal.sqlite'
    index = temporal.build_real(index_path)
    built = time.perf_counter()
    reopened = temporal.ensure_real_file(index_path)
    assert reopened.metadata == index.metadata
    verified_at = time.perf_counter()
    expected = json.loads(inventory.read_bytes())['bodies']
    assert omitted <= {row['id'] for row in expected}
    assert {row['id']: row['geometric_center_target_id'] for row in expected if row['id'] not in omitted} == REGISTRY.targets
    handles, oracles = {}, {}
    for oid, target in REGISTRY.targets.items():
        row = REGISTRY.object(oid)
        model = REGISTRY.model(row['model_id'])
        filename = Path(model['asset']).resolve()
        if filename not in handles:
            handles[filename] = descriptors(filename)
        oracles[oid] = (*handles[filename], row.get('chain') or core[target])
    engine = ephemeris.Ephemeris()
    worst, vectors, candidate_checks, tangent_checks = 0., 0, 0, 0
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    dates = [{'jd_tdb': (lower+i*step+min(upper,lower+(i+1)*step))/2} for i in range(buckets)]
    dates += [{'jd_tdb': value} for value in (lower, 2458849.5, 2461350.5, math.nextafter(upper, -math.inf))]
    dates += [{'at': utc} for utc in ('2000-01-01T00:00:00Z', '2024-04-08T18:17:00Z', now, '2027-06-27T23:59:59.999999Z')]
    try:
        with index.snapshot() as snap:
            pages = [temporal.source_page(snap.db, snap.metadata, offset, 128, '')
                     for offset in range(0, len(REGISTRY.targets), 128)]
            found = [row['id'] for page in pages for row in page['objects']]
            assert len(found) == len(set(found)) == len(REGISTRY.targets) and set(found) == REGISTRY.targets.keys()
            assert all(snap.object(oid) is None for oid in omitted)
            assert all(row['position'] is None for row in engine.evaluate(jd_tdb=lower, ids=omitted)['objects'])
            sectors = {oid: snap.object(oid)['sector_id'] for oid in found}
            for no, date in enumerate(dates):
                frame = engine.evaluate(**date)
                jd = frame['jd_tdb']
                et = (jd-2451545)*86400
                bucket = math.floor((jd-lower)/step)
                record = snap.db.execute('SELECT payload,proof FROM real_buckets WHERE bucket=?', (bucket,)).fetchone()
                boxes = temporal._unpack(snap.metadata, bucket, *record)
                for row, box in zip(frame['objects'], boxes, strict=True):
                    oid = row['id']
                    native = coordinates(*oracles[oid], et)
                    actual = row['position']
                    worst = max(worst, math.dist(native, actual))
                    assert worst <= .003
                    assert all(lo <= x <= hi and lo <= y <= hi
                               for lo, x, y, hi in zip(box[::2], native, actual, box[1::2])), oid
                    if no >= buckets:
                        assert sectors[oid] in {s['id'] for s in snap.candidates(actual, 0, jd)}
                        candidate_checks += 1
                        shifted = [actual[0] + 1234.5, actual[1], actual[2]]
                        radius = abs(shifted[0] - actual[0])
                        assert sectors[oid] in {s['id'] for s in snap.candidates(shifted, radius, jd)}
                        tangent_checks += 1
                    vectors += 1
    finally:
        engine.close()
        for handle, _ in handles.values():
            spice.dafcls(handle)
    return dict(accepted=len(REGISTRY.targets), sectors=len(temporal.SECTOR_COUNTS),
                max_members=max(temporal.SECTOR_COUNTS.values()), dates=len(dates), vectors=vectors,
                max_cspice_delta_km=worst, zero_radius_selection_checks=candidate_checks,
                tangent_selection_checks=tangent_checks,
                sqlite_bytes=index_path.stat().st_size, build_seconds=built-start, reopen_seconds=verified_at-built,
                total_seconds=time.perf_counter()-start, peak_rss_native=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                registry_revision=REGISTRY.revision, temporal_revision=index.metadata['temporal_revision'],
                registry_sha256=hashlib.sha256(SOLAR_REGISTRY_PATH.read_bytes()).hexdigest(), actual_now_utc=now)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, default=Path('docs/reports/solar_system_acceptance.json'))
    parser.add_argument('--omit-id', nargs='*', default=[])
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix='astroverse-review-463-') as directory:
        result = verify(Path(directory), args.inventory, set(args.omit_id))
        args.report.write_text(json.dumps(result, indent=2) + '\n')
        print(f"Verified {result['vectors']} vectors and {result['tangent_selection_checks']} tangencies")
