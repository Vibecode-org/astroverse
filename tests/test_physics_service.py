"""Standalone physics routes and readiness against an isolated temporal index."""

import hashlib
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.http_api import create_app
from backend.physics_api import install_physics_api
from data.temporal_index import EPOCH_JD, build_synthetic


HEALTH = '/api/physics/health'


class PhysicsServiceTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / 'temporal.sqlite'
        self.enterContext(patch.dict(os.environ, {'ASTROVERSE_PHYSICAL_PATH': ''}))
        self.index = build_synthetic(self.path, 8)
        self.ensure = self.enterContext(patch('backend.position_api.ensure_real', return_value=self.index))

    def test_standalone_routes_exclude_catalog_and_preserve_validators(self):
        # Exercise the actual ASGI entry point without closing the process-wide worker pool.
        with patch.dict(sys.modules, {'backend.app': None, 'backend.catalog': None, 'backend.prepare_runtime': None}):
            app = runpy.run_module('backend.physics')['app']

        with TestClient(app) as client:
            for path in ('/api/health', '/api/objects', '/api/search', '/api/live-ephemeris'):
                self.assertEqual(client.get(path).status_code, 404)
            for path in ('/api/positions/v1/contract', '/api/sources/v1/objects?id=synthetic-0000000',
                         f'/api/positions/v1/objects/synthetic-0000000?jd_tdb={EPOCH_JD}',
                         '/api/visuals/v1/solar-system', '/api/stellar-sky'):
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    etag = response.headers['etag']
                    if path.startswith(('/api/positions/', '/api/sources/')):
                        self.assertTrue(response.json()['synthetic'])
                        self.assertEqual(etag, f'"{hashlib.sha256(response.content).hexdigest()}"')
                    for value in ('*', f'"other", W/{etag}'):
                        conditional = client.get(path, headers={'If-None-Match': value})
                        self.assertEqual(conditional.status_code, 304)
                        self.assertEqual(conditional.content, b'')
                        self.assertEqual(conditional.headers['etag'], etag)
                        self.assertEqual(conditional.headers['cache-control'], response.headers['cache-control'])

    def test_readiness_requires_lifespan_and_a_readable_current_snapshot(self):
        app = create_app('Physics readiness test')
        install_physics_api(app)
        self.assertEqual(TestClient(app).get(HEALTH).status_code, 503)
        self.ensure.assert_not_called()
        with TestClient(app) as client:
            self.ensure.assert_called_once()
            ready = client.get(HEALTH)
            self.assertEqual(ready.json(), {'status': 'ok'})
            self.assertEqual(ready.headers['cache-control'], 'no-store')
            self.path.rename(self.path.with_suffix('.offline'))
            missing = client.get(HEALTH)
            self.assertEqual(missing.status_code, 503)
            self.assertEqual(missing.headers['cache-control'], 'no-store')
            build_synthetic(self.path, 16)
            self.assertEqual(client.get(HEALTH).status_code, 200)
            self.assertEqual(client.get('/api/sources/v1/objects').json()['total'], 16)
        self.assertEqual(TestClient(app).get(HEALTH).status_code, 503)
