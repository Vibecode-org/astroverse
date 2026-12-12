"""Prepare and publish a coherent disk registry, scientific assets, and temporal index."""

import argparse
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory

from data.asset_paths import ASSET_ROOT
from data.bootstrap_catalog import DEFAULT_RUNTIME_PATH, verify_bootstrap
from data.ephemeris import contract
from data.physical_hierarchy import REVISION as HIERARCHY_REVISION
from data.physical_import import (SHA256, add_body, add_visual, add_visual_sources, digest, encoded,
                                  envelope_records, insert_audit, load_import, model_resource, validate_card_binding,
                                  validate_card_ownership, validate_coverage)
from data.physical_registry import DiskSourceRegistry, PROFILE, SCHEMA, SCHEMA_VERSION, connect_readonly, read_metadata
from data.publication import RevisionConflict, fsync_directory, publication_lock
from data.runtime_catalog import DiskCatalog
from data.source_registry import MODEL, REGISTRY
from data.spatial_temporal import SPATIAL_SCHEMA, insert_envelope


BOOTSTRAP_ROOT = ASSET_ROOT / 'data' / 'physical'
DEFAULT_ROOT = ASSET_ROOT / 'data' / 'runtime' / 'physical'
POINTER_FORMAT = 'astroverse-physical-publication/1'
ALGORITHM = 'swept-sector-rtree/1'
POINTER_LIMIT = 2048
CORE_IDS = ('sun', 'earth', 'moon', 'mercury', 'venus')
REGISTRY_TABLES = (
    ('source_audits', 'id'), ('source_models', 'id'), ('source_bodies', 'n'),
    ('source_identifiers', 'namespace,identifier'), ('source_aliases', 'alias'),
    ('source_coverage', 'body_id,start'), ('visual_sources', 'id'), ('physical_visuals', 'id'),
)


def _read_pointer(root):
    with (root / 'CURRENT').open('rb') as stream:
        data = stream.read(POINTER_LIMIT + 1)
    if len(data) > POINTER_LIMIT:
        raise ValueError('physical pointer exceeds size budget')
    pointer = json.loads(data)
    if (not isinstance(pointer, dict)
            or pointer.keys() != {'format', 'database_sha256', 'registry_revision', 'temporal_revision'}
            or not all(isinstance(value, str) for value in pointer.values())
            or pointer['format'] != POINTER_FORMAT
            or not SHA256.fullmatch(pointer['database_sha256'])
            or not SHA256.fullmatch(pointer['registry_revision'])
            or not pointer['temporal_revision'].startswith('temporal-physical-')
            or not SHA256.fullmatch(pointer['temporal_revision'].removeprefix('temporal-physical-'))):
        raise ValueError('invalid physical publication pointer')
    return pointer


def _database_path(root, pointer):
    return root / 'revisions' / (pointer['database_sha256'] + '.sqlite')


def _open(root, pointer):
    registry = DiskSourceRegistry(_database_path(root, pointer), asset_root=root / 'assets')
    if any(registry.metadata[key] != pointer[key] for key in ('registry_revision', 'temporal_revision')):
        raise ValueError('physical pointer is incompatible with its registry')
    return registry


def open_publication(root=DEFAULT_ROOT):
    """Pin a complete committed revision. Existing paths stay readable across updates."""
    root = Path(root).resolve()
    return _open(root, _read_pointer(root))


def _fsync_file(path):
    with path.open('rb') as stream:
        os.fsync(stream.fileno())


def _copy_immutable(source, target, expected):
    if target.exists():
        if digest(target) != expected:
            raise ValueError(f'damaged previously installed resource {target.name}')
        return
    with NamedTemporaryFile(dir=target.parent, prefix='staging-', delete=False) as stream:
        staging = Path(stream.name)
    try:
        shutil.copyfile(source, staging)
        if digest(staging) != expected:
            raise ValueError(f'resource checksum mismatch: {source.name}')
        staging.chmod(0o644)
        _fsync_file(staging)
        os.replace(staging, target)
        fsync_directory(target.parent)
    finally:
        staging.unlink(missing_ok=True)


def _write_pointer(root, pointer):
    stream = NamedTemporaryFile(dir=root, prefix='pointer-', delete=False)
    staging = Path(stream.name)
    try:
        with stream:
            stream.write(encoded(pointer).encode() + b'\n')
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.replace(staging, root / 'CURRENT')
        fsync_directory(root)
    finally:
        staging.unlink(missing_ok=True)


