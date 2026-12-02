"""Fetch a bounded Horizons export into a candidate physical-import bundle."""
import argparse
import base64
from contextlib import closing
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import urlopen

from data.spk_provider import SPKChain, SPKKernel

ENDPOINT = 'https://ssd.jpl.nasa.gov/api/horizons.api'
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
BASE_FILE = Path(__file__).resolve().parents[1] / 'data' / 'ephemeris' / 'de440s.bsp'
REQUESTER = re.compile(rb'(Requested by    : )([^\x00\x04\r\n]+)')


def read_remote(url):
    with urlopen(url, timeout=45) as response:
        location = urlsplit(response.geturl())
        if (location.scheme, location.netloc) != ('https', 'ssd.jpl.nasa.gov'):
            raise ValueError('unexpected Horizons reply origin')
        data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise ValueError('Horizons reply exceeds byte budget')
    return data


def prepare(manifest, oid, start, stop, output, expect_solution=None, *, read=read_remote):
    template = json.loads(manifest.read_text())
    record, = [row for row in template['records'] if row['body']['id'] == oid]
    body, model = record['body'], record['model']
    mpc = body['identifiers']['MPC']
    if (not re.fullmatch('[a-z][a-z0-9_-]{0,127}', oid) or not re.fullmatch('[1-9][0-9]*', mpc)
            or type(body['target']) is not int or not isinstance(start, date)
            or not isinstance(stop, date) or start >= stop):
        raise ValueError('expected a numbered body and ascending TDB civil dates')
    url = ENDPOINT + '?' + urlencode({
        'format': 'json', 'COMMAND': f"'{mpc};'", 'EPHEM_TYPE': 'SPK',
        'START_TIME': f"'{start}'", 'STOP_TIME': f"'{stop}'", 'OBJ_DATA': 'NO',
    }, quote_via=quote)
    reply = json.loads(read(url))
    signature = reply.get('signature', {})
    if (signature.get('source') != 'NASA/JPL Horizons API' or signature.get('version') not in ('1.2', '1.3')
            or reply.get('error') or reply.get('spk_file_id') != str(body['target'])):
        raise ValueError('unexpected Horizons signature, target, or error reply')
    upstream = base64.b64decode(''.join(reply['spk'].split()), validate=True)
    data, matches = REQUESTER.subn(lambda value: value[1] + b' ' * len(value[2]), upstream)
    if matches != 1:
        raise ValueError('unexpected Horizons SPK comments')
    checksum = sha256(data).hexdigest()
    asset = f"{oid}-{checksum[:16]}.bsp"
    with TemporaryDirectory() as directory:
        path = Path(directory) / asset
        path.write_bytes(data)
        with closing(SPKKernel(BASE_FILE)) as base, closing(SPKKernel(path, checksum)) as secondary:
            descriptors = secondary.kernel.segments
            if (not descriptors or any((s.center, s.target, s.frame, s.data_type) !=
                                      (10, body['target'], 1, 21) for s in descriptors)):
                raise ValueError('unexpected Horizons SPK target, center, frame or format')
            solution, = {s.source.decode().strip() for s in descriptors}
            if not re.fullmatch(r'Horizons_SPK:JPL#[1-9][0-9]*', solution):
                raise ValueError('missing orbit solution in Horizons SPK')
            if expect_solution and expect_solution != solution:
                raise ValueError('Horizons orbit solution changed')
            comments = secondary.kernel.comments()
            if (f'{{source: {solution}}}' not in comments or not re.search(r'Coord center\s+: Sun\s+\(\s*10\)', comments)
                    or not re.search(r'Start time\s+: .* TDB', comments)):
                raise ValueError('unexpected Horizons orbit provenance')
            intervals = sorted([s.start_second, s.end_second] for s in descriptors)
            for lower, upper in record['coverage']:
                chain = SPKChain((base, secondary), body['chain'], lower, upper)
                chain.bounds([lower, upper], {})
    candidate_source = dict(template['source'], checked_at=datetime.now(timezone.utc).date().isoformat(),
                            selection=f'Horizons export for numbered small body {mpc}, {start} through {stop} TDB.')
    model.update(model=f"Horizons {solution.split(':')[-1]}, heliocentric SPK type 21 + DE440s Sun",
                 provider_revision=solution, revision=f'horizons-spk21-de440s-{checksum[:16]}',
                 source=f"NASA/JPL Horizons SPK {solution.split(':')[-1]}", source_url=url,
                 asset=asset, sha256=checksum)
    # Visual parameters keep their currently verified source.
    candidate = dict(template, source=candidate_source, records=[record])
    receipt = {'source_url': url, 'signature': signature, 'provider_revision': solution,
               'spk_target': body['target'], 'spk_center': 10, 'spk_frame': 1, 'spk_type': 21,
               'native_intervals_seconds_after_j2000_tdb': intervals,
               'upstream_sha256': sha256(upstream).hexdigest(),
               'installed_sha256': checksum, 'asset': asset}
    output.mkdir()
    (output / asset).write_bytes(data)
    (output / 'provenance.json').write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + '\n')
    (output / 'manifest.json').write_text(json.dumps(candidate, indent=2, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--template', required=True, type=Path)
    parser.add_argument('--body', required=True)
    parser.add_argument('--start', required=True, type=date.fromisoformat)
    parser.add_argument('--stop', required=True, type=date.fromisoformat)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--expect-solution')
    args = parser.parse_args()
    prepare(args.template, args.body, args.start, args.stop, args.output, args.expect_solution)
