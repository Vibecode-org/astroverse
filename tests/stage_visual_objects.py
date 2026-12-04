"""Stage checksum-pinned texture objects outside the checkout for S3/CDN publication."""
import argparse
import hashlib
import json
from pathlib import Path
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen


MANIFEST = Path(__file__).resolve().parents[1] / 'data/visual/surface-sources.json'
MAX_SOURCE_BYTES = 4 * 1024 * 1024
EARTH_GEOTIFF_MAX_BYTES = 16 * 1024 * 1024


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def stage(output, existing=None, body_id=None):
    manifest = json.loads(MANIFEST.read_text())
    sources = {row['id']: row for row in manifest['sources']}
    objects = [row for row in manifest['objects'] if body_id is None or row['id'] == body_id]
    if not objects:
        raise ValueError(f'No surface for {body_id}')
    for row in objects:
        image = row['surface']
        source = sources[image['source_id']]
        path = output / image['url'].removeprefix('/planet-textures/')
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if digest(path) != image['sha256']:
                raise ValueError(f'Existing object checksum mismatch: {path}')
            continue
        with TemporaryDirectory(dir=path.parent) as tempdir:
            candidate = Path(tempdir) / 'object.jpg'
            if existing is not None:
                copyfile(existing / f"{row['id']}.jpg", candidate)
            else:
                original = Path(tempdir) / 'source'
                request = Request(source['url'], headers={'User-Agent': 'Astroverse asset verification'})
                byte_limit = EARTH_GEOTIFF_MAX_BYTES if row['id'] == 'earth' else MAX_SOURCE_BYTES
                with urlopen(request, timeout=30) as response:
                    contents = response.read(byte_limit + 1)
                if len(contents) > byte_limit or hashlib.sha256(contents).hexdigest() != source['sha256']:
                    raise ValueError(f"Upstream size or checksum mismatch: {source['url']}")
                original.write_bytes(contents)
                if row['id'] in ('earth', 'jupiter'):
                    subprocess.run(['magick', str(original), '-strip', '-resize', '2048x1024!',
                                    '-sampling-factor', '4:4:4', '-quality', '92', str(candidate)], check=True)
                else:
                    original.replace(candidate)
            if digest(candidate) != image['sha256']:
                raise ValueError(f"Object checksum mismatch: {row['id']}")
            candidate.replace(path)
        print(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--existing', type=Path, help='Directory with verified normalized JPEGs by body ID')
    parser.add_argument('--body', help='Stage only the named body')
    args = parser.parse_args()
    stage(args.output, args.existing, args.body)
