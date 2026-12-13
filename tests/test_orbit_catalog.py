"""One isolated SBDB sample never pretends to cover the full matching inventory."""

from contextlib import closing, redirect_stdout
import hashlib
from io import BytesIO, StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from data import orbit_catalog as catalog


def sample(spkid=20000001, **changes):
    values = [spkid, '1', 'JPL 48', '2461200.5', 'J2000', '2.76555', '.07969', '10.58',
              '80.24', '73.29', '274.41', '2.143e-1']
    for name, value in changes.items():
        values[catalog.FIELDS.index(name)] = value
    return values


class OrbitCatalogTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / 'response.json'
        self.output = Path(folder.name) / 'orbits.sqlite'
        self.doc = {'signature': {'source': 'NASA/JPL SBDB (Small-Body DataBase) Query API', 'version': '1.0'},
                    'fields': ['spkid', 'pdes', 'orbit_id', 'epoch', 'equinox', 'a', 'e', 'i', 'om', 'w', 'ma', 'n'],
                    'data': [sample()], 'count': 1412916}

    def build(self, **changes):
        self.source.write_text(json.dumps({**self.doc, **changes}))
        return catalog.build_catalog(self.source, self.output)

    def run_stdin(self, stream):
        with patch('sys.argv', ['orbit_catalog', '-', str(self.output)]), \
                patch('sys.stdin', buffer=stream), redirect_stdout(StringIO()) as out:
            catalog.main()
        return json.loads(out.getvalue())

    def test_stdin_matches_file_without_a_json_copy(self):
        expected = self.build()
        before = self.output.read_bytes()
        stream = BytesIO(self.source.read_bytes())
        self.source.unlink()
        self.assertEqual(self.run_stdin(stream), expected)
        self.assertFalse(stream.closed)
        self.assertEqual(self.output.read_bytes(), before)
        self.assertEqual(set(self.output.parent.iterdir()), {self.output, Path(str(self.output) + '.lock')})

    def test_stdin_interruption_or_byte_limit_preserves_previous_catalog(self):
        self.build()
        before = self.output.read_bytes()
        raw = json.dumps({**self.doc, 'data': [sample(20000002)]}).encode()
        truncated = BytesIO(raw[:-1])
        with self.assertRaises(ValueError):
            self.run_stdin(truncated)
        self.assertFalse(truncated.closed)
        self.assertEqual(self.output.read_bytes(), before)
        with patch.object(catalog, 'MAX_BYTES', len(raw) - 1), self.assertRaisesRegex(ValueError, 'byte limit'):
            self.run_stdin(BytesIO(raw))
        self.assertEqual(self.output.read_bytes(), before)

    def test_identified_models_have_typed_units_epoch_and_index(self):
        metadata = self.build()
        self.assertEqual(metadata['matching_count'], 1412916)
        self.assertEqual((metadata['returned'], metadata['modeled']), (1, 1))
        self.assertEqual(metadata['sha256'], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual(metadata['bytes'], self.source.stat().st_size)
        self.assertEqual((metadata['time_scale'], metadata['units']['epoch']), ('TDB', 'JD'))
        self.assertEqual((metadata['units']['a'], metadata['units']['n']), ('au', 'deg/day'))
        self.assertIsNone(metadata['accuracy'])
        with closing(sqlite3.connect(self.output)) as db:
            self.assertEqual(catalog.read_metadata(db), metadata)
            query = "SELECT * FROM orbits WHERE spkid=? AND status='modeled'"
            self.assertIn('INTEGER PRIMARY KEY', db.execute('EXPLAIN QUERY PLAN ' + query, (20000001,)).fetchone()[-1])
            self.assertEqual(db.execute(query, (20000001,)).fetchone(), (
                20000001, '1', 'JPL 48', 2461200.5, 'J2000', 2.76555, .07969, 10.58, 80.24, 73.29, 274.41,
                .2143, 'modeled'))
        before = self.output.read_bytes()
        with patch('sys.argv', ['orbit_catalog', str(self.source), str(self.output)]), redirect_stdout(StringIO()) as out:
            catalog.main()
        self.assertEqual(json.loads(out.getvalue()), metadata)
        self.assertEqual(self.output.read_bytes(), before)

    def test_gaps_preserve_identities_without_a_partial_model(self):
        missing = [sample(100 + k, **{key: None}) for k, key in enumerate(catalog.FIELDS[1:])]
        invalid = [sample(200 + k, **{key: value}) for k, (key, value) in enumerate([
            ('equinox', 'B1950'), ('epoch', 0), ('e', 1), ('e', -0.5), ('a', -1), ('n', 0),
            ('i', 181), ('om', 360), ('w', -1), ('ma', 360),
            ('a', '1e308'), ('a', '1.2e300')])]  # Last a converts to km, but overflows at aphelion.
        metadata = self.build(data=missing + invalid + [sample(i=180, e=0, w=0, ma=0)])
        self.assertEqual((metadata['missing'], metadata['unsupported'], metadata['modeled']),
                         (len(missing), len(invalid), 1))
        with closing(sqlite3.connect(self.output)) as db:
            self.assertEqual(db.execute('SELECT count(a), count(n), count(*) FROM orbits').fetchone(),
                             (1, 1, metadata['returned']))
            self.assertEqual(db.execute('SELECT orbit_id, status FROM orbits WHERE spkid=200').fetchone(),
                             ('JPL 48', 'unsupported'))
            self.assertEqual(db.execute('SELECT status FROM orbits WHERE spkid=100').fetchone(), ('missing',))

    def test_invalid_samples_leave_the_previous_database_untouched(self):
        self.build()
        before = self.output.read_bytes()
        for change in ({'signature': dict(self.doc['signature'], version='2.0')},
                       {'signature': dict(self.doc['signature'], source='other')},
                       {'fields': self.doc['fields'][::-1]}, {'count': 0}, {'count': True}, {'extra': []},
                       {'data': []}, {'data': [sample()[:-1]]}, {'data': [sample(), sample()]},
                       {'data': [sample(None)]}, {'data': [sample(pdes=1.2)]}, {'data': [sample(n=True)]},
                       {'data': [sample(e='NaN')]},
                       {'data': [sample(a='1e400')]}, {'data': [sample(n='1_2')]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.build(**change)
            self.assertEqual(self.output.read_bytes(), before)
        self.source.write_text('{"fields":[],"fields":[]}')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            catalog.build_catalog(self.source, self.output)
        with patch.object(catalog, 'MAX_BYTES', 10), self.assertRaisesRegex(ValueError, 'byte limit'):
            self.build()
        with patch.object(catalog, 'MAX_ROWS', 1), self.assertRaisesRegex(ValueError, 'sample size'):
            self.build(data=[sample(), sample(20000002)])
        self.assertEqual(self.output.read_bytes(), before)

    def test_refuse_to_replace_unrelated_sqlite(self):
        with closing(sqlite3.connect(self.output)) as db:
            db.execute('CREATE TABLE metadata(key,value)')
        before = self.output.read_bytes()
        with self.assertRaisesRegex(ValueError, 'destination'):
            self.build()
        self.assertEqual(self.output.read_bytes(), before)

    def test_refuse_open_and_checkpointed_wal(self):
        self.build()
        with closing(sqlite3.connect(self.output)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
            db.execute("UPDATE orbits SET orbit_id='active'")
            db.commit()
            with self.assertRaisesRegex(ValueError, 'WAL'):
                self.build()
            self.assertEqual(db.execute('SELECT orbit_id FROM orbits').fetchone(), ('active',))
        before = self.output.read_bytes()
        self.assertFalse(Path(str(self.output) + '-wal').exists())
        with self.assertRaisesRegex(ValueError, 'WAL'):
            self.build()
        self.assertEqual(self.output.read_bytes(), before)
        with closing(sqlite3.connect(self.output)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone(), ('wal',))
            self.assertEqual(db.execute('SELECT orbit_id FROM orbits').fetchone(), ('active',))

    def test_refuse_sidecars_even_if_created_during_import(self):
        self.build()
        before = self.output.read_bytes()
        parse = catalog._read_response
        for suffix in ('-wal', '-shm', '-journal'):
            sidecar = Path(str(self.output) + suffix)

            def create_sidecar(stream, db):
                result = parse(stream, db)
                sidecar.write_bytes(b'preserve me')
                return result

            with self.subTest(suffix=suffix), patch.object(catalog, '_read_response', create_sidecar):
                with self.assertRaisesRegex(ValueError, 'sidecars'):
                    self.build(data=[sample(20000002)])
            with patch.object(catalog, '_read_response', side_effect=AssertionError('unexpected parse')):
                with self.assertRaisesRegex(ValueError, 'sidecars'):
                    self.build()
            self.assertEqual(self.output.read_bytes(), before)
            self.assertEqual(sidecar.read_bytes(), b'preserve me')
            sidecar.unlink()

    def test_stream_data_first_validate_metadata_last_and_hash_through_eof(self):
        class LimitedStream(BytesIO):
            def read1(self, size):
                if not 0 <= size <= 65536:
                    raise AssertionError('unbounded read')
                return super().read1(min(size, 277))

            def read(self, *args):
                raise AssertionError('unexpected full read')

        payload = {'data': [sample(100 + k) for k in range(1000)],
                   'fields': catalog.FIELDS, 'count': '2000', 'signature': catalog.SIGNATURE}
        raw = json.dumps(payload).encode() + b' \n' * 1000
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(catalog.SCHEMA)
            metadata = catalog._read_response(LimitedStream(raw), db)
        self.assertEqual((metadata['returned'], metadata['matching_count']), (1000, 2000))
        self.assertEqual(metadata['sha256'], hashlib.sha256(raw).hexdigest())
        self.assertEqual(metadata['bytes'], len(raw))
        self.build()
        before = self.output.read_bytes()
        for invalid in (raw[:-2020], raw + b'{}', raw.replace(b'"2000"', b'"10"'),
                        raw.replace(b'"version":', b'"version":"2", "version":'),
                        raw.replace(b'"JPL 48"', b'"' + b'x' * 5000 + b'"', 1)):
            self.source.write_bytes(invalid)
            with self.assertRaises(ValueError):
                catalog.build_catalog(self.source, self.output)
            self.assertEqual(self.output.read_bytes(), before)
