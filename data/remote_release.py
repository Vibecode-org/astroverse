"""Stage a manifest-pinned S3-compatible release in a private runtime cache."""

import argparse
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from data.publication import fsync_directory, publication_lock


VERSION = 'astroverse-remote-release/1'
MANIFEST = 'manifest.json'
DEFAULT_CACHE = '/tmp/astroverse-release'
CATALOG = 'data/bootstrap/catalog.sqlite'
CATALOG_RELEASE = 'data/bootstrap/release.json'
REGISTRY = 'data/ephemeris/solar-registry.sqlite'
VISUALS = 'data/visual/solar-visuals.sqlite'
STELLAR = 'data/stellar/bright-stars.sqlite'
TEMPORAL = 'data/runtime/solar-temporal.sqlite'
BASE_KERNEL = 'data/ephemeris/de440s.bsp'
CATALOG_FILES = frozenset((CATALOG, CATALOG_RELEASE, CATALOG + '.manifest.json', CATALOG + '.sha256'))
REQUIRED = CATALOG_FILES | {BASE_KERNEL, REGISTRY, VISUALS}
OPTIONAL = frozenset((TEMPORAL, STELLAR))
PHYSICAL_CURRENT = 'data/physical/CURRENT'
PHYSICAL_FILES = frozenset((PHYSICAL_CURRENT, 'data/ephemeris/solar-card-identities.json',
                            'data/ephemeris/pilot-card-identities.json'))
REVISIONS = 'data/physical/revisions/'
ASSETS = 'data/physical/assets/'
POINTER_LIMIT = 2048
MAX_MANIFEST = 64 * 1024
MAX_FILES = 128
MAX_FILE = 1024 ** 3
MAX_TOTAL = 8 * MAX_FILE
CHUNK = 1024 * 1024


