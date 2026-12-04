"""Offline, geometric body centers. No apparent/observer or render coordinates."""

from datetime import datetime, timezone
from copy import deepcopy
from collections import OrderedDict
import hashlib
import math
from pathlib import Path
from itertools import islice
from struct import error as StructError

from data.asset_paths import ASSET_ROOT
from data.source_registry import REGISTRY, KERNEL_SHA256, MODEL
from data.physical_hierarchy import attach_hierarchy, REVISION as HIERARCHY_REVISION, VERSION as HIERARCHY_VERSION

KERNEL_PATH = ASSET_ROOT / MODEL['asset']
# Keep existing response order; use body-center segments 199/299, never 1/2.
TARGETS = REGISTRY.targets  # compatibility view, never an independent membership list
# Deliberately narrower than the kernel. UTC is bounded by confirmed leap data.
UTC_START = datetime.fromisoformat(MODEL['utc_interval'][0])
UTC_STOP = datetime.fromisoformat(MODEL['utc_interval'][1])
TDB_START, TDB_STOP = MODEL['tdb_jd_interval']
REVISION = 'positions1-' + REGISTRY.revision + '-' + HIERARCHY_REVISION
# Keep every link of one admitted chain open while bounding reuse across bodies.
MAX_DISK_KERNELS = 16
MAX_VERIFIED_FILES = 64


def contract(registry=REGISTRY):
    if getattr(registry, 'disk_backed', False):
        return deepcopy(registry.metadata['coordinates'])
    result = {
        'version': 'positions/1', 'representation': 'simulation_position',
        'unit': 'km', 'reference_system': 'ICRF', 'origin': 'solar_system_barycenter',
        'axes': 'right-handed equatorial XYZ, native DE440 axes; no Y/Z permutation',
        'position_type': 'geometric_center', 'corrections': 'NONE',
        'source': 'NASA/JPL DE440s', 'source_url': 'https://ssd.jpl.nasa.gov/doc/de440_de441.html',
        'kernel_sha256': KERNEL_SHA256, 'revision': REVISION,
        'source_epoch': None, 'source_epoch_status': 'time-dependent ephemeris, not a catalog epoch',
        'time_scale': 'TDB', 'input_time_scales': ['UTC', 'TDB'],
        'utc_interval': [UTC_START.isoformat(), UTC_STOP.isoformat()],
        'tdb_jd_interval': [TDB_START, TDB_STOP], 'interval_end': 'exclusive',
        'utc_source': 'Skyfield 1.53 built-in leap table; IERS Bulletin C 72, leap table expires 2027-06-28 (exclusive API bound)',
        'utc_source_url': 'https://hpiers.obspm.fr/iers/bul/bulc/Leap_Second.dat',
        'accuracy': None, 'accuracy_status': 'no per-vector physical uncertainty provided by kernel',
        'validation': {'reference': 'JPL Horizons geometric ICRF barycentric vectors',
                       'samples_per_body': 20, 'tolerance_km': 1.0,
                       'meaning': 'numerical regression tolerance, not absolute astronomical uncertainty'},
        'supported_ids': list(islice(registry.targets, 128)),
        'supported_ids_total': len(registry.targets),
        'capabilities_url': '/api/sources/v1/objects',
        'hierarchy_version': HIERARCHY_VERSION,
        'membership': 'solar:verified aggregate; requested-time evaluation of selected body centers',
    }

    first_id = next(iter(registry.targets), None)
    model = registry.model(registry.object(first_id)['model_id']) if first_id else MODEL
    result.update({key: value for key, value in model.items() if key in result})
    result['kernel_sha256'] = model['sha256']
    if model['solver'] != 'skyfield-bsp':
        result['validation'] = None
    if any(row.get('chain') and row['model_id'] != model['id']
           for row in (registry.object(oid) for oid in registry.targets)):
        result.update(source='NASA/JPL DE440s and planetary satellite SPKs',
                      source_url='https://ssd.jpl.nasa.gov/sats/ephem/',
                      kernel_sha256_scope='de440s_base',
                      validation={'reference': 'JPL Horizons and CSPICE on checksum-pinned chains',
                                  'meaning': 'Numerical regression, independent of absolute uncertainty'},
                      membership='solar:verified includes the five original centers; nearby discovers additional sectors')
    result['revision'] = 'positions1-' + registry.revision + '-' + HIERARCHY_REVISION
    return result


def parse_utc(value, start=UTC_START, stop=UTC_STOP):
    # Require a complete timestamp with an offset. No dates, local time, now alias
    # or leap-second syntax: Python datetime cannot represent second 60.
    if 'T' not in value:
        raise ValueError('at requires an ISO 8601 UTC timestamp with timezone')
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise ValueError('timezone required')
        result = result.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError('invalid timestamp or unsupported leap-second syntax') from exc
    if not start <= result < stop:
        raise ValueError(f'UTC date outside confirmed interval [{start.isoformat()}, {stop.isoformat()})')
    return result


