"""Build an isolated overview SQLite from one SBDB Query asteroid response."""

import argparse
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory

from data.kepler import AU_KM
from data.publication import fsync_directory, publication_lock


FIELDS = ['spkid', 'pdes', 'orbit_id', 'epoch', 'equinox', 'a', 'e', 'i', 'om', 'w', 'ma', 'n']
FORMAT = 'astroverse-sbdb-orbits/1'
SIGNATURE = {'source': 'NASA/JPL SBDB (Small-Body DataBase) Query API', 'version': '1.0'}
MAX_BYTES = 512 * 1024 * 1024
MAX_ROWS = 2_000_000
SCHEMA = """
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
CREATE TABLE orbits(
    spkid INTEGER PRIMARY KEY CHECK(spkid > 0),
    pdes TEXT, orbit_id TEXT, epoch REAL, equinox TEXT,
    a REAL, e REAL, i REAL, om REAL, w REAL, ma REAL, n REAL,
    status TEXT NOT NULL CHECK(status IN ('modeled', 'missing', 'unsupported'))
) STRICT;
"""


def _array(events):
    values = []
    for event, value in events:
        if event == 'end_array':
            return values
        if event not in ('null', 'string', 'number') or len(values) >= len(FIELDS):
            raise ValueError('invalid SBDB array')
        values.append(value)
    raise ValueError('incomplete SBDB array')


def _signature(events):
    signature = {}
    for event, key in events:
        if event == 'end_map':
            return signature
        if event != 'map_key' or key not in SIGNATURE or key in signature:
            raise ValueError('unexpected or duplicate signature field')
        kind, value = next(events)
        if kind != 'string':
            raise ValueError('invalid SBDB signature')
        signature[key] = value
    raise ValueError('incomplete SBDB signature')


def _insert_orbits(events, db):
    counts = dict(returned=0, modeled=0, missing=0, unsupported=0)
    for event, _ in events:
        if event == 'end_array':
            return counts
        if event != 'start_array' or counts['returned'] >= MAX_ROWS:
            raise ValueError('invalid SBDB sample size or row')
        orbit = _orbit(_array(events))
        try:
            db.execute('INSERT INTO orbits VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', orbit)
        except sqlite3.IntegrityError as exc:
            raise ValueError(f'duplicate SBDB spkid {orbit[0]}') from exc
        counts[orbit[-1]] += 1
        counts['returned'] += 1
    raise ValueError('incomplete SBDB rows')


def _read_response(stream, db):
    # Keep the optional import stack out of readers of the finished SQLite.
    import ijson
    from data.import_sbdb import BoundedReader, SourceError

    # Files and pipes have byte, token and nesting caps but no HTTP deadline.
    reader = BoundedReader(stream, MAX_BYTES, math.inf)
    doc = {}
    try:
        events = ijson.basic_parse(reader, use_float=True)
        if next(events)[0] != 'start_map':
            raise ValueError('invalid SBDB response')
        for event, key in events:
            if event == 'end_map':
                break
            if event != 'map_key' or key in doc:
                raise ValueError('invalid or duplicate SBDB member')
            kind, value = next(events)
            if key == 'signature' and kind == 'start_map':
                doc[key] = _signature(events)
            elif key == 'fields' and kind == 'start_array':
                doc[key] = _array(events)
            elif key == 'count' and kind in ('number', 'string'):
                doc[key] = str(value)
            elif key == 'data' and kind == 'start_array':
                doc[key] = _insert_orbits(events, db)
            else:
                raise ValueError('invalid SBDB member')
        # Consume EOF so the digest includes trailing whitespace and a second
        # document or malformed suffix cannot pass after a valid first result.
        if next(events, None) is not None or len(doc) != 4:
            raise ValueError('invalid SBDB response')
    except (ijson.JSONError, SourceError, StopIteration, OverflowError) as exc:
        raise ValueError(f'invalid SBDB response: {exc}') from exc
    if doc['signature'] != SIGNATURE or doc['fields'] != FIELDS:
        raise ValueError('unsupported SBDB signature or fields')
    counts, count = doc['data'], doc['count']
    if not re.fullmatch('[0-9]{1,12}', count) or not 0 < counts['returned'] <= int(count):
        raise ValueError('invalid SBDB sample size or count')
    return {
        'format': FORMAT, 'signature': doc['signature'], 'fields': doc['fields'],
        'source_url': 'https://ssd-api.jpl.nasa.gov/sbdb_query.api',
        'sha256': reader.digest.hexdigest(), 'bytes': reader.size,
        'matching_count': int(count), **counts,
        'origin': 'Sun', 'frame': 'ecliptic J2000', 'time_scale': 'TDB',
        'units': {'epoch': 'JD', 'a': 'au', 'e': '1', 'i': 'deg', 'om': 'deg',
                  'w': 'deg', 'ma': 'deg', 'n': 'deg/day'},
        'accuracy': None,
    }


