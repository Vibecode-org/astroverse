"""Build and read the measured full-sky backdrop for the Solar System scene."""

import argparse
from contextlib import closing
import csv
import hashlib
import math
import os
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory

from data.asset_paths import ASSET_ROOT


PATH = ASSET_ROOT / 'data' / 'stellar' / 'bright-stars.sqlite'
SOURCE_ID = 'usno-gnc-v1.1'
SOURCE_URL = 'https://crf.usno.navy.mil/data_products/ICRF/GNC/2023/gnc_v1_1_mar_2_2023.csv'
SOURCE_SHA256 = 'd317268726ff5fd28d87d6e3d0a3aa0f26abc0408a43e711f4b87579bb00b640'
SOURCE_ROWS = 1_247_094
MAGNITUDE_LIMIT = 6.5
MAX_STARS = 20_000
EPOCH_JD = 2457389.0  # Julian epoch J2016.0
MAS_TO_RAD = math.pi / (180 * 3600 * 1000)
MIN_PARALLAX_SNR = 5
MAGIC = b'AVSK'
VERSION = 1
GAIA_PHOTOMETRY = 2  # Gaia G and BP−RP, including the USNO catalog's calibrated values.
HEADER = struct.Struct('<4sHHIId')
RECORD = struct.Struct('<I9f')
NULL_FLOAT = math.nan
SCHEMA = '''
PRAGMA user_version = 1;
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE stars(
    id INTEGER PRIMARY KEY,
    hip_id INTEGER, gaia_dr3_id INTEGER, astrometric_source TEXT NOT NULL,
    ra_deg REAL NOT NULL, dec_deg REAL NOT NULL,
    pm_ra_cos_dec_mas_yr REAL, pm_dec_mas_yr REAL,
    parallax_mas REAL, parallax_error_mas REAL,
    g_mag REAL NOT NULL, bp_mag REAL, rp_mag REAL
);
'''
METADATA = {
    'source': SOURCE_ID,
    'source_url': SOURCE_URL,
    'source_sha256': SOURCE_SHA256,
    'frame': 'ICRS',
    'epoch_jd': str(EPOCH_JD),
    'magnitude_limit': str(MAGNITUDE_LIMIT),
}


def _float_or_null(value):
    if value == '':
        return None
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError('nonfinite USNO astrometry or photometry')
    return parsed


def _bright_rows(path):
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != SOURCE_SHA256:
            raise ValueError('USNO GNC source checksum mismatch')
    rows = []
    with path.open(encoding='ascii', newline='') as stream:
        source = csv.DictReader(stream)
        count = 0
        for row in source:
            count += 1
            magnitude = _float_or_null(row['gmag'])
            if magnitude is None or magnitude > MAGNITUDE_LIMIT:
                continue
            rows.append((
                int(row['gnc_id']), int(row['hip_id']) if row['hip_id'] else None,
                int(row['gaiadr3_id']) if row['gaiadr3_id'] else None, row['cat_2016'],
                *(_float_or_null(row[key]) for key in ('ra_2016', 'de_2016', 'pmra', 'pmde', 'plx', 'e_plx')),
                magnitude, _float_or_null(row['bpmag']), _float_or_null(row['rpmag']),
            ))
            if len(rows) > MAX_STARS:
                raise ValueError('stellar subset exceeds its response budget')
        if count != SOURCE_ROWS:
            raise ValueError('USNO GNC source row count mismatch')
    rows.sort(key=lambda row: row[0])
    return rows


def _record(row):
    star_id, _, _, _, ra_deg, dec_deg, pm_ra, pm_dec, parallax, parallax_error, g, bp, rp = row
    if (type(star_id) is not int or not 1 <= star_id <= SOURCE_ROWS
            or not 0 <= ra_deg < 360 or not -90 <= dec_deg <= 90 or not -5 <= g <= MAGNITUDE_LIMIT
            or any(value is not None and not math.isfinite(value)
                   for value in (pm_ra, pm_dec, parallax, parallax_error, bp, rp))
            or (pm_ra is None) != (pm_dec is None)):
        raise ValueError('invalid stellar astrometry or photometry')
    ra, dec = math.radians(ra_deg), math.radians(dec_deg)
    sin_ra, cos_ra = math.sin(ra), math.cos(ra)
    sin_dec, cos_dec = math.sin(dec), math.cos(dec)
    direction = (cos_dec * cos_ra, cos_dec * sin_ra, sin_dec)
    if pm_ra is None:
        motion = (NULL_FLOAT, NULL_FLOAT, NULL_FLOAT)
    else:
        motion = (
            (-pm_ra * sin_ra - pm_dec * sin_dec * cos_ra) * MAS_TO_RAD,
            (+pm_ra * cos_ra - pm_dec * sin_dec * sin_ra) * MAS_TO_RAD,
            pm_dec * cos_dec * MAS_TO_RAD,
        )
    color = bp - rp if bp is not None and rp is not None else NULL_FLOAT
    angle = NULL_FLOAT
    if parallax is not None and parallax_error is not None and 0 < parallax_error <= parallax / MIN_PARALLAX_SNR:
        angle = parallax * MAS_TO_RAD
    return RECORD.pack(star_id, *direction, *motion, g, color, angle)


def _encode(rows):
    if not 0 < len(rows) <= MAX_STARS:
        raise ValueError('stellar subset is empty or over budget')
    header = HEADER.pack(MAGIC, VERSION, RECORD.size, len(rows), GAIA_PHOTOMETRY, EPOCH_JD)
    return header + b''.join(map(_record, rows))


def payload(path=PATH):
    """Return a bounded binary catalog and the SHA-256 of its canonical payload."""
    uri = Path(path).resolve().as_uri() + '?mode=ro&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4096)
        if db.execute('PRAGMA user_version').fetchone() != (VERSION,):
            raise ValueError('invalid stellar SQLite version')
        metadata = dict(db.execute('SELECT key, value FROM metadata LIMIT ?', (len(METADATA) + 2,)))
        revision = metadata.pop('revision', None)
        if metadata != METADATA:
            raise ValueError('invalid stellar SQLite provenance')
        rows = db.execute('SELECT * FROM stars ORDER BY id LIMIT ?', (MAX_STARS + 1,)).fetchall()
    encoded = _encode(rows)
    if hashlib.sha256(encoded).hexdigest() != revision:
        raise ValueError('stellar payload revision mismatch')
    return encoded, revision


def build(source, output=PATH):
    """Compile the checksum-pinned USNO CSV into an atomic local SQLite release."""
    rows = _bright_rows(Path(source))
    encoded = _encode(rows)
    revision = hashlib.sha256(encoded).hexdigest()
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as directory:
        candidate = Path(directory) / output.name
        with closing(sqlite3.connect(candidate)) as db, db:
            db.executescript(SCHEMA)
            db.executemany('INSERT INTO stars VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
            db.executemany('INSERT INTO metadata VALUES (?,?)', (METADATA | {'revision': revision}).items())
        payload(candidate)
        os.replace(candidate, output)
    return encoded, revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest='command', required=True)
    compile_command = subcommands.add_parser('build')
    compile_command.add_argument('source', type=Path)
    compile_command.add_argument('--output', type=Path, default=PATH)
    verify_command = subcommands.add_parser('verify')
    verify_command.add_argument('path', type=Path, nargs='?', default=PATH)
    args = parser.parse_args()
    encoded, revision = build(args.source, args.output) if args.command == 'build' else payload(args.path)
    _, _, _, count, _, _ = HEADER.unpack_from(encoded)
    print(f'{count} stars, {len(encoded)} response bytes, revision {revision}')


if __name__ == '__main__':
    main()
