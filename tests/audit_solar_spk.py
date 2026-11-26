#!/usr/bin/env python3
"""Audit published JPL/NAIF SPK coverage without downloading trajectory payloads.

This inspects DAF summaries and Horizons support metadata. It cannot validate
positions, model accuracy, or availability of a production-pinned asset.
"""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import struct
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
LOCAL_DE440 = ROOT / 'data/ephemeris/de440s.bsp'
NAIF = 'https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/'
HORIZONS = 'https://ssd.jpl.nasa.gov/api/horizons_support.api?time-span=1&www=1&list='
GROUPS = ('planets', 'js', 'ss', 'us', 'ns', 'os')
REQUESTED_JD = (2451544.5, 2462502.5)
SECONDS_PER_DAY = 86400
J2000 = 2451545.0
DAF_RECORD_BYTES = 1024
DE440_SHA256 = 'c1c7feeab882263fc493a9d5a5b2ddd71b54826cdf65d8d17a76126b260a49f2'
CORE_TARGETS = {10, 199, 299, 301, 399}
SSD_FILES = 'https://ssd.jpl.nasa.gov/ftp/eph/satellites/bsp/'
EXTRA_ASSETS = (
    ('180927AP_RE_90165_18018.bsp', SSD_FILES + '180927AP_RE_90165_18018.bsp', None),
    ('sat480-ssd.bsp', SSD_FILES + 'sat480.bsp', None),
    ('ura117.bsp', SSD_FILES + 'ura117.bsp', None),
)


def get_snapshot(path, url):
    if not path.exists():
        with urlopen(url, timeout=30) as response:
            path.write_bytes(response.read())
    return path.read_bytes()


def load_horizons(cache):
    bodies = {}
    sources = []
    for group in GROUPS:
        url = HORIZONS + group
        contents = get_snapshot(cache / f'horizons_{group}.json', url)
        payload = json.loads(contents)
        if payload['signature']['version'] != '1.0':
            raise ValueError(f'unexpected Horizons support version for {group}')
        sources.append({'url': url, 'sha256': hashlib.sha256(contents).hexdigest(),
                        'signature': payload['signature']})
        for row in payload['list'][0]['list']:
            target = int(row['id'])
            if group == 'os' and target not in {301, 401, 402}:
                continue  # Pluto's satellites are outside the eight-planet inventory.
            if row['kind'] != 'MB' or target in bodies:
                raise ValueError(f'non-unique Horizons major body {target}')
            bodies[target] = {
                'name': row['name'],
                'jd_tdb': [row['jd_min'], row['jd_max']],
                'calendar_tdb': [row['cd_min'], row['cd_max']],
                'file': Path(row['spk_file']).name,
            }
    return bodies, sources


def inspect_summary(read_record):
    header = read_record(1)
    if header[:8] != b'DAF/SPK ':
        raise ValueError('expected a DAF/SPK file')
    endian = {b'LTL-IEEE': '<', b'BIG-IEEE': '>'}[header[88:96]]
    nd, ni = struct.unpack_from(endian + '2i', header, 8)
    if (nd, ni) != (2, 6):
        raise ValueError('expected two doubles and six integers in SPK summaries')
    index, last, free = struct.unpack_from(endian + '3i', header, 76)
    previous = 0
    visited = set()
    segments = []
    while index:
        if index in visited or index < 2:
            raise ValueError('invalid DAF directory pointer')
        visited.add(index)
        record = read_record(index)
        following, back, count = struct.unpack_from(endian + '3d', record)
        if back != previous or not 0 <= count <= 25 or count != int(count) or following != int(following):
            raise ValueError('invalid DAF summary record')
        for offset in range(24, 24 + 40 * int(count), 40):
            start, stop, target, center, frame, kind, begin, end = struct.unpack_from(
                endian + '2d6i', record, offset)
            if not start <= stop or not 0 < begin <= end < free:
                raise ValueError('invalid SPK segment descriptor')
            segments.append({'target': target, 'center': center, 'frame': frame,
                             'spk_type': kind, 'tdb_seconds_since_j2000': [start, stop]})
        previous, index = index, int(following)
    if previous != last:
        raise ValueError('DAF directory did not terminate at its declared last record')
    return segments


