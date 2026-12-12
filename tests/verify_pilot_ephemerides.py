"""Audit the pilot against CSPICE, optionally through the running HTTP API."""
import argparse
from contextlib import closing
from hashlib import file_digest
import json
import math
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import numpy as np

from data.source_registry import MODEL as DE440S
from data.spk_provider import J2000, SECONDS_PER_DAY, SPKChain, SPKKernel

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'data' / 'ephemeris'
# 1 mm is about 16 binary64 spacings at 500 million km. This leaves room
# for operation ordering in the reader while requiring sub-metre agreement.
TOLERANCE_KM = 1e-6


def around(jd):
    return [math.nextafter(jd, -math.inf), jd, math.nextafter(jd, math.inf)]


def tdb(jd):
    whole = math.floor(jd)
    return SimpleNamespace(whole=whole, tdb_fraction=jd-whole)


def et_to_jd(epoch):
    return J2000 + float(epoch) / SECONDS_PER_DAY


def query(base, route, expected=200, **params):
    path = route if route.startswith('/api/') else '/api/positions/v1/' + route
    try:
        with urlopen(base.rstrip('/') + path + '?' + urlencode(params), timeout=10) as response:
            assert response.status == expected, (route, params, response.status)
            return json.load(response)
    except HTTPError as exc:
        if exc.code != expected:
            raise
        return json.load(exc)


def http_tests(base, oid, target, oracle, lower, upper, seams):
    path = 'objects/' + oid
    dates = [lower, 2458849.5, 2461300.5, math.nextafter(upper, -math.inf)]
    dates.extend(jd for seam in seams for jd in around(seam) if lower <= jd < upper)
    maximum = 0.
    sector = None
    for jd in dates:
        result = query(base, path, jd_tdb=jd)
        body, = result['objects']
        assert body['id'] == oid and body['target'] == target and body['status'] == 'computed', body
        error = math.dist(oracle(jd), body['position'])
        assert error <= TOLERANCE_KM, (oid, jd, error)
        maximum = max(maximum, error)
        sector = result['sector']
    for jd in (math.nextafter(lower, -math.inf), upper):
        query(base, path, expected=422, jd_tdb=jd)
    for at, valid in (('2000-01-01T00:00:00Z', True), ('2027-06-27T23:59:59.999999Z', True),
                      ('1999-12-31T23:59:59.999999Z', False), ('2027-06-28T00:00:00Z', False)):
        result = query(base, path, expected=200 if valid else 422, at=at)
        if valid:
            # The returned JD is rounded to binary64, while the UTC solver
            # receives split time. One ULP at 350 days from J2000 and beyond
            # is 40.3 microseconds, < 1.7 m at 40 km/s even at a full ULP.
            error = math.dist(oracle(result['jd_tdb']), result['objects'][0]['position'])
            assert error < .002, (oid, at, error)

    test_date = seams[0]
    center = oracle(test_date)
    # Fixed box at one epoch. Verify both directions independently with
    # CSPICE, and require only completeness since swept boxes permit extras.
    days = [test_date - 40, test_date - 1, test_date, test_date + 1, test_date + 40]
    radius = 4_000_000.
    actual_inside, selected = [], []
    for jd in days + days[::-1]:
        manifest = query(base, 'nearby', anchor='sun', jd_tdb=jd, ox=center[0], oy=center[1],
                         oz=center[2], dx=0, dy=0, dz=0, radius=radius)
        candidates = {item['id'] for item in manifest['sectors']}
        inside = math.dist(center, oracle(jd)) <= radius
        present = sector in candidates
        assert not inside or present, (oid, jd, sector, candidates)
        actual_inside.append(inside)
        selected.append(present)
    assert any(actual_inside) and not all(actual_inside), (oid, actual_inside)
    assert selected == selected[::-1] and not all(selected), (oid, selected)
    for jd in around(test_date):
        position = oracle(jd)
        # Shift along X and derive the actual floating point radius from the
        # stored coordinates. This is a genuine mathematically tangent query.
        ox = position[0] + 1000.
        details = query(base, 'nearby', anchor='sun', jd_tdb=jd, ox=ox, oy=position[1],
                        oz=position[2], dx=0, dy=0, dz=0, radius=abs(ox-position[0]))
        assert sector in {item['id'] for item in details['sectors']}, (oid, jd, details)
    empty = query(base, 'nearby', anchor='sun', jd_tdb=test_date, ox=9e12, oy=9e12, oz=9e12,
                  dx=0, dy=0, dz=0, radius=0)
    assert empty['sectors'] == []
    return {'raw_tdb_http_vectors': len(dates), 'max_tdb_http_error_km': maximum,
            'utc_boundary_requests': 4, 'unsupported_tdb_requests': 2,
            'spatial_boundary_cases': 14, 'true_membership_forward_and_back': actual_inside,
            'candidate_membership_forward_and_back': selected}


