"""Compare HTTP center coordinates with NASA CSPICE and frozen Horizons vectors."""
import argparse
from hashlib import file_digest
import json
import math
from pathlib import Path
import sqlite3
import struct


# Fix numerical thresholds before inspecting the offsets. The UTC timestamps
# have a split-time solver argument; the HTTP JD that CSPICE receives is
# rounded to binary64 (~20 us maximum), even for valid in-range UTC input.
CSPICE_TOLERANCE_KM = .003
HORIZONS_TOLERANCE_KM = 1.0
CORE_CHAINS = {10: ((0, 10),), 199: ((0, 1), (1, 199)), 299: ((0, 2), (2, 299)),
               399: ((0, 3), (3, 399)), 301: ((0, 3), (3, 301))}


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def horizons_samples(path):
    contents = path.read_text()
    header, vectors = contents.split('$$SOE\n', 1)
    assert 'Solar System Barycenter (0)' in header and 'Center-site name: BODY CENTER' in header
    assert 'GEOMETRIC cartesian states' in header and 'Reference frame : ICRF' in header
    assert 'Output units    : KM-S' in header
    for line in vectors.split('$$EOE')[0].strip().splitlines():
        jd, _, x, y, z, *_ = line.split(',')
        yield float(jd), (float(x), float(y), float(z))


