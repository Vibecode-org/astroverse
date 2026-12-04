"""The expanded runtime registry loads bounded, ordered SQLite publications."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from data.source_registry import BASE_REGISTRY, MODEL, SourceRegistry, expanded_base_rows, load_expanded_registry


MARS_KERNEL = dict(MODEL, id='jpl-test-mars', solver='jpl-spk-chain')
MARS = dict(id='mars', target=499, identity_type='body_center', model_id=MARS_KERNEL['id'],
            name='Mars', kind='planet', color='#cf815b', parent_id='sun', chain=[[0, 4], [4, 499]])


class ExpandedRegistryTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / 'registry.sqlite'

    def write_db(self, models, bodies, version=1):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f'PRAGMA user_version = {version}')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS models(ordinal INTEGER PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS bodies(ordinal INTEGER PRIMARY KEY, payload TEXT NOT NULL);
                DELETE FROM models;
                DELETE FROM bodies;
            ''')
            db.executemany('INSERT INTO models VALUES (?, ?)', enumerate(map(json.dumps, models)))
            db.executemany('INSERT INTO bodies VALUES (?, ?)', enumerate(map(json.dumps, bodies)))

    def test_order_centers_and_parents(self):
        self.write_db([MODEL, MARS_KERNEL], [*expanded_base_rows(), MARS])
        registry = load_expanded_registry(self.path)
        self.assertEqual(tuple(registry.targets), (*BASE_REGISTRY.targets, 'mars'))
        self.assertEqual(registry.object('mars'), MARS)
        self.assertEqual(registry.page(limit=1)['objects'][0]['id'], 'sun')
        self.assertEqual(registry.object('moon')['parent_id'], 'earth')
        self.assertNotEqual(registry.revision, BASE_REGISTRY.revision)

    def test_unknown_version_missing_baseline_and_oversize(self):
        base = expanded_base_rows()
        fixtures = (
            ([MODEL, MARS_KERNEL], [*base, MARS], 0, 'version'),
            ([MODEL, MARS_KERNEL], [*reversed(base), MARS], 1, 'pinned baseline'),
            ([MODEL, MARS_KERNEL], [*base, dict(MARS, parent_id='earth')], 1, 'invalid expanded Solar System parent'),
            ([MODEL, MARS_KERNEL], [{}] * 513, 1, 'capacity exceeded'),
            ([{}] * 129, [*base, MARS], 1, 'capacity exceeded'),
        )
        for models, bodies, version, error in fixtures:
            with self.subTest(error=error):
                self.write_db(models, bodies, version)
                with self.assertRaisesRegex(ValueError, error):
                    load_expanded_registry(self.path)
        self.write_db([MODEL, MARS_KERNEL], [*base, 'x' * (64 * 1024)])
        with self.assertRaises(sqlite3.DataError):
            load_expanded_registry(self.path)

    def test_chain_identity_and_parent_errors(self):
        base = expanded_base_rows()
        for mutation, error in (
            ({'chain': None}, 'missing or invalid NAIF segment chain'),
            ({'chain': [[0, 4], [0, 499]]}, 'invalid NAIF segment chain'),
            ({'chain': [[0, 4], [4, 3], [3, 4], [4, 499]]}, 'invalid NAIF segment chain'),
            ({'chain': [[0, 4], [4, 401]]}, 'does not reach body target'),
            ({'parent_id': 10}, 'invalid parent ID'),
            ({'parent_id': 'unlisted'}, 'missing or invalid catalog parent ID'),
        ):
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, error):
                SourceRegistry([MODEL, MARS_KERNEL], [*base, dict(MARS, **mutation)])
        other_model = dict(MARS_KERNEL, id='other-model')
        self.write_db([MODEL, MARS_KERNEL, other_model],
                      [*base, MARS, dict(MARS, id='other', model_id=other_model['id'])])
        with self.assertRaisesRegex(ValueError, 'duplicate target'):
            load_expanded_registry(self.path)
