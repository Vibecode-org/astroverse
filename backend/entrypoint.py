"""Prepare only the resources owned by the selected ASGI service."""

import logging
import os
from pathlib import Path
import sys
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LOG = logging.getLogger(__name__)


def ensure_runtime(*, full):
    from backend.prepare_runtime import ensure_runtime as open_catalog

    return open_catalog(full=full)


def configure_remote_release(*, service='combined'):
    base = os.environ.get('ASTROVERSE_RELEASE_BASE_URL', '')
    digest = os.environ.get('ASTROVERSE_RELEASE_MANIFEST_SHA256', '')
    if not base and not digest:
        return
    if not base or not digest:
        raise ValueError('remote release requires both its base URL and manifest SHA-256')

    from data.remote_release import CATALOG, CATALOG_RELEASE, DEFAULT_CACHE, TEMPORAL, materialize

    root, files = materialize(
        base, digest, os.environ.get('ASTROVERSE_RELEASE_CACHE_DIR') or DEFAULT_CACHE,
        allow_http=os.environ.get('ASTROVERSE_RELEASE_ALLOW_HTTP') == '1', service=service,
    )
    # Select the verified release before loading any path-dependent modules.
    os.environ['ASTROVERSE_RELEASE_ROOT'] = str(root)
    LOG.info('Using manifest-pinned remote release %s', digest)
    if service != 'physics':
        from data.bootstrap_catalog import verify_bootstrap
        verify_bootstrap(root / CATALOG, release=root / CATALOG_RELEASE)
        os.environ['ASTROVERSE_CATALOG_MODE'] = 'published'
        os.environ['ASTROVERSE_SECTOR_PATH'] = str(root / CATALOG)
    if service == 'catalog':
        return

    from data.solar_visuals import payload
    from data.source_registry import REGISTRY

    model_ids = {REGISTRY.object(body_id)['model_id'] for body_id in REGISTRY.targets}
    ephemeris = {model['asset']: model['sha256'] for model in map(REGISTRY.model, model_ids)}
    files_kernels = {path: entry['sha256'] for path, entry in files.items()
                     if path.startswith('data/ephemeris/') and path.endswith('.bsp')}
    if ephemeris != files_kernels:
        raise ValueError('remote release kernels do not match the expanded center registry')
    payload()
    # Never mix a cached release with a writable publication from another pin.
    os.environ.pop('ASTROVERSE_PHYSICAL_PATH', None)
    if TEMPORAL in files:
        os.environ['ASTROVERSE_REAL_TEMPORAL_PATH'] = str(root / TEMPORAL)
    else:
        # The real index will be derived locally from the same pinned kernels.
        os.environ.pop('ASTROVERSE_REAL_TEMPORAL_PATH', None)


def configure_physical_publication():
    from data.physical_publication import BOOTSTRAP_ROOT, DEFAULT_ROOT, ensure_publication

    selected = os.environ.get('ASTROVERSE_PHYSICAL_PATH')
    if not selected and (os.environ.get('ASTROVERSE_REAL_TEMPORAL_PATH') or not (BOOTSTRAP_ROOT / 'CURRENT').is_file()):
        return
    root = Path(selected or DEFAULT_ROOT).resolve()
    publication = ensure_publication(root)
    os.environ['ASTROVERSE_PHYSICAL_PATH'] = str(root)
    LOG.info('Using physical registry %s', publication.revision)


def main():
    command = sys.argv[1:]
    if not command:
        LOG.error("No container command supplied")
        return 1

    # One-off commands (tests, explicit builds, shells) must not trigger a rebuild.
    if command[0] == "uvicorn":
        try:
            service = 'combined'
            if 'backend.catalog:create_catalog_app' in command:
                service = 'catalog'
            elif 'backend.physics:app' in command:
                service = 'physics'
            configure_remote_release(service=service)
            if service != 'physics':
                # The API performs the full check once, on open.
                target = ensure_runtime(full=False)
                LOG.info("Using SQLite catalog: %s", target)
            if service != 'catalog':
                configure_physical_publication()
        except (ValueError, OSError, KeyError, TypeError, OverflowError, sqlite3.Error) as exc:
            LOG.error("Service preparation failed; API will not start: %s", exc)
            return 1

    # Replace the entrypoint so Uvicorn receives Docker stop signals directly.
    os.execvp(command[0], command)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    sys.exit(main())
