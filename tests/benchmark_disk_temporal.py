"""Measure the shared on-disk candidate path with explicitly synthetic trajectories."""

import argparse
import hashlib
import json
import math
import platform
from pathlib import Path
import resource
import re
import shutil
import sqlite3
import subprocess
import sys
import time

from data.spatial_temporal import MAX_RAW_HITS, candidate_rows
from data.temporal_index import EPOCH_JD, MAX_SECTORS, TemporalIndex, build_synthetic


BUDGETS = {'candidate_rows': 17, 'raw_hits_with_overflow_witness': 65, 'candidate_logical_bytes': 2048,
           'selection_p95_ms': 100, 'selection_p99_ms': 250,
           'rss_mib': 512, 'late_query_growth_mib': 32}
CASES = {'sparse': ([2e6, 0, 0], 1e5, {17}), 'dense': ([0, 0, 0], 1e5, set(range(16))),
         'empty': ([0, 1e9, 0], 1e5, set()), 'overflow': ([0, 0, 0], 1e12, None)}


def peak_mib():
    scale = 1024**2 if sys.platform == 'darwin' else 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / scale


def distribution(values):
    ordered = sorted(values)
    return {k: round(ordered[math.ceil(len(ordered)*p)-1], 6)
            for k, p in (('p50', .5), ('p95', .95), ('p99', .99), ('max', 1))}


def oracle(n, jd):
    sector, offset = divmod(n, 128)
    if offset == 127:
        return None
    d = jd - EPOCH_JD
    x0 = 1_000_000 * max(0, sector-15) + 1000*offset - 63500
    return [x0 + (100 if sector % 2 == 0 else -100)*d,
            (sector % 3 - 1)*10*d, 1000*(offset % 8) - 3500]


def sqlite_page_reads(path, statement, page_size):
    if not shutil.which('sqlite3'):
        return None
    # New SQLite connection per measurement. The OS may still cache the file.
    stats = subprocess.check_output(['sqlite3', '-batch', '-readonly', str(path),
                                     '-cmd', 'PRAGMA cache_size=-2048;', '-cmd', '.stats on',
                                     statement], text=True)
    pages = int(re.findall(r'^Page cache misses:\s*(\d+)', stats, flags=re.M)[-1])
    return pages * page_size