def verify_baseline_http(base):
    fixture = json.loads((ROOT / 'tests' / 'fixtures' / 'horizons_centers.json').read_text())
    dated_samples = {}
    for body in fixture['samples']:
        for row in body['rows']:
            dated_samples.setdefault(row['jd_tdb'], {})[body['id']] = body['target'], row['position']
    distances = []
    for jd, reference in dated_samples.items():
        result = query(base, 'sectors/solar:verified', jd_tdb=jd)
        assert {row['id'] for row in result['objects']} == reference.keys()
        for row in result['objects']:
            target, expected = reference[row['id']]
            assert row['target'] == target
            distances.append(math.dist(row['position'], expected))
    assert len(distances) == 100 and max(distances) <= fixture['tolerance_km']
    gaps = ['moon-s-2005-s-1', 'moon-s-2009-s-1']
    for oid in gaps:
        for jd in (2451544.5, 2458849.5, math.nextafter(2462502.5, -math.inf)):
            object_row, = query(base, 'objects/' + oid, jd_tdb=jd)['objects']
            assert object_row['id'] == oid and object_row['status'] == 'unknown'
            assert object_row['position'] is None and object_row['reason'] == 'no_verified_ephemeris'
    return {'horizons_vectors': len(distances), 'max_difference_km': max(distances),
            'tolerance_km': fixture['tolerance_km'], 'null_coverage_checks': 3*len(gaps)}


def check_published_boxes(registry, oid, model, edges, boxes):
    """The SQLite R-tree must round outward and preserve every time window."""
    assert registry.model(model['id'])['sha256'] == model['sha256']
    with registry.connection() as db:
        rows = db.execute('''SELECT start,stop,min_x,min_y,min_z,max_x,max_y,max_z
            FROM envelopes JOIN bounds USING(rowid) WHERE sector_id=? ORDER BY start''',
                          ('physical:' + oid,)).fetchall()
    assert len(rows) == len(boxes)
    for i, (start, stop, *bounds) in enumerate(rows):
        assert (start, stop) == (edges[i], edges[i+1])
        lo, hi = boxes[i]
        assert all(bounds[:3] <= lo) and all(hi <= bounds[3:]), (oid, i)
    return len(rows)


