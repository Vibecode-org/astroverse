"""Measure one saved SBDB sample per fresh process, with temporary SQLite."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import platform
import random
import resource
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import ijson

from data.kepler import position_km
from data.orbit_catalog import build_catalog


BATCH = 128
QUERIES = 100
JD_TDB = 2461230.5
SEED = 104


def peak_mib():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(rss / (1024**2 if sys.platform == 'darwin' else 1024), 2)


def measure_queries(db, count):
    # Sample ranks, never materialize the full list of identifiers.
    rng = random.Random(SEED)
    ranks = set(rng.sample(range(count), BATCH * QUERIES))
    cursor = db.execute("SELECT spkid FROM orbits WHERE status='modeled' ORDER BY spkid")
    ids = [row[0] for rank, row in enumerate(cursor) if rank in ranks]
    rng.shuffle(ids)
    sql = ("SELECT epoch,a,e,i,om,w,ma,n FROM orbits WHERE status='modeled' AND spkid IN ("
           + ','.join('?' for _ in range(BATCH)) + ')')
    plan = db.execute('EXPLAIN QUERY PLAN ' + sql, ids[:BATCH]).fetchone()[-1]
    if 'INTEGER PRIMARY KEY' not in plan:
        raise RuntimeError(plan)
    ms = []
    for offset in range(0, BATCH * QUERIES, BATCH):
        batch = ids[offset:offset + BATCH]
        start = perf_counter()
        results = [position_km(jd_tdb=JD_TDB, epoch=epoch, a=a, e=e, i=i, om=om, w=w, ma=ma, n=n)
                   for epoch, a, e, i, om, w, ma, n in db.execute(sql, batch)]
        ms.append((perf_counter() - start) * 1000)
        if len(results) != BATCH:
            raise RuntimeError("Missing orbits")
    ms.sort()
    return {'queries': QUERIES, 'ids_per_query': BATCH, 'seed': SEED, 'jd_tdb': JD_TDB,
            'plan': plan, 'p50_ms': round(ms[math.ceil(QUERIES * .5) - 1], 3),
            'p95_ms': round(ms[math.ceil(QUERIES * .95) - 1], 3), 'max_ms': round(max(ms), 3)}


def measure(source):
    with TemporaryDirectory() as folder:
        path = Path(folder) / 'orbits.sqlite'
        start = perf_counter()
        metadata = build_catalog(source, path)
        elapsed = perf_counter() - start
        peak = peak_mib()
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            queries = measure_queries(db, metadata['modeled'])
        return {
            'checked_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'system': [platform.system(), platform.machine(), platform.python_version(),
                       sqlite3.sqlite_version, ijson.__version__, ijson.backend],
            'sbdb': metadata, 'sqlite_bytes': path.stat().st_size,
            'build_seconds': round(elapsed, 3), 'build_peak_rss_mib': peak,
            'warm_lookup_and_propagate': queries, 'process_peak_rss_mib': peak_mib(),
        }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='saved SBDB response with at least 12800 modeled orbits')
    print(json.dumps(measure(parser.parse_args().source), indent=2))