def _directories(root):
    root.mkdir(parents=True, exist_ok=True)
    for name in ('revisions', 'assets'):
        (root / name).mkdir(exist_ok=True)
    fsync_directory(root.parent)
    fsync_directory(root)


def _hash_rows(db, descriptors, initial=None):
    result = hashlib.sha256() if initial is None else initial
    for query, label in descriptors:
        result.update(label.encode() + b'\n')
        for row in db.execute(query):
            result.update(encoded(tuple(row)).encode() + b'\n')
    return result


def _registry_revision(db):
    return _hash_rows(db, [(f'SELECT * FROM {table} ORDER BY {order}', table)
                           for table, order in REGISTRY_TABLES]).hexdigest()


def _temporal_revision(db, registry_revision, days, algorithm):
    header = hashlib.sha256(encoded([registry_revision, days, algorithm]).encode())
    state = _hash_rows(db, [
        ('SELECT id,object_count FROM sectors ORDER BY id', 'sectors'),
        ('SELECT id,n,sector_id FROM bodies ORDER BY n', 'members'),
        ('''SELECT e.sector_id,e.bucket,e.start,e.stop,b.min_x,b.max_x,b.min_y,b.max_y,
                   b.min_z,b.max_z,b.min_t,b.max_t FROM envelopes e JOIN bounds b USING(rowid)
                   ORDER BY e.sector_id,e.bucket,e.start''', 'bounds')], header)
    return 'temporal-physical-' + state.hexdigest()


def _integrity(db):
    if (db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'
            or db.execute('PRAGMA foreign_key_check').fetchone() is not None
            or db.execute("SELECT rtreecheck('bounds')").fetchone()[0] != 'ok'
            or db.execute('SELECT count(*) FROM bounds').fetchone() != db.execute('SELECT count(*) FROM envelopes').fetchone()
            or db.execute('''SELECT 1 FROM sectors s WHERE s.object_count NOT BETWEEN 1 AND 128
                OR s.object_count != (SELECT count(*) FROM bodies b WHERE b.sector_id=s.id) LIMIT 1''').fetchone()
            or db.execute('''SELECT 1 FROM source_bodies s LEFT JOIN bodies b ON b.id=s.id
                WHERE (s.model_id IS NULL) != (b.id IS NULL) LIMIT 1''').fetchone()):
        raise ValueError('inconsistent physical publication')


def _verify_assets(registry, staged_assets=None):
    # Base assets are also pinned by the legacy registry. Full verification is
    # intentionally outside request service, in publication and startup work.
    assets = {}
    staged_assets = staged_assets or {}
    for model in registry.models():
        expected = model['sha256']
        path = staged_assets.get(expected) or registry.asset_path(model)
        previous = assets.setdefault(path, expected)
        if previous != expected:
            raise ValueError('incompatible versions for one SPK path')
    for path, expected in assets.items():
        if digest(path) != expected:
            raise ValueError(f'{path.name} checksum mismatch')


def verify_publication(root=DEFAULT_ROOT):
    root = Path(root).resolve()
    pointer = _read_pointer(root)
    registry = _open(root, pointer)
    if digest(registry.path) != pointer['database_sha256']:
        raise ValueError('physical database checksum mismatch')
    _verify_assets(registry)
    with registry.connection() as db:
        _integrity(db)
        if (registry.revision != _registry_revision(db)
                or registry.metadata['temporal_revision'] != _temporal_revision(
                    db, registry.revision, registry.metadata['bucket_days'], registry.metadata['algorithm'])):
            raise ValueError('physical semantic revision mismatch')
    return registry


def ensure_publication(root=DEFAULT_ROOT, bootstrap=BOOTSTRAP_ROOT):
    """Install a checked offline release into a clean or existing runtime volume."""
    root, bootstrap = Path(root).resolve(), Path(bootstrap).resolve()
    _directories(root)
    with publication_lock(root / 'CURRENT'):
        if not (root / 'CURRENT').exists():
            shipped = verify_publication(bootstrap)
            pointer = _read_pointer(bootstrap)
            for model in shipped.models():
                if model['asset'].startswith('sha256:'):
                    name = model['sha256'] + '.bsp'
                    _copy_immutable(shipped.asset_root / name, root / 'assets' / name, model['sha256'])
            _copy_immutable(shipped.path, _database_path(root, pointer), pointer['database_sha256'])
            _write_pointer(root, pointer)
            return _open(root, pointer)
        return verify_publication(root)


