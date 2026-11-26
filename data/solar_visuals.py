"""Publish and read the independently revisioned Solar System visual metadata."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from data.asset_paths import ASSET_ROOT
from data.catalog_schema import _finite_number as _number
from data.source_registry import REGISTRY


PATH = ASSET_ROOT / 'data' / 'visual' / 'solar-visuals.sqlite'
VERSION = 'visuals/1'
MAX_PAYLOAD = 256 * 1024
MAX_SOURCES = 128
SCHEMA = '''
PRAGMA user_version = 1;
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sources(id TEXT PRIMARY KEY, record TEXT NOT NULL);
CREATE TABLE bodies(
    id TEXT PRIMARY KEY, target INTEGER UNIQUE NOT NULL,
    shape TEXT, size TEXT, orientation TEXT, surface TEXT, photometry TEXT
);
'''
COMPONENTS = ('shape', 'size', 'orientation', 'surface', 'photometry')
RINGS_SCHEMA = 'CREATE TABLE rings(id TEXT PRIMARY KEY REFERENCES bodies(id), record TEXT NOT NULL)'
SATURN_RINGS_SOURCE = 'nasa-nssdc-saturn-rings'
# NAIF centers of the Sun, planets, the Moon, and four Galilean moons.
REQUIRED_TARGETS = frozenset((10, 199, 299, 399, 499, 599, 699, 799, 899, 301, 501, 502, 503, 504))
SOURCE_FIELDS = {'id', 'title', 'url', 'revision', 'sha256', 'notes', 'license'}
ORIENTATION_FIELDS = {
    'kind', 'frame', 'pole_ra_deg', 'pole_dec_deg', 'prime_meridian_deg',
    'phase_angles_deg', 'phase_ra_deg', 'phase_dec_deg', 'phase_meridian_deg',
    'accuracy_deg', 'source_id',
}
REGISTRATION_FIELDS = {
    'frame', 'longitude_direction', 'longitude_at_u0_deg', 'latitude_type', 'north_at_top', 'accuracy_deg',
}


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True)


def _file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _fields(value, keys, context):
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError(f'invalid fields in {context}')


def _digest(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _frame(value):
    return isinstance(value, str) and re.fullmatch('[A-Z][A-Z0-9_]{1,63}', value) is not None


def _series(values, minimum, maximum):
    return (isinstance(values, list) and minimum <= len(values) <= maximum
            and all(_number(value) for value in values))


def _nonnegative_or_null(value):
    return value is None or (_number(value) and value >= 0)


def _source(source):
    _fields(source, SOURCE_FIELDS, 'visual source')
    if (not isinstance(source['id'], str) or not re.fullmatch('[a-z0-9][a-z0-9._-]{0,95}', source['id'])
            or not all(isinstance(source[key], str) and source[key].strip() for key in ('url', 'title'))
            or (source['sha256'] is not None and not _digest(source['sha256']))
            or any(source[key] is not None and (not isinstance(source[key], str) or not source[key].strip())
                   for key in ('revision', 'notes', 'license'))):
        raise ValueError('invalid visual source metadata')
    url = urlsplit(source['url'])
    if url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password:
        raise ValueError('invalid visual source URL')


def _shape(shape):
    _fields(shape, {'kind', 'axes_km', 'source_id'}, 'shape')
    axes = shape['axes_km']
    if shape['kind'] != 'ellipsoid' or not _series(axes, 3, 3) or min(axes) <= 0:
        raise ValueError('invalid ellipsoid semiaxes')


def _size(size):
    _fields(size, {'mean_radius_km', 'source_id'}, 'size')
    radius = size['mean_radius_km']
    if not _number(radius) or radius <= 0:
        raise ValueError('invalid mean radius')


def _orientation(orientation):
    _fields(orientation, ORIENTATION_FIELDS, 'orientation')
    angles = orientation['phase_angles_deg']
    if (orientation['kind'] != 'iau_pck' or not _frame(orientation['frame'])
            or not _nonnegative_or_null(orientation['accuracy_deg'])
            or not all(_series(orientation[key], 1, 3)
                       for key in ('pole_ra_deg', 'pole_dec_deg', 'prime_meridian_deg'))
            or not isinstance(angles, list) or len(angles) > 128
            or not all(_series(angle, 1, 3) for angle in angles)
            or not all(_series(orientation[key], 0, len(angles))
                       for key in ('phase_ra_deg', 'phase_dec_deg', 'phase_meridian_deg'))):
        raise ValueError('invalid IAU PCK orientation')


def _surface(surface, body_id):
    _fields(surface, {'kind', 'url', 'sha256', 'width', 'height', 'source_id', 'registration'}, 'surface')
    width, height = surface['width'], surface['height']
    digest = surface['sha256']
    if (surface['kind'] != 'equirectangular' or not _digest(digest)
            or surface['url'] != f'/planet-textures/{digest}/{body_id}.jpg'
            or type(width) is not int or type(height) is not int
            or not 1 <= height <= 1024 or width != 2 * height):
        raise ValueError(f'invalid surface map for {body_id}')
    registration = surface['registration']
    _fields(registration, REGISTRATION_FIELDS, 'surface registration')
    frame = registration['frame']
    origin = registration['longitude_at_u0_deg']
    north = registration['north_at_top']
    if ((frame is not None and not _frame(frame))
            or registration['longitude_direction'] not in (None, 'east', 'west')
            or (origin is not None and (not _number(origin) or not -360 <= origin <= 360))
            or registration['latitude_type'] not in (None, 'planetocentric', 'planetographic')
            or (north is not None and type(north) is not bool)
            or not _nonnegative_or_null(registration['accuracy_deg'])):
        raise ValueError(f'invalid surface registration for {body_id}')


def _photometry(photometry):
    _fields(photometry, {'geometric_albedo', 'absolute_v_mag', 'luminosity_w', 'source_id'}, 'photometry')
    albedo, magnitude, luminosity = (photometry[field] for field in ('geometric_albedo', 'absolute_v_mag', 'luminosity_w'))
    if (albedo is None and magnitude is None and luminosity is None
            or not _nonnegative_or_null(albedo) or (magnitude is not None and not _number(magnitude))
            or (luminosity is not None and (not _number(luminosity) or luminosity <= 0))):
        raise ValueError('invalid photometry')


def _rings(rings, row):
    if (row['id'] != 'saturn' or row['target'] != 699 or row['shape'] is None
            or row['orientation'] is None or row['orientation']['frame'] != 'IAU_SATURN'):
        raise ValueError('rings require the oriented Saturn body center')
    _fields(rings, {'source_id', 'bands'}, 'rings')
    bands = rings['bands']
    if not isinstance(bands, list) or len(bands) != 3:
        raise ValueError('invalid ring bands')
    for band, expected in zip(bands, ('c', 'b', 'a')):
        _fields(band, {'id', 'inner_radius_km', 'outer_radius_km'}, 'ring band')
        inner, outer = band['inner_radius_km'], band['outer_radius_km']
        if band['id'] != expected or not _number(inner) or not _number(outer) or not 0 < inner < outer:
            raise ValueError('invalid ring band limits or order')
    c, b, a = bands
    if (c['inner_radius_km'] <= max(row['shape']['axes_km'][:2])
            or c['outer_radius_km'] != b['inner_radius_km']
            or b['outer_radius_km'] >= a['inner_radius_km']):
        raise ValueError('invalid ring boundary or Cassini Division')


def _validate(objects, sources, registry):
    if not 1 <= len(sources) <= MAX_SOURCES:
        raise ValueError('invalid visual source count')
    for source in sources:
        _source(source)
    source_ids = {source['id'] for source in sources}
    if len(source_ids) != len(sources):
        raise ValueError('duplicate visual source')
    if (len(objects) != len(registry.targets)
            or {row['id']: row['target'] for row in objects} != registry.targets):
        raise ValueError('visual bodies do not match the active NAIF registry')

    used = set()
    validators = {'shape': _shape, 'size': _size, 'orientation': _orientation, 'photometry': _photometry}
    for row in objects:
        components = (*COMPONENTS, 'rings') if 'rings' in row else COMPONENTS
        _fields(row, {'id', 'target', *components}, 'visual body')
        body_id = row['id']
        if type(row['target']) is not int:
            raise ValueError(f'invalid NAIF target for {body_id}')
        for key in components:
            component = row[key]
            if component is None:
                if key == 'rings':
                    raise ValueError('null optional ring record')
                if row['target'] in REQUIRED_TARGETS and key in ('shape', 'size', 'orientation', 'surface'):
                    raise ValueError(f'missing required {key} for {body_id}')
                continue
            if key == 'surface':
                _surface(component, body_id)
            elif key == 'rings':
                _rings(component, row)
            else:
                validators[key](component)
            if not isinstance(component['source_id'], str) or component['source_id'] not in source_ids:
                raise ValueError(f'invalid {key} source for {body_id}')
            used.add(component['source_id'])
    if used != source_ids:
        raise ValueError('unreferenced visual source')


def _result(objects, sources, registry):
    objects = sorted(objects, key=lambda row: row['id'])
    sources = sorted(sources, key=lambda source: source['id'])
    _validate(objects, sources, registry)
    result = {'version': VERSION, 'registry_revision': registry.revision, 'objects': objects, 'sources': sources}
    result['revision'] = hashlib.sha256(_json(result).encode()).hexdigest()
    return result


def read(path=PATH, registry=REGISTRY):
    """Read one immutable SQLite release and authenticate its canonical content."""
    uri = Path(path).resolve().as_uri() + '?mode=ro&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 64 * 1024)
        if db.execute('PRAGMA user_version').fetchone() != (1,):
            raise ValueError('invalid visual SQLite version')
        metadata = dict(db.execute('SELECT key, value FROM metadata LIMIT 4'))
        if metadata.keys() != {'version', 'registry_revision', 'revision'}:
            raise ValueError('invalid visual SQLite metadata')
        if metadata['version'] != VERSION or metadata['registry_revision'] != registry.revision:
            raise ValueError('visual data registry or schema revision mismatch')
        sources = []
        for source_id, record in db.execute('SELECT id,record FROM sources ORDER BY id LIMIT ?', (MAX_SOURCES + 1,)):
            source = json.loads(record)
            if source['id'] != source_id:
                raise ValueError('visual source index mismatch')
            sources.append(source)
        objects = []
        for body_id, target, *records in db.execute(
            'SELECT id,target,shape,size,orientation,surface,photometry FROM bodies ORDER BY id LIMIT ?',
            (len(registry.targets) + 1,),
        ):
            row = {'id': body_id, 'target': target}
            row.update((key, json.loads(value) if value is not None else None)
                       for key, value in zip(COMPONENTS, records))
            objects.append(row)
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='rings'").fetchone():
            ring_rows = db.execute('SELECT id,record FROM rings LIMIT 2').fetchall()
            if len(ring_rows) != 1 or ring_rows[0][0] != 'saturn':
                raise ValueError('invalid SQLite ring identity')
            saturn = next((row for row in objects if row['id'] == 'saturn'), None)
            if saturn is None:
                raise ValueError('missing Saturn body for SQLite rings')
            saturn['rings'] = json.loads(ring_rows[0][1])
    result = _result(objects, sources, registry)
    if metadata['revision'] != result['revision']:
        raise ValueError('visual SQLite content revision mismatch')
    return result


def payload(path=PATH, registry=REGISTRY):
    encoded = _json(read(path, registry)).encode()
    if len(encoded) > MAX_PAYLOAD:
        raise ValueError('visual response exceeds byte limit')
    return encoded


def _include_saturn_rings(objects, sources, registry):
    source = {
        'id': SATURN_RINGS_SOURCE,
        'title': 'NASA NSSDC Saturnian Rings Fact Sheet',
        'url': 'https://nssdc.gsfc.nasa.gov/planetary/factsheet/satringfact.html',
        'revision': '2022-04-19',
        'sha256': None,
        'license': None,
        'notes': ('Adopted Saturn-centered radial boundaries for the three main rings. '
                  'The Cassini Division, between B and A, contains optically thin material; '
                  'the display model leaves it open and omits narrow substructure.'),
    }
    rings = {
        'source_id': source['id'],
        'bands': [
            {'id': name, 'inner_radius_km': inner, 'outer_radius_km': outer}
            for name, inner, outer in (('c', 74658, 91975), ('b', 91975, 117507), ('a', 122340, 136780))
        ],
    }
    matching_sources = [row for row in sources if row['id'] == source['id']]
    if matching_sources and matching_sources != [source]:
        raise ValueError('conflicting Saturn rings source')
    if not matching_sources:
        sources = [*sources, source]
    return _result([dict(row, rings=rings) if row['target'] == 699 else row for row in objects], sources, registry)


def publish(physics, surfaces, texture_root, output, registry=REGISTRY):
    """Combine separately sourced records and atomically publish one SQLite file."""
    rows = {body_id: dict.fromkeys(COMPONENTS) | {'id': body_id, 'target': target}
            for body_id, target in registry.targets.items()}
    allowed_physics = {'id', 'target', 'shape', 'size', 'orientation', 'photometry'}
    for bundle, fields in ((physics, allowed_physics), (surfaces, {'id', 'surface'})):
        _fields(bundle, {'objects', 'sources'}, 'visual import')
        seen = set()
        for record in bundle['objects']:
            _fields(record, fields, 'imported visual body')
            body_id = record['id']
            if (body_id in seen or body_id not in rows or
                    'target' in record and record['target'] != rows[body_id]['target']):
                raise ValueError(f'invalid imported visual identity {body_id}')
            seen.add(body_id)
            rows[body_id].update(record)
    result = _include_saturn_rings(rows.values(), physics['sources'] + surfaces['sources'], registry)
    for row in result['objects']:
        surface = row['surface']
        if surface is not None and _file_digest(Path(texture_root) / f"{row['id']}.jpg") != surface['sha256']:
            raise ValueError(f"surface asset checksum mismatch for {row['id']}")
    _write(result, output, registry)
    return result


def add_saturn_rings(source, output, registry=REGISTRY):
    """Add the pinned rings to an authenticated visual release without staging textures."""
    release = read(source, registry)
    result = _include_saturn_rings(release['objects'], release['sources'], registry)
    _write(result, output, registry)
    return result


def _write(result, output, registry):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as directory:
        candidate = Path(directory) / output.name
        with closing(sqlite3.connect(candidate)) as db, db:
            db.executescript(SCHEMA)
            db.executemany('INSERT INTO metadata VALUES (?, ?)', (
                (key, result[key]) for key in ('version', 'registry_revision', 'revision')
            ))
            db.executemany('INSERT INTO sources VALUES (?, ?)',
                           ((source['id'], _json(source)) for source in result['sources']))
            db.executemany('INSERT INTO bodies VALUES (?, ?, ?, ?, ?, ?, ?)', (
                (row['id'], row['target'], *(_json(row[key]) if row[key] is not None else None
                                             for key in COMPONENTS))
                for row in result['objects']
            ))
            if ring_rows := [(row['id'], _json(row['rings'])) for row in result['objects'] if 'rings' in row]:
                db.execute(RINGS_SCHEMA)
                db.executemany('INSERT INTO rings VALUES (?, ?)', ring_rows)
        payload(candidate, registry)
        candidate.replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('publish')
    for name in ('physics', 'surfaces', 'texture_root'):
        build.add_argument(name, type=Path)
    build.add_argument('--output', type=Path, default=PATH)
    rings = commands.add_parser('add-saturn-rings', help='extend a verified SQLite release')
    rings.add_argument('path', type=Path)
    rings.add_argument('--output', type=Path, required=True)
    verify = commands.add_parser('verify')
    verify.add_argument('path', type=Path, nargs='?', default=PATH)
    args = parser.parse_args()
    if args.command == 'publish':
        result = publish(json.loads(args.physics.read_text()), json.loads(args.surfaces.read_text()),
                         args.texture_root, args.output)
    elif args.command == 'add-saturn-rings':
        result = add_saturn_rings(args.path, args.output)
    else:
        result = json.loads(payload(args.path))
    print(f"{len(result['objects'])} bodies, visual revision {result['revision']}")


if __name__ == '__main__':
    main()
