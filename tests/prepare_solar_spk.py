"""Crop official JPL SPK records without fitting or extrapolating trajectories.

The audit input pins the source file extent and summary records. Runtime uses
the SHA-256 of the completed crop. All coefficient records are copied unmodified
apart from endianness conversion when necessary.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import struct
from urllib.request import Request, urlopen


J2000 = 2451545.0
SECONDS_PER_DAY = 86400
RECORD = 1024
CORE = {
    'mar099s.bsp': (4, 401, 402, 499),
    'jup365.bsp': (5, 599),
    'sat441.bsp': (6, 699),
    'ura184_part-3.bsp': (7, 799),
    'nep098_part-1.bsp': (8, 899),
}
# JUP347's public SSB link differs from the SSB used by the matching
# Horizons trajectory. The JUP365 SSB link matches all 356 checked samples.
ANCHORS = {'jup347.bsp': 'jup365.bsp'}


class Source:
    def __init__(self, name, metadata, cache):
        self.name = name
        self.metadata = metadata
        self.local = cache / name
        self.cache = cache
        self.ranges = {}

    def read(self, offset, size):
        if offset < 0 or size < 1 or offset + size > self.metadata['asset_bytes']:
            raise ValueError(f'invalid read ends outside {self.name}')
        if self.local.is_file():
            with self.local.open('rb') as stream:
                stream.seek(offset)
                data = stream.read(size)
        else:
            path = self.cache / f'{self.name}.{offset}.{size}.spkrange'
            if path.is_file():
                data = path.read_bytes()
            else:
                data = self.download(offset, size)
                path.write_bytes(data)
        if len(data) != size:
            raise ValueError(f'wrong length at offset {offset} in {self.name}')
        self.ranges[offset, size] = hashlib.sha256(data).hexdigest()
        return data

    def receipt(self):
        return {
            'filename': self.name, 'url': self.metadata['url'], 'asset_bytes': self.metadata['asset_bytes'],
            'published_whole_file_md5': self.metadata.get('published_md5'),
            'ranges': [{'offset': offset, 'size': size, 'sha256': digest}
                       for (offset, size), digest in sorted(self.ranges.items())],
        }

    def download(self, offset, size):
        last = offset + size - 1
        extent = self.metadata['asset_bytes']
        request = Request(self.metadata['url'], headers={'Range': f'bytes={offset}-{last}'})
        with urlopen(request, timeout=65) as response:
            if response.status != 206 or response.headers.get('Content-Range') != f'bytes {offset}-{last}/{extent}':
                raise ValueError(f'inexact HTTP Range response for {self.name} bytes {offset}-{last}')
            data = response.read(size + 1)
        if len(data) != size:
            raise ValueError(f'wrong HTTP payload length for {self.name}')
        return data

    def summaries(self):
        validated = {entry['record']: entry['sha256'] for entry in self.metadata['summary_records']}

        def checked_record(index):
            data = self.read((index - 1) * RECORD, RECORD)
            if hashlib.sha256(data).hexdigest() != validated.get(index):
                raise ValueError(f'summary fingerprint mismatch: {self.name}, record {index}')
            return data

        header = checked_record(1)
        endian = {b'BIG-IEEE': '>', b'LTL-IEEE': '<'}[header[88:96]]
        if header[:8] != b'DAF/SPK ' or struct.unpack_from(endian + '2i', header, 8) != (2, 6):
            raise ValueError(f'unexpected DAF/SPK header in {self.name}')
        current, last, free = struct.unpack_from(endian + '3i', header, 76)
        previous = 0
        visited = set()
        while current:
            if current in visited:
                raise ValueError(f'cyclic DAF summaries in {self.name}')
            visited.add(current)
            record = checked_record(current)
            following, back, count = struct.unpack_from(endian + '3d', record)
            if back != previous or count != int(count) or not 0 <= count <= 25 or following != int(following):
                raise ValueError(f'invalid DAF summary directory in {self.name}')
            for offset in range(24, 24 + 40 * int(count), 40):
                start, stop, target, center, frame, spk_type, first, final = struct.unpack_from(
                    endian + '2d6i', record, offset)
                if not start <= stop or not 0 < first <= final < free:
                    raise ValueError(f'invalid SPK segment in {self.name}')
                yield Segment(start, stop, target, center, frame, spk_type, first, final, endian)
            previous, current = current, int(following)
        if previous != last:
            raise ValueError(f'invalid DAF last record in {self.name}')


@dataclass(frozen=True)
class Segment:
    start: float
    stop: float
    target: int
    center: int
    frame: int
    spk_type: int
    first: int
    final: int
    endian: str

    def crop(self, source, start, stop):
        tail = source.read((self.final - 4) * 8, 32)
        init, width, words, records = struct.unpack(self.endian + '4d', tail)
        if (not math.isfinite(init) or not math.isfinite(width) or width <= 0
                or words != int(words) or records != int(records) or records < 1
                or words < 5 or (int(words) - 2) % (3 if self.spk_type == 2 else 6)
                or int(words * records) + 4 != self.final - self.first + 1):
            raise ValueError(f'invalid Chebyshev record directory: {source.name} target {self.target}')
        words, records = int(words), int(records)
        # Keep an extra neighboring interval at each endpoint to retain the
        # original Chebyshev selection for a floating-point boundary timestamp.
        first = max(0, math.floor((start - init) / width) - 1)
        last = min(records - 1, math.floor((stop - init) / width) + 1)
        cropped_init = init + first * width
        count = last - first + 1
        if count < 1 or not cropped_init <= start <= stop <= cropped_init + count * width:
            raise ValueError(f'request outside Chebyshev records: {source.name} target {self.target}')
        data = source.read((self.first - 1 + first * words) * 8, count * words * 8)
        if self.endian == '>':
            from array import array
            swapped = array('d')
            swapped.frombytes(data)
            swapped.byteswap()
            data = swapped.tobytes()
        return data + struct.pack('<4d', cropped_init, width, words, count)


def header(stream, count, free):
    summary_count = math.ceil(count / 25)
    file_record = bytearray(RECORD)
    file_record[:8] = b'DAF/SPK '
    struct.pack_into('<2i', file_record, 8, 2, 6)
    file_record[16:76] = b'ASTROVERSE - EXACT JPL CHEBYSHEV RECORD SUBSET'.ljust(60)
    struct.pack_into('<3i', file_record, 76, 2, summary_count * 2, free)
    file_record[88:96] = b'LTL-IEEE'
    ftp_test = b'FTPSTR:\r:\n:\r\n:\r\x00:\x81:\x10\xce:ENDFTP'
    file_record[500:500 + len(ftp_test)] = ftp_test
    stream.seek(0)
    stream.write(file_record)


def write_kernel(path, selections):
    summary_count = math.ceil(len(selections) / 25)
    with path.open('w+b') as stream:
        stream.seek(RECORD * (1 + 2 * summary_count))
        summaries, names = [], []
        for source, segment, start, stop in selections:
            first = stream.tell() // 8 + 1
            stream.write(segment.crop(source, start, stop))
            final = stream.tell() // 8
            summaries.append(struct.pack('<2d6i', start, stop, segment.target, segment.center,
                                         segment.frame, segment.spk_type, first, final))
            names.append(f'JPL SOURCE {source.name}'.encode().ljust(40))
        free = stream.tell() // 8 + 1
        stream.write(bytes(-stream.tell() % RECORD))
        header(stream, len(summaries), free)
        for index in range(summary_count):
            block = summaries[index * 25:(index + 1) * 25]
            previous = 2 * index if index else 0
            following = 2 * index + 4 if index + 1 < summary_count else 0
            stream.write((struct.pack('<3d', following, previous, len(block)) + b''.join(block)).ljust(RECORD, b'\0'))
            stream.write(b''.join(names[index * 25:(index + 1) * 25]).ljust(RECORD))


def crop_kernel(name, kernels, targets, interval, cache, output):
    source = Source(name, kernels[name], cache)
    start, stop = [(jd - J2000) * SECONDS_PER_DAY for jd in interval]
    sources = {name: source}
    if anchor := ANCHORS.get(name):
        sources[anchor] = Source(anchor, kernels[anchor], cache)
    summaries = {filename: tuple(item.summaries()) for filename, item in sources.items()}
    selections = []
    for target in targets:
        expected_center = 0 if target < 10 else targets[0]
        filename = ANCHORS.get(name, name) if expected_center == 0 else name
        candidates = [segment for segment in summaries[filename] if segment.target == target
                      and segment.center == expected_center and segment.frame == 1 and segment.spk_type in (2, 3)
                      and segment.start < stop and segment.stop > start]
        cursor = start
        for segment in sorted(candidates, key=lambda item: item.start):
            if segment.start > cursor:
                raise ValueError(f'segment gap in {name} target {target} at {cursor}')
            cursor = max(cursor, segment.stop)
        if cursor < stop:
            raise ValueError(f'incomplete segment coverage in {name} target {target}')
        # Preserve source segment ordering so the library's last-segment
        # precedence still holds for overlapping descriptions.
        selections.extend((sources[filename], segment, max(start, segment.start), min(stop, segment.stop))
                          for segment in candidates)
    path = output / ('solar-' + name)
    temp = path.with_suffix('.bsp.tmp')
    write_kernel(temp, selections)
    with temp.open('rb') as stream:
        checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
    temp.replace(path)
    return name, {'sha256': checksum, 'asset_bytes': path.stat().st_size, 'targets': targets,
                  'sources': [item.receipt() for item in sources.values()]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('audit', type=Path, help='JSON report of official SPK summary audit')
    parser.add_argument('cache', type=Path, help='directory for cached HTTP Range data')
    parser.add_argument('output', type=Path, help='directory for cropped SPKs and report')
    parser.add_argument('--targets', type=Path, help='override default official filename-to-target selections')
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    args.output.mkdir(parents=True, exist_ok=True)
    audit = json.loads(args.audit.read_text())
    interval = audit['requested_jd_tdb_interval']
    targets = json.loads(args.targets.read_text()) if args.targets else CORE
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = [pool.submit(crop_kernel, name, audit['kernels'], tuple(target_ids), interval,
                            args.cache, args.output) for name, target_ids in targets.items()]
        results = dict(job.result() for job in jobs)
    (args.output / 'solar-spk-crops.json').write_text(json.dumps(results, indent=2) + '\n')


if __name__ == '__main__':
    main()