def selection_jd(time):
    """Round split TDB down so binary64 half-open edges keep their exact side."""
    jd = float(time.tdb)
    if math.fsum((float(time.whole) - jd, float(time.tdb_fraction))) < 0:
        return math.nextafter(jd, -math.inf)
    return jd


class Ephemeris:
    """Memory-mapped immutable kernel, verified once. No network at runtime."""

    def __init__(self, path=KERNEL_PATH, registry=REGISTRY, provider=None):
        self.registry = registry
        self.revision = 'positions1-' + registry.revision + '-' + HIERARCHY_REVISION
        self.disk_backed = getattr(registry, 'disk_backed', False)
        self.model = (MODEL if self.disk_backed or not registry.targets
                      else registry.model(registry.object(next(iter(registry.targets)))['model_id']))
        self.coordinates = contract(registry)
        self.extra_kernels, self.extra_chains = {}, {}
        self.model_ids = {}
        self.extra_sources = {}
        self.disk_kernels = OrderedDict()
        self.verified_disk_files = OrderedDict()
        self.base_path = None
        for oid in () if self.disk_backed else registry.targets:
            row = registry.object(oid)
            model = registry.model(row['model_id'])
            self.model_ids[oid] = row['model_id']
            if any(model[key] != self.model[key] for key in
                   ('reference_system', 'origin', 'unit', 'time_scale', 'utc_interval', 'tdb_jd_interval')):
                raise ValueError('incompatible models in one physical sector')
            if model['solver'] == 'jpl-spk-chain' and provider is None:
                self.extra_sources[oid] = (row, model)
            elif any(model[key] != self.model[key] for key in ('solver', 'sha256')):
                raise ValueError('incompatible models in one physical sector')
        if provider is not None:
            self.kernel, self.timescale = provider.kernel, provider.timescale
            return
        if any(self.model[key] != MODEL[key] for key in ('solver', 'sha256', 'reference_system', 'origin', 'unit', 'time_scale')):
            raise ValueError('provider asset mismatch')
        self.base_path = Path(path)
        self.kernel, self.base_file_identity = self._open_base()
        from skyfield.api import Loader
        self.timescale = Loader(str(self.base_path.parent)).timescale(builtin=True)

    def _open_base(self):
        from data.spk_provider import _file_identity
        from skyfield.api import load_file

        with self.base_path.open('rb') as stream:
            verified = _file_identity(stream)
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            if digest != KERNEL_SHA256 or _file_identity(stream) != verified:
                raise ValueError('DE440s checksum mismatch')
            try:
                kernel = load_file(str(self.base_path))
            except (OSError, ValueError, StructError) as exc:
                raise ValueError('DE440s file unavailable after verification') from exc
            if _file_identity(kernel.spk.daf.file) != verified:
                kernel.close()
                raise ValueError('DE440s file changed after verification')
        return kernel, verified

    def _base_position(self, target, t):
        if self.base_path is None:
            return self.kernel[target].at(t).position.km.tolist()
        from data.spk_provider import _file_identity

        if _file_identity(self.kernel.spk.daf.file) != self.base_file_identity:
            try:
                kernel, verified = self._open_base()
            except ValueError as exc:
                raise OSError('Pinned DE440s unavailable') from exc
            self.kernel.close()
            self.kernel, self.base_file_identity = kernel, verified
        position = self.kernel[target].at(t).position.km.tolist()
        if _file_identity(self.kernel.spk.daf.file) != self.base_file_identity:
            raise OSError('Pinned DE440s file changed during computation')
        return position

    def _load_chain(self, oid):
        from data.spk_provider import SPKKernel
        row, model = self.extra_sources[oid]
        asset = ASSET_ROOT / model['asset']
        try:
            key = (asset, model['sha256'])
            kernel = self.extra_kernels.get(key)
            if kernel is None or not kernel.file_is_unchanged():
                previous = kernel
                kernel = self.extra_kernels[key] = SPKKernel(*key)
                if previous is not None:
                    self.extra_chains = {oid: chain for oid, chain in self.extra_chains.items()
                                         if chain[0] is not previous}
                    previous.close()
            chain = kernel.chain(row['chain'], TDB_START, TDB_STOP)
            if chain[-1][1] != row['target']:
                raise ValueError('SPK chain targets a different center')
        except (ValueError, KeyError) as exc:
            raise OSError(f'pinned SPK unavailable for {oid}') from exc
        extra = self.extra_chains[oid] = (kernel, chain)
        return extra

    def close(self):
        for kernel in self.disk_kernels.values():
            kernel.close()
        self.disk_kernels.clear()
        self.verified_disk_files.clear()
        for kernel in self.extra_kernels.values():
            kernel.close()
        self.extra_kernels.clear()
        self.kernel.close()

    def _disk_kernel(self, registry, model):
        from data.spk_provider import SPKKernel

        key = (registry.asset_path(model), model['sha256'])
        kernel = self.disk_kernels.get(key)
        if kernel is not None and not kernel.file_is_unchanged():
            self.disk_kernels.pop(key).close()
            self.verified_disk_files.pop(key, None)
            kernel = None
        if kernel is None:
            # Publications use immutable paths. Keep a small receipt for an
            # opened file so LRU eviction need not hash an unchanged large BSP.
            verified = self.verified_disk_files.pop(key, None)
            kernel = self.disk_kernels[key] = SPKKernel(*key, verified_file=verified)
            self.verified_disk_files[key] = kernel.file_identity
            if len(self.verified_disk_files) > MAX_VERIFIED_FILES:
                self.verified_disk_files.popitem(last=False)
            if len(self.disk_kernels) > MAX_DISK_KERNELS:
                self.disk_kernels.popitem(last=False)[1].close()
        self.disk_kernels.move_to_end(key)
        return kernel

    def _disk_position(self, registry, oid, t, link_cache):
        row = registry.object(oid)
        target = row['target'] if row is not None else None
        model_id = row['model_id'] if row is not None else None
        if model_id is None:
            return target, None, None, 'no_verified_ephemeris'
        interval = registry.coverage_at(oid, selection_jd(t))
        if interval is None:
            return target, model_id, None, 'outside_ephemeris_coverage'
        model = registry.model(model_id)
        if model['solver'] == 'skyfield-bsp' and model['sha256'] == KERNEL_SHA256:
            return target, model_id, self._base_position(target, t), None
        if model['solver'] != 'jpl-spk-chain':
            raise OSError(f'Unsupported verified solver for {oid}')
        from data.spk_provider import SPKChain

        try:
            pairs = row['chain']
            assets = model.get('chain_assets', [None] * len(pairs))
            kernels = tuple(self._disk_kernel(registry, registry.model(ref) if ref else model)
                            for ref in assets)
            if pairs[-1][1] != target:
                raise ValueError('SPK chain targets a different center')
            vector = SPKChain(kernels, pairs, *interval).position_km(t, link_cache)
        except (ValueError, KeyError) as exc:
            raise OSError(f'Pinned SPK unavailable for {oid}') from exc
        return target, model_id, vector, None

    def evaluate(self, *, at=None, jd_tdb=None, ids=None, registry=None, check=None):
        if (at is None) == (jd_tdb is None):
            raise ValueError('provide exactly one of at (UTC) or jd_tdb (TDB)')
        if at is not None:
            utc = parse_utc(at, *(datetime.fromisoformat(value) for value in self.model['utc_interval']))
            t = self.timescale.from_datetime(utc)
            evaluated_at = utc.isoformat()
        else:
            if not math.isfinite(jd_tdb) or not self.model['tdb_jd_interval'][0] <= jd_tdb < self.model['tdb_jd_interval'][1]:
                raise ValueError('TDB Julian date outside supported interval')
            t = self.timescale.tdb_jd(jd_tdb)
            evaluated_at = None
        rows, link_cache = [], {}
        selected_registry = registry if registry is not None else self.registry
        if self.disk_backed and ids is None:
            raise ValueError('disk ephemeris requires a bounded body selection')
        for oid in selected_registry.targets if ids is None else ids:
            if check is not None:
                check()
            if self.disk_backed:
                target, model_id, vector, reason = self._disk_position(selected_registry, oid, t, link_cache)
                rows.append({'id': oid, 'target': target, 'status': 'computed' if vector is not None else 'unknown',
                             'position': vector, 'reason': reason, 'model_id': model_id})
                continue
            target = self.registry.targets.get(oid)
            if oid in self.extra_sources:
                cached = self.extra_chains.get(oid)
                kernel, chain = cached if cached is not None and cached[0].file_is_unchanged() else self._load_chain(oid)
                vector = kernel.position_km(chain, t, link_cache)
            else:
                vector = self._base_position(target, t) if target is not None else None
            rows.append({'id': oid, 'target': target, 'status': 'computed' if target is not None else 'unknown',
                         'position': vector, 'reason': None if target is not None else 'no_verified_ephemeris'})
            if self.extra_sources and target is not None:
                rows[-1]['model_id'] = self.model_ids[oid]
        return attach_hierarchy({'version': 'positions/1', 'revision': self.revision, 'registry_revision': self.registry.revision, 'coordinates': deepcopy(self.coordinates),
                'evaluated_at': evaluated_at, 'input_time_scale': 'UTC' if at is not None else 'TDB',
                'jd_tdb': float(t.tdb), 'sector': 'solar:verified', 'objects': rows})
