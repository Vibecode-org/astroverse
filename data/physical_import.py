"""Validate and stage explicit source records for a physical publication."""

from contextlib import ExitStack
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from data.source_registry import MODEL
from data.sources import JPL_SBDB


IMPORT_FORMAT = 'astroverse-physical-import/1'
IDENTITY = re.compile(r'[a-z][a-z0-9_-]{0,127}\Z')
CARD_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,127}\Z')
SOURCE_KEY = re.compile(r'[a-z0-9][a-z0-9._-]{0,127}\Z')
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_ASSET_BYTES = 64 * 1024 * 1024
REQUIRED_BODY = {'id', 'target', 'identity_type', 'model_id', 'name', 'kind', 'color', 'parent_id'}
# The pilot Horizons receipts and the pinned catalog identify these legacy cards.
# 1_ceres is the numbered SBDB entry for the same center as the curated Ceres card.
PILOT_CARDS = {
    'ceres': ('ceres', 20000001, '1', 'dwarf_planet', 'dwarf_planet'),
    '1_ceres': ('ceres', 20000001, '1', 'dwarf_planet', 'asteroid'),
    '2_pallas': ('pallas', 20000002, '2', 'asteroid', 'asteroid'),
    '4_vesta': ('vesta', 20000004, '4', 'asteroid', 'asteroid'),
    '10_hygiea': ('hygiea', 20000010, '10', 'asteroid', 'asteroid'),
}
LEGACY_CARD_IDENTITY_FIELDS = ('id', 'kind', 'scale', 'parent', 'name', 'latin', 'jpl_command',
                               'source', 'source_id', 'source_url', 'import_owner', 'input_sha256',
                               'adapter_version', 'normalization_version')
# Only the audited SBDB adapter and normalization versions establish MPC evidence here.
SBDB_CARD_PROVENANCE = {
    'source': JPL_SBDB,
    'source_url': 'https://ssd-api.jpl.nasa.gov/sbdb_query.api',
    'import_owner': 'astroverse:sbdb-asteroids/1',
    'adapter_version': 'sbdb-asteroids/1',
    'normalization_version': 'small-body/1',
}


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _https(value, *, provider=False):
    url = urlsplit(value)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password or url.fragment
            or (provider and url.hostname not in ('ssd.jpl.nasa.gov', 'ssd-api.jpl.nasa.gov', 'naif.jpl.nasa.gov'))):
        raise ValueError('invalid source URL')


def _bounded(value, size, description):
    result = encoded(value)
    if len(result.encode()) > size:
        raise ValueError(f'{description} exceeds published size budget')
    return result


def load_import(path):
    path = Path(path).resolve()
    with path.open('rb') as stream:
        payload = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(payload) > MAX_MANIFEST_BYTES:
        raise ValueError('physical import manifest exceeds size budget')
    manifest = json.loads(payload)
    if (manifest.keys() - {'format', 'source', 'records', 'visual_sources'}
            or manifest.get('format') != IMPORT_FORMAT or not isinstance(manifest.get('records'), list)):
        raise ValueError('invalid physical import manifest')
    source = manifest['source']
    if not {'checked_at', 'inventory_url', 'selection', 'gaps'} <= source.keys():
        raise ValueError('source audit missing date, scope or gaps')
    date.fromisoformat(source['checked_at'])
    _https(source['inventory_url'])
    if not isinstance(source['selection'], str) or not source['selection'].strip() or not isinstance(source['gaps'], list):
        raise ValueError('invalid import scope or gaps')
    return path.parent, manifest


def insert_audit(db, source):
    record = _bounded(source, 8192, 'source audit')
    key = hashlib.sha256(record.encode()).hexdigest()
    db.execute('INSERT OR IGNORE INTO source_audits VALUES (?,?)', (key, record))
    return key


