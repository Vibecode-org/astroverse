"""Lifecycle and failure tests for the installed physical registry bundle."""

from contextlib import redirect_stdout
from concurrent.futures import ThreadPoolExecutor
import io
import json
import math
import sqlite3
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from data import physical_publication as publication
from data import physical_import, physical_registry
from data.ephemeris import TDB_START, TDB_STOP
from data.physical_import import digest
from data.publication import RevisionConflict
from data.source_registry import REGISTRY


INPUTS = publication.ASSET_ROOT / 'data' / 'ephemeris'
ORIGINAL = INPUTS / 'pilot.json'
UPDATED = INPUTS / 'pilot-update-ceres.json'
ADDITIONAL = INPUTS / 'pilot-add-hygiea.json'


class PhysicalPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = publication.verify_publication(publication.BOOTSTRAP_ROOT)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.root = self.folder / 'physical'
        with patch.object(publication, 'verify_publication', return_value=self.original):
            self.installed = publication.ensure_publication(self.root, publication.BOOTSTRAP_ROOT)

    def staged_source(self, template=UPDATED):
        manifest = json.loads(template.read_text())
        for record in manifest['records']:
            model = record['model']
            shutil.copyfile(INPUTS / model['asset'], self.folder / model['asset'])
        return manifest

    def write(self, manifest):
        target = self.folder / 'test-import.json'
        target.write_text(json.dumps(manifest))
        return target

    def assert_current(self, before):
        current = publication.open_publication(self.root)
        self.assertEqual(current.path, before.path)
        self.assertEqual(current.revision, before.revision)

    def test_installer_pages_identity_coverage_visual_and_legacy_centers(self):
        catalogue = self.folder / 'catalog.sqlite'
        catalogue.write_bytes(b'existing catalog volume bytes')
        self.assertEqual(publication.ensure_publication(self.root).path, self.installed.path)
        self.assertEqual(catalogue.read_bytes(), b'existing catalog volume bytes')
        self.assertEqual(len(self.installed.targets), 467)
        self.assertEqual(list(self.installed.targets)[:463], list(REGISTRY.targets))
        self.assertEqual(self.installed.targets['ceres'], 20000001)
        self.assertEqual(self.installed.resolve(' (1) CERES '), 'ceres')
        self.assertEqual(self.installed.resolve('4_vesta'), 'vesta')
        self.assertEqual(self.installed.resolve('Титан'), 'moon-saturn-vi')
        self.assertIsNone(self.installed.resolve('unknown'))
        self.assertIsNone(self.installed.object('Ceres'))
        self.assertEqual(self.installed.object('ceres')['card_id'], 'ceres')
        self.assertEqual(self.installed.object('earth')['card_id'], 'earth')
        self.assertEqual(self.installed.object('moon-saturn-vi')['card_id'], 'titan')
        first = self.installed.page(limit=10)
        self.assertEqual(first['position_total'], 467)
        self.assertEqual(first['total'], 469)
        second = self.installed.page(first['next_offset'], limit=10)
        self.assertFalse({row['id'] for row in first['objects']} & {row['id'] for row in second['objects']})
        self.assertEqual(self.installed.page(q='1_ceres')['objects'][0]['id'], 'ceres')
        self.assertEqual(self.installed.page(q='S/2009 S 1')['objects'][0]['id'], 'moon-s-2009-s-1')
        exact = self.installed.page(ids=['1_ceres', 'ceres', 'missing', 'S/2009 S 1'])
        self.assertEqual([row['id'] for row in exact['objects']], ['ceres', 'moon-s-2009-s-1'])
        self.assertEqual(len(exact['models']), 1)
        self.assertEqual(self.installed.page(2**63 - 1)['objects'], [])
        self.assertEqual(self.installed.coverage_at('ceres', TDB_START), (TDB_START, TDB_STOP))
        self.assertIsNone(self.installed.coverage_at('ceres', TDB_STOP))
        self.assertIsNone(self.installed.coverage_at('ceres', math.nextafter(TDB_START, -math.inf)))
        daphnis = self.installed.object('moon-s-2005-s-1')
        self.assertEqual(daphnis['target'], 635)
        self.assertIsNone(daphnis['model_id'])
        self.assertEqual(self.installed.coverage(daphnis['id']), [])
        self.assertIsNone(self.installed.visual(daphnis['id']))
        visuals = self.installed.visual_page(['1_ceres', 'Pallas', 'Saturn', 'Daphnis'])
        self.assertEqual([row['id'] for row in visuals['objects']], ['ceres', 'pallas', 'saturn'])
        self.assertEqual(visuals['objects'][0]['size']['mean_radius_km'], 469.7)
        with self.installed.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM sectors').fetchone()[0], 19)
            self.assertEqual(db.execute('SELECT count(*) FROM source_audits').fetchone()[0], 5)
        with self.assertRaises(KeyError):
            self.installed.model('missing')
        with self.assertRaises(KeyError):
            self.installed.targets['moon-s-2009-s-1']

    def test_update_pinned_reader_noop_and_two_concurrent_cas_writers(self):
        old = self.installed
        old_model = old.model(old.object('ceres')['model_id'])
        with old.connection() as reader:
            reader.execute('BEGIN')
            self.assertEqual(reader.execute('SELECT count(*) FROM bodies').fetchone()[0], 467)

            def write_active():
                return publication.publish(self.root, import_path=ORIGINAL, expected_revision=old.revision)

            with ThreadPoolExecutor(2) as workers:
                attempts = [workers.submit(write_active) for _ in range(2)]
                outcomes = []
                for attempt in attempts:
                    try:
                        outcomes.append(attempt.result())
                    except RevisionConflict:
                        pass
            self.assertEqual(len(outcomes), 1)
            updated, changed = outcomes[0]
            self.assertTrue(changed)
            self.assertNotEqual(old.revision, updated.revision)
            self.assertEqual(reader.execute('SELECT count(*) FROM bodies').fetchone()[0], 467)
            self.assertEqual(old.model(old.object('ceres')['model_id']), old_model)
        new_model = updated.model(updated.object('ceres')['model_id'])
        self.assertNotEqual(new_model['sha256'], old_model['sha256'])
        self.assertEqual(new_model['provider_revision'], old_model['provider_revision'])
        self.assertIsNotNone(updated.object('hygiea'))
        self.assertEqual(digest(old.asset_path(old_model)), old_model['sha256'])
        self.assertEqual(digest(updated.asset_path(new_model)), new_model['sha256'])
        same, changed = publication.publish(self.root, import_path=ORIGINAL, expected_revision=updated.revision)
        self.assertFalse(changed)
        self.assertEqual(same.path, updated.path)
        restored, changed = publication.publish(self.root, import_path=UPDATED)
        self.assertTrue(changed)
        self.assertEqual(restored.model(restored.object('ceres')['model_id']), old_model)
        self.assert_current(restored)

    def test_corrupt_interrupted_and_invalid_candidate_leave_publication_intact(self):
        manifest = self.staged_source()
        source = self.folder / manifest['records'][0]['model']['asset']
        source.unlink()
        with self.assertRaises(FileNotFoundError):
            publication.publish(self.root, import_path=self.write(manifest))
        source.write_bytes(b'partial download')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            publication.publish(self.root, import_path=self.write(manifest))
        manifest = self.staged_source(ORIGINAL)
        records = manifest['records']
        records[0]['model']['provider_revision'] = 'Horizons_SPK:JPL#False'
        before_assets = sorted((self.root / 'assets').iterdir())
        with self.assertRaisesRegex(ValueError, 'source solution'):
            publication.publish(self.root, import_path=self.write(manifest))
        self.assertEqual(sorted((self.root / 'assets').iterdir()), before_assets)
        with patch.object(publication, '_write_pointer', side_effect=OSError('crash before pointer switch')):
            with self.assertRaisesRegex(OSError, 'crash before pointer switch'):
                publication.publish(self.root, import_path=ORIGINAL)
        self.assert_current(self.installed)
        verified = publication.verify_publication(self.root)
        self.assertEqual(verified.revision, self.installed.revision)

    def test_untouched_resource_checked_before_switch_and_on_noop(self):
        body = self.installed.object('hygiea')
        resource = self.installed.asset_path(self.installed.model(body['model_id']))
        content = resource.read_bytes()
        resource.write_bytes(content[:-1])
        try:
            for candidate in (ORIGINAL, UPDATED):
                with self.subTest(candidate=candidate), self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                    publication.publish(self.root, import_path=candidate)
                self.assert_current(self.installed)
        finally:
            resource.write_bytes(content)
        self.assertEqual(publication.verify_publication(self.root).revision, self.installed.revision)

    def test_explicit_identity_only_partial_coverage_and_alias_added_via_identifier(self):
        manifest = self.staged_source(ADDITIONAL)
        record, = manifest['records']
        record['body']['id'] = 'test-hygiea-reimport'
        record['visual']['id'] = 'test-hygiea-reimport'
        record['coverage'] = [[TDB_START + 4, TDB_START + 6], [TDB_START + 7, TDB_START + 20]]
        result, changed = publication.publish(self.root, import_path=self.write(manifest))
        self.assertTrue(changed)
        self.assertEqual(len(result.targets), 467)
        self.assertEqual(result.resolve('test-hygiea-reimport'), 'hygiea')
        for jd, covered in ((TDB_START + 3, False), (TDB_START + 4, True), (TDB_START + 6, False),
                            (TDB_START + 7, True), (TDB_START + 19, True), (TDB_START + 20, False)):
            with self.subTest(jd=jd):
                self.assertEqual(result.coverage_at('hygiea', jd) is not None, covered)
                with result.connection() as db:
                    self.assertEqual(db.execute('''SELECT count(*) FROM envelopes
                        WHERE sector_id='physical:hygiea' AND start<=? AND stop>?''', (jd, jd)).fetchone()[0], covered)
        body = record['body']
        del body['chain']
        body['model_id'] = record['model'] = record['visual'] = None
        record['coverage'] = []
        result, changed = publication.publish(self.root, import_path=self.write(manifest))
        self.assertTrue(changed)
        self.assertIsNotNone(result.object('hygiea'))
        self.assertEqual(len(result.targets), 466)
        self.assertIsNone(result.visual('hygiea'))
        self.assertIsNone(result.coverage_at('hygiea', TDB_START + 7))

    def test_rejects_invalid_coverage_identity_and_parents(self):
        invalid = [
            (lambda row: row.update(coverage=[[TDB_START, TDB_STOP], [TDB_STOP - 1, TDB_STOP]]), 'overlapping coverage'),
            (lambda row: row['body'].update(target=3), 'center and barycenter'),
            (lambda row: row['body'].update(parent_id='unknown'), 'missing physical parent'),
            (lambda row: row['body'].update(parent_id='ceres'), 'own parent'),
            (lambda row: row['body'].update(aliases=['Pallas']), 'ambiguous alias'),
            (lambda row: row['body']['identifiers'].update(MPC='2'), 'conflicting confirmed'),
            (lambda row: row['body']['identifiers'].update(NAIF='0'), 'contradictory NAIF'),
            (lambda row: row['model'].update(unit='au'), 'unsupported model'),
            (lambda row: row['model'].update(chain_assets=[None]), 'center chain'),
            (lambda row: row['model'].update(source_url='https://example.invalid/data.bsp'), 'source URL'),
            (lambda row: row['model'].update(asset='../pilot-ceres-update.bsp'), 'adjacent'),
            (lambda row: row['visual']['size'].update(source_id='missing'), 'missing visual source'),
            (lambda row: row['visual'].update(target=1), 'name the confirmed center'),
            (lambda row: row['visual'].update(surface={}), 'does not provision texture'),
            (lambda row: row['body'].update(name=''), 'invalid body identity'),
            (lambda row: row['body'].update(card_id='invalid/Card'), 'invalid card_id'),
            (lambda row: row['body'].update(aliases=['']), 'invalid source aliases'),
            (lambda row: row['body'].update(identifiers={'abc': '1'}), 'confirmed identifiers'),
            (lambda row: row['body'].update(model_id=''), 'ambiguous declared model'),
            (lambda row: row.update(coverage=[]), 'explicit verified coverage'),
            (lambda row: row['model'].update(axes=''), 'missing model metadata axes'),
            (lambda row: row['model'].update(accuracy=0), 'absolute uncertainty'),
            (lambda row: row['model'].update(utc_interval=[]), 'use coverage'),
            (lambda row: row['model'].update(chain_assets=['jpl-de440s']), 'invalid SPK chain assets'),
        ]
        for mutate, error in invalid:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                manifest = self.staged_source()
                mutate(manifest['records'][0])
                publication.publish(self.root, import_path=self.write(manifest))
        self.assert_current(self.installed)

    def test_center_confirmation_requires_existing_external_identifier(self):
        oid = 'moon-s-2009-s-1'
        body = self.installed.object(oid)
        manifest = self.staged_source()
        del body['coverage']
        body.update(target=65871, identifiers={'NAIF': '65871'})
        manifest['records'] = [{'body': body, 'model': None, 'coverage': []}]
        with self.assertRaisesRegex(ValueError, 'matching confirmed identifier'):
            publication.publish(self.root, import_path=self.write(manifest))
        body['identifiers']['IAUC'] = '9091'
        updated, changed = publication.publish(self.root, import_path=self.write(manifest))
        self.assertTrue(changed)
        self.assertEqual(updated.object(oid)['target'], 65871)
        self.assertIsNone(updated.object(oid)['model_id'])
        self.assertEqual(len(updated.targets), 467)
        body.update(target=65872, identifiers={'IAUC': '9091', 'NAIF': '65872'})
        with self.assertRaisesRegex(ValueError, 'change the confirmed center'):
            publication.publish(self.root, import_path=self.write(manifest))
        self.assert_current(updated)

    def test_rejects_cyclic_parents_and_baseline_replacements(self):
        manifest = self.staged_source(ORIGINAL)
        ceres, pallas, _ = manifest['records']
        ceres['body']['parent_id'] = 'pallas'
        pallas['body']['parent_id'] = 'ceres'
        with self.assertRaisesRegex(ValueError, 'cyclic physical parent graph'):
            publication.publish(self.root, import_path=self.write(manifest))
        ceres['body']['id'] = 'earth'
        with self.assertRaisesRegex(ValueError, 'base solar models'):
            publication.publish(self.root, import_path=self.write(manifest))
        self.assert_current(self.installed)

    def test_manifest_and_source_audit_budgets_are_rejected(self):
        for update, error in (({'format': 'unknown'}, 'invalid physical import manifest'),
                              ({'source': {}}, 'source audit missing date'),
                              ({'source': {'checked_at': '2026-11-26', 'inventory_url': 'https://ssd.jpl.nasa.gov/',
                                           'selection': '', 'gaps': []}}, 'invalid import scope')):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                manifest = self.staged_source()
                manifest.update(update)
                publication.publish(self.root, import_path=self.write(manifest))
        manifest = self.staged_source()
        manifest['source']['selection'] = 'long' * 3000
        with self.assertRaisesRegex(ValueError, 'source audit exceeds published size'):
            publication.publish(self.root, import_path=self.write(manifest))
        with patch.object(physical_import, 'MAX_MANIFEST_BYTES', 10):
            with self.assertRaisesRegex(ValueError, 'manifest exceeds size budget'):
                publication.publish(self.root, import_path=ORIGINAL)
        self.assert_current(self.installed)

    def test_exact_identity_pages_continue_when_wire_budget_is_reached(self):
        ids = ['ceres', 'vesta', 'hygiea', 'pallas']
        with patch.object(physical_registry, 'MAX_PAGE_BYTES', 3500):
            first = self.installed.page(ids=ids)
            self.assertEqual(first['next_offset'], 1)
            second = self.installed.page(ids=ids, offset=first['next_offset'], limit=1)
        self.assertEqual([row['id'] for row in first['objects']], ['ceres'])
        self.assertEqual([row['id'] for row in second['objects']], ['vesta'])
        with patch.object(physical_registry, 'MAX_PAGE_BYTES', 128):
            with self.assertRaisesRegex(OverflowError, 'record exceeds page byte budget'):
                self.installed.page(ids=ids)
        with self.assertRaisesRegex(ValueError, 'invalid exact identity page'):
            self.installed.page(ids=[''] * 129)
        with self.assertRaisesRegex(ValueError, 'invalid physical registry page'):
            self.installed.page(offset=-1)

    def test_cli_and_invalid_pointer_are_explicit(self):
        CLI = ['data.physical_publication', '--root', str(self.root)]
        for args in (['verify'], ['install'], ['publish', '--import', str(UPDATED)]):
            with patch('sys.argv', CLI + args), redirect_stdout(io.StringIO()) as stdout:
                publication.main()
                self.assertEqual(json.loads(stdout.getvalue())['registry_revision'], self.installed.revision)
        pointer = self.root / 'CURRENT'
        active = publication._read_pointer(self.root)
        for invalid in ([], None, {'format': 1}, dict(active, temporal_revision=0)):
            with self.subTest(pointer=invalid), self.assertRaisesRegex(ValueError, 'invalid physical publication pointer'):
                pointer.write_text(json.dumps(invalid))
                publication.ensure_publication(self.root)
        pointer.write_bytes(b'x' * (publication.POINTER_LIMIT + 1))
        with self.assertRaisesRegex(ValueError, 'pointer exceeds size'):
            publication.open_publication(self.root)

    def test_pointer_file_sync_failure_cleans_staging_and_preserves_current(self):
        pointer_path = self.root / 'CURRENT'
        original_bytes = pointer_path.read_bytes()
        with patch.object(publication.os, 'fsync', side_effect=OSError('Cannot sync staged pointer')):
            with self.assertRaisesRegex(OSError, 'Cannot sync staged pointer'):
                publication._write_pointer(self.root, publication._read_pointer(self.root))
        self.assertEqual(pointer_path.read_bytes(), original_bytes)
        self.assertEqual(list(self.root.glob('pointer-*')), [])
        self.assert_current(self.installed)

    def test_checksum_pointer_and_semantic_checks_are_independent(self):
        current = publication._read_pointer(self.root)
        pointer = self.root / 'CURRENT'
        pointer.write_text(json.dumps(dict(current, registry_revision='0' * 64)))
        with self.assertRaisesRegex(ValueError, 'pointer is incompatible'):
            publication.open_publication(self.root)
        pointer.write_text(json.dumps(current))
        with sqlite3.connect(self.installed.path) as db:
            db.execute("UPDATE source_aliases SET alias='new-alias' WHERE alias='1_ceres'")
        with self.assertRaisesRegex(ValueError, 'database checksum mismatch'):
            publication.verify_publication(self.root)
        with self.assertRaisesRegex(ValueError, 'database checksum mismatch'):
            publication.publish(self.root, import_path=ORIGINAL)
        modified = dict(current, database_sha256=digest(self.installed.path))
        self.installed.path.rename(publication._database_path(self.root, modified))
        publication._write_pointer(self.root, modified)
        with self.assertRaisesRegex(ValueError, 'semantic revision mismatch'):
            publication.verify_publication(self.root)

    def test_initialize_from_authenticated_solar_index_then_import_additional_body(self):
        from data.real_temporal import build_real
        from data.temporal_index import TemporalIndex

        legacy = self.folder / 'legacy.sqlite'
        target = self.folder / 'from-legacy'
        with self.assertRaisesRegex(ValueError, 'requires a verified baseline'):
            publication.publish(target, import_path=ORIGINAL)
        build_real(legacy, bucket_days=365)
        initial, changed = publication.publish(target, baseline=legacy, import_path=ORIGINAL)
        self.assertTrue(changed)
        self.assertIsNone(initial.object('hygiea'))
        self.assertEqual(len(initial.targets), 466)
        self.assertEqual(initial.object('jupiter')['card_id'], 'jupiter')
        self.assertEqual(initial.metadata['bucket_days'], 365)
        index = TemporalIndex(initial.path, expected_profile='real-registry', registry=initial)
        with index.snapshot() as snapshot:
            self.assertEqual(len(snapshot.members('solar:verified')), 5)
            self.assertEqual(len(snapshot.members('physical:pallas')), 1)
        with self.assertRaisesRegex(ValueError, 'only accepted for a new publication'):
            publication.publish(target, baseline=legacy)
        added, changed = publication.publish(target, import_path=ADDITIONAL, expected_revision=initial.revision)
        self.assertTrue(changed)
        self.assertEqual(added.object('hygiea')['target'], 20000010)
        self.assertEqual(len(added.targets), 467)
        self.assertIsNone(initial.object('hygiea'))
        self.assertEqual(publication.open_publication(target).revision, added.revision)


if __name__ == '__main__':
    unittest.main()
