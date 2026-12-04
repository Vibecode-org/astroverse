"""Immutable requested-time candidate publications, separate from snapshot catalogs.

Real DE440s publications select separately indexed body-center envelopes.
Synthetic affine swept envelopes are conservative candidates, never observations.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import math
from pathlib import Path
import os
import sqlite3
import tempfile
import time
from threading import Lock

from data.ephemeris import contract, parse_utc, selection_jd
from data.source_registry import REGISTRY, MODEL
from data.publication import publication_lock, fsync_directory
from data.spatial_temporal import RTREE_SCHEMA, SPATIAL_SCHEMA, candidate_rows, insert_envelope

MAX_SECTORS = 16
MAX_MEMBERS = 128
MAX_BYTES = 256 * 1024
REAL_PROFILES = frozenset(('real-five', 'real-solar'))
DISK_PROFILE = 'real-registry'
EPOCH_JD = 2461041.5
BASE_SCHEMA = '''
PRAGMA journal_mode=DELETE;
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE sectors(id TEXT PRIMARY KEY,object_count INTEGER NOT NULL);
CREATE TABLE bodies(id TEXT PRIMARY KEY,n INTEGER UNIQUE,sector_id TEXT NOT NULL,
 x REAL,y REAL,z REAL,vx REAL,vy REAL,vz REAL);
CREATE INDEX members ON bodies(sector_id,n);
'''
SCHEMA = BASE_SCHEMA + '''
CREATE TABLE envelopes(rowid INTEGER PRIMARY KEY,sector_id TEXT NOT NULL,bucket INTEGER NOT NULL);
''' + RTREE_SCHEMA
_timescale = None
_time_lock = Lock()


def normalize_time(at=None, jd_tdb=None, *, include_selection=False):
    global _timescale
    if (at is None) == (jd_tdb is None):
        raise ValueError('provide exactly one of at (UTC) or jd_tdb (TDB)')
    if at is not None:
        utc = parse_utc(at)
        with _time_lock:
            if _timescale is None:
                from skyfield.api import load
                _timescale = load.timescale(builtin=True)
            t = _timescale.from_datetime(utc)
        jd = float(t.tdb)
        return (jd, utc.isoformat(), selection_jd(t)) if include_selection else (jd, utc.isoformat())
    if not math.isfinite(jd_tdb) or not MODEL['tdb_jd_interval'][0] <= jd_tdb < MODEL['tdb_jd_interval'][1]:
        raise ValueError('TDB Julian date outside supported interval')
    jd = float(jd_tdb)
    return (jd, None, jd) if include_selection else (jd, None)


def synthetic_record(n):
    """Deterministic bounded generator: affine centers; every 128th is unknown."""
    sector = n // MAX_MEMBERS
    offset = n % MAX_MEMBERS
    known = offset != 127
    return (f'synthetic-{n:07d}', n, f'temporal:{sector:07d}',
            (0 if sector < 16 else (sector - 15) * 1_000_000) + (offset - 63.5) * 1000 if known else None,
            0 if known else None,
            (offset % 8 - 3.5) * 1000 if known else None,
            (1 if sector % 2 == 0 else -1) * 100 if known else None,
            (sector % 3 - 1) * 10 if known else None, 0 if known else None)


def _publish(path, metadata, fill, metrics=None, *, schema=SCHEMA, validate=None,
             only_missing=False, expected_profile=None):
    started = time.perf_counter()
    metrics = {} if metrics is None else metrics
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with publication_lock(path):
        if expected_profile and path.exists():
            # Never replace a catalog, synthetic fixture or incompatible DB.
            previous = TemporalIndex(path, expected_profile=expected_profile)
            if only_missing:
                with previous.snapshot() as snapshot:
                    validate(snapshot.db, snapshot.metadata)
                return previous
        fd, temporary = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
        os.close(fd)
        try:
            with closing(sqlite3.connect(temporary)) as db:
                db.executescript(schema)
                fill_started = time.perf_counter()
                fill(db)
                db.executemany('INSERT INTO metadata VALUES (?,?)',
                               ((key, json.dumps(value, separators=(',', ':'), allow_nan=False)) for key, value in metadata.items()))
                if validate is not None:
                    validation_started = time.perf_counter()
                    validate(db, metadata)
                    metrics['semantic_validation_seconds'] = time.perf_counter() - validation_started
                db.commit()
                metrics['fill_seconds'] = time.perf_counter()-fill_started
                integrity_started = time.perf_counter()
                if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('invalid temporal publication')
                metrics['integrity_seconds'] = time.perf_counter()-integrity_started
            publish_started = time.perf_counter()
            with open(temporary, 'rb') as stream:
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            fsync_directory(path.parent)
            metrics['fsync_publish_seconds'] = time.perf_counter()-publish_started
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    result = TemporalIndex(path, expected_profile=expected_profile)
    metrics['total_seconds'] = time.perf_counter()-started
    return result


def build_synthetic(path, count, *, bucket_days=365, metrics=None):
    if type(count) is not int or count < 1 or type(bucket_days) is not int or bucket_days < 1:
        raise ValueError('positive count and bucket_days required')
    specification = {'schema': 1, 'profile': 'synthetic-affine', 'count': count,
                     'bucket_days': bucket_days, 'epoch_jd': EPOCH_JD,
                     'interval': MODEL['tdb_jd_interval'], 'generator': 'affine-lattice/1',
                     'spatial_windows': True}
    revision = 'synthetic-temporal-' + hashlib.sha256(json.dumps(specification, sort_keys=True).encode()).hexdigest()
    coordinates = contract()
    coordinates.update(source='SYNTHETIC affine lattice; no measured astronomy', source_url=None,
                       kernel_sha256=None, revision=revision, supported_ids=[], supported_ids_total=count,
                       validation=None, synthetic=True, accuracy=None,
                       source_epoch=EPOCH_JD, source_epoch_status='synthetic affine model epoch JD TDB',
                       membership='bounded immutable synthetic temporal sectors')
    metadata = {**specification, 'revision': revision, 'temporal_revision': revision,
                'coordinates': coordinates, 'registry_revision': revision.rsplit('-',1)[1]}
    def fill(db):
        db.executemany('INSERT INTO bodies VALUES (?,?,?,?,?,?,?,?,?)', (synthetic_record(n) for n in range(count)))
        start, stop = specification['interval']
        buckets = math.ceil((stop - start) / bucket_days)
        for sector in range(math.ceil(count / MAX_MEMBERS)):
            sid = f'temporal:{sector:07d}'
            rows = db.execute('SELECT x,y,z,vx,vy,vz FROM bodies WHERE sector_id=? ORDER BY n', (sid,)).fetchall()
            db.execute('INSERT INTO sectors VALUES (?,?)', (sid, len(rows)))
            known = [row for row in rows if row[0] is not None]
            if not known:
                continue
            for bucket in range(buckets):
                lower_t = start + bucket * bucket_days
                upper_t = min(stop, lower_t + bucket_days)
                bounds = []
                for axis in range(3):
                    values = [row[axis] + row[axis + 3] * (t - EPOCH_JD)
                              for row in known for t in (lower_t, upper_t)]
                    # Rtree rounds outward again; nextafter covers Python rounding.
                    bounds.extend((math.nextafter(min(values), -math.inf), math.nextafter(max(values), math.inf)))
                insert_envelope(db, sid, bucket, lower_t, upper_t, bounds)
    return _publish(path, metadata, fill, metrics, schema=BASE_SCHEMA + SPATIAL_SCHEMA)


def ensure_real(path=None, registry=REGISTRY):
    if registry.revision == REGISTRY.revision:
        from data.real_temporal import ensure_real_file
        return ensure_real_file(path)
    # Injected test providers have their own registry/solver with no DE440s
    # coefficient bounds. They retain the explicit aggregate sector.
    revision = contract(registry)['revision']
    path = Path(path) if path else Path(tempfile.gettempdir()) / ('astroverse-provider-aggregate-' + registry.revision + '.sqlite')
    expected = 'registry-aggregate'
    if path.exists():
        index = TemporalIndex(path, expected_profile=expected)
        if index.metadata['revision'] != revision:
            raise ValueError('incompatible provider registry')
        return index
    metadata = {'schema': 1, 'profile': expected, 'count': len(registry.targets),
                'revision': revision, 'temporal_revision': 'temporal-provider-' + registry.revision,
                'registry_revision': registry.revision, 'coordinates': contract(registry),
                'interval': MODEL['tdb_jd_interval']}
    def fill(db):
        db.execute('INSERT INTO sectors VALUES (?,?)', ('solar:verified', len(registry.targets)))
        db.executemany('INSERT INTO bodies VALUES (?,?,?,?,?,?,?,?,?)',
                       ((oid, n, 'solar:verified', None, None, None, None, None, None)
                        for n, oid in enumerate(registry.targets)))
    return _publish(path, metadata, fill, expected_profile=expected)


class TemporalIndex:
    def __init__(self, path, *, expected_profile=None, registry=None):
        self.expected_profile = expected_profile
        self.registry = registry
        self.path = Path(path).resolve()
        with self.snapshot() as snapshot:
            self.metadata = snapshot.metadata

    @contextmanager
    def snapshot(self):
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            # Also bound individual cells before sqlite materializes malformed
            # metadata, bucket payloads or member ids into Python memory.
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BYTES)
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA cache_size=-2048')
            db.execute('BEGIN')
            snapshot = TemporalSnapshot(db, self.registry)
            if self.expected_profile and snapshot.metadata['profile'] != self.expected_profile:
                raise ValueError('incompatible selected temporal publication')
            yield snapshot


class TemporalSnapshot:
    def __init__(self, db, registry=None):
        self.db = db
        self.registry = registry
        self._registry_view = None
        rows = db.execute('SELECT key,value FROM metadata LIMIT 33').fetchall()
        if len(rows) > 32:
            raise ValueError('temporal metadata budget exceeded')
        self.metadata = {row[0]: json.loads(row[1]) for row in rows}
        if self.metadata.get('profile') in REAL_PROFILES:
            from data.real_temporal import validate_header
            validate_header(db, self.metadata)
            return
        profile = self.metadata.get('profile')
        schema = 4 if profile == DISK_PROFILE else 1
        if self.metadata.get('schema') != schema or profile not in ('registry-aggregate', 'synthetic-affine', DISK_PROFILE):
            raise ValueError('incompatible temporal publication')
        metadata = self.metadata
        lower, upper = metadata['interval']
        if (type(metadata['count']) is not int or metadata['count'] < 0
                or not all(type(v) in (int,float) and math.isfinite(v) for v in (lower,upper))
                or lower >= upper
                or any(not isinstance(metadata[k],str) or not 1 <= len(metadata[k]) <= 256 for k in ('revision','temporal_revision','registry_revision'))
                or metadata['coordinates']['revision'] != metadata['revision']
                or any(metadata['coordinates'][key] != value for key,value in
                       (('unit','km'),('reference_system','ICRF'),('origin','solar_system_barycenter'),('time_scale','TDB')))):
            raise ValueError('invalid temporal model metadata')
        if profile in ('synthetic-affine', DISK_PROFILE) and (type(metadata['bucket_days']) is not int or metadata['bucket_days'] < 1):
            raise ValueError('invalid temporal bucket width')
        if profile == 'synthetic-affine' and (
                type(metadata['epoch_jd']) not in (int,float) or not math.isfinite(metadata['epoch_jd'])):
            raise ValueError('invalid affine temporal metadata')
        if registry is not None and registry.revision != metadata['registry_revision']:
            raise ValueError('registry and temporal publication revisions differ')
        for name in ('sectors', 'bodies', 'envelopes', 'bounds'):
            if db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (name,)).fetchone() is None:
                raise ValueError('missing temporal index table')

    def candidates(self, center, radius, jd):
        start, stop = self.metadata['interval']
        if not start <= jd < stop:
            raise ValueError('outside temporal interval')
        if self.metadata['profile'] in REAL_PROFILES:
            from data.real_temporal import candidates
            return candidates(self.db, self.metadata, center, radius, jd)
        if self.metadata['profile'] == 'registry-aggregate':
            return [{'id': 'solar:verified', 'object_count': self.metadata['count']}]
        bucket = math.floor((jd - start) / self.metadata['bucket_days'])
        exact_time = jd if self.metadata['profile'] == DISK_PROFILE or self.metadata.get('spatial_windows') else None
        rows = candidate_rows(self.db, center, radius, bucket, MAX_SECTORS + 1, jd=exact_time)
        if len(rows) > MAX_SECTORS or (rows and rows[0][0] is None):
            raise OverflowError('temporal candidate budget exceeded; reduce radius')
        if any(not 0 < row[1] <= MAX_MEMBERS for row in rows) or len({row[0] for row in rows}) != len(rows):
            raise ValueError('invalid temporal candidate member count')
        result = [{'id': row[0], 'object_count': row[1]} for row in rows]
        if self.metadata['profile'] == DISK_PROFILE:
            for sector, row in zip(result, rows):
                sector.update(min=[row[2], row[4], row[6]], max=[row[3], row[5], row[7]])
        return result

    def members(self, sid):
        if sid == 'solar:verified' and self.metadata['profile'] in REAL_PROFILES | {DISK_PROFILE}:
            return self.db.execute(
                "SELECT * FROM bodies WHERE id IN ('sun','earth','moon','mercury','venus') ORDER BY n"
            ).fetchall()
        info = self.db.execute('SELECT object_count FROM sectors WHERE id=?', (sid,)).fetchone()
        if info is None:
            return None
        if info[0] > MAX_MEMBERS:
            raise OverflowError('physical sector exceeds 128 centers; use individual reads')
        if info[0] < 0:
            raise ValueError('invalid temporal member budget')
        rows = self.db.execute('SELECT * FROM bodies WHERE sector_id=? ORDER BY n LIMIT ?', (sid, MAX_MEMBERS + 1)).fetchall()
        if len(rows) != info[0]:
            raise ValueError('invalid temporal membership')
        return rows

    def object(self, oid):
        return self.db.execute('SELECT * FROM bodies WHERE id=?', (oid,)).fetchone()

    def registry_view(self):
        if self._registry_view is None:
            from data.physical_registry import DiskSourceRegistry
            self._registry_view = DiskSourceRegistry(self.db, self.metadata, self.registry.asset_root)
        return self._registry_view

    def positions(self, rows, jd):
        return [{'id': row['id'], 'status': 'computed' if row['x'] is not None else 'unknown',
                 'source': 'SYNTHETIC affine lattice; no measured astronomy',
                 'position': [row[a] + row[v] * (jd-self.metadata.get('epoch_jd', EPOCH_JD)) for a,v in (('x','vx'),('y','vy'),('z','vz'))] if row['x'] is not None else None,
                 'reason': None if row['x'] is not None else 'synthetic_unknown_position'} for row in rows]