def verify(receipt, kernels, horizons, core_fixture, index_path=None):
    import spiceypy

    def segments(handle):
        by_link = {}
        spiceypy.dafbfs(handle)
        while spiceypy.daffna():
            descriptor = spiceypy.dafgs(5)
            span, integers = spiceypy.dafus(descriptor, 2, 6)
            target, center, frame = integers[:3]
            if frame == 1:
                by_link.setdefault((center, target), []).append((span, descriptor, integers[3:]))
        return by_link

    def oracle(asset_name, chain, jd):
        et = (jd - 2451545.0) * 86400
        handle, by_link = assets[asset_name]
        links = []
        for center, target in chain:
            span, descriptor, _ = next(item for item in reversed(by_link[center, target])
                                       if item[0][0] <= et <= item[0][1])
            frame, vector, returned_center = spiceypy.spkpvn(handle, descriptor, et)
            assert frame == 1 and returned_center == center, (asset_name, target, center, span)
            links.append(vector[:3])
        return [math.fsum(axis) for axis in zip(*links)]

    def seam_dates(asset_name, chain, start, stop, days):
        guard = (start, math.nextafter(stop, -math.inf))
        dates = set(guard)

        def include(seam):
            dates.update(jd for jd in (math.nextafter(seam, -math.inf), seam, math.nextafter(seam, math.inf))
                         if start <= jd < stop)

        for bucket in (1, math.floor((stop-start)/(2*days)), math.floor((stop-start)/days)):
            include(start + bucket * days)
        handle, by_link = assets[asset_name]
        for link in chain:
            for span, _, (kind, _, end_word) in by_link[tuple(link)]:
                for et in span:
                    include(2451545 + et / 86400)
                if kind in (2, 3) and span[0] < (stop - 2451545)*86400 and span[1] > (start - 2451545)*86400:
                    init, interval, _, _ = spiceypy.dafgda(handle, int(end_word)-3, int(end_word))
                    left = max(span[0], (start - 2451545)*86400)
                    right = min(span[1], (stop - 2451545)*86400)
                    next_record = math.floor(((left + right) / 2 - init) / interval) + 1
                    include(2451545 + (init + next_record*interval) / 86400)
        return sorted(dates)

    hashes = {path.name: digest(path) for path in kernels}
    result = {'spiceypy': spiceypy.__version__, 'cspice': spiceypy.tkvrsn('TOOLKIT'),
              'kernel_sha256': hashes,
              'horizons_fixture_sha256': digest(core_fixture), 'bodies': {}}
    boxes = {}
    if index_path:
        db = sqlite3.connect(index_path.resolve().as_uri() + '?mode=ro', uri=True)
        with db:
            metadata = {key: json.loads(value) for key, value in db.execute('SELECT key,value FROM metadata')}
            assert metadata['temporal_revision'] == receipt['pin']['temporal_revision']
            start, stop = metadata['interval']
            days = metadata['bucket_days']
            ordinals = {oid: index for index, (oid, _) in enumerate(metadata['targets'])}
            boxes = {bucket: packed for bucket, packed in db.execute('SELECT bucket,payload FROM real_buckets')}
        db.close()
    try:
        assets = {}
        for kernel in kernels:
            handle = spiceypy.spklef(str(kernel))
            assets[kernel.name] = (handle, segments(handle))
        model_assets = {}
        for model in receipt['models']:
            asset = Path(model['asset']).name
            assert hashes[asset] == model['sha256'], asset
            model_assets[model['id']] = asset
        core = {sample['id']: sample for sample in json.loads(core_fixture.read_text())['samples']}
        for body in receipt['bodies']:
            oid, target = body['id'], body['target']
            asset_name = model_assets[body['model_id']]
            chain = body.get('chain') or CORE_CHAINS[target]
            assert chain[0][0] == 0 and chain[-1][1] == target
            assert all(a[1] == b[0] for a, b in zip(chain, chain[1:]))
            distances = {
                label: math.dist(actual, oracle(asset_name, chain, receipt['epochs'][label]['evaluated_jd_tdb']))
                for label, actual in body['epochs'].items()
            }
            checked = {'cspice_error_km': distances, 'cspice_tolerance_km': CSPICE_TOLERANCE_KM,
                       'cspice_pass': max(distances.values()) <= CSPICE_TOLERANCE_KM}
            if boxes:
                dates = seam_dates(asset_name, chain, start, stop, days)
                for jd in dates:
                    payload = boxes[math.floor((jd-start)/days)]
                    bounds = struct.unpack_from('>6d', payload, ordinals[oid]*48)
                    vector = oracle(asset_name, chain, jd)
                    assert all(lo <= value <= hi for lo, value, hi in zip(bounds[::2], vector, bounds[1::2])), (
                        'solved center outside candidate bounds', oid, jd, vector, bounds)
                checked['cspice_envelope_seam_samples'] = len(dates)
            if oid in core:
                sample = core[oid]
                assert sample['target'] == target
                samples = [(row['jd_tdb'], row['position']) for row in sample['rows']]
                source = str(core_fixture)
            else:
                path = horizons / f'ssb-acceptance-{target}.txt'
                if not path.is_file():
                    checked['horizons_status'] = 'no_saved_matching_response'
                    result['bodies'][oid] = checked
                    continue
                checked['horizons_response_sha256'] = digest(path)
                header = next(line for line in path.read_text().splitlines() if line.startswith('Target body name:'))
                checked['horizons_target_header'] = header
                if f'({target})' not in header:
                    checked['horizons_status'] = 'different_target_identity'
                    result['bodies'][oid] = checked
                    continue
                samples = list(horizons_samples(path))
                source = str(path)
                checked['horizons_vectors'] = [[jd, *vector] for jd, vector in samples]
                query = path.with_suffix('.url')
                if query.is_file():
                    checked['horizons_query'] = query.read_text().strip()
            http_positions = {receipt['epochs'][label]['evaluated_jd_tdb']: xyz
                              for label, xyz in body['epochs'].items()}
            errors = [math.dist(reference, http_positions[jd] if jd in http_positions else oracle(asset_name, chain, jd))
                      for jd, reference in samples]
            checked.update(horizons_source=source, horizons_samples=len(errors),
                           horizons_http_samples=sum(jd in http_positions for jd, _ in samples),
                           horizons_max_km=max(errors), horizons_tolerance_km=HORIZONS_TOLERANCE_KM,
                           horizons_pass=max(errors) <= HORIZONS_TOLERANCE_KM)
            result['bodies'][oid] = checked
    finally:
        spiceypy.kclear()
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--http-receipt', type=Path, required=True)
    parser.add_argument('--kernel', type=Path, action='append', required=True)
    parser.add_argument('--horizons-dir', type=Path, required=True)
    parser.add_argument('--index', type=Path)
    parser.add_argument('--core-fixture', type=Path, default=Path('tests/fixtures/horizons_centers.json'))
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    result = verify(json.loads(args.http_receipt.read_text()), args.kernel, args.horizons_dir, args.core_fixture,
                    args.index)
    args.report.write_text(json.dumps(result, indent=2) + '\n')
    failures = [oid for oid, body in result['bodies'].items()
                if not (body['cspice_pass'] and body.get('horizons_pass', True))]
    print(f"Checked {len(result['bodies'])} centers. Failed {len(failures)}: {', '.join(failures)}")
    if failures:
        raise SystemExit(1)
