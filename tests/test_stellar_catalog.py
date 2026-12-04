"""Check the measured stellar release and its separate binary route."""

from contextlib import closing, redirect_stdout
import hashlib
from io import StringIO
import math
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.stellar_api import install_stellar_api
from data.stellar_catalog import HEADER, PATH, RECORD, build, main, payload


ROUTE = '/api/stellar-sky'
REVISION = '2871dad5e55be03114a04c5c9178b07bc9cb1eb8b670bddfbbe95e0b21097998'
CSV_HEADER = 'gnc_id,hip_id,gaiadr3_id,cat_2016,ra_2016,de_2016,pmra,pmde,plx,e_plx,gmag,bpmag,rpmag\n'
CSV_SAMPLE = (
    '4,101,,HIP,0,90,,,,,6.5,,\n'
    '3,,123456789,GAIA,90,0,1,2,20,1,0.5,1.5,0.25\n'
    '2,,,GAIA,180,45,3,4,0,1,6.51,7,6\n'
    '1,,,GAIA,270,10,3,4,-1,1,,7,6\n'
)


class StellarCatalogTests(unittest.TestCase):
    def test_binary_astrometry_photometry_and_sky_coverage(self):
        encoded, revision = payload()
        self.assertEqual(revision, REVISION)
        self.assertEqual(hashlib.sha256(encoded).hexdigest(), revision)
        self.assertEqual(HEADER.unpack_from(encoded), (b'AVSK', 1, 40, 12192, 2, 2457389.0))
        self.assertEqual(len(encoded), 487704)
        cells = set()
        absent_motion = absent_color = absent_parallax = 0
        previous_id = 0
        for star_id, x, y, z, dx, dy, dz, g, color, parallax in RECORD.iter_unpack(encoded[HEADER.size:]):
            self.assertGreater(star_id, previous_id)
            previous_id = star_id
            self.assertAlmostEqual(math.hypot(x, y, z), 1, delta=5e-8)
            if math.isnan(dx):
                self.assertTrue(math.isnan(dy) and math.isnan(dz))
                absent_motion += 1
            else:
                self.assertAlmostEqual(x * dx + y * dy + z * dz, 0, delta=2e-12)
            self.assertGreaterEqual(g, -1.116)
            self.assertLessEqual(g, 6.5)
            absent_color += math.isnan(color)
            absent_parallax += math.isnan(parallax)
            if not math.isnan(parallax):
                self.assertGreater(parallax, 0)
            ra = math.degrees(math.atan2(y, x)) % 360
            cells.add((int(ra) // 45, int(2 * (1 + z))))
        self.assertEqual(len(cells), 32)
        self.assertEqual((absent_motion, absent_color, absent_parallax), (27, 1, 132))

    def test_sirius_and_polaris_finite_positions_in_reference_epoch(self):
        encoded, _ = payload()
        records = {row[0]: row[1:] for row in RECORD.iter_unpack(encoded[HEADER.size:])}
        for star_id, ra, dec, magnitude in (
            (179296, 101.28462149, -16.72155170, -1.11517850),  # Sirius, HIP 32349
            (119490, 37.96981600, 89.26405727, 1.83184500),  # Polaris, HIP 11767
        ):
            with self.subTest(star=star_id):
                x, y, z, _, _, _, g, _, _ = records[star_id]
                self.assertAlmostEqual(math.degrees(math.atan2(y, x)) % 360, ra, delta=1e-5)
                self.assertAlmostEqual(math.degrees(math.atan2(z, math.hypot(x, y))), dec, delta=1e-5)
                self.assertAlmostEqual(g, magnitude, delta=1e-6)

    def test_http_revision_and_missing_or_corrupt_release(self):
        def install(path):
            app = FastAPI()
            install_stellar_api(app, lambda header, etag: header in (etag, '*'), path)
            return TestClient(app)

        with install(PATH) as client:
            response = client.get(ROUTE)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['content-type'], 'application/octet-stream')
            self.assertEqual(response.content, payload()[0])
            self.assertEqual(response.headers['etag'], f'"{REVISION}"')
            self.assertEqual(client.get(ROUTE, headers={'If-None-Match': f'"{REVISION}"'}).status_code, 304)
        with TemporaryDirectory() as directory:
            corrupt = Path(directory) / 'stars.sqlite'
            with install(corrupt) as client:
                self.assertEqual(client.get(ROUTE).status_code, 503)
            shutil.copyfile(PATH, corrupt)
            with closing(sqlite3.connect(corrupt)) as db, db:
                db.execute('UPDATE stars SET g_mag=-1 WHERE id=179296')
            with install(corrupt) as client:
                response = client.get(ROUTE, headers={'If-None-Match': '*'})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers['cache-control'], 'no-store')

    def test_bad_source_leaves_published_database_readable(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'bad.csv'
            output = Path(directory) / 'published.sqlite'
            source.write_text('corrupt source')
            shutil.copyfile(PATH, output)
            before = output.read_bytes()
            with self.assertRaisesRegex(ValueError, 'source checksum mismatch'):
                build(source, output)
            self.assertEqual(output.read_bytes(), before)
            self.assertEqual(payload(output)[1], REVISION)

    def test_import_filters_orders_and_atomically_replaces_the_catalog(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'fixture.csv'
            output = Path(directory) / 'published.sqlite'
            source.write_text(CSV_HEADER + CSV_SAMPLE, encoding='ascii')
            shutil.copyfile(PATH, output)
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            with patch.multiple('data.stellar_catalog', SOURCE_SHA256=digest, SOURCE_ROWS=4):
                with patch('sys.argv', ['stellar_catalog', 'build', str(source), '--output', str(output)]):
                    with redirect_stdout(StringIO()) as stdout:
                        main()
                self.assertIn('2 stars, 104 response bytes', stdout.getvalue())
                encoded, revision = payload(output)
                self.assertNotEqual(revision, REVISION)
                rows = list(RECORD.iter_unpack(encoded[HEADER.size:]))
                self.assertEqual([row[0] for row in rows], [3, 4])
                self.assertAlmostEqual(rows[0][2], 1)
                self.assertAlmostEqual(rows[0][9], 20 * math.pi / (180 * 3600 * 1000), delta=1e-13)
                self.assertEqual(rows[1][7], 6.5)
                self.assertTrue(math.isnan(rows[1][9]))
                self.assertEqual(set(output.parent.iterdir()), {source, output})
                with patch('sys.argv', ['stellar_catalog', 'verify', str(output)]):
                    with redirect_stdout(StringIO()) as stdout:
                        main()
                self.assertIn(revision, stdout.getvalue())

    def test_import_budget_and_invalid_fields_preserve_the_existing_database(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'fixture.csv'
            output = Path(directory) / 'published.sqlite'
            shutil.copyfile(PATH, output)
            before = output.read_bytes()
            for sample, count, limit, message in (
                (CSV_SAMPLE, 5, 20000, 'source row count mismatch'),
                (CSV_SAMPLE, 4, 1, 'subset exceeds its response budget'),
                (CSV_SAMPLE.replace('0.5,1.5', 'NaN,1.5'), 4, 20000, 'nonfinite USNO'),
                (CSV_SAMPLE.replace('90,0,1,2', '360,0,1,2'), 4, 20000, 'invalid stellar astrometry'),
                (CSV_SAMPLE.replace('6.5,,', '7,,').replace('0.5,1.5', '7.5,1.5'),
                 4, 20000, 'subset is empty'),
            ):
                with self.subTest(message=message):
                    source.write_text(CSV_HEADER + sample, encoding='ascii')
                    digest = hashlib.sha256(source.read_bytes()).hexdigest()
                    with patch.multiple('data.stellar_catalog', SOURCE_SHA256=digest, SOURCE_ROWS=count,
                                        MAX_STARS=limit):
                        with self.assertRaisesRegex(ValueError, message):
                            build(source, output)
                    self.assertEqual(output.read_bytes(), before)

    def test_incompatible_database_schema_and_provenance_are_rejected(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'published.sqlite'
            for sql, message in (
                ('PRAGMA user_version = 0', 'invalid stellar SQLite version'),
                ("UPDATE metadata SET value='bad' WHERE key='frame'", 'invalid stellar SQLite provenance'),
            ):
                with self.subTest(message=message):
                    shutil.copyfile(PATH, output)
                    with closing(sqlite3.connect(output)) as db, db:
                        db.execute(sql)
                    with self.assertRaisesRegex(ValueError, message):
                        payload(output)
