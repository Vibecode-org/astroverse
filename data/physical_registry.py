"""Indexed identity and model reads from one immutable physical publication."""

from collections.abc import Mapping
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3

from data.asset_paths import ASSET_ROOT


PROFILE = 'real-registry'
SCHEMA_VERSION = 4
MAX_PAGE = 128
MAX_PAGE_BYTES = 256 * 1024
SCHEMA = '''
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE source_audits(id TEXT PRIMARY KEY,record TEXT NOT NULL);
CREATE TABLE source_models(id TEXT PRIMARY KEY,record TEXT NOT NULL);
CREATE TABLE source_bodies(
    id TEXT PRIMARY KEY,n INTEGER UNIQUE NOT NULL,model_id TEXT REFERENCES source_models(id),
    target INTEGER,parent_id TEXT REFERENCES source_bodies(id) DEFERRABLE INITIALLY DEFERRED,
    audit_id TEXT NOT NULL REFERENCES source_audits(id),search TEXT NOT NULL,record TEXT NOT NULL
);
CREATE TABLE source_identifiers(
    namespace TEXT NOT NULL,identifier TEXT NOT NULL,body_id TEXT NOT NULL REFERENCES source_bodies(id),
    PRIMARY KEY(namespace,identifier)
);
CREATE INDEX source_body_identifiers ON source_identifiers(body_id);
CREATE TABLE source_aliases(alias TEXT PRIMARY KEY,body_id TEXT NOT NULL REFERENCES source_bodies(id));
CREATE TABLE source_coverage(
    body_id TEXT NOT NULL REFERENCES source_bodies(id),start REAL NOT NULL,stop REAL NOT NULL,
    CHECK(start<stop),PRIMARY KEY(body_id,start)
);
CREATE TABLE visual_sources(id TEXT PRIMARY KEY,record TEXT NOT NULL);
CREATE TABLE physical_visuals(id TEXT PRIMARY KEY REFERENCES source_bodies(id),record TEXT NOT NULL);
CREATE TABLE sectors(id TEXT PRIMARY KEY,object_count INTEGER NOT NULL);
CREATE TABLE bodies(
    id TEXT PRIMARY KEY REFERENCES source_bodies(id),n INTEGER UNIQUE NOT NULL,
    sector_id TEXT NOT NULL REFERENCES sectors(id)
);
CREATE INDEX members ON bodies(sector_id,n);
'''


def read_metadata(db):
    rows = db.execute('SELECT key,value FROM metadata LIMIT 33').fetchall()
    if len(rows) > 32:
        raise ValueError('physical metadata budget exceeded')
    return {row[0]: json.loads(row[1]) for row in rows}


@contextmanager
def connect_readonly(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 256 * 1024)
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA cache_size=-2048')
        yield db


def _record(db, table, key):
    row = db.execute(f'SELECT record FROM {table} WHERE id=?', (key,)).fetchone()
    return json.loads(row[0]) if row is not None else None


def _resolve(db, value):
    row = db.execute('SELECT body_id FROM source_aliases WHERE alias=?', (value.strip().casefold(),)).fetchone()
    return row[0] if row is not None else None


def _exact_ids(db, ids):
    if len(ids) > MAX_PAGE or any(not isinstance(oid, str) or not 1 <= len(oid) <= 128 for oid in ids):
        raise ValueError('invalid exact identity page')
    return tuple(dict.fromkeys(filter(None, (_resolve(db, oid) for oid in ids))))


def source_page(db, metadata, offset=0, limit=MAX_PAGE, q='', ids=None):
    if not 0 <= offset <= 2**63-1 or not 1 <= limit <= MAX_PAGE or len(q) > 128:
        raise ValueError('invalid physical registry page')
    reply = {'version': 'sources/1', 'profile': 'physical-registry', 'revision': metadata['registry_revision'],
             'objects': [], 'models': [], 'total': metadata['identity_count'], 'position_total': metadata['count'],
             'next_offset': None}
    if ids is None:
        if q:
            rows = db.execute('''SELECT n,model_id,record FROM source_bodies WHERE instr(search,?)>0
                ORDER BY n LIMIT ? OFFSET ?''', (q.strip().casefold(), limit + 1, offset)).fetchall()
        else:
            rows = db.execute('SELECT n,model_id,record FROM source_bodies WHERE n>=? ORDER BY n LIMIT ?',
                              (offset, limit + 1)).fetchall()
    else:
        rows = [db.execute('SELECT n,model_id,record FROM source_bodies WHERE id=?', (oid,)).fetchone()
                for oid in _exact_ids(db, ids)[offset:offset + limit + 1]]
    size = 512  # Fixed framing and cursor, including up to 19 offset digits.
    models = set()

    def wire(value):
        return len(json.dumps(value, ensure_ascii=True, separators=(',', ':'), allow_nan=False)) + 1

    for _, mid, record in rows[:limit]:
        obj = json.loads(record)
        model = _record(db, 'source_models', mid) if mid is not None and mid not in models else None
        size += wire(obj) + (wire(model) if model is not None else 0)
        if size > MAX_PAGE_BYTES:
            break
        reply['objects'].append(obj)
        if model is not None:
            models.add(mid)
            reply['models'].append(model)
    emitted = len(reply['objects'])
    if emitted == 0 and rows:
        raise OverflowError('physical source record exceeds page byte budget')
    if emitted < len(rows):
        reply['next_offset'] = rows[emitted][0] if ids is None and not q else offset + emitted
    return reply


