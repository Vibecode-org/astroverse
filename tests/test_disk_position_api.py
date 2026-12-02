"""The shipped publication through exact registry reads and positions/1."""

from contextlib import closing
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.position_api import install_position_api
from data.ephemeris import Ephemeris, TDB_START, TDB_STOP
from data.asset_paths import ASSET_ROOT
from data.physical_publication import BOOTSTRAP_ROOT, ensure_publication, open_publication, publish
from data.physical_registry import DiskSourceRegistry
from data.spatial_temporal import SPATIAL_SCHEMA, candidate_rows, insert_envelope


class DiskPositionApiTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        self.enterContext(patch.dict(os.environ, ASTROVERSE_PHYSICAL_PATH=str(BOOTSTRAP_ROOT)))
        install_position_api(app, lambda supplied, etag: supplied in ('*', etag))
        self.client = self.enterContext(TestClient(app))
        self.prefix = '/api/positions/v1/'
        self.sources = '/api/sources/v1/objects'
        self.contract = self.client.get(self.prefix+'contract').json()
        self.pin = {'revision': self.contract['revision'], 'temporal_revision': self.contract['temporal_revision'],
                    'jd_tdb': 2458849.5}

    def test_paged_and_exact_registry_share_the_published_identity(self):
        first = self.client.get(self.sources, params={'limit': 5}).json()
        self.assertEqual(len(first['objects']), 5)
        self.assertEqual(first['next_offset'], 5)
        self.assertGreater(first['total'], self.contract['supported_ids_total'])
        exact = self.client.get(self.sources, params=[('id', '1_ceres'), ('id', 'Ceres'), ('id', 'unknown'),
                                                     ('revision', first['revision'])])
        self.assertEqual(exact.status_code, 200, exact.text)
        body = exact.json()
        self.assertEqual([row['id'] for row in body['objects']], ['ceres'])
        self.assertEqual(body['objects'][0]['card_id'], 'ceres')
        self.assertEqual(body['visuals']['registry_revision'], first['revision'])
        self.assertEqual(body['visuals']['objects'][0]['target'], 20000001)
        self.assertEqual(body['visuals']['sources'][0]['id'], body['visuals']['objects'][0]['size']['source_id'])
        for query in ({'id':'ceres','q':'ceres'}, {'id':'ceres','offset':1}, {'id':'x'*129}):
            self.assertEqual(self.client.get(self.sources, params=query).status_code, 422)
        stale = self.client.get(self.sources, params={'revision':'stale'}, headers={'If-None-Match':'*'})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.headers['cache-control'], 'no-store')

    def test_solver_alias_discovery_and_admission_share_revisions(self):
        publication = open_publication(BOOTSTRAP_ROOT)
        before = []
        original = Ephemeris.evaluate

        def measured(engine, **kwargs):
            before.extend(kwargs['ids'])
            return original(engine, **kwargs)

        with patch.object(Ephemeris, 'evaluate', measured):
            overflow = self.client.get(self.prefix+'nearby', params={**self.pin, 'anchor':'sun',
                'ox':0, 'oy':0, 'oz':0, 'dx':0, 'dy':0, 'dz':0, 'include_sky':True, 'radius':1e10})
            self.assertEqual(overflow.status_code, 413, overflow.text)
            self.assertEqual(overflow.json()['detail']['code'], 'temporal_candidate_overflow')
            self.assertEqual(before, [])
            single = self.client.get(self.prefix+'objects/1_ceres', params=self.pin).json()
            self.assertEqual(before, ['ceres'])
        ceres = single['objects'][0]
        self.assertEqual(ceres['target'], 20000001)
        self.assertIsNotNone(ceres['position'])
        self.assertEqual(single['registry_revision'], publication.revision)
        near = self.client.get(self.prefix+'nearby', params={**self.pin, 'anchor':'1_ceres',
                               'dx':0, 'dy':0, 'dz':0, 'radius':0, 'include_sky':True}).json()
        self.assertIn(single['sector'], [sector['id'] for sector in near['sectors']])
        self.assertEqual(near['query']['anchor_position_km'], ceres['position'])
        self.assertEqual(near['registry_revision'], single['registry_revision'])
        self.assertEqual(self.client.get(self.prefix+'sectors/'+single['sector'], params=self.pin).json()['objects'], [ceres])
        for oid in ('moon-s-2005-s-1', 'moon-s-2009-s-1'):
            self.assertIsNone(self.client.get(self.prefix+'objects/'+oid, params=self.pin).json()['objects'][0]['position'])
        for jd in (TDB_START, math.nextafter(TDB_STOP, -math.inf), TDB_STOP):
            result = self.client.get(self.prefix+'objects/ceres', params={**self.pin, 'jd_tdb':jd})
            self.assertEqual(result.status_code, 200 if jd < TDB_STOP else 422)

    def test_live_publication_switch_rejects_old_pins_and_honors_coverage_gaps(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        root = folder / 'physical'
        old = ensure_publication(root)
        self.enterContext(patch.dict(os.environ, ASTROVERSE_PHYSICAL_PATH=str(root)))
        url = self.prefix + 'objects/ceres'
        old_frame = self.client.get(url, params=self.pin)
        self.assertEqual(old_frame.status_code, 200)
        manifest_path = ASSET_ROOT / 'data/ephemeris/pilot-update-ceres.json'
        manifest = json.loads(manifest_path.read_text())
        record, = manifest['records']
        record['coverage'] = [[TDB_START, self.pin['jd_tdb']]]
        asset = record['model']['asset']
        shutil.copyfile(manifest_path.parent / asset, folder / asset)
        candidate = folder / 'candidate.json'
        candidate.write_text(json.dumps(manifest))
        new, changed = publish(root, import_path=candidate, expected_revision=old.revision)
        self.assertTrue(changed)
        self.assertEqual(self.client.get(url, params=self.pin).status_code, 409)
        gap = self.client.get(url, params={'jd_tdb':self.pin['jd_tdb']}).json()
        self.assertEqual(gap['registry_revision'], new.revision)
        self.assertEqual(gap['objects'][0]['reason'], 'outside_ephemeris_coverage')
        self.assertIsNone(gap['objects'][0]['position'])
        before = self.client.get(url, params={'jd_tdb':math.nextafter(self.pin['jd_tdb'], -math.inf)})
        self.assertEqual(before.json()['objects'][0]['status'], 'computed')
        with closing(Ephemeris(registry=old)) as engine:
            result = engine.evaluate(jd_tdb=self.pin['jd_tdb'], ids=['ceres'])
            self.assertEqual(result['objects'], old_frame.json()['objects'])

    def test_unavailable_publication_and_scientific_asset_fail_closed(self):
        with patch.object(DiskSourceRegistry, 'asset_path', side_effect=OSError('missing verified BSP')):
            response = self.client.get(self.prefix+'objects/pallas', params=self.pin)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        with patch('data.physical_publication.open_publication', side_effect=ValueError('invalid CURRENT')):
            for path in (self.sources, self.prefix+'contract', self.prefix+'objects/ceres'):
                with self.subTest(path=path):
                    response = self.client.get(path, params=self.pin if path.endswith('ceres') else {})
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers['cache-control'], 'no-store')

    def test_malformed_disk_pointer_fails_closed_and_recovers(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        pointer = root / 'CURRENT'
        routes = (
            (self.sources, {}),
            (self.prefix + 'contract', {}),
            (self.prefix + 'objects/ceres', self.pin),
            (self.prefix + 'nearby', {**self.pin, 'anchor': 'sun', 'dx': 0, 'dy': 0, 'dz': 0, 'radius': 0}),
        )
        with patch.dict(os.environ, ASTROVERSE_PHYSICAL_PATH=str(root)):
            for invalid in ([], None):
                pointer.write_text(json.dumps(invalid))
                for path, params in routes:
                    with self.subTest(pointer=invalid, path=path):
                        response = self.client.get(path, params=params, headers={'If-None-Match': '*'})
                        self.assertEqual(response.status_code, 503, response.text)
                        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertEqual(self.client.get(self.prefix + 'contract').json(), self.contract)

    def test_solver_reopens_evicted_resources_without_unbounded_evaluation(self):
        publication = open_publication(BOOTSTRAP_ROOT)
        ceres_model = publication.model(publication.object('ceres')['model_id'])
        local_ceres = Path(self.enterContext(TemporaryDirectory())) / 'ceres.bsp'
        shutil.copyfile(publication.asset_path(ceres_model), local_ceres)
        asset_path = DiskSourceRegistry.asset_path

        def local_path(registry, model):
            return local_ceres if model['sha256'] == ceres_model['sha256'] else asset_path(registry, model)

        self.enterContext(patch.object(DiskSourceRegistry, 'asset_path', local_path))
        with closing(Ephemeris(registry=publication)) as engine, patch('data.ephemeris.MAX_DISK_KERNELS', 2):
            with self.assertRaisesRegex(ValueError, 'bounded body selection'):
                engine.evaluate(jd_tdb=self.pin['jd_tdb'])
            ceres = engine.evaluate(jd_tdb=self.pin['jd_tdb'], ids=['ceres'])
            ceres_asset = (local_ceres, ceres_model['sha256'])
            engine.evaluate(jd_tdb=self.pin['jd_tdb'], ids=['pallas'])
            self.assertNotIn(ceres_asset, engine.disk_kernels)
            self.assertEqual(len(engine.disk_kernels), 2)
            with patch('data.spk_provider.hashlib.file_digest', side_effect=AssertionError('unnecessary rehash')):
                self.assertEqual(engine.evaluate(jd_tdb=self.pin['jd_tdb'], ids=['ceres']), ceres)
            engine.evaluate(jd_tdb=self.pin['jd_tdb'], ids=['pallas'])
            self.assertNotIn(ceres_asset, engine.disk_kernels)
            with local_ceres.open('r+b') as stream:
                stream.write(b'X')
            with self.assertRaisesRegex(OSError, 'Pinned SPK unavailable'):
                engine.evaluate(jd_tdb=self.pin['jd_tdb'], ids=['ceres'])


class SpatialWindowsTests(unittest.TestCase):
    def test_half_open_gap_moving_boxes_and_float32_tangency(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript('CREATE TABLE sectors(id TEXT PRIMARY KEY, object_count INTEGER);' + SPATIAL_SCHEMA)
            db.execute("INSERT INTO sectors VALUES ('physical:test', 1)")
            a, b, c, d = 2451544.5, 2451545.5, 2451546.5, 2451547.5
            edge = 1e9 + 17.1234
            insert_envelope(db, 'physical:test', 0, a, b, [edge, edge+1, 0, 0, 0, 0])
            insert_envelope(db, 'physical:test', 0, c, d, [edge+1000, edge+1001, 0, 0, 0, 0])
            with self.assertRaisesRegex(ValueError, 'overlapping'):
                insert_envelope(db, 'physical:test', 0, c+.5, d+.5, [edge, edge+1, 0, 0, 0, 0])
            with self.assertRaisesRegex(ValueError, 'invalid'):
                insert_envelope(db, 'physical:test', -1, c, d, [edge, edge-1, 0, 0, 0, 0])
            for jd, expected in ((a, True), (math.nextafter(b, -math.inf), True), (b, False),
                                 (c, False), (d, False), (a, True)):
                self.assertEqual(bool(candidate_rows(db, [edge-5, 0, 0], 5, 0, 17, jd=jd)), expected)
            self.assertTrue(candidate_rows(db, [edge+1005, 0, 0], 5, 0, 17, jd=c))

    def test_rounded_time_false_hits_have_a_separate_admission_limit(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript('CREATE TABLE sectors(id TEXT PRIMARY KEY, object_count INTEGER);' + SPATIAL_SCHEMA)
            stop = 2460000.123456
            for index in range(200):
                sid = f'physical:{index}'
                db.execute('INSERT INTO sectors VALUES (?,1)', (sid,))
                insert_envelope(db, sid, 0, stop - 1, stop, [0, 0, 0, 0, 0, 0])
            rows = candidate_rows(db, [0, 0, 0], 0, 0, 17, jd=math.nextafter(stop, math.inf))
            self.assertEqual(rows, [(None, 0, None, None, None, None, None, None, 65)])
