"""Cross-service smoke test against the ordinary nginx gateway and bundled release."""

import argparse
import gzip
import json
import struct
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener


def check(base):
    opener = build_opener(ProxyHandler({}))

    def get(path, status=200, **headers):
        try:
            response = opener.open(Request(base + path, headers=headers), timeout=15)
        except HTTPError as exc:
            response = exc
        with response:
            assert response.status == status, (path, response.status)
            return response.headers, response.read()

    def document(path):
        return json.loads(get(path)[1])

    assert document('/api/physics/health')['status'] == 'ok'
    health = document('/api/health')
    assert health['status'] == 'ok' and health['objects'] > 0
    assert any(row['id'] == 'earth' for row in document('/api/search?' + urlencode({'q': 'Земля'})))
    assert document('/api/objects/earth')['id'] == 'earth'
    get('/api/spatial/v1/sectors/solar:system?at=now', 422)
    sources = document('/api/sources/v1/objects?id=earth&id=moon')
    assert [row['id'] for row in sources['objects']] == ['earth', 'moon']
    assert sources['version'] == 'sources/1'
    for path in ('/api/positions/v1/contract', '/api/visuals/v1/solar-system', '/api/stellar-sky'):
        headers, body = get(path)
        assert body
        for tag in ('*', '"other", W/' + headers['ETag'].removeprefix('W/')):
            assert not get(path, 304, **{'If-None-Match': tag})[1]
    for path in ('/api/objects', '/api/objects?format=v2'):
        headers, body = get(path, **{'Accept-Encoding': 'gzip'})
        assert headers['Content-Encoding'] == 'gzip'
        decoded = gzip.decompress(body)
        assert decoded == get(path, **{'Accept-Encoding': 'identity'})[1]
        if '?' in path:
            assert struct.unpack_from('<4sII', decoded) == (b'ASTV', 2, health['objects'])
        else:
            assert len(json.loads(decoded)) == health['objects']
    print(f"Gateway OK, {health['objects']} cards, registry {sources['revision']}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='http://127.0.0.1:5173')
    check(parser.parse_args().base.rstrip('/'))
