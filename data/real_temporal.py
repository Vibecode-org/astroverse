"""Immutable, checksum-bound requested-time solar sector envelopes.

Each B-tree leaf contains exactly one time bucket in registry order. Its Merkle
path authenticates the selected bytes against the publication revision without
reading bounds for other dates. Generated values and solver output are in km.
"""
import argparse
from collections import Counter
from contextlib import ExitStack
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import time

import numpy as np

from data import de440_bounds
from data.asset_paths import ASSET_ROOT
from data.ephemeris import KERNEL_PATH, contract
from data.source_registry import KERNEL_SHA256, MODEL, REGISTRY

CORE_IDS = ('sun', 'earth', 'moon', 'mercury', 'venus')
OBJECTS = tuple(REGISTRY.targets)
TARGETS = tuple(REGISTRY.targets.values())


def _sector_ids():
    system_counts = Counter()
    for oid in OBJECTS:
        if oid in CORE_IDS:
            yield 'solar:' + oid
            continue
        row = REGISTRY.object(oid)
        system = row['parent_id'] if row['kind'] == 'moon' else oid
        shard = system_counts[system] // 64
        yield f'solar:{system}:{shard}'
        system_counts[system] += 1


SECTORS = tuple(_sector_ids())
SECTOR_COUNTS = Counter(SECTORS)
SECTOR_ORDINALS = {sid: [n for n, assigned in enumerate(SECTORS) if sid == assigned]
                   for sid in SECTOR_COUNTS}
EXPECTED_MEMBERS = tuple((oid, n, SECTORS[n]) for n, oid in enumerate(OBJECTS))
EXPECTED_SECTORS = tuple(sorted(SECTOR_COUNTS.items()))
if len(SECTOR_COUNTS) > 16:
    raise ValueError('physical sector count exceeds admission budget')
EXTRA_CENTERS = tuple(REGISTRY.object(oid) for oid in OBJECTS if oid not in CORE_IDS)
DEFAULT_PATH = ASSET_ROOT / 'data' / 'runtime' / (
    'temporal.sqlite' if OBJECTS == CORE_IDS else f'temporal-{REGISTRY.revision}.sqlite'
)
BUCKET = struct.Struct('>' + '6d' * len(TARGETS))
PROFILE = 'real-five' if OBJECTS == CORE_IDS else 'real-solar'
# Fixed verified 30-year profile, minimum bucket width 1 day. At most 10,958
# SHA leaves and <22,000 nodes (704 kB digest bytes, plus Python containers).
MAX_BUCKETS = 10_958
COORDINATES = contract()
SCHEMA = '''
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE sectors(id TEXT PRIMARY KEY,object_count INTEGER NOT NULL);
CREATE TABLE bodies(id TEXT PRIMARY KEY,n INTEGER UNIQUE NOT NULL,sector_id TEXT NOT NULL);
CREATE INDEX members ON bodies(sector_id,n);
CREATE TABLE real_buckets(bucket INTEGER PRIMARY KEY,payload BLOB NOT NULL,proof BLOB NOT NULL);
'''
SOURCE_SCHEMA = '''
CREATE TABLE source_models(id TEXT PRIMARY KEY,record TEXT NOT NULL);
CREATE TABLE source_bodies(id TEXT PRIMARY KEY,model_id TEXT NOT NULL,search TEXT NOT NULL,record TEXT NOT NULL);
'''


def _spec(days):
    if type(days) is not int or not 1 <= days <= MAX_BUCKETS:
        raise ValueError('invalid real envelope bucket width')
    spec = {'schema': 2, 'profile': PROFILE, 'count': len(OBJECTS),
            'revision': COORDINATES['revision'], 'registry_revision': REGISTRY.revision,
            'coordinates': COORDINATES, 'algorithm': de440_bounds.ALGORITHM,
            'interval': MODEL['tdb_jd_interval'], 'bucket_days': days,
            'targets': [[oid, target] for oid, target in zip(OBJECTS, TARGETS)], 'layout': 'big-endian-f64/merkle-sha256-v1'}
    if OBJECTS != CORE_IDS:
        spec['schema'] = 3
        spec['sector_assignment'] = list(SECTORS)
        spec['algorithm'] += '+spk-chain-record-interval/1'
    return spec


