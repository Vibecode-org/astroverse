"""The remote cache never exposes a partial or unpinned release."""

import hashlib
from contextlib import closing, redirect_stdout
from http.client import IncompleteRead
from io import BytesIO
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from data.remote_release import (ASSETS, BASE_KERNEL, CATALOG, CATALOG_FILES, MANIFEST, PHYSICAL_CURRENT,
                                 PHYSICAL_FILES, REQUIRED, REVISIONS, TEMPORAL, _NoRedirect, generate_manifest,
                                 main, materialize)


class Origin:
    def __init__(self, objects):
        self.objects = objects
        self.requests = []

    def open(self, request, timeout):
        name = request.full_url.removeprefix('https://example.test/release/')
        self.requests.append(name)
        return BytesIO(self.objects[name])


class RemoteReleaseTests(unittest.TestCase):
    def stage(self, root):
        paths = REQUIRED | {'data/ephemeris/solar-jup347.bsp', TEMPORAL}
        objects = {path: path.encode() for path in paths}
        for name, content in objects.items():
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        objects[MANIFEST] = generate_manifest(root)
        return objects

    def stage_physical(self, root):
        objects = self.stage(root)
        objects.pop(TEMPORAL)  # Stale on disk, excluded from the new release.
        assets = {}
        for path in (BASE_KERNEL, 'data/ephemeris/solar-jup347.bsp'):
            assets[path] = hashlib.sha256(objects[path]).hexdigest()
        payload = b'pilot kernel'
        digest = hashlib.sha256(payload).hexdigest()
        assets['sha256:' + digest] = digest
        revisions = {'registry_revision': 'a' * 64, 'temporal_revision': 'temporal-physical-' + 'b' * 64}
        with closing(sqlite3.connect(root / 'stage.sqlite')) as db:
            db.execute('CREATE TABLE metadata(key,value)')
            db.executemany('INSERT INTO metadata VALUES (?,?)', [(k, json.dumps(v)) for k, v in revisions.items()])
            db.execute('CREATE TABLE source_models(record)')
            db.executemany('INSERT INTO source_models VALUES (?)', [
                (json.dumps({'asset': asset, 'sha256': sha}),) for asset, sha in assets.items()])
            db.commit()
        database = (root / 'stage.sqlite').read_bytes()
        sha = hashlib.sha256(database).hexdigest()
        physical = {ASSETS + digest + '.bsp': payload, REVISIONS + sha + '.sqlite': database,
                    PHYSICAL_CURRENT: json.dumps(dict(revisions, database_sha256=sha,
                                                      format='astroverse-physical-publication/1')).encode()}
        for crosswalk in PHYSICAL_FILES - {PHYSICAL_CURRENT}:
            physical[crosswalk] = b'{"cards":[]}'
        for name, data in physical.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (root / REVISIONS / ('f' * 64 + '.sqlite')).write_bytes(b'old')
        (root / ASSETS / ('f' * 64 + '.bsp')).write_bytes(b'old')
        return {**objects, **physical, MANIFEST: generate_manifest(root)}

    def test_catalog_cache_is_separate_from_current_physical_release(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            objects = self.stage_physical(root / 'origin')
            origin = Origin(objects)
            digest = hashlib.sha256(objects[MANIFEST]).hexdigest()
            args = ('https://example.test/release', digest, root / 'cache')
            with patch('data.remote_release.build_opener', return_value=origin):
                catalog, subset = materialize(*args, service='catalog')
                self.assertCountEqual(origin.requests, CATALOG_FILES | {MANIFEST})
                self.assertEqual(set(subset), CATALOG_FILES)
                self.assertFalse((catalog / 'data/physical').exists())
                origin.requests.clear()
                physics, models = materialize(*args, service='physics')
                self.assertCountEqual(origin.requests, set(objects) - CATALOG_FILES)
                self.assertFalse((physics / CATALOG).exists())
                self.assertIn(PHYSICAL_CURRENT, models)
                origin.requests.clear()
                target, files = materialize(*args)
                self.assertNotEqual(catalog, target)
                self.assertCountEqual(origin.requests, objects)
                self.assertEqual(set(files), set(objects) - {MANIFEST})
                self.assertNotIn(TEMPORAL, files)
            with patch('data.remote_release.build_opener', side_effect=AssertionError('unexpected network')):
                self.assertEqual(materialize(*args, service='catalog'), (catalog, subset))
                (catalog / CATALOG).write_bytes(b'corrupt')
                with self.assertRaisesRegex(ValueError, 'size mismatch'):
                    materialize(*args, service='catalog')
                self.assertEqual(materialize(*args), (target, files))

    def test_conflicting_physical_files_are_never_published(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            objects = self.stage_physical(root / 'origin')
            asset = next(path for path in objects if path.startswith(ASSETS))
            for case, message in [('missing asset', 'resources do not match'),
                                  ('wrong asset name', 'file path'),
                                  ('wrong revision', 'revision does not match'),
                                  ('wrong metadata', 'revision does not match'),
                                  ('legacy index', 'conflicting physical'),
                                  ('missing crosswalk', 'conflicting physical')]:
                modified = objects.copy()
                if case == 'missing asset':
                    del modified[asset]
                elif case == 'wrong asset name':
                    modified[ASSETS + 'f' * 64 + '.bsp'] = modified.pop(asset)
                elif case.startswith('wrong '):
                    pointer = json.loads(modified[PHYSICAL_CURRENT])
                    pointer['database_sha256' if case == 'wrong revision' else 'registry_revision'] = 'f' * 64
                    modified[PHYSICAL_CURRENT] = json.dumps(pointer).encode()
                elif case == 'legacy index':
                    modified[TEMPORAL] = b'legacy'
                else:
                    del modified['data/ephemeris/pilot-card-identities.json']
                index = json.loads(modified.pop(MANIFEST))
                index['files'] = [{'path': path, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                                  for path, data in modified.items()]
                modified[MANIFEST] = json.dumps(index).encode()
                digest = hashlib.sha256(modified[MANIFEST]).hexdigest()
                with self.subTest(case=case), patch('data.remote_release.build_opener', return_value=Origin(modified)):
                    with self.assertRaisesRegex(ValueError, message):
                        materialize('https://example.test/release', digest, root / 'cache')
                    self.assertFalse((root / 'cache' / digest).exists())

    def test_cached_release_can_be_reopened_without_origin(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            objects = self.stage(root / 'origin')
            origin = Origin(objects)
            digest = hashlib.sha256(objects[MANIFEST]).hexdigest()
            cache = root / 'cache'
            with patch('data.remote_release.build_opener', return_value=origin):
                target, files = materialize('https://example.test/release', digest, cache)
            self.assertEqual(target, cache.resolve() / digest)
            self.assertCountEqual(origin.requests, objects)
            self.assertEqual(set(files), set(objects) - {MANIFEST})
            with patch('data.remote_release.build_opener', side_effect=AssertionError('origin was contacted')):
                self.assertEqual(materialize('https://example.test/release', digest, cache), (target, files))
                (target / TEMPORAL).write_bytes(b'corrupt')
                with self.assertRaisesRegex(ValueError, 'size mismatch'):
                    materialize('https://example.test/release', digest, cache)

    def test_invalid_path_and_partial_download_are_never_published(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            objects = self.stage(root / 'origin')
            valid_digest = hashlib.sha256(objects[MANIFEST]).hexdigest()
            cache = root / 'cache'
            origin = Origin({**objects, TEMPORAL: b'dropped connection'})
            with patch('data.remote_release.build_opener', return_value=origin):
                with self.assertRaisesRegex(ValueError, 'checksum or size mismatch'):
                    materialize('https://example.test/release', valid_digest, cache)
            self.assertFalse((cache / valid_digest).exists())
            self.assertEqual(list(cache.glob('.download-*')), [])

            modified = json.loads(objects[MANIFEST])
            modified['files'][0]['path'] = '../outside'
            invalid = json.dumps(modified).encode()
            invalid_digest = hashlib.sha256(invalid).hexdigest()
            origin = Origin({**objects, MANIFEST: invalid})
            with patch('data.remote_release.build_opener', return_value=origin):
                with self.assertRaisesRegex(ValueError, 'invalid remote release file path'):
                    materialize('https://example.test/release', invalid_digest, cache)
            self.assertEqual(origin.requests, [MANIFEST])
            self.assertFalse((cache / invalid_digest).exists())

    def test_cli_manifest_validation_and_http_failures(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'origin'
            objects = self.stage(source)
            (source / TEMPORAL).unlink()
            with patch('sys.argv', ['remote_release', str(source)]), redirect_stdout(StringIO()) as printed:
                main()
            content = (source / MANIFEST).read_bytes()
            checksum = hashlib.sha256(content).hexdigest()
            self.assertIn(checksum, printed.getvalue())
            index = json.loads(content)
            self.assertNotIn(TEMPORAL, {item['path'] for item in index['files']})
            self.assertIsNone(_NoRedirect().redirect_request(None, None, 302, '', {}, 'https://new.example'))

            for config, message in ((('https://example.test/release','bad'), 'lowercase SHA-256'),
                                    (('http://example.test/release',checksum), 'HTTPS prefix'),
                                    (('https://user@example.test/release',checksum), 'no credentials')):
                with self.subTest(config=config), self.assertRaisesRegex(ValueError, message):
                    materialize(*config, root / 'cache')

            files = index['files']
            missing_kernel = [row for row in files if not row['path'].startswith('data/ephemeris/solar-jup')]
            broken = [
                ({**index, 'version':'wrong'}, 'invalid remote release manifest'),
                ({**index, 'files':[]}, 'invalid remote release file count'),
                ({**index, 'files':[{}, *files[1:]]}, 'invalid remote release file record'),
                ({**index, 'files':[files[0], *files]}, 'invalid remote release file path'),
                ({**index, 'files':files[1:]+[dict(files[0],path=TEMPORAL)]}, 'incomplete or oversized'),
                ({**index, 'files':missing_kernel}, 'requires the expanded satellite kernels'),
            ]
            for document, message in broken:
                raw = json.dumps(document).encode()
                origin = Origin({MANIFEST:raw})
                with self.subTest(message=message), patch('data.remote_release.build_opener', return_value=origin):
                    with self.assertRaisesRegex(ValueError, message):
                        materialize('https://example.test/release', hashlib.sha256(raw).hexdigest(), root / 'cache')

            for blob, message, pin in ((content+b'x', 'manifest checksum', checksum),
                                       (content, 'size exceeded', checksum)):
                bad = Origin({**objects, MANIFEST:blob, files[0]['path']:b'x' * (files[0]['bytes']+1)})
                with patch('data.remote_release.build_opener', return_value=bad), self.assertRaisesRegex(ValueError, message):
                    materialize('https://example.test/release', pin, root / 'cache')
            failing = Origin({})
            with patch.object(failing, 'open', side_effect=IncompleteRead(b'')), \
                 patch('data.remote_release.build_opener', return_value=failing), \
                 self.assertRaisesRegex(ValueError, 'download was interrupted'):
                materialize('https://example.test/release', checksum, root / 'cache')

            good = Origin({**objects, MANIFEST:content})
            with patch('data.remote_release.build_opener', return_value=good):
                target, _ = materialize('https://example.test/release', checksum, root / 'cache')
            (target / files[0]['path']).write_bytes(b'x' * files[0]['bytes'])
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                materialize('https://example.test/release', checksum, root / 'cache')