def inspect_local(path, expected_sha256):
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest != expected_sha256:
            raise ValueError(f'checksum mismatch for {path}')

        def read_record(index):
            stream.seek((index - 1) * DAF_RECORD_BYTES)
            return stream.read(DAF_RECORD_BYTES)

        return {'segments': inspect_summary(read_record), 'asset_sha256': digest,
                'asset_bytes': path.stat().st_size}


def inspect_remote(cache, filename, url, published_md5):
    fingerprints = []
    source_sizes = set()

    def read_record(index):
        start = (index - 1) * DAF_RECORD_BYTES
        stop = start + DAF_RECORD_BYTES - 1
        url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
        path = cache / f'{filename}.{url_hash}.{index}.bin'
        headers_path = path.with_suffix('.size')
        if path.exists() and headers_path.exists():
            data = path.read_bytes()
            size = int(headers_path.read_text())
        else:
            request = Request(url, headers={'Range': f'bytes={start}-{stop}'})
            with urlopen(request, timeout=35) as response:
                content_range = response.headers.get('Content-Range', '')
                match = re.fullmatch(rf'bytes {start}-{stop}/(\d+)', content_range)
                if response.status != 206 or not match:
                    raise ValueError(f'expected an exact HTTP 206 record from {url}')
                size = int(match[1])
                data = response.read(DAF_RECORD_BYTES + 1)
            path.write_bytes(data)
            headers_path.write_text(str(size))
        if len(data) != DAF_RECORD_BYTES:
            raise ValueError(f'truncated record {index} from {url}')
        source_sizes.add(size)
        fingerprints.append({'record': index, 'sha256': hashlib.sha256(data).hexdigest()})
        return data

    try:
        segments = inspect_summary(read_record)
        if len(source_sizes) != 1:
            raise ValueError(f'file size changed during audit of {url}')
    except (OSError, KeyError, ValueError, struct.error) as exc:
        return filename, {'url': url, 'published_md5': published_md5, 'error': str(exc)}
    return filename, {'url': url, 'published_md5': published_md5, 'asset_bytes': source_sizes.pop(),
                      'summary_records': fingerprints, 'segments': segments}


