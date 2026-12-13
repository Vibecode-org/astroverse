"""Docker startup opens SQLite only; preparation remains an explicit command."""

import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import entrypoint


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.args = patch.object(sys, "argv", ["entrypoint.py", "uvicorn", "app:app"])
        self.args.start()
        self.addCleanup(self.args.stop)
        self.runtime = patch.object(entrypoint, "ensure_runtime", return_value="runtime/catalog.sqlite").start()
        self.physical = patch.object(entrypoint, "configure_physical_publication").start()
        self.execute = patch.object(entrypoint.os, "execvp").start()
        self.addCleanup(patch.stopall)

    def test_default_offline_open_precedes_api(self):
        self.execute.side_effect = lambda *_: self.runtime.assert_called_once_with(full=False)
        entrypoint.main()
        self.execute.assert_called_once_with("uvicorn", ["uvicorn", "app:app"])
        self.physical.assert_called_once_with()

    def test_separate_services_prepare_only_their_own_resources(self):
        with patch.object(sys, "argv", ["entrypoint", "uvicorn", "backend.physics:app"]):
            entrypoint.main()
        self.runtime.assert_not_called()
        self.physical.assert_called_once_with()
        self.physical.reset_mock()
        with patch.object(sys, "argv", ["entrypoint", "uvicorn", "backend.catalog:create_catalog_app", "--factory"]):
            entrypoint.main()
        self.runtime.assert_called_once_with(full=False)
        self.physical.assert_not_called()

    def test_remote_catalog_skips_physics(self):
        from data.remote_release import CATALOG
        os.environ.update(ASTROVERSE_RELEASE_BASE_URL="https://example.test",
                          ASTROVERSE_RELEASE_MANIFEST_SHA256="f" * 64)
        with patch("data.remote_release.materialize", return_value=(Path("/catalog"), {})) as stage, \
                patch("data.bootstrap_catalog.verify_bootstrap") as verify:
            entrypoint.configure_remote_release(service="catalog")
        self.assertEqual(stage.call_args.kwargs["service"], "catalog")
        verify.assert_called_once()
        self.assertEqual(os.environ["ASTROVERSE_SECTOR_PATH"], "/catalog/" + CATALOG)

    def test_runtime_failure_prevents_api_without_fallback(self):
        for error in (ValueError("unsupported schema"), OSError("missing publication"), sqlite3.DatabaseError("corrupt")):
            with self.subTest(error=error), self.assertLogs(entrypoint.LOG, level="ERROR"):
                self.runtime.side_effect = error
                self.assertEqual(entrypoint.main(), 1)
            self.execute.assert_not_called()

    def test_one_off_commands_do_not_open_or_prepare_catalog(self):
        with patch.object(sys, "argv", ["entrypoint.py", "python", "-m", "unittest"]):
            entrypoint.main()
        self.runtime.assert_not_called()
        self.physical.assert_not_called()
        self.execute.assert_called_once_with("python", ["python", "-m", "unittest"])

    def test_missing_command(self):
        with patch.object(sys, "argv", ["entrypoint.py"]), self.assertLogs(entrypoint.LOG, level="ERROR"):
            self.assertEqual(entrypoint.main(), 1)
        self.runtime.assert_not_called()
        self.execute.assert_not_called()

    def test_incomplete_remote_pin_prevents_api(self):
        os.environ['ASTROVERSE_RELEASE_BASE_URL'] = 'https://objects.example/release'
        with self.assertLogs(entrypoint.LOG, level='ERROR'):
            self.assertEqual(entrypoint.main(), 1)
        self.execute.assert_not_called()

    def test_remote_release_configures_readonly_startup(self):
        from data.remote_release import CATALOG, TEMPORAL
        from data.source_registry import REGISTRY

        folder = Path('/tmp/release-cached')
        models = [REGISTRY.model(REGISTRY.object(body_id)['model_id']) for body_id in REGISTRY.targets]
        files = {model['asset']: {'sha256': model['sha256']} for model in models}
        for prebuilt_index in (False, True):
            with self.subTest(prebuilt_index=prebuilt_index):
                entries = dict(files)
                if prebuilt_index:
                    entries[TEMPORAL] = {}
                with patch.dict(os.environ, {'ASTROVERSE_RELEASE_BASE_URL':'https://objects.example/release',
                                              'ASTROVERSE_RELEASE_MANIFEST_SHA256':'e'*64,
                                              'ASTROVERSE_REAL_TEMPORAL_PATH':'old.sqlite'}), \
                     patch('data.remote_release.materialize', return_value=(folder, entries)) as stage, \
                     patch('data.bootstrap_catalog.verify_bootstrap') as verify, \
                     patch('data.solar_visuals.payload') as visuals:
                    entrypoint.configure_remote_release()
                    self.assertEqual(os.environ['ASTROVERSE_CATALOG_MODE'], 'published')
                    self.assertEqual(os.environ['ASTROVERSE_SECTOR_PATH'], str(folder/CATALOG))
                    self.assertEqual(os.environ.get('ASTROVERSE_REAL_TEMPORAL_PATH'),
                                     str(folder/TEMPORAL) if prebuilt_index else None)
                    stage.assert_called_once()
                    verify.assert_called_once()
                    visuals.assert_called_once()
                    stage.return_value = (folder, {})
                    with self.assertRaisesRegex(ValueError, 'kernels do not match'):
                        entrypoint.configure_remote_release()


if __name__ == "__main__":
    unittest.main()