def model_resource(model, asset_directory):
    if (model.keys() - set(MODEL) - {'chain_assets'} or not set(MODEL) <= model.keys()
            or not SOURCE_KEY.fullmatch(model['id']) or not SHA256.fullmatch(model['sha256'])
            or model['solver'] != 'jpl-spk-chain' or model['provider'] != 'NASA/JPL'
            or any(model[key] != MODEL[key] for key in ('reference_system', 'origin', 'unit', 'time_scale',
                                                       'identity_namespace', 'interval_end'))):
        raise ValueError('unsupported model metadata')
    for key in set(MODEL) - {'utc_interval', 'tdb_jd_interval', 'source_epoch', 'accuracy'}:
        if not isinstance(model[key], str) or not model[key]:
            raise ValueError(f'missing model metadata {key}')
    _https(model['source_url'], provider=True)
    if model['source_epoch'] is not None or model['accuracy'] is not None:
        raise ValueError('this model does not provide absolute uncertainty or a single epoch')
    if model['utc_interval'] != MODEL['utc_interval'] or model['tdb_jd_interval'] != MODEL['tdb_jd_interval']:
        raise ValueError('model interval is the API time domain; use coverage to declare source availability')
    links = model.get('chain_assets')
    if links is not None and (not isinstance(links, list) or not links or len(links) > 16
                              or any(mid is not None and (not isinstance(mid, str) or not SOURCE_KEY.fullmatch(mid)) for mid in links)
                              or None not in links):
        raise ValueError('invalid SPK chain assets')
    filename = model['asset']
    if Path(filename).name != filename or not filename.endswith('.bsp'):
        raise ValueError('import SPK must be adjacent to its source manifest')
    resource = Path(asset_directory) / filename
    if not 0 < resource.stat().st_size <= MAX_ASSET_BYTES or digest(resource) != model['sha256']:
        raise ValueError(f'{filename} checksum or resource size mismatch')
    record = dict(model, asset='sha256:' + model['sha256'])
    _bounded(record, 8192, 'model metadata')
    return record, resource


def validate_coverage(coverage, bound):
    if not isinstance(coverage, list) or len(coverage) > 32 or bool(coverage) != bound:
        raise ValueError('position bindings require explicit verified coverage')
    lower, upper = MODEL['tdb_jd_interval']
    previous = None
    for interval in coverage:
        if (not isinstance(interval, list) or len(interval) != 2
                or any(type(value) not in (float, int) or not math.isfinite(value) for value in interval)
                or not lower <= interval[0] < interval[1] <= upper or (previous is not None and interval[0] <= previous)):
            raise ValueError('invalid or overlapping coverage intervals; merge touching intervals')
        previous = interval[1]
    return [[float(start), float(stop)] for start, stop in coverage]


def _validate_body(body, coverage, model):
    if (not REQUIRED_BODY <= body.keys() or body.keys() - REQUIRED_BODY -
            {'chain', 'aliases', 'identifiers', 'card_id', 'gaps'} or not IDENTITY.fullmatch(body['id'])
            or body['kind'] not in ('star', 'planet', 'moon', 'dwarf_planet', 'asteroid', 'comet', 'object')
            or body['identity_type'] not in ('body_center', 'barycenter')
            or not isinstance(body['name'], str) or not body['name'].strip()
            or not re.fullmatch(r'#[0-9a-fA-F]{6}', body['color'])):
        raise ValueError('invalid body identity')
    for key, pattern in (('parent_id', IDENTITY), ('card_id', CARD_ID)):
        value = body.get(key)
        if value is not None and (not isinstance(value, str) or not pattern.fullmatch(value)):
            raise ValueError(f'invalid {key}')
    if body['id'] == body['parent_id']:
        raise ValueError('body is its own parent')
    target = body['target']
    if target is not None and (type(target) is not int or not 0 <= target <= 2147483647
                               or (target <= 9) != (body['identity_type'] == 'barycenter')):
        raise ValueError('NAIF center and barycenter identity mismatch')
    if bool(body['model_id']) != bool(model) or (model is not None and target is None):
        raise ValueError('incomplete model binding')
    aliases = body.get('aliases', [])
    if (not isinstance(aliases, list) or len(aliases) > 64
            or any(not isinstance(alias, str) or not 1 <= len(alias.strip()) <= 128 for alias in aliases)):
        raise ValueError('invalid source aliases')
    keys = dict(body.get('identifiers', {}))
    if target is not None:
        if keys.setdefault('NAIF', str(target)) != str(target):
            raise ValueError('contradictory NAIF identifier')
    if (not keys or len(keys) > 16 or any(not re.fullmatch(r'[A-Z][A-Z0-9_]{0,31}', namespace)
            or not isinstance(identifier, str) or not 1 <= len(identifier) <= 128 for namespace, identifier in keys.items())):
        raise ValueError('missing or invalid confirmed identifiers')
    validate_coverage(coverage, model is not None)
    if model is not None and model['solver'] == 'jpl-spk-chain':
        pairs = body.get('chain')
        if (not isinstance(pairs, list) or not 1 <= len(pairs) <= 16
                or any(not isinstance(pair, list) or len(pair) != 2 or any(type(v) is not int for v in pair) for pair in pairs)
                or pairs[0][0] != 0 or pairs[-1][1] != target
                or any(a[1] != b[0] for a, b in zip(pairs, pairs[1:]))
                or len({0, *(pair[1] for pair in pairs)}) != len(pairs) + 1
                or len(model.get('chain_assets', pairs)) != len(pairs)):
            raise ValueError('invalid SPK center chain')
    elif 'chain' in body:
        raise ValueError('ephemeris chain requires an SPK binding')
    return keys


