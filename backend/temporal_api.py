"""Bounded requested-time selection using the shared position admission pool."""
import hashlib
import json
import math
import sqlite3
import time as clock

from fastapi import HTTPException, Query, Request
from fastapi.responses import Response
from data.physical_hierarchy import attach_hierarchy
from data.temporal_index import DISK_PROFILE, MAX_BYTES, MAX_MEMBERS, MAX_SECTORS, normalize_time

SKY_BODY_IDS = ('mercury', 'venus', 'earth', 'moon', 'mars', 'jupiter', 'saturn', 'uranus', 'neptune')


def install_temporal_api(router, etag_matches, work, get_index, compute):
    def reply(request, result):
        coordinates = result['coordinates']
        if coordinates.get('kernel_sha256_scope') == 'de440s_base':
            # Position responses retain the original capability preview. The
            # contract and paged registry expose the expanded membership.
            result['coordinates'] = dict(coordinates, supported_ids=coordinates['supported_ids'][:5])
        payload = json.dumps(result, separators=(',', ':'), allow_nan=False).encode()
        if len(payload) > MAX_BYTES:
            raise HTTPException(413, 'Temporal position response byte budget exceeded')
        etag = '"' + hashlib.sha256(payload).hexdigest() + '"'
        duration = (clock.perf_counter()-request.state.temporal_started)*1000
        metric = 'temporal' if request.url.path.endswith('/nearby') else 'positions'
        headers = {'Server-Timing': f'{metric};dur={duration:.3f}', 'ETag': etag, 'Cache-Control': 'public, max-age=0, must-revalidate',
                   'X-Coordinate-Contract': 'positions/1'}
        if etag_matches(request.headers.get('if-none-match'), etag):
            return Response(status_code=304, headers=headers)
        return Response(payload, media_type='application/json', headers=headers)

    def check(snapshot, revision, temporal_revision, cancelled):
        from backend.position_work import PositionWorkCancelled
        if cancelled.is_set():
            raise PositionWorkCancelled()
        metadata = snapshot.metadata
        if ((revision is not None and revision != metadata['revision']) or
                (temporal_revision is not None and temporal_revision != metadata['temporal_revision'])):
            raise HTTPException(409, detail={'code': 'position_revision_changed',
                                           'message': 'Position publication changed; rediscover sectors'},
                                headers={'Cache-Control': 'no-store'})

    def check_time(snapshot, jd):
        lower, upper = snapshot.metadata['interval']
        if not lower <= jd < upper:
            raise HTTPException(422, detail={'code':'unsupported_simulation_time', 'message':'Outside temporal publication interval'})

    def frame(snapshot, rows, at, jd_tdb, jd, evaluated_at, sector, cancelled):
        metadata = snapshot.metadata
        if metadata['profile'] != 'synthetic-affine':
            result = compute(at, jd_tdb, [row['id'] for row in rows], cancelled, snapshot)
            if result['revision'] != metadata['revision'] or result['registry_revision'] != metadata['registry_revision']:
                raise ValueError('temporal publication and verified solver revisions differ')
            if result['sector'] != sector:
                result['sector'] = sector
                attach_hierarchy(result)
        else:
            result = attach_hierarchy({'version': 'positions/1', 'revision': metadata['revision'],
                    'registry_revision': metadata['registry_revision'], 'coordinates': metadata['coordinates'],
                    'evaluated_at': evaluated_at, 'jd_tdb': jd, 'input_time_scale': 'UTC' if at is not None else 'TDB',
                    'sector': sector, 'objects': snapshot.positions(rows, jd), 'synthetic': True})
        result['temporal_revision'] = metadata['temporal_revision']
        return result

    def guarded(operation):
        try:
            return operation()
        except HTTPException:
            raise
        except OverflowError as exc:
            raise HTTPException(413, detail={'code': 'temporal_candidate_overflow', 'message': str(exc)},
                                headers={'Cache-Control': 'no-store'}) from exc
        except (sqlite3.Error, OSError, KeyError, TypeError) as exc:
            raise HTTPException(503, 'Temporal publication unavailable', headers={'Cache-Control': 'no-store'}) from exc
        except ValueError as exc:
            # Time parsing is handled separately; invalid publications fail closed.
            raise HTTPException(503, 'Temporal publication invalid', headers={'Cache-Control': 'no-store'}) from exc

    def time(at, jd_tdb):
        try:
            return normalize_time(at, jd_tdb, include_selection=True)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(422, detail={'code': 'unsupported_simulation_time', 'message': str(exc)}) from exc

    @router.get('/nearby')
    async def nearby(request: Request, anchor: str, dx: float, dy: float, dz: float, radius: float,
                     at: str | None = Query(None, max_length=64), jd_tdb: float | None = None,
                     revision: str | None = Query(None, max_length=256),
                     temporal_revision: str | None = Query(None, max_length=256),
                     ox: float | None = None, oy: float | None = None, oz: float | None = None,
                     include_sun: bool = False, include_sky: bool = False):
        if len(anchor) > 512 or any(not math.isfinite(v) or abs(v) > 1e13 for v in (dx, dy, dz, radius)) or radius < 0:
            raise HTTPException(422, 'Invalid physical neighborhood')
        fixed = None if all(v is None for v in (ox, oy, oz)) else [ox, oy, oz]
        if fixed is not None and any(v is None or not math.isfinite(v) or abs(v) > 1e13 for v in fixed):
            raise HTTPException(422, 'Expected complete finite ICRF/SSB origin km within 1e13')
        def operation(cancelled):
            request.state.temporal_started = clock.perf_counter()
            jd, evaluated_at, selection_jd = time(at, jd_tdb)
            def build():
                with get_index().snapshot() as snapshot:
                    check_time(snapshot, jd)
                    check(snapshot, revision, temporal_revision, cancelled)
                    metadata = snapshot.metadata
                    anchor_id = (snapshot.registry_view().resolve(anchor) if metadata['profile'] == DISK_PROFILE
                                 else anchor)
                    anchor_row = snapshot.object(anchor_id)
                    if anchor_row is None:
                        raise HTTPException(422, detail={'code':'anchor_position_unavailable',
                                                        'message':'Unsupported physical anchor'})
                    real_solar = metadata['profile'] in ('real-solar', DISK_PROFILE)
                    with_sky = include_sky and real_solar
                    with_sun = (include_sun or include_sky) and real_solar
                    reference_positions = {}
                    if fixed is None:
                        data = frame(snapshot, [anchor_row], at, jd_tdb, jd, evaluated_at, 'anchor', cancelled)
                        reference_positions[anchor_id] = data['objects'][0]['position']
                    origin = fixed if fixed is not None else reference_positions[anchor_id]
                    if origin is None:
                        raise HTTPException(422, detail={'code':'anchor_position_unavailable',
                                                        'message':'Anchor position unavailable on requested date'})
                    center = [value + delta for value, delta in zip(origin, (dx, dy, dz))]
                    snapshot.db.set_progress_handler(lambda: int(cancelled.is_set()), 1000)
                    sectors = snapshot.candidates(center, radius, selection_jd)
                    extra_ids = ('sun',) if with_sun else ()
                    if with_sky:
                        extra_ids += SKY_BODY_IDS
                    refs = [snapshot.object(oid) for oid in extra_ids if oid not in reference_positions]
                    if refs:
                        data = frame(snapshot, refs, at, jd_tdb, jd, evaluated_at, 'anchor', cancelled)
                        reference_positions.update((row['id'], row['position']) for row in data['objects'])
                    result = {'version': 'positions/1', 'revision': metadata['revision'],
                              'temporal_revision': metadata['temporal_revision'],
                              'registry_revision': metadata['registry_revision'],
                              'coordinates': metadata['coordinates'], 'evaluated_at': evaluated_at,
                              'jd_tdb': jd, 'input_time_scale': 'UTC' if at is not None else 'TDB',
                              'objects': []}
                    if metadata['profile'] == 'synthetic-affine':
                        result['synthetic'] = True
                    if with_sun:
                        sun = reference_positions['sun']
                        if sun is None:
                            raise ValueError('Missing verified illumination reference')
                        result['sun_position_km'] = sun
                    if with_sky:
                        # These are fixed-size horizon references, independent
                        # of the local sector selection and its residency.
                        result['sky_positions_km'] = {body_id: reference_positions[body_id] for body_id in SKY_BODY_IDS
                                                      if reference_positions[body_id] is not None}
                    for sector in sectors:
                        sector['revision'] = snapshot.metadata['revision']
                    result.update(sectors=sectors,
                                  query={'anchor': anchor_id, 'offset_km': [dx, dy, dz], 'radius_km': radius},
                                  selection={'method': {'real-five': 'de440s-record-envelopes',
                                              'real-solar': 'solar-spk-record-envelopes',
                                              DISK_PROFILE: 'spatial-temporal-swept-aabb',
                                              'registry-aggregate': 'registry-aggregate',
                                              'synthetic-affine': 'conservative-affine-swept-aabb'}[metadata['profile']],
                                             'false_positives_possible': True, 'max_sectors': MAX_SECTORS,
                                             'max_members_per_sector': MAX_MEMBERS, 'max_candidate_members': MAX_SECTORS*MAX_MEMBERS})
                    if fixed is not None:
                        result['query']['origin_km'] = fixed
                    else:
                        result['query']['anchor_position_km'] = origin
                    check_time(snapshot, jd)
                    check(snapshot, revision, temporal_revision, cancelled)
                    return reply(request, result)
            return guarded(build)
        return await work.run(request, operation)

    @router.get('/sectors/{sector_id}')
    async def sector(request: Request, sector_id: str,
                     at: str | None = Query(None, max_length=64), jd_tdb: float | None = None,
                     revision: str | None = Query(None, max_length=256),
                     temporal_revision: str | None = Query(None, max_length=256)):
        if len(sector_id) > 256:
            raise HTTPException(422, 'Sector ID too long')
        def operation(cancelled):
            request.state.temporal_started = clock.perf_counter()
            jd, evaluated_at, _ = time(at, jd_tdb)
            def build():
                with get_index().snapshot() as snapshot:
                    check_time(snapshot, jd)
                    check(snapshot, revision, temporal_revision, cancelled)
                    rows = snapshot.members(sector_id)
                    if rows is None:
                        raise HTTPException(404, 'Unknown physical sector')
                    result = frame(snapshot, rows, at, jd_tdb, jd, evaluated_at, sector_id, cancelled)
                    check_time(snapshot, jd)
                    check(snapshot, revision, temporal_revision, cancelled)
                    return reply(request, result)
            return guarded(build)
        return await work.run(request, operation)

    @router.get('/objects/{object_id}')
    async def object_position(request: Request, object_id: str,
                              at: str | None = Query(None, max_length=64), jd_tdb: float | None = None,
                              revision: str | None = Query(None, max_length=256),
                              temporal_revision: str | None = Query(None, max_length=256)):
        if len(object_id) > 512:
            raise HTTPException(422, 'Object ID too long')
        def operation(cancelled):
            request.state.temporal_started = clock.perf_counter()
            jd, evaluated_at, _ = time(at, jd_tdb)
            def build():
                with get_index().snapshot() as snapshot:
                    check_time(snapshot, jd)
                    check(snapshot, revision, temporal_revision, cancelled)
                    selected = object_id
                    if snapshot.metadata['profile'] == DISK_PROFILE:
                        selected = snapshot.registry_view().resolve(object_id) or object_id
                    row = snapshot.object(selected)
                    if row is None and snapshot.metadata['profile'] != 'synthetic-affine':
                        result = compute(at, jd_tdb, [selected], cancelled, snapshot)
                        result['temporal_revision'] = snapshot.metadata['temporal_revision']
                    elif row is None:
                        result = frame(snapshot, [], at, jd_tdb, jd, evaluated_at, 'unknown', cancelled)
                        result['objects'] = [{'id': object_id, 'status': 'unknown', 'position': None, 'reason': 'no_synthetic_model'}]
                        result = attach_hierarchy(result)
                    else:
                        result = frame(snapshot, [row], at, jd_tdb, jd, evaluated_at, row['sector_id'], cancelled)
                    return reply(request, result)
            return guarded(build)
        return await work.run(request, operation)
