"""Stage a manifest-pinned S3-compatible release in a private runtime cache."""

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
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
REQUIRED = frozenset((CATALOG, CATALOG_RELEASE, CATALOG + '.manifest.json', CATALOG + '.sha256',
                      BASE_KERNEL, REGISTRY, VISUALS))
OPTIONAL = frozenset((TEMPORAL, STELLAR))
MAX_MANIFEST = 64 * 1024
MAX_FILES = 128
MAX_FILE = 1024 ** 3
MAX_TOTAL = 8 * MAX_FILE
CHUNK = 1024 * 1024


def _sha256(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _satellite_kernel(path):
    return re.fullmatch('data/ephemeris/solar-[a-z0-9][a-z0-9_-]{0,63}\\.bsp', path) is not None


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
        if (not isinstance(path, str) or path in indexed
                or not (path in REQUIRED or path in OPTIONAL or _satellite_kernel(path))
                or type(size) is not int or not 0 < size <= MAX_FILE or not _sha256(digest)):
            raise ValueError('invalid remote release file path, size, or digest')
        indexed[path] = entry
        total += size
    if not REQUIRED <= indexed.keys() or total > MAX_TOTAL:
        raise ValueError('incomplete or oversized remote release')
    if not any(_satellite_kernel(path) for path in indexed):
        raise ValueError('remote release requires the expanded satellite kernels')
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


def materialize(base_url, manifest_sha256, cache_dir=DEFAULT_CACHE, *, allow_http=False):
    """Return a verified release root and index, or leave the cache unpublished."""
    if not _sha256(manifest_sha256):
        raise ValueError('a lowercase SHA-256 pin for the remote release manifest is required')
    base = _base_url(base_url, allow_http)
    cache = Path(cache_dir).resolve()
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = cache / manifest_sha256
    with publication_lock(destination):
        if destination.exists():
            with (destination / MANIFEST).open('rb') as stream:
                indexed = _manifest(stream.read(MAX_MANIFEST + 1), manifest_sha256)
            for entry in indexed.values():
                _check_file(destination / entry['path'], entry)
            return destination, indexed
        opener = build_opener(_NoRedirect())
        with TemporaryDirectory(dir=cache, prefix='.download-') as directory:
            staging = Path(directory)
            request = Request(base + MANIFEST, headers={'Accept-Encoding': 'identity'})
            try:
                with opener.open(request, timeout=30) as response:
                    content = response.read(MAX_MANIFEST + 1)
                indexed = _manifest(content, manifest_sha256)
                for entry in indexed.values():
                    _download(opener, base, entry, staging)
            except http.client.HTTPException as exc:
                raise ValueError('remote release download was interrupted') from exc
            (staging / MANIFEST).write_bytes(content)
            staging.replace(destination)
            fsync_directory(cache)
    return destination, indexed


def generate_manifest(root):
    """Generate deterministic manifest bytes from a staged release directory."""
    root = Path(root)
    relatives = REQUIRED | {
        path.relative_to(root).as_posix() for path in (root / 'data' / 'ephemeris').glob('solar-*.bsp')
    }
    relatives |= {path for path in OPTIONAL if (root / path).is_file()}
    files = []
    for relative in sorted(relatives):
        path = root / relative
        with path.open('rb') as stream:
            files.append({'path': relative, 'bytes': path.stat().st_size,
                          'sha256': hashlib.file_digest(stream, 'sha256').hexdigest()})
    content = (json.dumps({'version': VERSION, 'files': files}, sort_keys=True,
                          indent=2) + '\n').encode()
    _manifest(content, hashlib.sha256(content).hexdigest())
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