def _solar_card_crosswalk():
    descriptors = json.loads((ASSET_ROOT / 'data' / 'ephemeris' / 'solar-card-identities.json').read_text())
    cards = {}
    ids = set()
    for oid, target, card_id in descriptors['cards']:
        body = REGISTRY.object(oid)
        if body is None or body['target'] != target or oid in ids or card_id in cards:
            raise ValueError('invalid baseline catalog identity crosswalk')
        cards[card_id] = (oid, target, body['kind'], body.get('parent_id'))
        ids.add(oid)
    return descriptors, cards


def _baseline_card_links():
    descriptors, cards = _solar_card_crosswalk()
    links = {}
    with connect_readonly(ASSET_ROOT / 'data' / 'bootstrap' / 'catalog.sqlite') as catalog:
        for card_id, (oid, _, kind, parent) in cards.items():
            record = catalog.execute('SELECT payload FROM objects WHERE id=?', (card_id,)).fetchone()
            if record is None:
                raise ValueError('invalid baseline catalog identity crosswalk')
            card = json.loads(record[0])
            if card['kind'] != kind or card['scale'] != 'solar' or card.get('parent') != parent:
                raise ValueError('baseline catalog card has incompatible identity')
            links[oid] = {'card_id': card_id, 'aliases': sorted(set(filter(None, (card_id, card['name'], card.get('latin')))))}
    audit = {'checked_at': descriptors['checked_at'], 'inventory_url': descriptors['source_url'],
             'linked_cards': len(links)}
    return links, audit


def _bootstrap_baseline(db, baseline_path):
    from data import real_temporal
    from data.solar_visuals import read as read_visuals

    baseline = real_temporal.ensure_real_file(baseline_path)
    card_links, card_audit = _baseline_card_links()
    with baseline.snapshot() as snapshot:
        spec = snapshot.metadata
        days = spec['bucket_days']
        audit = insert_audit(db, {
            'checked_at': '2026-11-18', 'inventory_url': 'https://ssd.jpl.nasa.gov/sats/discovery.html',
            'selection': 'Pinned geometric Solar System centers verified in the previous 463-center publication.',
            'gaps': ['Daphnis (NAIF 635)', 'S/2009 S 1 (IAUC 9091)'],
            'previous_temporal_revision': spec['temporal_revision'],
            'catalog_card_crosswalk': card_audit,
        })
        full = MODEL['tdb_jd_interval']
        start, stop = full
        for oid in REGISTRY.targets:
            row = {**REGISTRY.object(oid), **card_links.get(oid, {})}
            model = REGISTRY.model(row['model_id'])
            db.execute('INSERT OR IGNORE INTO source_models VALUES (?,?)', (model['id'], encoded(model)))
            add_body(db, row, [full], audit, model)
        audit = insert_audit(db, {
            'checked_at': '2026-11-18', 'inventory_url': 'https://ssd.jpl.nasa.gov/sats/discovery.html',
            'selection': 'The two identified Saturn satellites without accepted requested-time models.',
            'gaps': [
                {'id': 'moon-s-2005-s-1', 'uncovered_tdb': full, 'reason': 'SAT393 arc discontinuities. Direct Horizons availability stops before JD TDB 2458135.5; no active model accepted.'},
                {'id': 'moon-s-2009-s-1', 'uncovered_tdb': full, 'reason': 'No verified JPL target or requested-time source. Separate from S/2009 S 2.'},
            ],
        })
        for oid, name, target, reference, alias, gap in (
                ('moon-s-2005-s-1', 'Daphnis', 635, '8524', 'S/2005 S 1', 'SAT393 and source handoff need validation'),
                ('moon-s-2009-s-1', 'S/2009 S 1', None, '9091', 'S2009_S1', 'no verified requested-time source')):
            add_body(db, {'id': oid, 'target': target, 'identity_type': 'body_center', 'model_id': None,
                         'name': name, 'kind': 'moon', 'color': '#c6c5c3', 'parent_id': 'saturn',
                         'aliases': [alias, name], 'identifiers': {'IAUC': reference}, 'gaps': [{'tdb_jd': full, 'reason': gap}]},
                     [], audit, None)
        db.executemany('INSERT INTO sectors VALUES (?,?)', snapshot.db.execute('SELECT id,object_count FROM sectors'))
        db.executemany('INSERT INTO bodies VALUES (?,?,?)', snapshot.db.execute('SELECT id,n,sector_id FROM bodies'))
        for bucket, raw, proof in snapshot.db.execute('SELECT bucket,payload,proof FROM real_buckets ORDER BY bucket'):
            boxes = real_temporal._unpack(spec, bucket, raw, proof)
            lower_t = start + bucket * days
            upper_t = min(stop, lower_t + days)
            for sid, ordinals in real_temporal.SECTOR_ORDINALS.items():
                group = boxes[ordinals]
                lower = group[:, ::2].min(axis=0)
                upper = group[:, 1::2].max(axis=0)
                insert_envelope(db, sid, bucket, lower_t, upper_t,
                                tuple(float(value) for pair in zip(lower, upper) for value in pair))
    visuals = read_visuals()
    add_visual_sources(db, visuals['sources'])
    db.executemany('INSERT INTO physical_visuals VALUES (?,?)', ((row['id'], encoded(row)) for row in visuals['objects']))
    return days


