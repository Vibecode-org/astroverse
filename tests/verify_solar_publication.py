"""Check every published solar center through the ordinary HTTP entry points."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import urlopen


START_UTC = '2000-01-01T00:00:00+00:00'
STOP_UTC = '2027-06-28T00:00:00+00:00'
START_TDB = 2451544.5
STOP_TDB = 2462502.5
CORE = {'sun', 'earth', 'moon', 'mercury', 'venus'}


def pilot_identities(paths):
    identities = {}
    for path in paths:
        manifest = json.loads(path.read_bytes())
        assert manifest['format'] == 'astroverse-physical-import/1', path
        for record in manifest['records']:
            body = record['body']
            identity = {'geometric_center_target_id': body['target'], 'parent_id': body['parent_id']}
            assert identities.setdefault(body['id'], identity) == identity, body
    return identities


def compare_centers(previous, epochs, checks):
    assert previous['epochs'] == epochs
    bodies = previous['bodies']
    assert len({body['id'] for body in bodies}) == len(bodies) == previous['published'] > 0
    for body in bodies:
        assert checks[body['id']] == body, body['id']


def verify(base, inventory_path, accepted_ids, *, registry_extension=False, pilot_manifests=(),
           expected_sectors=None, previous=None):
    metrics = {}

    def get(path, expected_status=200, **query):
        started = time.perf_counter()
        url = base + path + ('?' + urlencode(query) if query else '')
        try:
            response = urlopen(url, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read(262145)
            assert response.status == expected_status, (url, response.status, raw[:300])
        assert len(raw) <= 262144, (url, len(raw))
        group = path.rsplit('/', 1)[0] if '/sectors/' in path or '/objects/' in path else path
        metrics.setdefault(group, []).append((1000 * (time.perf_counter() - started), len(raw)))
        return json.loads(raw)

    inventory_bytes = inventory_path.read_bytes()
    inventory = json.loads(inventory_bytes)
    expected = {body['id']: body for body in inventory['bodies']}
    pilots = pilot_identities(pilot_manifests)
    assert not expected.keys() & pilots.keys(), pilots
    expected.update(pilots)
    accepted_ids = accepted_ids | pilots.keys()
    registry_url = '/api/sources/v1/objects'
    prefix = '/api/positions/v1'
    health = get('/api/health')
    publication = get(prefix + '/contract')
    registry_revision = get(registry_url, limit=1)['revision']
    pin = {key: publication[key] for key in ('revision', 'temporal_revision')}
    rows = {}
    models = {}
    offset = 0
    while offset is not None:
        page = get(registry_url, limit=128, offset=offset, revision=registry_revision)
        for row in page['objects']:
            assert row['id'] not in rows, row
            rows[row['id']] = row
        models.update((model['id'], model) for model in page['models'])
        offset = page['next_offset']
        assert offset is None or offset == len(rows), page
    assert len(rows) == page['total']
    identity_count = len(rows)
    center_count = sum(row['model_id'] is not None for row in rows.values())
    if registry_extension:
        assert center_count == publication['supported_ids_total']
        for oid in expected.keys() - accepted_ids:
            assert rows[oid]['model_id'] is None
        if pilots:
            assert rows.keys() == expected.keys()
            assert center_count == len(accepted_ids)
        rows = {oid: row for oid, row in rows.items() if oid in accepted_ids}
    else:
        assert len(rows) == publication['supported_ids_total']
        assert CORE <= rows.keys() <= expected.keys()
    assert rows.keys() == accepted_ids, (accepted_ids - rows.keys(), rows.keys() - accepted_ids)

    checks = {}
    for oid, row in rows.items():
        body = expected[oid]
        assert row['target'] == body['geometric_center_target_id'] and row['identity_type'] == 'body_center', (oid, row)
        search = get(registry_url, q=oid, revision=registry_revision)
        assert row in search['objects'], (oid, search)
        assert row['model_id'] in models, row
        parent = body['parent_id']
        if 'parent_id' in row or oid not in CORE:
            assert row.get('parent_id') == parent, (oid, row, parent)
        if parent:
            assert parent in rows, (oid, parent)
        checks[oid] = {'id': oid, 'target': row['target'], 'model_id': row['model_id'],
                       'parent_id': parent, 'search': 'pass', 'epochs': {}}
        if 'chain' in row:
            checks[oid]['chain'] = row['chain']

    epochs = {
        'utc_start': {'at': START_UTC},
        'tdb_start': {'jd_tdb': START_TDB},
        'horizons_2020': {'jd_tdb': 2458849.5},
        'horizons_2026': {'jd_tdb': 2461350.5},
        'horizons_last': {'jd_tdb': 2462502.4999},
        'selected': {'at': '2024-04-08T18:17:00+00:00'},
        'now': {'at': datetime.now(timezone.utc).isoformat(timespec='seconds')},
        'tdb_before_end': {'jd_tdb': math.nextafter(STOP_TDB, -math.inf)},
    }

    if previous is not None:
        # Replay the same UTC instant, including the first run's live sample.
        epochs['now']['at'] = previous['epochs']['now']['at']

    def discover(q):
        if not registry_extension:
            result = get(prefix + '/nearby', **q)
            return result, result['sectors']
        # Broad phase uses an enclosing cube. Cover it with eight inclusive
        # child cubes when admission rejects the parent's sector count.
        from itertools import product

        candidates = {}
        accepted_manifest = None
        pending = [((0, 0, 0), q['radius'], 0)]
        while pending:
            center, radius, depth = pending.pop()
            args = dict(q, dx=center[0], dy=center[1], dz=center[2], radius=radius,
                        ox=0, oy=0, oz=0)
            try:
                result = get(prefix + '/nearby', **args)
            except AssertionError as exc:
                _, status, body = exc.args[0]
                assert status == 413 and depth < 6, (args, status, body)
                assert b'temporal_candidate_overflow' in body, body
                half = radius / 2
                pending.extend((tuple(value + delta*half for value, delta in zip(center, signs)), half, depth+1)
                               for signs in product((-1, 1), repeat=3))
                continue
            assert len(result['sectors']) <= 16
            accepted_manifest = result
            candidates.update((sector['id'], sector) for sector in result['sectors'])
        return accepted_manifest, candidates.values()

    def dense_boundary(q, sectors):
        # The fixed SSB cube first intersects a box at its L-infinity distance.
        assert publication['temporal_selection']['max_sectors'] == 16
        ranked = sorted((max(0, *item['min'], *(-x for x in item['max'])), item['id'])
                        for item in sectors)
        assert ranked[15][0] < ranked[16][0], ranked
        args = dict(q, ox=0, oy=0, oz=0, radius=(ranked[15][0]+ranked[16][0])/2)
        result = get(prefix + '/nearby', **args)
        ids = sorted(item['id'] for item in result['sectors'])
        assert ids == sorted(oid for _, oid in ranked[:16]), ids
        args['radius'] = ranked[16][0]
        overflow = get(prefix + '/nearby', 413, **args)
        assert overflow['detail']['code'] == 'temporal_candidate_overflow'
        return {'accepted': len(ids), 'first_overflow_radius_km': args['radius'], 'overflow_status': 413}

    sector_counts, dense = {}, {}
    for label, epoch in epochs.items():
        # 5e9 km centered at the Sun encloses all planetary systems in this
        # inventory throughout the verified dates.
        q = dict(anchor='sun', dx=0, dy=0, dz=0, radius=5e9, **epoch, **pin)
        discovery, sectors = discover(q)
        sector_counts[label] = len(sectors)
        if expected_sectors is not None:
            assert sector_counts[label] == expected_sectors, (label, sector_counts)
            if registry_extension and expected_sectors > 16:
                dense[label] = dense_boundary(q, sectors)
        epoch['evaluated_jd_tdb'] = discovery['jd_tdb']
        assert discovery['revision'] == pin['revision']
        assert discovery['temporal_revision'] == pin['temporal_revision']
        assert discovery['registry_revision'] == registry_revision
        candidate_members = {}
        for sector in sectors:
            assert 0 < sector['object_count'] <= 128
            frame = get(prefix + '/sectors/' + quote(sector['id'], safe=':'), **epoch, **pin)
            for key in ('revision', 'temporal_revision', 'registry_revision', 'jd_tdb', 'evaluated_at'):
                assert frame[key] == discovery[key], (label, sector['id'], key)
            hierarchy = frame['hierarchy']
            assert hierarchy['version'] == 'physical-hierarchy/1'
            assert hierarchy['revision'] == pin['revision'] and hierarchy['jd_tdb'] == frame['jd_tdb']
            assert len(frame['objects']) == sector['object_count']
            offsets = {body['id']: body['offset_km'] for body in hierarchy['bodies']}
            for row in frame['objects']:
                oid, position = row['id'], row['position']
                if registry_extension and not pilots and oid not in rows:
                    continue
                assert oid in rows and oid not in candidate_members
                assert row['status'] == 'computed' and row['target'] == rows[oid]['target']
                if accepted_ids != CORE:
                    assert row['model_id'] == rows[oid]['model_id']
                assert len(position) == 3 and all(map(math.isfinite, position))
                assert position == offsets[oid], (oid, label)
                candidate_members[oid] = row
                checks[oid]['epochs'][label] = position
        assert candidate_members.keys() == rows.keys(), (label, rows.keys() - candidate_members.keys())
        if label in ('selected', 'now'):
            for oid, row in candidate_members.items():
                result = get(prefix + '/objects/' + quote(oid, safe=''), **epoch, **pin)
                assert result['objects'] == [row], (label, oid)
            omitted_probes = (expected.keys() - rows.keys()) if accepted_ids != CORE else inventory['blockers']
            for oid in omitted_probes:
                result = get(prefix + '/objects/' + quote(oid, safe=''), **epoch, **pin)
                assert result['objects'][0]['position'] is None, (label, oid)
        if label == 'selected':
            alias = get(prefix + '/sectors/solar:verified', **epoch, **pin)
            assert {row['id']: row for row in alias['objects']} == {oid: candidate_members[oid] for oid in CORE}

    get(prefix + '/nearby', 422, anchor='sun', dx=0, dy=0, dz=0, radius=0, at=STOP_UTC)
    get(prefix + '/objects/earth', 422, jd_tdb=STOP_TDB)
    get(prefix + '/objects/earth', 409, jd_tdb=START_TDB, temporal_revision='stale')
    snapshot_error = get('/api/spatial/v1/nearby', 422, at=START_UTC, x=0, y=0, z=0,
                         radius=0, scale='local', frame='equatorial')
    assert 'at' in str(snapshot_error['detail']), snapshot_error
    unknown = get(prefix + '/objects/unverified-astroverse-probe', jd_tdb=START_TDB)
    assert unknown['objects'][0]['position'] is None
    if previous is not None:
        compare_centers(previous, epochs, checks)
    timings = {}
    for path, samples in metrics.items():
        delays = sorted(pair[0] for pair in samples)
        timings[path] = {'requests': len(samples), 'bytes': sum(pair[1] for pair in samples),
                         'max_bytes': max(pair[1] for pair in samples),
                         'p95_ms': delays[math.ceil(len(samples)*.95)-1],
                         'p99_ms': delays[math.ceil(len(samples)*.99)-1]}
    return {'health': health, 'source_inventory_sha256': sha256(inventory_bytes).hexdigest(),
            'published': len(rows), 'registry_identities': identity_count, 'registry_centers': center_count,
            'dense_boundary': dense, 'unchanged_centers': previous['published'] if previous is not None else None,
            'sectors_per_epoch': sector_counts, 'epochs': epochs, 'models': list(models.values()), 'pin': pin,
            'registry_revision': registry_revision, 'bodies': list(checks.values()),
            'omitted_ids': sorted(expected.keys() - rows.keys()), 'http': timings}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='http://localhost:5173')
    parser.add_argument('--inventory', type=Path, default=Path('docs/reports/solar_system_acceptance.json'))
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument('--core-only', action='store_true')
    scope.add_argument('--accepted-ids', nargs='+')
    scope.add_argument('--omit-id', nargs='+', help='Explicit inventory IDs excluded for missing coverage')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--registry-extension', action='store_true', help='Check baseline centers inside an expanded publication')
    parser.add_argument('--pilot-manifest', type=Path, action='append', default=[],
                        help='Also verify every declared pilot body and require the complete disk inventory')
    parser.add_argument('--expected-sectors', type=int)
    parser.add_argument('--compare-report', type=Path, help='Replay prior Now and require identical prior XYZ and identities')
    args = parser.parse_args()
    if args.pilot_manifest and not args.registry_extension:
        parser.error('--pilot-manifest requires --registry-extension')
    if args.omit_id:
        inventory_ids = {row['id'] for row in json.loads(args.inventory.read_bytes())['bodies']}
        assert set(args.omit_id) <= inventory_ids, set(args.omit_id) - inventory_ids
        accepted = inventory_ids - set(args.omit_id)
    else:
        accepted = CORE if args.core_only else set(args.accepted_ids)
    result = verify(args.base, args.inventory, accepted, registry_extension=args.registry_extension,
                    pilot_manifests=args.pilot_manifest, expected_sectors=args.expected_sectors,
                    previous=json.loads(args.compare_report.read_bytes()) if args.compare_report else None)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(f"Verified {result['published']} bodies, {len(result['epochs'])} dates, report {args.report}")
