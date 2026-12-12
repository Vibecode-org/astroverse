"""Lifecycle and failure tests for the installed physical registry bundle."""

from contextlib import closing, redirect_stdout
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
from data.runtime_catalog import DiskCatalog, validate_runtime
from data.source_registry import REGISTRY


INPUTS = publication.ASSET_ROOT / 'data' / 'ephemeris'
ORIGINAL = INPUTS / 'pilot.json'
UPDATED = INPUTS / 'pilot-update-ceres.json'
ADDITIONAL = INPUTS / 'pilot-add-hygiea.json'
BELT = INPUTS / 'pilot-add-belt.json'
CATALOG = publication.ASSET_ROOT / 'data' / 'bootstrap' / 'catalog.sqlite'


class PhysicalPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = publication.verify_publication(publication.BOOTSTRAP_ROOT)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.root = self.folder / 'physical'
        self.enterContext(patch.dict(publication.os.environ, {'ASTROVERSE_SECTOR_PATH': str(CATALOG)}))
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

    def api_client(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from backend.position_api import install_position_api
        from backend.sector_api import install_sector_api

        self.enterContext(patch.dict(publication.os.environ, {'ASTROVERSE_PHYSICAL_PATH': str(self.root)}))
        app = FastAPI()
        install_position_api(app, etag_matches=lambda supplied, etag: supplied == etag)
        install_sector_api(app, DiskCatalog(CATALOG), etag_matches=lambda supplied, etag: supplied == etag,
                           cache_bytes=8 * 1024 * 1024)
        return self.enterContext(TestClient(app))

    def test_installer_pages_identity_coverage_visual_and_legacy_centers(self):
        catalogue = self.folder / 'catalog.sqlite'
        catalogue.write_bytes(b'existing catalog volume bytes')
        self.assertEqual(publication.ensure_publication(self.root).path, self.installed.path)
        self.assertEqual(catalogue.read_bytes(), b'existing catalog volume bytes')
        self.assertEqual(len(self.installed.targets), 469)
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
        self.assertEqual(first['position_total'], 469)
        self.assertEqual(first['total'], 471)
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
            self.assertEqual(db.execute('SELECT count(*) FROM sectors').fetchone()[0], 21)
            self.assertEqual(db.execute('SELECT count(*) FROM source_audits').fetchone()[0], 6)
        with self.assertRaises(KeyError):
            self.installed.model('missing')
        with self.assertRaises(KeyError):
            self.installed.targets['moon-s-2009-s-1']

    def test_belt_increment_matches_shipped_registry_and_temporal_revision(self):
        pointer = json.loads((Path(__file__).parent / 'fixtures/physical-before-belt.json').read_bytes())
        baseline = publication._database_path(publication.BOOTSTRAP_ROOT, pointer)
        shutil.copyfile(baseline, publication._database_path(self.root, pointer))
        publication._write_pointer(self.root, pointer)
        before = publication.open_publication(self.root)
        self.assertEqual(len(before.targets), 467)
        expanded, changed = publication.publish(self.root, import_path=BELT, expected_revision=before.revision)
        self.assertTrue(changed)
        self.assertEqual(expanded.revision, self.original.revision)
        self.assertEqual(expanded.metadata['temporal_revision'], self.original.metadata['temporal_revision'])
        self.assertIsNone(before.object('juno'))
        same, changed = publication.publish(self.root, import_path=BELT, expected_revision=expanded.revision)
        self.assertFalse(changed)
        self.assertEqual(same.path, expanded.path)

    def test_belt_identity_and_noop_even_with_reordered_identifiers(self):
        manifest = self.staged_source(BELT)
        for record in manifest['records']:
            body = record['body']
            oid = body['id']
            self.assertEqual(self.installed.resolve(body['card_id']), oid)
            self.assertEqual(self.installed.object(oid)['card_id'], body['card_id'])
            self.assertEqual(self.installed.coverage_at(oid, TDB_START), (TDB_START, TDB_STOP))
            self.assertEqual(self.installed.visual(oid)['size'], record['visual']['size'])
            body['identifiers'] = dict(reversed(body['identifiers'].items()))
        same, changed = publication.publish(self.root, import_path=self.write(manifest))
        self.assertFalse(changed)
        self.assertEqual(same.path, self.installed.path)
        manifest['records'][0]['body']['card_id'] = '5_astraea'
        with self.assertRaisesRegex(ValueError, 'card_id 5_astraea does not identify physical body juno'):
            publication.publish(self.root, import_path=self.write(manifest))
        self.assert_current(self.installed)
        with self.assertRaisesRegex(ValueError, 'ambiguous pilot card identity'):
            publication._pilot_card_crosswalk({'3_juno': None})

    def test_update_pinned_reader_noop_and_two_concurrent_cas_writers(self):
        old = self.installed
        old_model = old.model(old.object('ceres')['model_id'])
        with old.connection() as reader:
            reader.execute('BEGIN')
            self.assertEqual(reader.execute('SELECT count(*) FROM bodies').fetchone()[0], 469)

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
            self.assertEqual(reader.execute('SELECT count(*) FROM bodies').fetchone()[0], 469)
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

    def test_foreign_card_rejects_entire_multi_record_import(self):
        manifest = self.staged_source()
        ceres = manifest['records'][0]['body']
        del ceres['chain']
        ceres.update(model_id=None, card_id='earth')
        first = self.installed.object('moon-s-2009-s-1')
        del first['coverage']
        first['aliases'].append('first-record-in-failed-import')
        manifest['records'] = [{'body': row, 'model': None, 'coverage': []} for row in (first, ceres)]

        pointer = self.root / 'CURRENT'
        before_pointer = pointer.read_bytes()
        before_revisions = set((self.root / 'revisions').iterdir())
        before_assets = set((self.root / 'assets').iterdir())
        before = self.installed.page(q='ceres')
        client = self.api_client()
        urls = ['/api/sources/v1/objects?q=ceres', '/api/positions/v1/objects/ceres?jd_tdb=2458849.5']
        before_http = [client.get(url) for url in urls]
        self.assertTrue(all(response.status_code == 200 for response in before_http))
        with self.assertRaisesRegex(ValueError, 'card_id.*earth'):
            publication.publish(self.root, import_path=self.write(manifest), expected_revision=self.installed.revision)

        for url, previous in zip(urls, before_http, strict=True):
            after = client.get(url)
            self.assertEqual((after.status_code, after.content), (200, previous.content))
        self.assertEqual(pointer.read_bytes(), before_pointer)
        self.assertEqual(set((self.root / 'revisions').iterdir()), before_revisions)
        self.assertEqual(set((self.root / 'assets').iterdir()), before_assets)
        self.assertEqual(list(self.root.glob('staging-*')), [])
        self.assert_current(self.installed)
        for reader in (self.installed, publication.open_publication(self.root)):
            self.assertEqual(reader.page(q='ceres'), before)
            self.assertEqual(reader.object('ceres')['card_id'], 'ceres')
            self.assertEqual(reader.object('earth')['card_id'], 'earth')
            self.assertIsNone(reader.resolve('first-record-in-failed-import'))

    def test_existing_card_for_another_asteroid_and_unknown_card_are_rejected(self):
        manifest = self.staged_source(ADDITIONAL)
        record, = manifest['records']
        for card_id, error in (('2_pallas', 'card_id 2_pallas does not identify physical body hygiea'),
                               ('missing-card', 'unknown card_id missing-card for hygiea')):
            with self.subTest(card_id=card_id), self.assertRaisesRegex(ValueError, error):
                record['body'].update(card_id=card_id, name='2 Pallas')
                publication.publish(self.root, import_path=self.write(manifest))
            self.assert_current(self.installed)

    def test_matching_canonical_and_crosswalk_cards_and_explicit_null(self):
        manifest = self.staged_source()
        record, = manifest['records']
        body = record['body']
        del body['chain']
        body.update(id='candidate-ceres', model_id=None)
        record.update(model=None, coverage=[])
        current = self.installed
        client = self.api_client()
        for card_id in ('ceres', '1_ceres', None):
            with self.subTest(card_id=card_id):
                body['card_id'] = card_id
                target = self.write(manifest)
                updated, changed = publication.publish(self.root, import_path=target, expected_revision=current.revision)
                self.assertTrue(changed)
                self.assertEqual(updated.metadata['identity_count'], 471)
                self.assertEqual(updated.resolve('candidate-ceres'), 'ceres')
                result = client.get('/api/sources/v1/objects', params={'q': 'candidate-ceres', 'revision': updated.revision})
                self.assertEqual(result.status_code, 200)
                found, = result.json()['objects']
                self.assertEqual((found['id'], found['target'], found['card_id']), ('ceres', 20000001, card_id))
                if card_id is not None:
                    located = client.get(f'/api/spatial/v1/objects/{card_id}/sector')
                    self.assertEqual(located.status_code, 200)
                    location = located.json()
                    sector = location['sector']['id']
                    self.assertEqual(sector, 'solar:system')
                    cards = client.get(f'/api/spatial/v1/sectors/{sector}',
                                       params={'limit': 512, 'snapshot': location['snapshot']})
                    self.assertEqual(cards.status_code, 200)
                    self.assertEqual(cards.headers['X-Catalog-Snapshot'], location['snapshot'])
                    self.assertIn(card_id, {card['object']['id'] for card in cards.json()['objects']})
                same, changed = publication.publish(self.root, import_path=target, expected_revision=updated.revision)
                self.assertFalse(changed)
                self.assertEqual(same.path, updated.path)
                self.assert_current(updated)
                current = updated

    def test_canonical_card_requires_matching_target_in_selected_catalog(self):
        manifest = self.staged_source()
        pluto = {'id': 'pluto', 'name': 'Pluto', 'target': 990, 'identity_type': 'body_center',
                 'model_id': None, 'kind': 'dwarf_planet', 'parent_id': 'sun', 'color': '#a0a0a0', 'card_id': 'pluto'}
        manifest['records'] = [{'body': pluto, 'model': None, 'coverage': []}]
        catalog = self.folder / 'served_catalog.sqlite'
        shutil.copyfile(CATALOG, catalog)
        with patch.dict(publication.os.environ, {'ASTROVERSE_SECTOR_PATH': str(catalog)}):
            with self.assertRaisesRegex(ValueError, 'card_id pluto does not identify physical body pluto'):
                publication.publish(self.root, import_path=self.write(manifest))
            self.assert_current(self.installed)
            pluto['target'] = 999
            with sqlite3.connect(catalog) as db:
                db.execute("DELETE FROM objects WHERE id='pluto'")
            with self.assertRaisesRegex(ValueError, 'unknown card_id pluto for pluto'):
                publication.publish(self.root, import_path=self.write(manifest))
            self.assert_current(self.installed)
        updated, changed = publication.publish(self.root, import_path=self.write(manifest))
        self.assertTrue(changed)
        self.assertEqual(updated.object('pluto')['card_id'], 'pluto')

    def test_selected_catalog_cannot_relabel_a_legacy_card_without_identity_evidence(self):
        manifest = self.staged_source(ORIGINAL)
        body = manifest['records'][1]['body']
        del body['chain']
        body['model_id'] = None
        manifest['records'] = [{'body': body, 'model': None, 'coverage': []}]
        import_path = self.write(manifest)
        before_pointer = (self.root / 'CURRENT').read_bytes()
        for journal in ('delete', 'wal'):
            with self.subTest(journal=journal):
                catalog = self.folder / f'relabeled_{journal}.sqlite'
                shutil.copyfile(CATALOG, catalog)
                # Keep the writer connected so a committed WAL remains uncheckpointed.
                with closing(sqlite3.connect(catalog)) as db:
                    self.assertEqual(db.execute(f'PRAGMA journal_mode={journal}').fetchone()[0], journal)
                    if journal == 'wal':
                        db.execute('PRAGMA wal_autocheckpoint=0')
                    db.execute("""UPDATE objects SET payload=json_set(payload,'$.name','1 Ceres',
                                  '$.latin','1 Ceres','$.source','independent legacy import') WHERE id='2_pallas'""")
                    db.commit()
                    validate_runtime(catalog, full=True)
                    with DiskCatalog(catalog).snapshot() as snapshot:
                        self.assertEqual(snapshot.object('2_pallas')['name'], '1 Ceres')
                    with patch.dict(publication.os.environ, {'ASTROVERSE_SECTOR_PATH': str(catalog)}):
                        with self.assertRaisesRegex(ValueError, 'card_id 2_pallas does not identify physical body pallas'):
                            publication.publish(self.root, import_path=import_path)
                self.assertEqual((self.root / 'CURRENT').read_bytes(), before_pointer)
                self.assert_current(self.installed)

    def test_selected_catalog_accepts_legacy_presentation_changes_or_explicit_identifier_evidence(self):
        manifest = self.staged_source(ORIGINAL)
        body = manifest['records'][1]['body']
        del body['chain']
        body['model_id'] = None
        manifest['records'] = [{'body': body, 'model': None, 'coverage': []}]
        import_path = self.write(manifest)
        catalog = self.folder / 'updated_catalog.sqlite'
        shutil.copyfile(CATALOG, catalog)
        with DiskCatalog(catalog).snapshot() as snapshot:
            original_card = snapshot.object('2_pallas')
        sbdb = {'name': '(2) Pallas', 'latin': 'Pallas', 'source_id': '2', 'source': 'NASA JPL SBDB',
                'source_url': 'https://ssd-api.jpl.nasa.gov/sbdb_query.api', 'input_sha256': '3' * 64,
                'import_owner': 'astroverse:sbdb-asteroids/1', 'adapter_version': 'sbdb-asteroids/1',
                'normalization_version': 'small-body/1'}
        edits = [
            ('presentation', {'description': 'Updated description', 'radius_km': 255.0}, True),
            ('unattested MPC', {'name': '(2) Pallas', 'source_id': '2'}, False),
            ('missing input receipt', dict(sbdb, input_sha256=None), False),
            ('contradictory MPC', dict(sbdb, source_id='1'), False),
            ('audited MPC', sbdb, True),
            ('explicit NAIF', {'name': 'Паллада', 'jpl_command': '20000002'}, True),
            ('contradictory NAIF', dict(sbdb, jpl_command='20000001'), False),
            ('incompatible parent', dict(sbdb, parent='mars'), False),
        ]
        current = self.installed
        with patch.dict(publication.os.environ, {'ASTROVERSE_SECTOR_PATH': str(catalog)}):
            for label, attributes, accepted in edits:
                with self.subTest(label=label):
                    card = dict(original_card, **attributes)
                    with sqlite3.connect(catalog) as db:
                        db.execute("UPDATE objects SET payload=? WHERE id='2_pallas'", (json.dumps(card),))
                    if accepted:
                        current, changed = publication.publish(self.root, import_path=import_path)
                        self.assertEqual(changed, label == 'presentation')
                        self.assertEqual(current.object('pallas')['card_id'], '2_pallas')
                    else:
                        with self.assertRaisesRegex(ValueError, 'card_id 2_pallas does not identify physical body pallas'):
                            publication.publish(self.root, import_path=import_path)
                    self.assert_current(current)

    def test_legacy_card_claim_by_another_identity_is_ambiguous(self):
        manifest = self.staged_source(ADDITIONAL)
        record, = manifest['records']
        record['body']['card_id'] = '1_ceres'
        # Reproduce a release written before card identity checks were added.
        with patch.object(publication, 'validate_card_binding'):
            legacy, changed = publication.publish(self.root, import_path=self.write(manifest))
        self.assertTrue(changed)
        manifest = self.staged_source()
        manifest['records'][0]['body']['card_id'] = '1_ceres'
        with self.assertRaisesRegex(ValueError, 'ambiguous card_id 1_ceres'):
            publication.publish(self.root, import_path=self.write(manifest))
        self.assert_current(legacy)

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
        self.assertEqual(len(result.targets), 469)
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
        self.assertEqual(len(result.targets), 468)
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
        self.assertEqual(len(updated.targets), 469)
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