def _card_catalog_path():
    mode = os.environ.get('ASTROVERSE_CATALOG_MODE', 'offline')
    selected = os.environ.get('ASTROVERSE_SECTOR_PATH', '').strip()
    if mode not in {'offline', 'published'} or (mode == 'published' and not selected):
        raise ValueError('physical card validation requires an offline or explicitly selected catalog')
    if selected:
        return Path(selected)
    if DEFAULT_RUNTIME_PATH.exists() or DEFAULT_RUNTIME_PATH.is_symlink():
        return DEFAULT_RUNTIME_PATH
    return ASSET_ROOT / 'data' / 'bootstrap' / 'catalog.sqlite'


def _apply_import(db, import_path, candidate_dir):
    assets, manifest = load_import(import_path)
    audit = insert_audit(db, manifest['source'])
    add_visual_sources(db, manifest.get('visual_sources', []))
    affected = set()
    declared = {}
    changed_models = set()
    resources = {}
    bindings = []
    for record in manifest['records']:
        if record.keys() - {'body', 'model', 'coverage', 'visual'} or not {'body', 'model', 'coverage'} <= record.keys():
            raise ValueError('invalid physical record')
        body, model = record['body'], record['model']
        # Existing baseline sector membership and audited source bytes are pinned.
        if body['id'] in REGISTRY.targets or (body['target'] is not None and db.execute('''
                SELECT 1 FROM source_bodies b JOIN bodies m USING(id)
                WHERE b.target=? AND m.sector_id LIKE 'solar:%' LIMIT 1''', (body['target'],)).fetchone()):
            raise ValueError('base solar models require a new verified baseline release')
        if model is not None:
            model, resource = model_resource(model, assets)
            mid = model['id']
            if body['model_id'] != mid or (mid in declared and declared[mid] != model):
                raise ValueError('ambiguous declared model')
            declared[mid] = model
            existing = db.execute('SELECT record FROM source_models WHERE id=?', (mid,)).fetchone()
            if existing is not None:
                before = json.loads(existing[0])
                if not before['asset'].startswith('sha256:'):
                    raise ValueError('cannot replace a baseline scientific asset')
                if before != model:
                    changed_models.add(mid)
            sha = model['sha256']
            staged = resources.setdefault(sha, candidate_dir / (sha + '.bsp'))
            _copy_immutable(resource, staged, sha)
            db.execute('INSERT INTO source_models VALUES (?,?) ON CONFLICT(id) DO UPDATE SET record=excluded.record',
                       (mid, encoded(model)))
        coverage = validate_coverage(record['coverage'], model is not None)
        oid, _ = add_body(db, body, coverage, audit, model)
        if oid in REGISTRY.targets:
            raise ValueError('cannot merge into a pinned baseline identity')
        if body.get('card_id') is not None:
            bindings.append((oid, body['card_id']))
        affected.add(oid)
        if 'visual' in record:
            visual = record['visual']
            if visual is not None and visual['id'] == body['id']:
                visual = dict(visual, id=oid)
            add_visual(db, oid, body['target'], visual)
    db.execute('DELETE FROM source_audits WHERE id NOT IN (SELECT DISTINCT audit_id FROM source_bodies)')
    # Model definitions used as constituent links remain available independently
    # of a direct body binding. Unreferenced historical definitions are retained.
    if changed_models:
        impacted = changed_models.copy()
        for mid, value in db.execute('SELECT id,record FROM source_models'):
            if changed_models.intersection(json.loads(value).get('chain_assets', [])):
                impacted.add(mid)
        for mid in impacted:
            affected.update(row[0] for row in db.execute('SELECT id FROM source_bodies WHERE model_id=?', (mid,)))
    return affected, resources, bindings


