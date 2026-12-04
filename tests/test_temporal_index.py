"""Bounded temporal index and immutable-publication regression checks."""
import json
import os
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.position_api import install_position_api

from data.real_temporal import CORE_IDS, OBJECTS, PROFILE, SECTORS, build_real, source_page
from data.temporal_index import (TemporalIndex, build_synthetic, ensure_real,
                                 EPOCH_JD, MAX_MEMBERS, MAX_SECTORS, normalize_time)


class TemporalIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.temp.name) / 'temporal.sqlite'
        cls.index = build_synthetic(cls.path, 2304)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_bounded_dense_sparse_empty_and_overflow(self):
        with self.index.snapshot() as snapshot:
            dense = snapshot.candidates([0, 0, 0], 100000, EPOCH_JD)
            self.assertEqual({row['id'] for row in dense}, {f'temporal:{i:07d}' for i in range(16)})
            self.assertEqual(sum(row['object_count'] for row in dense), 2048)
            sparse = snapshot.candidates([2e6, 0, 0], 100000, EPOCH_JD)
            self.assertEqual([row['id'] for row in sparse], ['temporal:0000017'])
            self.assertEqual(snapshot.candidates([0, 1e9, 0], 100000, EPOCH_JD), [])
            statements = []
            snapshot.db.set_trace_callback(statements.append)
            with self.assertRaises(OverflowError):
                snapshot.candidates([0, 0, 0], 1e12, EPOCH_JD)
            self.assertTrue(any('LIMIT 17' in sql for sql in statements))
            self.assertFalse(any('FROM bodies' in sql for sql in statements))

    def test_synthetic_metadata_lookup_preserves_the_synthetic_label(self):
        app = FastAPI()
        install_position_api(app, lambda *_: False, temporal_index_factory=lambda: self.index)
        with TestClient(app) as client:
            response = client.get('/api/sources/v1/objects', params=[
                ('id', 'synthetic-0000000'), ('id', 'missing'), ('id', 'synthetic-0000000')])
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result['synthetic'])
        self.assertEqual([row['id'] for row in result['objects']], ['synthetic-0000000'])

    def test_members_exact_time_null_and_unknown(self):
        with self.index.snapshot() as snapshot:
            rows = snapshot.members('temporal:0000017')
            self.assertEqual(len(rows), MAX_MEMBERS)
            self.assertIsNone(snapshot.members('missing'))
            self.assertIsNone(snapshot.object('missing'))
            for jd in (EPOCH_JD, EPOCH_JD+1, EPOCH_JD-1, EPOCH_JD):
                result = snapshot.positions(rows, jd)
                for row in result:
                    n = int(row['id'].rsplit('-', 1)[1]); s, i = divmod(n, 128)
                    if i == 127:
                        self.assertIsNone(row['position'])
                        self.assertEqual(row['status'], 'unknown')
                    else:
                        expected = [(s-15)*1e6+(i-63.5)*1000-100*(jd-EPOCH_JD),
                                    (s%3-1)*10*(jd-EPOCH_JD), (i%8-3.5)*1000]
                        self.assertEqual(row['position'], expected)

    def test_missing_or_invalid_publication_fails_closed(self):
        with self.assertRaises(sqlite3.Error):
            TemporalIndex(Path(self.temp.name) / 'missing.sqlite')
        bad = Path(self.temp.name) / 'bad.sqlite'
        bad.write_bytes(b'not sqlite')
        with self.assertRaises(sqlite3.Error):
            TemporalIndex(bad)
        with self.assertRaises(ValueError):
            build_synthetic(bad, 0)

    def test_atomic_replacement_preserves_old_readers_and_failure_keeps_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'index.sqlite'
            index = build_synthetic(path, 128)
            before = path.read_bytes()
            with patch('data.temporal_index.os.replace', side_effect=OSError('injected')):
                with self.assertRaises(OSError):
                    build_synthetic(path, 256)
            self.assertEqual(path.read_bytes(), before)
            with index.snapshot() as old:
                old_revision = old.metadata['revision']
                build_synthetic(path, 256)
                self.assertEqual(old.metadata['revision'], old_revision)
                self.assertIsNone(old.object('synthetic-0000128'))
                with index.snapshot() as new:
                    self.assertNotEqual(new.metadata['revision'], old_revision)
                    self.assertIsNotNone(new.object('synthetic-0000128'))

    def test_time_is_validated(self):
        for arguments in ({}, {'at':'now'}, {'jd_tdb':float('nan')},
                          {'at':'2026-01-01T00:00:00Z','jd_tdb':EPOCH_JD}):
            with self.assertRaises(ValueError):
                normalize_time(**arguments)
        jd, at = normalize_time(at='2026-01-01T00:00:00Z')
        self.assertTrue(math.isfinite(jd))
        self.assertEqual(at,'2026-01-01T00:00:00+00:00')



class RealTemporalPublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.original = Path(temp.name) / 'original.sqlite'
        cls.index = ensure_real(cls.original)
        cls.bytes = cls.original.read_bytes()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'real.sqlite'
        self.path.write_bytes(self.bytes)

    def test_reopen_is_read_only_and_real_query_reads_one_bucket(self):
        with patch('data.de440_bounds.iter_bounds', side_effect=AssertionError('unexpected regeneration')):
            index = ensure_real(self.path)
        self.assertEqual(index.metadata, self.index.metadata)
        self.assertEqual(self.path.read_bytes(), self.bytes)
        with index.snapshot() as snapshot:
            self.assertEqual([r['id'] for r in snapshot.members('solar:verified')], list(CORE_IDS))
            for oid in CORE_IDS:
                self.assertEqual([r['id'] for r in snapshot.members('solar:' + oid)], [oid])
            for oid, sid in zip(OBJECTS, SECTORS):
                self.assertEqual(snapshot.object(oid)['sector_id'], sid)
            statements = []
            snapshot.db.set_trace_callback(statements.append)
            self.assertEqual(snapshot.candidates([1e12]*3, 1, EPOCH_JD), [])
            self.assertEqual(len(statements), 1)
            self.assertIn('WHERE bucket=', statements[0])
            with self.assertRaises(ValueError):
                snapshot.candidates([0]*3, 1, index.metadata['interval'][1])

    def test_real_republication_revisions_reader_isolation_and_failure(self):
        current = ensure_real(self.path)
        with current.snapshot() as old:
            revision = old.metadata['temporal_revision']
            old_candidates = old.candidates([0]*3, 1e12, EPOCH_JD)
            new = build_real(self.path, bucket_days=16)
            self.assertEqual(old.metadata['temporal_revision'], revision)
            self.assertEqual(old.candidates([0]*3, 1e12, EPOCH_JD), old_candidates)
            with current.snapshot() as reopened:
                self.assertEqual(reopened.metadata, new.metadata)
                self.assertNotEqual(reopened.metadata['temporal_revision'], revision)
                self.assertEqual(reopened.metadata['revision'], old.metadata['revision'])
        stable = self.path.read_bytes()
        with patch('data.real_temporal.KERNEL_PATH', self.path):
            with self.assertRaisesRegex(ValueError, 'checksum'):
                ensure_real(self.path)

        with patch('data.de440_bounds.iter_bounds', return_value=iter([])):
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                build_real(self.path)
        self.assertEqual(self.path.read_bytes(), stable)
        self.assertEqual(ensure_real(self.path).metadata, new.metadata)
        self.assertFalse(list(self.path.parent.glob('*.tmp')))

    def test_corrupt_bucket_missing_bounds_or_identity_fails_closed(self):
        index = ensure_real(self.path)
        for sql, value in [
            ('UPDATE real_buckets SET proof=zeroblob(length(proof)) WHERE bucket=0', None),
            ('UPDATE real_buckets SET payload=zeroblob(length(payload)) WHERE bucket=0', None),
            ('UPDATE real_buckets SET payload=(SELECT payload FROM real_buckets WHERE bucket=1) WHERE bucket=0', None),
            ('DELETE FROM real_buckets WHERE bucket=0', None),
            ('UPDATE bodies SET sector_id=? WHERE n=0', 'solar:earth'),
            ("UPDATE metadata SET value=? WHERE key='bounds_root'", json.dumps('a'*64)),
            ("UPDATE metadata SET value=? WHERE key='algorithm'", json.dumps('stale')),
        ]:
            with self.subTest(sql=sql):
                self.path.write_bytes(self.bytes)
                with sqlite3.connect(self.path) as db:
                    db.execute(sql, (value,) if value is not None else ())
                with self.assertRaises(ValueError):
                    ensure_real(self.path)
                with self.assertRaises(ValueError):
                    with index.snapshot() as snapshot:
                        snapshot.candidates([0]*3, 1, index.metadata['interval'][0])

    @unittest.skipUnless(PROFILE == 'real-solar', 'requires the installed expanded publication')
    def test_persisted_solar_sources_page_and_reject_damage(self):
        index = ensure_real(self.path)
        with index.snapshot() as snapshot:
            page = source_page(snapshot.db, snapshot.metadata, 0, 2, '')
            self.assertEqual(page['profile'], 'solar-verified')
            self.assertEqual(page['total'], len(OBJECTS))
            self.assertEqual(page['next_offset'], 2)
            self.assertEqual([row['id'] for row in page['objects']], list(CORE_IDS[:2]))
            moon = source_page(snapshot.db, snapshot.metadata, 0, 128, 'ЛУНА')
            self.assertEqual(moon['objects'][0]['parent_id'], 'earth')
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE source_bodies SET record='{}' WHERE id='moon'")
        with self.assertRaisesRegex(ValueError, 'persisted solar source'):
            ensure_real(self.path)
        with index.snapshot() as snapshot, self.assertRaisesRegex(ValueError, 'invalid solar source'):
            source_page(snapshot.db, snapshot.metadata, 0, 128, 'ЛУНА')

    @unittest.skipUnless(PROFILE == 'real-solar', 'requires the installed expanded publication')
    def test_legacy_solar_release_delivers_pinned_exact_visual_metadata(self):
        app = FastAPI()
        install_position_api(app, lambda *_: False, temporal_index_factory=lambda: self.index)
        with TestClient(app) as client:
            url = '/api/sources/v1/objects'
            page = client.get(url, params={'limit': 2}).json()
            response = client.get(url, params=[('id', 'earth'), ('id', 'jupiter'), ('id', 'missing'),
                                               ('revision', page['revision'])])
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result['revision'], page['revision'])
        self.assertEqual([row['id'] for row in result['objects']], ['earth', 'jupiter'])
        self.assertEqual([row['id'] for row in result['visuals']['objects']], ['earth', 'jupiter'])
        self.assertTrue(result['visuals']['sources'])

    def test_missing_selected_publication_and_wrong_live_profile(self):
        index = ensure_real(self.path)
        self.path.unlink()
        with patch.dict(os.environ, {'ASTROVERSE_REAL_TEMPORAL_PATH': str(self.path)}):
            with self.assertRaises(sqlite3.Error):
                ensure_real()
            self.assertFalse(self.path.exists())
        build_synthetic(self.path, 1)
        with self.assertRaises(ValueError):
            with index.snapshot():
                self.fail('live profile substitution accepted')
        with self.assertRaises(ValueError):
            build_real(self.path)