def _bucket_count(spec):
    start, stop = spec['interval']
    return math.ceil((stop - start) / spec['bucket_days'])


def _digest(data):
    return hashlib.sha256(data).digest()


def _revision(spec, root):
    encoded = json.dumps(spec, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    family = 'de440s' if spec['profile'] == 'real-five' else 'solar'
    return f'temporal-{family}-' + _digest(encoded + root).hex()


def _leaf(bucket, payload):
    return _digest(b'\x00' + struct.pack('>I', bucket) + payload)


def _parent(left, right):
    return _digest(b'\x01' + left + right)


def _check_box(box):
    if (not all(math.isfinite(value) for value in box)
            or any(box[i] > box[i+1] for i in (0, 2, 4))):
        raise ValueError('invalid real envelope bounds')


def _asset_models():
    return {mid: REGISTRY.model(mid) for mid in dict.fromkeys(row['model_id'] for row in EXTRA_CENTERS)}


def _verify_assets(models):
    pinned = {KERNEL_PATH: KERNEL_SHA256}
    pinned.update((ASSET_ROOT / model['asset'], model['sha256']) for model in models.values())
    for path, expected in pinned.items():
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError(f'{path.name} checksum mismatch')


def _extra_bounds(metadata):
    if not EXTRA_CENTERS:
        return []
    from data.spk_provider import SPKKernel

    start, stop = metadata['interval']
    days = metadata['bucket_days']
    edges = [start + i * days for i in range(_bucket_count(metadata))] + [stop]
    models = _asset_models()
    with ExitStack() as loaded:
        kernels, shared_bounds = {}, {}
        payload = []
        remaining = Counter((row['model_id'], tuple(link)) for row in EXTRA_CENTERS for link in row['chain'])
        for row in EXTRA_CENTERS:
            mid = row['model_id']
            if mid not in kernels:
                model = models[mid]
                kernel = SPKKernel(ASSET_ROOT / model['asset'], model['sha256'])
                loaded.callback(kernel.close)
                kernels[mid] = kernel
            kernel = kernels[mid]
            chain = kernel.chain(row['chain'], start, stop)
            payload.append(kernel.bounds(chain, edges, shared_bounds))
            for pair in chain:
                remaining[mid, pair] -= 1
                if remaining[mid, pair] == 0:
                    del shared_bounds[kernel, pair]
    return payload


def _source_bodies():
    for oid in OBJECTS:
        body = REGISTRY.object(oid)
        yield oid, body['model_id'], f"{oid} {body['name']}".casefold(), json.dumps(body, allow_nan=False)


def _source_models():
    for model_id in dict.fromkeys(row[1] for row in _source_bodies()):
        yield model_id, json.dumps(REGISTRY.model(model_id), allow_nan=False)


def source_page(db, metadata, offset, limit, query):
    rows = db.execute('''SELECT s.id,s.model_id,s.record FROM bodies b
        JOIN source_bodies s ON s.id=b.id WHERE instr(s.search,?)>0
        ORDER BY b.n LIMIT ? OFFSET ?''', (query.casefold(), limit + 1, offset)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    objects = [json.loads(record) for _, _, record in rows]
    mids = list(dict.fromkeys(row[1] for row in rows))
    models = [json.loads(db.execute('SELECT record FROM source_models WHERE id=?', (mid,)).fetchone()[0])
              for mid in mids]
    if (any(obj != REGISTRY.object(row[0]) or obj['model_id'] != row[1] for row, obj in zip(rows, objects))
            or any(model != REGISTRY.model(mid) for mid, model in zip(mids, models))):
        raise ValueError('invalid solar source registry')
    return {'version': 'sources/1', 'profile': 'solar-verified', 'revision': metadata['registry_revision'],
            'objects': objects, 'models': models, 'total': metadata['count'],
            'next_offset': offset + limit if more else None}


def _fill(db, metadata, metrics):
    buckets = _bucket_count(metadata)
    if buckets > MAX_BUCKETS:
        raise ValueError('DE440s publication exceeds build bucket budget')
    started = time.perf_counter()
    db.executemany('INSERT INTO sectors VALUES (?,?)', SECTOR_COUNTS.items())
    db.executemany('INSERT INTO bodies VALUES (?,?,?)',
                   ((oid, n, SECTORS[n]) for n, oid in enumerate(OBJECTS)))
    if EXTRA_CENTERS:
        db.executemany('INSERT INTO source_models VALUES (?,?)', _source_models())
        db.executemany('INSERT INTO source_bodies VALUES (?,?,?,?)', _source_bodies())
    generated = iter(de440_bounds.iter_bounds(bucket_days=metadata['bucket_days'], metrics=metrics))
    extra = _extra_bounds(metadata)
    leaves = []
    for bucket in range(buckets):
        values = []
        for target in TARGETS[:len(CORE_IDS)]:
            item = next(generated, None)
            if item is None or item[:2] != (bucket, target) or len(item[2]) != 6:
                raise ValueError('incomplete or misidentified DE440s envelope')
            _check_box(item[2])
            values.extend(item[2])
        for bounds in extra:
            lower, upper = bounds[bucket]
            box = tuple(value for pair in zip(lower, upper) for value in pair)
            _check_box(box)
            values.extend(box)
        payload = BUCKET.pack(*values)
        db.execute("INSERT INTO real_buckets VALUES (?,?,X'')", (bucket, payload))
        leaves.append(_leaf(bucket, payload))
    if next(generated, None) is not None:
        raise ValueError('unexpected DE440s envelope')

    # At an odd level duplicate its last node. The leaf hash includes the bucket
    # number; placing a valid payload/proof at another date cannot authenticate.
    metrics['generate_and_write_seconds'] = time.perf_counter() - started
    proof_started = time.perf_counter()
    levels = [leaves]
    while len(levels[-1]) > 1:
        nodes = levels[-1]
        levels.append([_parent(nodes[i], nodes[min(i+1, len(nodes)-1)])
                       for i in range(0, len(nodes), 2)])
    for bucket in range(buckets):
        i = bucket
        siblings = []
        for level in levels[:-1]:
            siblings.append(level[min(i ^ 1, len(level)-1)])
            i //= 2
        db.execute('UPDATE real_buckets SET proof=? WHERE bucket=?', (b''.join(siblings), bucket))
    root = levels[-1][0]
    metadata['temporal_revision'] = _revision(metadata, root)
    metadata['bounds_root'] = root.hex()
    metrics['proofs_seconds'] = time.perf_counter() - proof_started
    metrics['buckets'] = buckets
    metrics['merkle_nodes'] = sum(map(len, levels))


@lru_cache(maxsize=16)
def _expected_header(days, bounds_root):
    # Repeated requests parse the DB metadata, but hash/construct the canonical
    # model descriptor only once per publication. Replacements get a new key.
    if not isinstance(bounds_root, str) or len(bounds_root) != 64:
        raise ValueError('invalid DE440s envelope root')
    root = bytes.fromhex(bounds_root)
    if root.hex() != bounds_root:
        raise ValueError('invalid DE440s envelope root')
    spec = _spec(days)
    return dict(spec, bounds_root=bounds_root, temporal_revision=_revision(spec, root))


def validate_header(db, metadata):
    if metadata != _expected_header(metadata['bucket_days'], metadata['bounds_root']):
        raise ValueError('incompatible DE440s temporal publication')
    members = db.execute('SELECT id,n,sector_id FROM bodies ORDER BY n LIMIT ?', (len(OBJECTS) + 1,))
    sectors = db.execute('SELECT id,object_count FROM sectors ORDER BY id LIMIT ?', (len(SECTOR_COUNTS) + 1,))
    if (tuple(map(tuple, members)) != EXPECTED_MEMBERS
            or tuple(map(tuple, sectors)) != EXPECTED_SECTORS):
        raise ValueError('invalid DE440s sector membership')


def _unpack(metadata, bucket, payload, proof):
    depth = (_bucket_count(metadata) - 1).bit_length()
    if (not isinstance(payload, bytes) or len(payload) != BUCKET.size
            or not isinstance(proof, bytes) or len(proof) != depth * 32):
        raise ValueError('invalid DE440s bucket size')
    node = _leaf(bucket, payload)
    index = bucket
    for offset in range(0, len(proof), 32):
        sibling = proof[offset:offset+32]
        node = _parent(sibling, node) if index & 1 else _parent(node, sibling)
        index //= 2
    if node.hex() != metadata['bounds_root']:
        raise ValueError('DE440s envelope checksum mismatch')
    boxes = np.frombuffer(payload, dtype='>f8').reshape(-1, 6)
    if not np.isfinite(boxes).all() or (boxes[:, ::2] > boxes[:, 1::2]).any():
        raise ValueError('invalid real envelope bounds')
    return boxes


def validate_all(db, metadata):
    validate_header(db, metadata)
    if EXTRA_CENTERS:
        source_bodies = db.execute('SELECT * FROM source_bodies ORDER BY id LIMIT ?', (len(OBJECTS)+1,))
        source_models = db.execute('SELECT * FROM source_models ORDER BY id LIMIT 129')
        if ([tuple(row) for row in source_bodies] != sorted(_source_bodies())
                or [tuple(row) for row in source_models] != sorted(_source_models())):
            raise ValueError('invalid persisted solar source registry')
    count = 0
    for bucket, payload, proof in db.execute('SELECT bucket,payload,proof FROM real_buckets ORDER BY bucket'):
        if bucket != count or bucket >= _bucket_count(metadata):
            raise ValueError('invalid DE440s bucket sequence')
        _unpack(metadata, bucket, payload, proof)
        count += 1
    if count != _bucket_count(metadata):
        raise ValueError('incomplete DE440s bucket publication')


def candidates(db, metadata, center, radius, jd):
    bucket = math.floor((jd - metadata['interval'][0]) / metadata['bucket_days'])
    row = db.execute('SELECT payload,proof FROM real_buckets WHERE bucket=?', (bucket,)).fetchone()
    if row is None:
        raise ValueError('missing DE440s bucket')
    boxes = _unpack(metadata, bucket, *row)
    # Query cube encloses the requested sphere, including tangencies.
    lower_query = [math.nextafter(value - radius, -math.inf) for value in center]
    upper_query = [math.nextafter(value + radius, math.inf) for value in center]
    selected = []
    for sid, ordinals in SECTOR_ORDINALS.items():
        group = boxes[ordinals]
        lower = group[:, ::2].min(axis=0)
        upper = group[:, 1::2].max(axis=0)
        if (lower <= upper_query).all() and (upper >= lower_query).all():
            selected.append({'id': sid, 'object_count': len(ordinals),
                             'min': lower.tolist(), 'max': upper.tolist()})
    return selected


def build_real(path, *, bucket_days=None, only_missing=False, metrics=None):
    """Stage, validate and atomically switch the real index under its writer lock."""
    from data.temporal_index import _publish
    _verify_assets(_asset_models())
    metadata = _spec(de440_bounds.BUCKET_DAYS if bucket_days is None else bucket_days)
    metrics = {} if metrics is None else metrics
    schema = SCHEMA + (SOURCE_SCHEMA if EXTRA_CENTERS else '')
    return _publish(path, metadata, lambda db: _fill(db, metadata, metrics), metrics, schema=schema,
                    validate=validate_all, only_missing=only_missing, expected_profile=PROFILE)


def ensure_real_file(path=None):
    from data.temporal_index import TemporalIndex
    selected = os.environ.get('ASTROVERSE_REAL_TEMPORAL_PATH') if path is None else None
    target = Path(selected or path or DEFAULT_PATH)
    if not selected and not target.exists():
        return build_real(target, only_missing=True)
    # Even a fixed-origin empty query must only advertise this model when its
    # pinned coefficients are available. This full-file check runs at startup.
    _verify_assets(_asset_models())
    index = TemporalIndex(target, expected_profile=PROFILE)
    with index.snapshot() as snapshot:
        if snapshot.db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('invalid DE440s temporal SQLite integrity')
        validate_all(snapshot.db, snapshot.metadata)
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['build', 'verify'])
    parser.add_argument('path', type=Path)
    parser.add_argument('--bucket-days', type=int, default=de440_bounds.BUCKET_DAYS)
    args = parser.parse_args()
    if args.operation == 'build':
        index = build_real(args.path, bucket_days=args.bucket_days)
    else:
        if not args.path.is_file():
            parser.error('verification requires an existing publication')
        index = ensure_real_file(args.path)
    print(index.metadata['temporal_revision'])


if __name__ == '__main__':
    main()