def _assert_parents(db, affected):
    for oid in affected:
        seen = set()
        child = oid
        while child is not None:
            if child in seen:
                raise ValueError('cyclic physical parent graph')
            seen.add(child)
            row = db.execute('SELECT parent_id FROM source_bodies WHERE id=?', (child,)).fetchone()
            if row is None:
                raise ValueError('missing physical parent')
            child = row[0]


def _pilot_card_crosswalk(solar_cards):
    # Trust only the shipped crosswalk, never aliases in an incoming manifest.
    path = ASSET_ROOT / 'data' / 'ephemeris' / 'pilot-card-identities.json'
    cards = {}
    for card_id, oid, target, mpc, kind, card_kind in json.loads(path.read_text())['cards']:
        if card_id in cards or card_id in solar_cards:
            raise ValueError('ambiguous pilot card identity')
        cards[card_id] = (oid, target, mpc, kind, card_kind)
    return cards


def _assert_card_bindings(db, bindings):
    if not bindings:
        return
    _, solar_cards = _solar_card_crosswalk()
    pilot_cards = _pilot_card_crosswalk(solar_cards)
    bootstrap = ASSET_ROOT / 'data' / 'bootstrap' / 'catalog.sqlite'
    verify_bootstrap(bootstrap, release=bootstrap.with_name('release.json'))
    with DiskCatalog(_card_catalog_path()).snapshot() as catalog, connect_readonly(bootstrap) as reference:
        catalog.db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 256 * 1024)
        for oid, card_id in bindings:
            validate_card_binding(db, catalog, reference, solar_cards, pilot_cards, oid, card_id)
    validate_card_ownership(db, {card_id for _, card_id in bindings})


def _update_envelopes(db, root, days, affected, staged_assets):
    registry = DiskSourceRegistry(db, {'profile': PROFILE, 'schema': SCHEMA_VERSION, 'registry_revision': '',
                                       'coordinates': {}}, root / 'assets')
    for oid in sorted(affected):
        sid = f'physical:{oid}'
        db.execute('DELETE FROM bounds WHERE rowid IN (SELECT rowid FROM envelopes WHERE sector_id=?)', (sid,))
        db.execute('DELETE FROM envelopes WHERE sector_id=?', (sid,))
        db.execute('DELETE FROM bodies WHERE id=?', (oid,))
        db.execute('DELETE FROM sectors WHERE id=?', (sid,))
        row = registry.object(oid)
        if row['model_id'] is None:
            continue
        n = db.execute('SELECT n FROM source_bodies WHERE id=?', (oid,)).fetchone()[0]
        db.execute('INSERT INTO sectors VALUES (?,1)', (sid,))
        db.execute('INSERT INTO bodies VALUES (?,?,?)', (oid, n, sid))
        for bucket, start, stop, box in envelope_records(registry, row, days, staged_assets):
            insert_envelope(db, sid, bucket, start, stop, box)


def _set_metadata(db, registry_revision, days):
    count = db.execute('SELECT count(*) FROM bodies').fetchone()[0]
    identity_count = db.execute('SELECT count(*) FROM source_bodies').fetchone()[0]
    revision = f'positions1-{registry_revision}-{HIERARCHY_REVISION}'
    coordinates = contract()
    coordinates.update(revision=revision, source='NASA/JPL DE440s, planetary SPKs and Horizons small-body SPKs',
                       source_url='https://ssd.jpl.nasa.gov/', supported_ids=list(CORE_IDS), supported_ids_total=count)
    metadata = {'schema': SCHEMA_VERSION, 'profile': PROFILE, 'count': count, 'identity_count': identity_count,
                'revision': revision, 'registry_revision': registry_revision, 'coordinates': coordinates,
                'algorithm': ALGORITHM, 'interval': MODEL['tdb_jd_interval'], 'bucket_days': days,
                'temporal_revision': _temporal_revision(db, registry_revision, days, ALGORITHM)}
    db.execute('DELETE FROM metadata')
    db.executemany('INSERT INTO metadata VALUES (?,?)', ((key, encoded(value)) for key, value in metadata.items()))
    return metadata