def verify_cached_asset(cache, filename, kernel):
    path = cache / filename
    published_md5 = kernel.get('published_md5')
    if path.is_file() and published_md5 and path.stat().st_size == kernel.get('asset_bytes'):
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'md5').hexdigest() != published_md5:
                raise ValueError(f'NAIF checksum mismatch for cached {filename}')
            stream.seek(0)
            kernel['asset_sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()


def merge_intervals(intervals):
    merged = []
    for start, stop in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(stop, merged[-1][1])
        else:
            merged.append([start, stop])
    return merged


def find_paths(target, edges, requested, chain=()):
    if target == 0:
        return [(chain, [list(requested)])]
    paths = []
    for edge in edges[target]:
        if any(previous['target'] == target for previous in chain):
            continue
        for suffix, intervals in find_paths(edge['center'], edges, requested, (*chain, edge)):
            common = merge_intervals((max(a, c), min(b, d)) for a, b in edge['intervals']
                                     for c, d in intervals if max(a, c) <= min(b, d))
            if common:
                paths.append((suffix, common))
    return paths


def source_release(filename):
    return re.match(r'^[a-z]+\d+', filename.lower())[0] if re.match(r'^[a-z]+\d+', filename.lower()) else filename


def body_paths(kernels, targets, horizons):
    parts = defaultdict(list)
    for filename, info in kernels.items():
        for segment in info.get('segments', []):
            if segment['frame'] == 1:  # NAIF J2000 inertial frame.
                key = segment['target'], segment['center'], filename, segment['spk_type']
                parts[key].append(segment['tdb_seconds_since_j2000'])
    edges = defaultdict(list)
    for (target, center, filename, kind), intervals in parts.items():
        edges[target].append({'target': target, 'center': center, 'file': filename,
                              'spk_type': kind, 'intervals': merge_intervals(intervals)})
    seconds = tuple((jd - J2000) * SECONDS_PER_DAY for jd in REQUESTED_JD)
    results = {}
    for target in targets:
        reference = horizons.get(target)
        preferred = source_release(reference['file']) if reference else ('ura184' if target == 75052 else None)
        paths = []
        for chain, intervals in find_paths(target, edges, seconds):
            if target in CORE_TARGETS and any(edge['file'] != LOCAL_DE440.name for edge in chain):
                continue
            files = [edge['file'] for edge in chain]
            releases = [source_release(filename) for filename in files]
            paths.append({'full_interval': intervals == [list(seconds)],
                          'single_kernel': len(set(files)) == 1,
                          'same_satellite_release': len(set(releases)) == 1,
                          'jd_tdb_within_requested_interval': [[J2000 + t / SECONDS_PER_DAY for t in bounds]
                                                               for bounds in intervals],
                          'steps': [{**{key: edge[key] for key in ('target', 'center', 'file', 'spk_type')}, 'frame': 1}
                                    for edge in chain]})
        paths.sort(key=lambda path: (not path['full_interval'], not path['single_kernel'],
                                    not path['same_satellite_release'],
                                    source_release(path['steps'][0]['file']) != preferred,
                                    path['steps'][0]['file'] == 'sat480-ssd.bsp'))
        representatives = {}
        for path in paths:
            representatives.setdefault(path['steps'][0]['file'], path)
        results[target] = list(representatives.values())
    return results


def inventory_rows(path, horizons):
    inventory = json.loads(path.read_bytes())
    rows = inventory['objects']
    if {item['horizons_id'] for item in rows if item['horizons_id'] is not None} != horizons.keys():
        raise ValueError('Horizons snapshots and inventory identity crosswalk differ')
    jpl_targets = {row['jpl_id'] for row in rows if row['jpl_id'] is not None}
    if len(jpl_targets) != sum(row['jpl_id'] is not None for row in rows):
        raise ValueError('duplicate kernel target in inventory')
    return inventory['as_of'], rows, sorted(jpl_targets)


def audit(cache, inventory):
    bodies, sources = load_horizons(cache)
    checksums_url = NAIF + 'aa_checksums.txt'
    checksums = get_snapshot(cache / 'naif_checksums.txt', checksums_url)
    assets = [(filename, NAIF + filename, md5) for md5, filename in
              (line.split() for line in checksums.decode().splitlines() if line.strip())
              if filename.endswith('.bsp') and not filename.startswith('plu')]
    with ThreadPoolExecutor(max_workers=4) as pool:
        kernels = dict(pool.map(lambda asset: inspect_remote(cache, *asset), assets))
    for asset in EXTRA_ASSETS:
        filename, kernel = inspect_remote(cache, *asset)
        kernels[filename] = kernel
    for filename, kernel in kernels.items():
        verify_cached_asset(cache, filename, kernel)
    kernels[LOCAL_DE440.name] = inspect_local(LOCAL_DE440, DE440_SHA256)
    inventory_date, rows, targets = inventory_rows(inventory, bodies)
    paths = body_paths(kernels, targets, bodies)
    numerical_path = cache / 'daphnis-numerical.json'
    return {
        'inventory_date': inventory_date,
        'requested_jd_tdb_interval': REQUESTED_JD,
        'utc_interval': ['2000-01-01T00:00:00Z', '2027-06-28T00:00:00Z'],
        'interval_end': 'exclusive',
        'scope': 'SPK summary directories and Horizons support metadata only. Chains record '
                 'segment coverage and center IDs. Multi-kernel chains require dynamical '
                 'compatibility verification. No trajectory or accuracy acceptance is implied.',
        'horizons_sources': sources,
        'naif_checksums': {'url': checksums_url, 'sha256': hashlib.sha256(checksums).hexdigest()},
        'kernels': kernels,
        'targets': {target: {'horizons': bodies.get(target), 'offline_paths': paths[target]} for target in targets},
        'inventory_coverage': {
            row['id']: {'jpl_id': row['jpl_id'], 'horizons_id': row['horizons_id'],
                        'status': (
                            'no_linked_ephemeris' if row['jpl_id'] is None else
                            'no_full_candidate' if not any(path['full_interval'] for path in paths[row['jpl_id']]) else
                            'full_interval_metadata_candidate')}
            for row in rows
        },
        'daphnis_numerical_comparison': json.loads(numerical_path.read_text()) if numerical_path.exists() else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    result = audit(args.cache, args.inventory)
    args.report.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    targets = result['targets']
    print(f"{len(targets)} targets from Horizons and SSD, {len(result['kernels'])} kernel directories")
    print('No full interval path:', [target for target, row in targets.items()
                                    if not any(path['full_interval'] for path in row['offline_paths'])])
    print('Unreadable kernels:', [name for name, data in result['kernels'].items() if 'error' in data])


if __name__ == '__main__':
    main()
