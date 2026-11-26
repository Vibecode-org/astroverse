"""Generate the installation manifest for an audited, numerically verified SPK subset."""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from data.source_registry import BASE_REGISTRY, MODEL, expanded_base_rows, load_expanded_registry


SAT480 = 'sat480.bsp'
SAT480_TARGET = 65304
SAT480_CHAIN = [[0, 6], [6, 699], [699, SAT480_TARGET]]
PLANET_COLORS = {'mars': '#cf815b', 'jupiter': '#deb794', 'saturn': '#e8ce98',
                 'uranus': '#94d2d8', 'neptune': '#6f98e5'}


def stage_manifest(inventory, audit, plan, assets):
    models = []
    targets = {}
    for filename, body_ids in plan.items():
        model_id = 'jpl-' + filename.removesuffix('.bsp').replace('_', '-')
        asset = assets / f'solar-{filename}'
        with asset.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        source = audit['kernels'][filename]['url']
        model = filename.removesuffix('.bsp').upper()
        if filename == 'jup347.bsp':
            model = 'JUP347 with JUP365 Jupiter barycenter anchor'
        models.append(dict(
            MODEL, id=model_id, solver='jpl-spk-chain', revision=f'{model_id}-chain1',
            model=model, source=f'NASA/JPL {model}', source_url=source,
            asset=f'data/ephemeris/{asset.name}', sha256=digest, provider_revision=f'asset-sha256-{digest}',
            axes='right-handed equatorial XYZ, native JPL J2000 axes; no Y/Z permutation',
            accuracy_status='no per-vector physical uncertainty provided by the JPL SPK model',
        ))
        center, *target_ids = body_ids
        if not 4 <= center <= 8 or not target_ids:
            raise ValueError(f'missing system barycenter or bodies for {filename}')
        for target in target_ids:
            if target in targets:
                raise ValueError(f'duplicate admitted target {target}')
            if filename == SAT480:
                if center != 6 or target_ids != [SAT480_TARGET]:
                    raise ValueError('SAT480 must be restricted to S/2009 S 2')
                chain = SAT480_CHAIN
            else:
                chain = [[0, center], [center, target]]
            targets[target] = model_id, chain
    objects = []
    for identity in inventory['objects']:
        target = identity['jpl_id']
        if target not in targets:
            continue
        model_id, chain = targets.pop(target)
        oid = identity['id']
        if oid in BASE_REGISTRY.targets:
            raise ValueError(f'cannot replace an accepted baseline center: {oid}')
        objects.append(dict(
            id=oid, name=identity['name'], kind=identity['kind'], identity_type='body_center',
            color=PLANET_COLORS.get(oid, '#c6c5c3'), target=target, model_id=model_id,
            parent_id=identity['parent_id'], chain=chain,
        ))
    if targets:
        raise ValueError(f'could not resolve audited identities for targets {sorted(targets)}')
    return {'models': [MODEL, *models], 'objects': [*expanded_base_rows(), *objects]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('inventory', 'audit', 'plan', 'assets', 'output'):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    inventory, audit, plan = (json.loads(path.read_text()) for path in (args.inventory, args.audit, args.plan))
    manifest = stage_manifest(inventory, audit, plan, args.assets)
    with TemporaryDirectory(dir=args.output.parent) as directory:
        temp = Path(directory) / args.output.name
        with sqlite3.connect(temp) as db:
            db.executescript('''
                PRAGMA user_version = 1;
                CREATE TABLE models(ordinal INTEGER PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE bodies(ordinal INTEGER PRIMARY KEY, payload TEXT NOT NULL);
            ''')
            db.executemany('INSERT INTO models VALUES (?, ?)',
                           ((n, json.dumps(row, ensure_ascii=False)) for n, row in enumerate(manifest['models'])))
            db.executemany('INSERT INTO bodies VALUES (?, ?)',
                           ((n, json.dumps(row, ensure_ascii=False)) for n, row in enumerate(manifest['objects'])))
        registry = load_expanded_registry(temp)
        temp.replace(args.output)
    print(f'{len(registry.targets)} bodies, registry {registry.revision}')


if __name__ == '__main__':
    main()
