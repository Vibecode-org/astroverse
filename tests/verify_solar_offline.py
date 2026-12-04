"""Verify clean offline HTTP startup and rejection of damaged copies."""
import hashlib
import json
import sqlite3
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from data import real_temporal

with urlopen('http://127.0.0.1:8000/api/positions/v1/contract') as stream:
    contract = json.load(stream)
with urlopen('http://127.0.0.1:8000/api/health') as stream:
    health = json.load(stream)
assert contract['supported_ids_total'] == 463 and health['objects'] == 3471
index = real_temporal.DEFAULT_PATH

def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

before = digest(index)
failures = {}
with TemporaryDirectory() as temp:
    root = Path(temp)
    for label, sql in {
        'sealed_bucket': "UPDATE real_buckets SET proof=zeroblob(length(proof)) WHERE bucket=0",
        'absent_bucket': 'DELETE FROM real_buckets WHERE bucket=1',
        'source_body': "UPDATE source_bodies SET search='' WHERE id='sun'",
    }.items():
        candidate = root / (label + '.sqlite')
        copyfile(index, candidate)
        with sqlite3.connect(candidate) as writable:
            writable.execute(sql)
        try:
            real_temporal.ensure_real_file(candidate)
        except ValueError as exc:
            failures[label] = str(exc)
        else:
            raise AssertionError(label)
    assets = root / 'data/ephemeris'
    assets.mkdir(parents=True)
    for asset in (real_temporal.ASSET_ROOT / 'data/ephemeris').glob('solar-*.bsp'):
        if asset.name == 'solar-jup348.bsp':
            (assets / asset.name).write_bytes(b'invalid BSP bytes')
        else:
            (assets / asset.name).symlink_to(asset)
    original = real_temporal.ASSET_ROOT
    real_temporal.ASSET_ROOT = root
    try:
        real_temporal.ensure_real_file(index)
    except ValueError as exc:
        assert 'solar-jup348.bsp checksum mismatch' in str(exc)
        failures['source_kernel'] = str(exc)
    else:
        raise AssertionError('source_kernel')
    finally:
        real_temporal.ASSET_ROOT = original
assert digest(index) == before and real_temporal.ensure_real_file(index).metadata['temporal_revision'] == contract['temporal_revision']
print(json.dumps({'health':health, 'supported':contract['supported_ids_total'], 'revision':contract['revision'], 'temporal_revision':contract['temporal_revision'], 'index_sha256':before, 'rejected':failures, 'original_unchanged':True}, indent=2))