def _number(value):
    if value is None:
        return None
    if not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', value):
        raise ValueError('malformed SBDB number')
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('non-finite SBDB number')
    return number


def _orbit(row):
    if (not isinstance(row, list) or len(row) != len(FIELDS)
            or any(v is not None and (type(v) not in (str, int, float) or len(str(v)) > 128) for v in row)):
        raise ValueError('invalid SBDB row')
    if any(v is not None and type(v) not in (int, str) for v in row[:3]):
        raise ValueError('invalid SBDB identifier')
    values = [None if v is None else (str(v).strip() or None) for v in row]
    spkid, pdes, orbit_id, epoch, equinox, *elements = values
    if not spkid or not re.fullmatch('[1-9][0-9]{0,17}', spkid):
        raise ValueError('missing or invalid SBDB spkid')
    epoch = _number(epoch)
    a, e, i, om, w, ma, n = map(_number, elements)
    if None in values:
        status = 'missing'
    elif (equinox != 'J2000' or epoch <= 0 or a <= 0 or n <= 0 or not 0 <= e < 1
          or not math.isfinite(a * AU_KM * (1 + e))
          or not 0 <= i <= 180 or not all(0 <= angle < 360 for angle in (om, w, ma))):
        status = 'unsupported'
    else:
        return (int(spkid), pdes, orbit_id, epoch, equinox, a, e, i, om, w, ma, n, 'modeled')
    # Preserve the source identity, but never expose a partial set as a model.
    return (int(spkid), pdes, orbit_id, epoch, equinox) + (None,) * 7 + (status,)


def read_metadata(db):
    return {key: json.loads(value) for key, value in db.execute('SELECT key,value FROM metadata')}


def _check_destination(output):
    if output.is_symlink() or any(os.path.lexists(str(output) + suffix)
                                  for suffix in ('-wal', '-shm', '-journal')):
        raise ValueError('destination must be a standalone SQLite without WAL or sidecars')
    if not output.exists() or not output.stat().st_size:
        return
    # immutable=1 hides WAL mode, even after the last writer has checkpointed
    # and removed the sidecars. Require rollback format for both header bytes.
    with output.open('rb') as stream:
        if stream.read(20)[18:20] != bytes((1, 1)):
            raise ValueError('destination must be a standalone rollback-mode SQLite without WAL')
    uri = output.resolve().as_uri() + '?mode=ro&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as old:
        marker = old.execute("SELECT value FROM metadata WHERE key='format'").fetchone()
        if marker != (json.dumps(FORMAT),):
            raise ValueError('destination is not an SBDB overview catalog')


def build_catalog(source, output):
    """Atomically publish a sample. A limited response is not a full inventory."""
    with Path(source).open('rb') as stream:
        return _build_stream(stream, Path(output))


def _build_stream(stream, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    with publication_lock(output), TemporaryDirectory(dir=output.parent) as temp:
        _check_destination(output)
        staging = Path(temp) / 'orbits.sqlite'
        with closing(sqlite3.connect(staging)) as db:
            db.executescript(SCHEMA)
            metadata = _read_response(stream, db)
            db.executemany('INSERT INTO metadata VALUES (?,?)', (
                (key, json.dumps(value, sort_keys=True)) for key, value in metadata.items()))
            db.commit()
            if db.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('SBDB SQLite integrity failure')
        _check_destination(output)
        os.replace(staging, output)
        fsync_directory(output.parent)
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', help='SBDB Query JSON file or - for standard input')
    parser.add_argument('output', type=Path, help='standalone overview SQLite')
    args = parser.parse_args()
    if args.source == '-':
        metadata = _build_stream(sys.stdin.buffer, args.output)
    else:
        metadata = build_catalog(args.source, args.output)
    print(json.dumps(metadata, sort_keys=True))


if __name__ == '__main__':
    main()