def add_body(db, body, coverage, audit_id, model):
    keys = _validate_body(body, coverage, model)
    matches = {row[0] for namespace, value in keys.items() for row in db.execute(
        'SELECT body_id FROM source_identifiers WHERE namespace=? AND identifier=?', (namespace, value))}
    oid = body['id']
    existing = db.execute('SELECT n,record FROM source_bodies WHERE id=?', (oid,)).fetchone()
    if len(matches) > 1 or (matches and oid not in matches and existing is not None):
        raise ValueError('conflicting confirmed body identifiers')
    aliases = list(body.get('aliases', []))
    if matches and oid not in matches:
        aliases.append(oid)
        oid = next(iter(matches))
        existing = db.execute('SELECT n,record FROM source_bodies WHERE id=?', (oid,)).fetchone()
    if existing:
        before = json.loads(existing[1])
        if oid not in matches:
            raise ValueError('body update requires a matching confirmed identifier')
        if ((before['target'] is not None and before['target'] != body['target'])
                or before['identity_type'] != body['identity_type']):
            raise ValueError('body update would change the confirmed center')
        old_keys = before.get('identifiers', {})
        if any(namespace in keys and keys[namespace] != value for namespace, value in old_keys.items()):
            raise ValueError('body update would replace a confirmed identifier')
        keys = {**old_keys, **keys}
        aliases.extend(before.get('aliases', []))
    aliases = sorted(set(aliases), key=lambda alias: (alias.casefold(), alias))
    if len(aliases) > 64:
        raise ValueError('too many aliases')
    record = {**body, 'id': oid, 'aliases': aliases, 'identifiers': keys, 'coverage': coverage}
    compact = _bounded(record, 4096, 'body metadata')
    search = ' '.join((oid, body['name'], *aliases, *keys.values())).casefold()
    ordinal = existing[0] if existing else db.execute('SELECT coalesce(max(n), -1)+1 FROM source_bodies').fetchone()[0]
    db.execute('''INSERT INTO source_bodies VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
        model_id=excluded.model_id,target=excluded.target,parent_id=excluded.parent_id,audit_id=excluded.audit_id,
        search=excluded.search,record=excluded.record''',
        (oid, ordinal, body['model_id'], body['target'], body['parent_id'], audit_id, search, compact))
    db.executemany('INSERT OR IGNORE INTO source_identifiers VALUES (?,?,?)',
                   ((namespace, value, oid) for namespace, value in keys.items()))
    aliases = {alias.strip().casefold() for alias in (oid, *aliases)}
    for alias in aliases:
        owner = db.execute('SELECT body_id FROM source_aliases WHERE alias=?', (alias,)).fetchone()
        if owner is not None and owner[0] != oid:
            raise ValueError(f'ambiguous alias: {alias}')
        db.execute('INSERT OR IGNORE INTO source_aliases VALUES (?,?)', (alias, oid))
    db.execute('DELETE FROM source_coverage WHERE body_id=?', (oid,))
    db.executemany('INSERT INTO source_coverage VALUES (?,?,?)', ((oid, start, stop) for start, stop in coverage))
    return oid, ordinal


def _matches_legacy_card(bootstrap, card_id, card):
    row = bootstrap.execute('SELECT payload FROM objects WHERE id=?', (card_id,)).fetchone()
    if row is None:
        return False
    reference = json.loads(row[0])
    return all(card.get(field) == reference.get(field) for field in LEGACY_CARD_IDENTITY_FIELDS)


def _matches_sbdb_card(body, card, mpc):
    receipt = card.get('input_sha256')
    return (card.get('kind') == 'asteroid' and card.get('source_id') == mpc
            and body['identifiers'].get('MPC') == mpc
            and all(card.get(field) == value for field, value in SBDB_CARD_PROVENANCE.items())
            and isinstance(receipt, str) and SHA256.fullmatch(receipt) is not None)