def _sha256(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _satellite_kernel(path):
    return re.fullmatch('data/ephemeris/solar-[a-z0-9][a-z0-9_-]{0,63}\\.bsp', path) is not None


def _physical_resources(root, indexed=None):
    # Do not import physical_publication here. Its imports bind ASSET_ROOT
    # before the entrypoint can select the verified release.
    with (root / PHYSICAL_CURRENT).open('rb') as stream:
        content = stream.read(POINTER_LIMIT + 1)
    if len(content) > POINTER_LIMIT:
        raise ValueError('physical pointer exceeds size budget')
    pointer = json.loads(content)
    digest = pointer.get('database_sha256') if isinstance(pointer, dict) else None
    if (not _sha256(digest) or pointer.get('format') != 'astroverse-physical-publication/1'
            or pointer.keys() != {'format', 'database_sha256', 'registry_revision', 'temporal_revision'}):
        raise ValueError('invalid physical publication pointer')
    database = REVISIONS + digest + '.sqlite'
    if indexed is not None and database not in indexed:
        raise ValueError('physical revision does not match CURRENT')
    resources = {database: digest}
    uri = (root / database).resolve().as_uri() + '?mode=ro&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 256 * 1024)
        for key in ('registry_revision', 'temporal_revision'):
            row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
            if row is None or json.loads(row[0]) != pointer[key]:
                raise ValueError('physical revision does not match CURRENT')
        for (record,) in db.execute('SELECT record FROM source_models'):
            model = json.loads(record)
            asset, sha = model['asset'], model['sha256']
            if not _sha256(sha) or not isinstance(asset, str):
                raise ValueError('invalid physical model asset')
            if asset == 'sha256:' + sha:
                asset = ASSETS + sha + '.bsp'
            elif asset != BASE_KERNEL and not _satellite_kernel(asset):
                raise ValueError('invalid physical model asset path')
            if resources.setdefault(asset, sha) != sha:
                raise ValueError('conflicting physical model checksums')
    return resources


def _check_physical(root, indexed):
    if PHYSICAL_CURRENT in indexed:
        resources = {path: entry['sha256'] for path, entry in indexed.items()
                     if path.startswith(REVISIONS) or path.endswith('.bsp')}
        if resources != _physical_resources(root, indexed):
            raise ValueError('physical release resources do not match registry')


def _manifest(content, expected):
    if len(content) > MAX_MANIFEST or hashlib.sha256(content).hexdigest() != expected:
        raise ValueError('remote release manifest checksum or size mismatch')
    document = json.loads(content)
    if not isinstance(document, dict) or document.keys() != {'version', 'files'} or document['version'] != VERSION:
        raise ValueError('invalid remote release manifest')
    files = document['files']
    if not isinstance(files, list) or not len(REQUIRED) <= len(files) <= MAX_FILES:
        raise ValueError('invalid remote release file count')
    indexed, total = {}, 0
    for entry in files:
        if not isinstance(entry, dict) or entry.keys() != {'path', 'bytes', 'sha256'}:
            raise ValueError('invalid remote release file record')
        path, size, digest = entry['path'], entry['bytes'], entry['sha256']
        if (not isinstance(path, str) or path in indexed or not _sha256(digest)
                or not (path in REQUIRED or path in OPTIONAL or _satellite_kernel(path)
                        or path in PHYSICAL_FILES or path == REVISIONS + digest + '.sqlite'
                        or path == ASSETS + digest + '.bsp')
                or type(size) is not int or not 0 < size <= MAX_FILE):
            raise ValueError('invalid remote release file path, size, or digest')
        indexed[path] = entry
        total += size
    if not REQUIRED <= indexed.keys() or total > MAX_TOTAL:
        raise ValueError('incomplete or oversized remote release')
    if not any(_satellite_kernel(path) for path in indexed):
        raise ValueError('remote release requires the expanded satellite kernels')
    if PHYSICAL_FILES.intersection(indexed) or any(path.startswith('data/physical/') for path in indexed):
        if (not PHYSICAL_FILES <= indexed.keys() or TEMPORAL in indexed
                or indexed[PHYSICAL_CURRENT]['bytes'] > POINTER_LIMIT
                or sum(path.startswith(REVISIONS) for path in indexed) != 1):
            raise ValueError('incomplete or conflicting physical release')
    return indexed


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _base_url(value, allow_http):
    url = urlsplit(value)
    schemes = ('https', 'http') if allow_http else ('https',)
    if url.scheme not in schemes or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError('remote release base URL must be an HTTPS prefix with no credentials or query')
    return value.rstrip('/') + '/'


def _check_file(path, entry):
    if path.stat().st_size != entry['bytes']:
        raise ValueError(f"remote release size mismatch: {entry['path']}")
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
            raise ValueError(f"remote release checksum mismatch: {entry['path']}")


def _download(opener, base, entry, directory):
    relative, size = entry['path'], entry['bytes']
    request = Request(base + relative, headers={'Accept-Encoding': 'identity'})
    destination = directory / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    count = 0
    with opener.open(request, timeout=30) as response, destination.open('xb') as stream:
        while chunk := response.read(min(CHUNK, size - count + 1)):
            count += len(chunk)
            if count > size:
                raise ValueError(f'remote release size exceeded: {relative}')
            digest.update(chunk)
            stream.write(chunk)
        if count != size or digest.hexdigest() != entry['sha256']:
            raise ValueError(f'remote release checksum or size mismatch: {relative}')
        stream.flush()
        os.fsync(stream.fileno())


def materialize(base_url, manifest_sha256, cache_dir=DEFAULT_CACHE, *, allow_http=False, service='combined'):
    """Return a verified release root and index, or leave the cache unpublished."""
    if not _sha256(manifest_sha256):
        raise ValueError('a lowercase SHA-256 pin for the remote release manifest is required')
    base = _base_url(base_url, allow_http)
    cache = Path(cache_dir).resolve()
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    if service not in ('catalog', 'physics', 'combined'):
        raise ValueError('unknown release service')
    destination = cache / (manifest_sha256 if service == 'combined' else f'{manifest_sha256}-{service}')

    def select_files(content):
        indexed = _manifest(content, manifest_sha256)
        if service == 'catalog':
            return {path: entry for path, entry in indexed.items() if path in CATALOG_FILES}
        if service == 'physics':
            return {path: entry for path, entry in indexed.items() if path not in CATALOG_FILES}
        return indexed

    with publication_lock(destination):
        if destination.exists():
            with (destination / MANIFEST).open('rb') as stream:
                indexed = select_files(stream.read(MAX_MANIFEST + 1))
            for entry in indexed.values():
                _check_file(destination / entry['path'], entry)
            _check_physical(destination, indexed)
            return destination, indexed
        opener = build_opener(_NoRedirect())
        with TemporaryDirectory(dir=cache, prefix='.download-') as directory:
            staging = Path(directory)
            request = Request(base + MANIFEST, headers={'Accept-Encoding': 'identity'})
            try:
                with opener.open(request, timeout=30) as response:
                    content = response.read(MAX_MANIFEST + 1)
                indexed = select_files(content)
                for entry in indexed.values():
                    _download(opener, base, entry, staging)
                _check_physical(staging, indexed)
            except http.client.HTTPException as exc:
                raise ValueError('remote release download was interrupted') from exc
            (staging / MANIFEST).write_bytes(content)
            staging.replace(destination)
            fsync_directory(cache)
    return destination, indexed


def generate_manifest(root):
    """Generate deterministic manifest bytes from a staged release directory."""
    root = Path(root)
    relatives = REQUIRED | {path for path in OPTIONAL if (root / path).is_file()}
    if (root / PHYSICAL_CURRENT).is_file():
        relatives -= {TEMPORAL}
        relatives |= PHYSICAL_FILES | _physical_resources(root).keys()
    else:
        relatives |= {
            path.relative_to(root).as_posix() for path in (root / 'data' / 'ephemeris').glob('solar-*.bsp')
        }
    files = []
    for relative in sorted(relatives):
        path = root / relative
        with path.open('rb') as stream:
            files.append({'path': relative, 'bytes': path.stat().st_size,
                          'sha256': hashlib.file_digest(stream, 'sha256').hexdigest()})
    content = (json.dumps({'version': VERSION, 'files': files}, sort_keys=True,
                          indent=2) + '\n').encode()
    _check_physical(root, _manifest(content, hashlib.sha256(content).hexdigest()))
    return content


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='Staged directory that contains the data subtree')
    args = parser.parse_args()
    content = generate_manifest(args.root)
    path = args.root / MANIFEST
    path.write_bytes(content)
    print(f'{hashlib.sha256(content).hexdigest()}  {path}')


if __name__ == '__main__':
    main()
