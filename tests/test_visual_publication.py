"""Offline identity, provenance, and HTTP validation for the solar visual release."""

from contextlib import closing, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.visual_api import install_visual_api
from data.solar_visuals import (COMPONENTS, PATH, REQUIRED_TARGETS, SATURN_RINGS_SOURCE, VERSION,
                                _result, add_saturn_rings, main, payload, publish, read)
from data.source_registry import BASE_REGISTRY, REGISTRY


ROUTE = '/api/visuals/v1/solar-system'
PRE_RINGS_REVISION = 'a42d7f8c5d63ee4fccc0560693e84bd313ffb85855e23f216e226699222aea21'
PRE_EARTH_REVISION = 'c0fdf6c1a94bf1fca0df4aa99ac6bff539c2583be9aa92eb8c43da404df2267a'
OLD_EARTH_SOURCE = {
    'id': 'surface-earth',
    'title': 'Solar System Scope / INOVE — earth_daymap',
    'url': 'https://www.solarsystemscope.com/textures/download/2k_earth_daymap.jpg',
    'revision': 'Published 2K download',
    'license': 'CC BY 4.0 https://creativecommons.org/licenses/by/4.0/',
    'sha256': '767ee1dc6eb3802699bfccf6f264880f8acd0b80de3191cd24984fe279b07b7c',
    'notes': ('Solar System Scope / INOVE (NASA imagery and elevation sources), '
              'https://www.solarsystemscope.com/textures/. Display composite with adjusted colors and possible gap fills. '
              'The publisher does not provide a cartographic accuracy. Nominal east-right, 0° at map center inferred '
              'from Greenwich, coastline distribution and polar continents; quantitative registration unverified.'),
}
SATURN_RINGS = {
    'source_id': 'nasa-nssdc-saturn-rings',
    'bands': [
        {'id': 'c', 'inner_radius_km': 74658, 'outer_radius_km': 91975},
        {'id': 'b', 'inner_radius_km': 91975, 'outer_radius_km': 117507},
        {'id': 'a', 'inner_radius_km': 122340, 'outer_radius_km': 136780},
    ],
}