def publish(root=DEFAULT_ROOT, *, import_path=None, baseline=None, expected_revision=None):
    """Stage and verify a delta, then switch the single active revision pointer."""
    root = Path(root).resolve()
    _directories(root)
    with publication_lock(root / 'CURRENT'):
        active = _read_pointer(root) if (root / 'CURRENT').exists() else None
        if active is not None and baseline is not None:
            raise ValueError('baseline is only accepted for a new publication root')
        if active is None and baseline is None:
            raise ValueError('first publication requires a verified baseline temporal DB')
        if expected_revision is not None and (active is None or active['registry_revision'] != expected_revision):
            raise RevisionConflict('active physical registry changed before import')
        with TemporaryDirectory(prefix='staging-', dir=root) as directory:
            staging = Path(directory) / 'candidate.sqlite'
            if active is not None:
                previous = _database_path(root, active)
                if digest(previous) != active['database_sha256']:
                    raise ValueError('active physical database checksum mismatch')
                shutil.copyfile(previous, staging)
            with closing(sqlite3.connect(staging)) as db:
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('PRAGMA journal_mode=DELETE')
                if active is None:
                    db.executescript(SCHEMA + SPATIAL_SCHEMA)
                    days = _bootstrap_baseline(db, baseline)
                else:
                    days = read_metadata(db)['bucket_days']
                affected, resources, bindings = (_apply_import(db, import_path, Path(directory))
                                                  if import_path is not None else (set(), {}, []))
                _assert_parents(db, affected)
                _assert_card_bindings(db, bindings)
                registry_revision = _registry_revision(db)
                if active is not None and registry_revision == active['registry_revision']:
                    previous = _open(root, active)
                    _verify_assets(previous)
                    return previous, False
                _update_envelopes(db, root, days, affected, resources)
                metadata = _set_metadata(db, registry_revision, days)
                _verify_assets(DiskSourceRegistry(db, metadata, root / 'assets'), resources)
                _integrity(db)
                db.commit()
            pointer = {'format': POINTER_FORMAT, 'database_sha256': digest(staging), 'registry_revision': registry_revision,
                       'temporal_revision': metadata['temporal_revision']}
            for sha, asset in resources.items():
                _copy_immutable(asset, root / 'assets' / asset.name, sha)
            _copy_immutable(staging, _database_path(root, pointer), pointer['database_sha256'])
            result = _open(root, pointer)
            _write_pointer(root, pointer)
            return result, True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(os.environ.get('ASTROVERSE_PHYSICAL_PATH') or DEFAULT_ROOT))
    commands = parser.add_subparsers(dest='command', required=True)
    prepare = commands.add_parser('publish')
    prepare.add_argument('--baseline', type=Path, help='verified legacy temporal DB for a new publication')
    prepare.add_argument('--import', type=Path, dest='import_path', help='explicit source manifest, omitted records are retained')
    prepare.add_argument('--expect-revision')
    commands.add_parser('verify')
    install = commands.add_parser('install')
    install.add_argument('--bootstrap', type=Path, default=BOOTSTRAP_ROOT)
    arguments = parser.parse_args()
    if arguments.command == 'publish':
        registry, changed = publish(arguments.root, import_path=arguments.import_path, baseline=arguments.baseline,
                                    expected_revision=arguments.expect_revision)
    elif arguments.command == 'install':
        registry, changed = ensure_publication(arguments.root, arguments.bootstrap), None
    else:
        registry, changed = verify_publication(arguments.root), None
    print(encoded({'changed': changed, 'database': str(registry.path), 'registry_revision': registry.revision,
                   'temporal_revision': registry.metadata['temporal_revision'], 'count': len(registry.targets),
                   'identity_count': registry.metadata['identity_count']}))


if __name__ == '__main__':
    main()
