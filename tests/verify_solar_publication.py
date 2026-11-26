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


def verify(base, inventory_path, accepted_ids):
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
    assert len(rows) == page['total'] == publication['supported_ids_total']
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
    for label, epoch in epochs.items():
        # 5e9 km centered at the Sun encloses all planetary systems in this
        # inventory throughout the verified dates.
        q = dict(anchor='sun', dx=0, dy=0, dz=0, radius=5e9, **epoch, **pin)
        discovery = get(prefix + '/nearby', **q)
        epoch['evaluated_jd_tdb'] = discovery['jd_tdb']
        assert discovery['revision'] == pin['revision']
        assert discovery['temporal_revision'] == pin['temporal_revision']
        assert discovery['registry_revision'] == registry_revision
        candidate_members = {}
        for sector in discovery['sectors']:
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
    timings = {}
    for path, samples in metrics.items():
        delays = sorted(pair[0] for pair in samples)
        timings[path] = {'requests': len(samples), 'bytes': sum(pair[1] for pair in samples),
                         'max_bytes': max(pair[1] for pair in samples),
                         'p95_ms': delays[math.ceil(len(samples)*.95)-1],
                         'p99_ms': delays[math.ceil(len(samples)*.99)-1]}
    return {'health': health, 'source_inventory_sha256': sha256(inventory_bytes).hexdigest(),
            'published': len(rows), 'epochs': epochs, 'models': list(models.values()), 'pin': pin,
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
    args = parser.parse_args()
    if args.omit_id:
        inventory_ids = {row['id'] for row in json.loads(args.inventory.read_bytes())['bodies']}
        assert set(args.omit_id) <= inventory_ids, set(args.omit_id) - inventory_ids
        accepted = inventory_ids - set(args.omit_id)
    else:
        accepted = CORE if args.core_only else set(args.accepted_ids)
    result = verify(args.base, args.inventory, accepted)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(f"Verified {result['published']} bodies, {len(result['epochs'])} dates, report {args.report}")