def query(path, cycles):
    cases = {}
    index = TemporalIndex(path, expected_profile='synthetic-affine')
    query_start_rss = peak_mib()
    with index.snapshot() as snapshot:
        page_size = snapshot.db.execute('PRAGMA page_size').fetchone()[0]
        for kind, (center, radius, sectors) in CASES.items():
            times, frame_times = [], []
            evaluated, output_bytes = 0, 0
            candidate_count, candidate_bytes, raw_hits, vm_steps = 0, 0, 0, 0
            page_reads = []
            for i in range(cycles):
                # Visit the same dates in both directions, crossing a bucket edge.
                start = snapshot.metadata['interval'][0]
                boundary = start + math.floor((EPOCH_JD-start)/365)*365
                jd = boundary + (-.25, 0, .25, 0)[i % 4]
                begun = time.perf_counter()
                try:
                    selected = snapshot.candidates(center, radius, jd)
                except OverflowError:
                    assert sectors is None
                    selected = None
                times.append((time.perf_counter()-begun)*1000)
                if selected is not None:
                    assert {int(row['id'].split(':')[1]) for row in selected} == sectors
                    for sector in selected:
                        members = snapshot.members(sector['id'])
                        positions = snapshot.positions(members, jd)
                        evaluated += sum(row['position'] is not None for row in positions)
                        output_bytes += sum(len(json.dumps(row, separators=(',', ':')).encode()) for row in positions)
                        for member, result in zip(members, positions):
                            assert result['position'] == oracle(member['n'], jd)
                    frame_times.append((time.perf_counter()-begun)*1000)
                if i < 4:
                    steps = 0
                    statements = []

                    def count_steps():
                        nonlocal steps
                        steps += 1
                        return 0

                    snapshot.db.set_progress_handler(count_steps, 1)
                    snapshot.db.set_trace_callback(statements.append)
                    bucket = math.floor((jd-start)/365)
                    rows = candidate_rows(snapshot.db, center, radius, bucket, MAX_SECTORS+1, jd=jd)
                    snapshot.db.set_trace_callback(None)
                    snapshot.db.set_progress_handler(None, 0)
                    candidate_count = max(candidate_count, len(rows))
                    size = sum(len((row[0] or '').encode()) + 8 * sum(value is not None for value in row[1:])
                               for row in rows)
                    candidate_bytes = max(candidate_bytes, size)
                    raw_hits = max(raw_hits, *(row[-1] for row in rows), 0)
                    vm_steps = max(vm_steps, steps)
                    selector = next(statement for statement in statements if 'CROSS JOIN envelopes' in statement)
                    page_reads.append(sqlite_page_reads(path, selector, page_size))
            if sectors is None:
                assert candidate_count == MAX_SECTORS+1 or raw_hits == MAX_RAW_HITS+1
            stats = {'selection_ms': distribution(times),
                     'evaluations_per_request': evaluated / cycles, 'candidate_rows_max': candidate_count,
                     'raw_candidates_max_or_overflow_witness': raw_hits,
                     'candidate_logical_bytes_max': candidate_bytes, 'sqlite_vm_steps_max': vm_steps,
                     'sqlite_cold_connection_page_bytes_max': max(filter(None, page_reads), default=None),
                     'position_logical_bytes_per_request': output_bytes / cycles}
            if frame_times:
                stats['selection_and_frame_validation_ms'] = distribution(frame_times)
            assert candidate_count <= BUDGETS['candidate_rows'] and candidate_bytes <= BUDGETS['candidate_logical_bytes']
            assert raw_hits <= BUDGETS['raw_hits_with_overflow_witness']
            assert stats['selection_ms']['p95'] <= BUDGETS['selection_p95_ms']
            assert stats['selection_ms']['p99'] <= BUDGETS['selection_p99_ms']
            assert evaluated == (127*len(sectors)*cycles if sectors is not None else 0)
            cases[kind] = stats
        sector_count = snapshot.db.execute('SELECT count(*) FROM sectors').fetchone()[0]
        envelopes = snapshot.db.execute('SELECT count(*) FROM envelopes').fetchone()[0]
    rss = peak_mib()
    assert rss <= BUDGETS['rss_mib'] and rss-query_start_rss <= BUDGETS['late_query_growth_mib']
    return {'count': index.metadata['count'], 'sector_count': sector_count, 'envelopes': envelopes,
            'revision': index.metadata['temporal_revision'], 'file_bytes': path.stat().st_size,
            'cases': cases, 'cycles_per_case': cycles, 'start_peak_rss_mib': query_start_rss,
            'peak_rss_mib': rss}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['build', 'query'])
    parser.add_argument('db', type=Path)
    parser.add_argument('--count', type=int)
    parser.add_argument('--cycles', type=int, default=200)
    args = parser.parse_args()
    if args.operation == 'build':
        if args.count is None:
            parser.error('build requires --count')
        result = {}
        build_synthetic(args.db, args.count, metrics=result)
        result.update(count=args.count, file_bytes=args.db.stat().st_size, peak_rss_mib=peak_mib())
    else:
        result = query(args.db, args.cycles)
    files = ('data/spatial_temporal.py', 'data/temporal_index.py', 'tests/benchmark_disk_temporal.py')
    hardware = platform.processor()
    if sys.platform == 'darwin':
        profiler = subprocess.check_output(['system_profiler', 'SPHardwareDataType'], text=True)
        hardware = [line.strip() for line in profiler.splitlines() if any(
            field in line for field in ('Chip:', 'Memory:', 'Total Number of Cores:'))]
    result.update(synthetic=True, budgets=BUDGETS, python=platform.python_version(), sqlite=sqlite3.sqlite_version,
                  platform=platform.platform(), machine=platform.machine(),
                  hardware=hardware,
                  code_base=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
                  file_sha256={name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in files},
                  byte_scope='SQLite result fields, excluding SQLite page I/O and Python wrapper overhead')
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