def verify(manifest_paths, base=None, publication=None):
    import spiceypy as spice

    report = {'oracle': 'CSPICE spkgeo, geometric, J2000, SSB; pinned DE440s + same Horizons kernel',
              'spiceypy': spice.__version__, 'cspice': spice.tkvrsn('TOOLKIT'),
              'tolerance_km': TOLERANCE_KM, 'absolute_uncertainty': None, 'assets': {}}
    fixtures = {}
    if publication:
        from data.physical_publication import verify_publication
        registry = verify_publication(publication)
        report['registry_revision'] = registry.revision
    base_kernel = ASSETS / 'de440s.bsp'
    with base_kernel.open('rb') as stream:
        report['de440s_sha256'] = file_digest(stream, 'sha256').hexdigest()
    assert report['de440s_sha256'] == DE440S['sha256'], 'unexpected DE440s checksum'
    for manifest_path in manifest_paths:
        for row in json.loads(manifest_path.read_text())['records']:
            body, model = row['body'], row['model']
            oid, target = body['id'], body['target']
            assert row['coverage'] == [DE440S['tdb_jd_interval']], (oid, row['coverage'])
            lower, upper = DE440S['tdb_jd_interval']
            asset = manifest_path.parent / model['asset']
            with closing(SPKKernel(base_kernel, report['de440s_sha256'])) as primary, closing(
                    SPKKernel(asset, model['sha256'])) as secondary:
                try:
                    spice.furnsh(str(base_kernel))
                    handle = spice.spklef(str(asset))
                    intervals = spice.spkcov(str(asset), target)
                    assert spice.wncard(intervals) == 1
                    first, last = spice.wnfetd(intervals, 0)
                    assert et_to_jd(first) <= lower < upper <= et_to_jd(last)
                    descriptor_seams, record_seams = set(), set()
                    spice.dafbfs(handle)
                    while spice.daffna():
                        descriptor = spice.dafgs(5)
                        times, numbers = spice.dafus(descriptor, 2, 6)
                        body_code, center, frame, kind, start_word, end_word = map(int, numbers)
                        assert (body_code, center, frame, kind) == (target, 10, 1, 21)
                        dimension, count = map(int, spice.dafgda(handle, end_word-1, end_word))
                        first_epoch = start_word + count * (4 * dimension + 11)
                        descriptor_seams.update(map(et_to_jd, times))
                        record_seams.update(map(et_to_jd, spice.dafgda(handle, first_epoch, first_epoch+count-1)))
                    within = lambda dates: {jd for jd in dates if lower <= jd < upper}
                    descriptor_seams = sorted(jd for jd in descriptor_seams if lower < jd < upper)
                    edges = list(np.arange(lower, upper, 8)) + [upper]
                    span = np.linspace(lower, math.nextafter(upper, -math.inf), 1001)
                    special = within(jd for seam in descriptor_seams for jd in around(seam))
                    special.update([lower, math.nextafter(upper, -math.inf), *span[200:1000:200]])
                    dates = set(span) | special | within(
                        jd for seam in record_seams | set(edges) for jd in around(seam))
                    chain = SPKChain((primary, secondary), body['chain'], lower, upper)
                    boxes = chain.bounds(edges, {})

                    def oracle(jd):
                        et = (jd - J2000) * SECONDS_PER_DAY
                        return spice.spkgeo(target, et, 'J2000', 0)[0][:3].tolist()

                    discrepancy, expected_vectors = 0., []
                    for jd in sorted(dates):
                        expected = oracle(jd)
                        actual = chain.position_km(tdb(jd), {})
                        error = math.dist(expected, actual)
                        assert error <= TOLERANCE_KM, (oid, jd, error)
                        discrepancy = max(discrepancy, error)
                        lo, hi = boxes[min(int((jd-lower)//8), len(boxes)-1)]
                        for position in (expected, actual):
                            assert all((lo <= position) & (position <= hi)), (oid, jd, lo, position, hi)
                        if jd in special:
                            expected_vectors.append([jd, expected])
                    seam_steps = []
                    for jd in descriptor_seams:
                        left, _, right = around(jd)
                        step = math.dist(oracle(left), oracle(right))
                        # The fixed 50 km/s bound exceeds main-belt orbital
                        # speeds. This catches discontinuous source segments
                        # across the approx. 80 microseconds between samples.
                        assert step <= (right-left) * SECONDS_PER_DAY * 50. + TOLERANCE_KM, (oid, jd, step)
                        seam_steps.append(step)
                    for jd in (math.nextafter(lower, -math.inf), upper):
                        try:
                            chain.position_km(tdb(jd), {})
                        except ValueError:
                            continue
                        raise AssertionError((oid, jd, 'unsupported date computed'))
                    result = {'body': oid, 'target': target, 'sha256': model['sha256'],
                              'solution': model['provider_revision'], 'tested_tdb_interval': [lower, upper],
                              'native_tdb_interval': [et_to_jd(first), et_to_jd(last)],
                              'descriptor_seams': descriptor_seams, 'descriptor_seam_step_km': seam_steps,
                              'vectors': len(dates),
                              'max_error_km': discrepancy, 'envelope_pass': True}
                    if publication and registry.model(model['id'])['sha256'] == model['sha256']:
                        result['sqlite_windows'] = check_published_boxes(registry, oid, model, edges, boxes)
                    if base:
                        source = query(base, '/api/sources/v1/objects', id=oid)
                        live, = source['objects']
                        served, = (item for item in source['models'] if item['id'] == live['model_id'])
                        assert live['target'] == target and live['id'] == oid
                        if publication:
                            assert source['revision'] == registry.revision
                        if served['sha256'] == model['sha256']:
                            result['http'] = http_tests(base, oid, target, oracle, lower, upper, descriptor_seams)
                            result['http']['registry_revision'] = source['revision']
                        else:
                            result['http'] = {'active_resource_sha256': served['sha256'], 'tested': False}
                    report['assets'][asset.name] = result
                    fixtures[asset.name] = expected_vectors
                finally:
                    spice.kclear()
    # Historical kernels can coexist with an update in the input list.
    # Require an actually checked active kernel for every requested body.
    for key in (['http'] if base else []) + (['sqlite_windows'] if publication else []):
        assets = report['assets'].values()
        checked = {r['body'] for r in assets if key in r and r.get('http', {}).get('tested') is not False}
        assert checked == {r['body'] for r in assets}, (key, checked)
    if base:
        report['baseline_http'] = verify_baseline_http(base)
    return report, fixtures


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifests', type=Path, nargs='+')
    parser.add_argument('--base')
    parser.add_argument('--publication', type=Path, help='Also verify the active eight-day SQLite envelopes')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--fixtures', type=Path)
    args = parser.parse_args()
    report, fixtures = verify(args.manifests, args.base, args.publication)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    if args.fixtures:
        args.fixtures.write_text(json.dumps(fixtures, indent=2) + '\n')
