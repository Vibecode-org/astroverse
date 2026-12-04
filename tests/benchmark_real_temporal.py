"""Matched five-center and complete solar HTTP workloads in test images."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import math
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode

from tests.benchmark_api_load import fetch, payload, rss
from tests.benchmark_temporal_streaming import distribution


def app_factory():
    from fastapi import FastAPI
    import backend.position_api as api
    from data.ephemeris import Ephemeris
    app = FastAPI()
    counts = Counter()
    # The benchmark sends one discovery at a time, then only sector requests.
    phase = ['startup']

    class MeasuredCache(api.ByteLRU):
        def get(self, key):
            cached = super().get(key)
            ids = key[-1]
            kind = 'anchor' if phase[0] == 'nearby' and len(ids) == 1 else phase[0]
            counts[kind + ('_miss' if cached is None else '_hit')] += 1
            return cached

    class MeasuredEngine(Ephemeris):
        def evaluate(self, **kwargs):
            ids = kwargs['ids']
            kind = 'anchor' if phase[0] == 'nearby' and len(ids) == 1 else phase[0]
            counts[kind + '_centers'] += len(ids)
            return super().evaluate(**kwargs)

    api.ByteLRU = MeasuredCache
    api.install_position_api(app, lambda *_: False, engine_factory=MeasuredEngine)

    @app.middleware('http')
    async def observe(request, call_next):
        phase[0] = 'nearby' if request.url.path.endswith('/nearby') else 'sector'
        return await call_next(request)

    @app.get('/measure')
    def measure():
        return dict(counts=counts, admission=app.state.position_work.inspect())
    return app


@contextmanager
def server():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = f'http://127.0.0.1:{port}'
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'tests.benchmark_real_temporal:app_factory',
                                 '--factory', '--port', str(port), '--no-access-log'], stdout=log, stderr=log)
        try:
            for _ in range(1000):
                if proc.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read().decode())
                try:
                    payload(fetch(base, '/measure'))
                    break
                except OSError:
                    time.sleep(.05)
            yield base, proc.pid
        finally:
            proc.terminate()
            proc.wait(15)


def run(scope='five'):
    selection, positions, assembly = [], [], []
    candidates = Counter()
    false_positives = total = transferred = max_response = 0
    core = {'solar:' + oid for oid in ('sun', 'earth', 'moon', 'mercury', 'venus')}
    with server() as (base, pid), ThreadPoolExecutor(max_workers=4) as pool:
        initial = rss(pid)['VmRSS']
        started = time.monotonic()
        for i in range(120):
            # 60 unique times; second half revisits the same epochs in reverse.
            j = i if i < 60 else 119-i
            jd = 2451545 + j*23.5
            mode = j % 4
            anchor = ('earth', 'mars', 'jupiter', 'saturn', 'uranus', 'neptune')[j % 6] if scope == 'full' else 'earth'
            q = dict(anchor=anchor, dx=0, dy=0, dz=0, radius=1, jd_tdb=jd)
            if mode:
                q.update(ox=1e12 if mode == 1 else 0, oy=0, oz=0,
                         radius=1 if mode == 1 else (2e6 if mode == 2 else 2e8))
            if scope == 'full' and mode == 3:
                q.update(radius=5e9)
            t = time.perf_counter()
            manifest_reply = fetch(base, '/api/positions/v1/nearby?'+urlencode(q))
            manifest = payload(manifest_reply)
            selection.append(manifest_reply['ms'])
            pin = urlencode(dict(jd_tdb=jd, revision=manifest['revision'],
                                 temporal_revision=manifest['temporal_revision']))
            assert len(manifest['sectors']) <= 16
            paths = ['/api/positions/v1/sectors/'+s['id']+'?'+pin for s in manifest['sectors']
                     if scope == 'full' or s['id'] in core]
            frames = list(pool.map(lambda path: fetch(base,path), paths))
            sizes = [len(response['body']) for response in [manifest_reply, *frames]]
            transferred += sum(sizes)
            max_response = max(max_response, *sizes)
            rows = []
            for response in frames:
                frame = payload(response)
                assert frame['jd_tdb'] == jd and frame['temporal_revision'] == manifest['temporal_revision']
                rows.extend(frame['objects'])
                positions.append(response['ms'])
            assembly.append((time.perf_counter()-t)*1000)
            candidates[len(rows)] += 1
            origin = ([q['ox'],0,0] if mode else next(r['position'] for r in rows if r['id']==anchor))
            false_positives += sum(math.dist(origin,r['position']) > q['radius'] for r in rows)
            total += len(rows)
            if i == 59:
                midpoint = rss(pid)['VmRSS']
        final = rss(pid)
        return dict(duration_s=time.monotonic()-started,
                    selection_http_ms=distribution(selection), positions_http_ms=distribution(positions),
                    driver_assembly_ms=distribution(assembly), first_ms=assembly[0],
                    candidates_histogram=candidates, returned_centers=total, outside_sphere=false_positives,
                    response_bytes=transferred, max_response_bytes=max_response,
                    http_requests=len(selection)+len(positions),
                    rss_kib=dict(initial=initial, peak=final['VmHWM'], middle=midpoint, post=final['VmRSS']),
                    **payload(fetch(base,'/measure')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', required=True, type=Path)
    parser.add_argument('--scope', choices=('five', 'full'), default='five')
    args = parser.parse_args()
    args.report.write_text(json.dumps([run(args.scope) for _ in range(3)], indent=2)+'\n')