def validate_card_binding(db, catalog, bootstrap, solar_cards, oid, card_id):
    """Check a requested card against the resolved physical center and catalog row."""
    body = json.loads(db.execute('SELECT record FROM source_bodies WHERE id=?', (oid,)).fetchone()[0])
    card = catalog.object(card_id)
    if card is None:
        raise ValueError(f'unknown card_id {card_id} for {oid}')
    target, kind, parent = body['target'], body['kind'], body['parent_id']
    card_kind = kind
    command = card.get('jpl_command')
    naif_matches = target is not None and command == str(target)
    if card_id in solar_cards:
        verified = (solar_cards[card_id] == (oid, target, kind, parent)
                    and (naif_matches or _matches_legacy_card(bootstrap, card_id, card)))
    elif card_id in PILOT_CARDS:
        canonical, naif, mpc, body_kind, card_kind = PILOT_CARDS[card_id]
        verified = ((oid, target, kind, parent) == (canonical, naif, body_kind, 'sun')
                    and body['identifiers'].get('MPC', mpc) == mpc
                    and card.get('source_id') in (None, mpc)
                    and (naif_matches or _matches_sbdb_card(body, card, mpc)
                         or _matches_legacy_card(bootstrap, card_id, card)))
    else:
        verified = card_id == oid and naif_matches
    if (not verified or body['identity_type'] != 'body_center' or card.get('id') != card_id
            or card.get('scale') != 'solar' or card.get('kind') != card_kind or card.get('parent') != parent
            or (command is not None and command != str(target))):
        raise ValueError(f'card_id {card_id} does not identify physical body {oid}')
    owner = db.execute('SELECT body_id FROM source_aliases WHERE alias=?', (card_id,)).fetchone()
    if owner is not None and owner[0] != oid:
        raise ValueError(f'ambiguous card_id {card_id} for {oid}')


def validate_card_ownership(db, imported_cards):
    duplicates = db.execute('''SELECT json_extract(record,'$.card_id') FROM source_bodies
        WHERE json_extract(record,'$.card_id') IS NOT NULL
        GROUP BY json_extract(record,'$.card_id') HAVING count(*)>1''')
    for card_id, in duplicates:
        if card_id in imported_cards:
            raise ValueError(f'ambiguous card_id {card_id}: multiple physical bodies')


def add_visual_sources(db, sources):
    from data.solar_visuals import _source

    for source in sources:
        _source(source)
        record = _bounded(source, 8192, 'visual source')
        before = db.execute('SELECT record FROM visual_sources WHERE id=?', (source['id'],)).fetchone()
        if before is not None and before[0] != record:
            raise ValueError('changed visual provenance requires a new source ID')
        db.execute('INSERT OR IGNORE INTO visual_sources VALUES (?,?)', (source['id'], record))


def add_visual(db, oid, target, visual):
    from data.solar_visuals import COMPONENTS, _orientation, _photometry, _shape, _size

    if visual is None:
        db.execute('DELETE FROM physical_visuals WHERE id=?', (oid,))
        return
    if visual.keys() != {'id', 'target', *COMPONENTS} or visual['id'] != oid or visual['target'] != target:
        raise ValueError('visual model must name the confirmed center')
    if visual['surface'] is not None:
        raise ValueError('source import does not provision texture assets')
    for key, validate in (('shape', _shape), ('size', _size), ('orientation', _orientation), ('photometry', _photometry)):
        value = visual[key]
        if value is not None:
            validate(value)
            if db.execute('SELECT 1 FROM visual_sources WHERE id=?', (value['source_id'],)).fetchone() is None:
                raise ValueError('missing visual source')
    db.execute('INSERT OR REPLACE INTO physical_visuals VALUES (?,?)', (oid, _bounded(visual, 8192, 'visual metadata')))


def envelope_records(registry, row, days, staged_assets):
    """Yield bucket-local bounds for each verified half-open coverage component."""
    from data.spk_provider import SPKChain, SPKKernel

    model = registry.model(row['model_id'])
    pairs = row['chain']
    model_ids = model.get('chain_assets', [None] * len(pairs))
    base, _ = MODEL['tdb_jd_interval']
    with ExitStack() as stack:
        opened = {}
        for mid in set(model_ids):
            dependency = registry.model(mid) if mid is not None else model
            sha = dependency['sha256']
            kernel = SPKKernel(staged_assets.get(sha) or registry.asset_path(dependency), sha)
            stack.callback(kernel.close)
            opened[mid] = kernel
        local = opened[None]
        for mid, pair in zip(model_ids, pairs):
            if mid is None:
                descriptors = local.links.get(tuple(pair), ())
                if not descriptors or any(segment.source.decode('ascii').strip() != model['provider_revision']
                                          for segment in descriptors):
                    raise ValueError('SPK segment source solution does not match the manifest')
        for start, stop in registry.coverage(row['id']):
            chain = SPKChain([opened[mid] for mid in model_ids], pairs, start, stop)
            first_bucket = math.floor((start-base) / days)
            last_bucket = math.ceil((stop-base) / days) - 1
            edges = [start, *(base + index * days for index in range(first_bucket + 1, last_bucket + 1)), stop]
            bounds = chain.bounds(edges, {})
            if len(bounds) != len(edges)-1:
                raise ValueError('adapter returned incomplete SPK bounds')
            for offset, (lower, upper) in enumerate(bounds):
                box = tuple(float(value) for pair in zip(lower, upper) for value in pair)
                yield first_bucket + offset, edges[offset], edges[offset + 1], box