class _Targets(Mapping):
    def __init__(self, registry):
        self.registry = registry

    def __len__(self):
        return self.registry.metadata['count']

    def __iter__(self):
        with self.registry.connection() as db:
            for (oid,) in db.execute('SELECT id FROM bodies ORDER BY n'):
                yield oid

    def __getitem__(self, oid):
        with self.registry.connection() as db:
            result = db.execute('SELECT target FROM source_bodies WHERE id=? AND model_id IS NOT NULL', (oid,)).fetchone()
            if result is None:
                raise KeyError(oid)
            return result[0]


class DiskSourceRegistry:
    """A pinned file or an existing read transaction. No whole-registry materialization."""

    disk_backed = True

    def __init__(self, db_or_path, metadata=None, asset_root=None):
        self.db = db_or_path if isinstance(db_or_path, sqlite3.Connection) else None
        path = (self.db.execute('PRAGMA database_list').fetchone()[2] if self.db is not None else db_or_path)
        self.path = Path(path).resolve()
        self.asset_root = Path(asset_root).resolve() if asset_root is not None else self.path.parent.parent / 'assets'
        if metadata is None:
            with self.connection() as db:
                metadata = read_metadata(db)
        if metadata['profile'] != PROFILE or metadata['schema'] != SCHEMA_VERSION:
            raise ValueError('unsupported physical registry publication')
        self.metadata = metadata
        self.revision = metadata['registry_revision']
        self.coordinates = metadata['coordinates']
        self.targets = _Targets(self)

    @contextmanager
    def connection(self):
        if self.db is not None:
            yield self.db
        else:
            with connect_readonly(self.path) as db:
                yield db

    def resolve(self, value):
        with self.connection() as db:
            return _resolve(db, value)

    def object(self, oid):
        with self.connection() as db:
            return _record(db, 'source_bodies', oid)

    def model(self, mid):
        with self.connection() as db:
            result = _record(db, 'source_models', mid)
        if result is None:
            raise KeyError(mid)
        return result

    def models(self):
        with self.connection() as db:
            for (record,) in db.execute('SELECT record FROM source_models ORDER BY id'):
                yield json.loads(record)

    def coverage(self, oid):
        with self.connection() as db:
            return [list(row) for row in db.execute(
                'SELECT start,stop FROM source_coverage WHERE body_id=? ORDER BY start', (oid,))]

    def coverage_at(self, oid, jd):
        with self.connection() as db:
            row = db.execute('''SELECT start,stop FROM source_coverage WHERE body_id=? AND start<=?
                ORDER BY start DESC LIMIT 1''', (oid, jd)).fetchone()
        return tuple(row) if row is not None and jd < row[1] else None

    def visual(self, oid):
        with self.connection() as db:
            return _record(db, 'physical_visuals', oid)

    def visual_page(self, ids):
        with self.connection() as db:
            objects = list(filter(None, (_record(db, 'physical_visuals', oid) for oid in _exact_ids(db, ids))))
            source_ids = sorted({value['source_id'] for row in objects for key, value in row.items()
                                 if key not in ('id', 'target') and value is not None})
            sources = [_record(db, 'visual_sources', sid) for sid in source_ids]
        return {'version': 'visuals/1', 'registry_revision': self.revision, 'revision': self.revision,
                'objects': objects, 'sources': sources}

    def asset_path(self, model):
        asset = model['asset']
        if asset == 'sha256:' + model['sha256']:
            return self.asset_root / (model['sha256'] + '.bsp')
        path = (ASSET_ROOT / asset).resolve()
        if path.parent != ASSET_ROOT / 'data' / 'ephemeris' or path.suffix != '.bsp':
            raise ValueError('invalid release SPK path')
        return path

    def page(self, offset=0, limit=MAX_PAGE, q='', ids=None):
        with self.connection() as db:
            return source_page(db, self.metadata, offset, limit, q, ids)
