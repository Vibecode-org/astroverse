"""Cache official Horizons geometric vectors for the frozen solar inventory."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


ENDPOINT = 'https://ssd.jpl.nasa.gov/api/horizons.api'
JD_TDB = '2451544.5 2458849.5 2461350.5 2462502.4999'
CORE_TARGETS = {10, 199, 299, 301, 399}


def vector_url(target):
    params = dict(COMMAND=target, OBJ_DATA='NO', MAKE_EPHEM='YES', EPHEM_TYPE='VECTORS',
                  CENTER='500@0', REF_PLANE='FRAME', REF_SYSTEM='ICRF', VEC_CORR='NONE',
                  OUT_UNITS='KM-S', VEC_TABLE=2, CSV_FORMAT='YES', TLIST_TYPE='JD', TLIST=JD_TDB)
    return ENDPOINT + '?format=text&' + urlencode({key: f"'{value}'" for key, value in params.items()})


def download(inventory, cache):
    cache.mkdir(parents=True, exist_ok=True)
    ids = {body['horizons_id'] or body['geometric_center_target_id']
           for body in json.loads(inventory.read_text())['bodies']}
    # JPL requests serial API usage. A retry can reuse all valid cached vectors.
    for target in sorted(ids - CORE_TARGETS - {None}):
        path = cache / f'ssb-acceptance-{target}.txt'
        if path.is_file():
            continue
        url = vector_url(target)
        with urlopen(url, timeout=30) as response:
            raw = response.read()
        path.with_suffix('.url').write_text(url + '\n')
        if b'$$SOE' in raw:
            path.write_bytes(raw)
            print(target, len(raw), flush=True)
        else:
            path.with_suffix('.error').write_bytes(raw)
            print(target, 'no matching all-interval vectors', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, default=Path('docs/reports/solar_system_acceptance.json'))
    parser.add_argument('--cache', type=Path, required=True)
    args = parser.parse_args()
    download(args.inventory, args.cache)