class VisualPublicationTests(unittest.TestCase):
    def test_publication_matches_active_registry_and_source_manifest(self):
        release = read()
        self.assertEqual(release['version'], VERSION)
        self.assertEqual(release['registry_revision'], REGISTRY.revision)
        self.assertEqual({row['id']: row['target'] for row in release['objects']}, REGISTRY.targets)
        primary = {row['target']: row for row in release['objects'] if row['target'] in REQUIRED_TARGETS}
        self.assertEqual(set(primary), REQUIRED_TARGETS)
        for row in primary.values():
            with self.subTest(body_id=row['id']):
                for key in ('shape', 'size', 'orientation', 'surface'):
                    self.assertIsNotNone(row[key], key)
        self.assertEqual(primary[599]['shape']['axes_km'], [71492, 71492, 66854])
        self.assertEqual(primary[599]['orientation']['frame'], 'IAU_JUPITER')
        self.assertEqual(primary[399]['orientation']['frame'], 'IAU_EARTH')
        self.assertEqual(primary[399]['surface']['registration'], {
            'frame': 'EPSG_4326',
            'longitude_direction': 'east',
            'longitude_at_u0_deg': -180,
            'latitude_type': 'planetographic',
            'north_at_top': True,
            'accuracy_deg': None,
        })
        self.assertEqual({row['target']: row['rings'] for row in release['objects'] if 'rings' in row},
                         {699: SATURN_RINGS})
        self.assertTrue(any(row['size'] is not None and row['target'] not in REQUIRED_TARGETS
                            for row in release['objects']))
        self.assertTrue(any(all(row[key] is None for key in COMPONENTS) for row in release['objects']))
        manifest = json.loads(PATH.with_name('surface-sources.json').read_text())
        self.assertEqual(
            {row['id']: row['surface'] for row in release['objects'] if row['surface'] is not None},
            {row['id']: row['surface'] for row in manifest['objects']},
        )
        sources = {source['id']: source for source in release['sources']}
        self.assertEqual(sources[SATURN_RINGS['source_id']]['url'],
                         'https://nssdc.gsfc.nasa.gov/planetary/factsheet/satringfact.html')
        for source in manifest['sources']:
            self.assertEqual(sources[source['id']], source)
        with self.assertRaisesRegex(ValueError, 'registry or schema revision mismatch'):
            read(registry=BASE_REGISTRY)

    def test_republish_preserves_previous_file_after_bad_texture_or_identity(self):
        release = read()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            maps = []
            physics = {'objects': [], 'sources': []}
            for row in release['objects']:
                physics['objects'].append({key: value for key, value in row.items() if key not in ('surface', 'rings')})
                if row['surface'] is None:
                    continue
                encoded = row['id'].encode()
                (root / (row['id'] + '.jpg')).write_bytes(encoded)
                digest = sha256(encoded).hexdigest()
                surface = dict(row['surface'], sha256=digest, url=f"/planet-textures/{digest}/{row['id']}.jpg")
                maps.append({'id': row['id'], 'surface': surface})
            surface_ids = {row['surface']['source_id'] for row in maps}
            surfaces = {'objects': maps, 'sources': []}
            for source in release['sources']:
                if source['id'] == SATURN_RINGS_SOURCE:
                    continue
                (surfaces if source['id'] in surface_ids else physics)['sources'].append(source)
            output = root / 'release.sqlite'
            publication = publish(physics, surfaces, root, output)
            self.assertEqual(read(output), publication)
            saturn = next(row for row in publication['objects'] if row['id'] == 'saturn')
            self.assertEqual(saturn['rings'], SATURN_RINGS)
            for file, bundle in ((root/'physics.json', physics), (root/'surfaces.json', surfaces)):
                file.write_text(json.dumps(bundle))
            target = root/'cli.sqlite'
            for args in (['publish', str(root/'physics.json'), str(root/'surfaces.json'), str(root), '--output', str(target)],
                         ['verify', str(target)]):
                with patch('sys.argv', ['solar_visuals', *args]), redirect_stdout(StringIO()) as printed:
                    main()
                self.assertIn(publication['revision'], printed.getvalue())
            snapshot = output.read_bytes()
            (root / (maps[0]['id'] + '.jpg')).write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'asset checksum mismatch'):
                publish(physics, surfaces, root, output)
            invalid = dict(physics, objects=physics['objects'] + physics['objects'][:1])
            with self.assertRaisesRegex(ValueError, 'invalid imported visual identity'):
                publish(invalid, surfaces, root, output)
            self.assertEqual(output.read_bytes(), snapshot)

    def test_old_release_preserves_revision_and_can_be_extended_without_textures(self):
        with TemporaryDirectory() as directory:
            old = Path(directory) / 'old.sqlite'
            upgraded = Path(directory) / 'upgraded.sqlite'
            shutil.copyfile(PATH, old)
            earth = next(row['surface'] for row in read()['objects'] if row['target'] == 399)
            old_sha = OLD_EARTH_SOURCE['sha256']
            old_surface = dict(earth, sha256=old_sha, url=f'/planet-textures/{old_sha}/earth.jpg',
                               registration=dict(earth['registration'], frame=None, latitude_type=None))
            with closing(sqlite3.connect(old)) as db, db:
                db.execute('DROP TABLE rings')
                db.execute('DELETE FROM sources WHERE id = ?', (SATURN_RINGS_SOURCE,))
                db.execute('UPDATE sources SET record = ? WHERE id = ?', (json.dumps(OLD_EARTH_SOURCE), 'surface-earth'))
                db.execute('UPDATE bodies SET surface = ? WHERE target = 399', (json.dumps(old_surface),))
                db.execute("UPDATE metadata SET value = ? WHERE key = 'revision'", (PRE_RINGS_REVISION,))
            old_bytes = old.read_bytes()
            release = read(old)
            self.assertEqual(release['revision'], PRE_RINGS_REVISION)
            self.assertTrue(all('rings' not in row for row in release['objects']))
            with patch('sys.argv', ['solar_visuals', 'add-saturn-rings', str(old), '--output', str(upgraded)]), \
                    redirect_stdout(StringIO()):
                main()
            new_release = read(upgraded)
            self.assertEqual(new_release['revision'], PRE_EARTH_REVISION)
            self.assertEqual(next(row['surface'] for row in new_release['objects'] if row['target'] == 399), old_surface)
            self.assertEqual(next(row['rings'] for row in new_release['objects'] if row['target'] == 699), SATURN_RINGS)
            self.assertEqual(old.read_bytes(), old_bytes)
            self.assertEqual(add_saturn_rings(upgraded, upgraded), new_release)

    def test_rejects_bad_component_schema_and_provenance(self):
        release = read()
        for component, edits, error in (
            ('shape', {'axes_km':[1,0,3]}, 'semiaxes'),
            ('shape', {'extra':'field'}, 'invalid fields'),
            ('shape', {'source_id':'unpublished'}, 'invalid shape source'),
            ('size', {'mean_radius_km':-1}, 'mean radius'),
            ('orientation', {'accuracy_deg':-1}, 'IAU PCK'),
            ('orientation', {'phase_meridian_deg':[1]*129}, 'IAU PCK'),
            ('surface', {'height':4096, 'width':8192}, 'invalid surface map'),
            ('surface', {'url':'https://wrong.example/map.jpg'}, 'invalid surface map'),
            ('registration', {'longitude_at_u0_deg':361}, 'invalid surface registration'),
            ('photometry', {'geometric_albedo':-1}, 'invalid photometry'),
        ):
            rows = deepcopy(release['objects'])
            jupiter = next(row for row in rows if row['id']=='jupiter')
            selected = jupiter['surface']['registration'] if component == 'registration' else jupiter[component]
            selected.update(edits)
            with self.subTest(component=component, edits=edits), self.assertRaisesRegex(ValueError, error):
                _result(rows, release['sources'], REGISTRY)

        rows = release['objects']
        sources = release['sources']
        for candidate, error in (([], 'source count'), (sources+sources[:1], 'duplicate visual source'),
                                 ([dict(sources[0], url='file:///tmp/data'), *sources[1:]], 'invalid visual source URL'),
                                 ([dict(sources[0], id='Space'), *sources[1:]], 'invalid visual source metadata'),
                                 (sources+[dict(sources[0], id='unused')], 'unreferenced visual source')):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                _result(rows, candidate, REGISTRY)
        with self.assertRaisesRegex(ValueError, 'active NAIF registry'):
            _result(rows[1:], sources, REGISTRY)
        with self.assertRaisesRegex(ValueError, 'invalid NAIF target'):
            _result([dict(rows[0], target=float(rows[0]['target'])), *rows[1:]], sources, REGISTRY)
        jupiter = next(row for row in rows if row['id']=='jupiter')
        with self.assertRaisesRegex(ValueError, 'missing required surface'):
            _result([dict(row, surface=None) if row is jupiter else row for row in rows], sources, REGISTRY)

    def test_rejects_rings_for_wrong_body_invalid_spans_or_source(self):
        release = read()
        for key, value, error in (
            ('c_inner', 50000, 'ring boundary'),
            ('b_inner', 91000, 'ring boundary'),
            ('a_inner', 117507, 'Cassini Division'),
            ('a_outer', 100000, 'band limits or order'),
            ('c_id', 'd', 'band limits or order'),
            ('source', 'unknown-rings-source', 'invalid rings source'),
        ):
            rows = deepcopy(release['objects'])
            rings = next(row['rings'] for row in rows if row['target'] == 699)
            if key == 'source':
                rings['source_id'] = value
            else:
                band_id, field = key.split('_')
                band = next(band for band in rings['bands'] if band['id'] == band_id)
                band[field if field == 'id' else f'{field}_radius_km'] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, error):
                _result(rows, release['sources'], REGISTRY)
        rows = deepcopy(release['objects'])
        next(row for row in rows if row['target'] == 599)['rings'] = SATURN_RINGS
        with self.assertRaisesRegex(ValueError, 'oriented Saturn body center'):
            _result(rows, release['sources'], REGISTRY)

    def test_corrupt_sqlite_schema_and_oversized_response_fail_closed(self):
        with TemporaryDirectory() as directory:
            candidate = Path(directory) / PATH.name
            for sql, error in (('PRAGMA user_version=0', 'SQLite version'), ('DELETE FROM metadata', 'SQLite metadata'),
                               ("UPDATE sources SET id='edited' WHERE id=(SELECT min(id) FROM sources)", 'source index mismatch'),
                               ("UPDATE rings SET id='jupiter'", 'SQLite ring identity'),
                               ("UPDATE rings SET record=json_set(record, '$.bands[2].outer_radius_km', 136781)",
                                'content revision mismatch')):
                shutil.copyfile(PATH, candidate)
                with closing(sqlite3.connect(candidate)) as db, db:
                    db.execute(sql)
                with self.subTest(sql=sql), self.assertRaisesRegex(ValueError, error):
                    read(candidate)
        with patch('data.solar_visuals.MAX_PAYLOAD', 1), self.assertRaisesRegex(ValueError, 'byte limit'):
            payload()

    def test_endpoint_etag_and_corrupt_release_fail_closed(self):
        app = FastAPI()
        install_visual_api(app, lambda header, etag: header in (etag, '*'))
        with TestClient(app) as client:
            response = client.get(ROUTE)
            self.assertEqual(response.status_code, 200)
            self.assertEqual({row['target']: row['rings'] for row in response.json()['objects'] if 'rings' in row},
                             {699: SATURN_RINGS})
            etag = response.headers['etag']
            self.assertEqual(etag, '"' + response.json()['revision'] + '"')
            self.assertEqual(client.get(ROUTE, headers={'If-None-Match': etag}).status_code, 304)

        with TemporaryDirectory() as directory:
            candidate = Path(directory) / PATH.name
            shutil.copyfile(PATH, candidate)
            with closing(sqlite3.connect(candidate)) as db, db:
                db.execute("UPDATE bodies SET size=json_set(size, '$.mean_radius_km', 71000) WHERE target=599")
            with self.assertRaisesRegex(ValueError, 'content revision mismatch'):
                read(candidate)
            app = FastAPI()
            install_visual_api(app, lambda header, etag: header in (etag, '*'), candidate)
            with TestClient(app) as client:
                unavailable = client.get(ROUTE, headers={'If-None-Match': '*'})
                self.assertEqual(unavailable.status_code, 503)
                self.assertEqual(unavailable.headers['cache-control'], 'no-store')
