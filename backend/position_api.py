"""Versioned offline positions, separate from catalog snapshots and legacy v2."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import os
import re
import sqlite3
from threading import Event, Lock
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response

from backend.byte_cache import ByteLRU
from backend.physics_responses import encode_json, json_publication, publication_response
from backend.position_work import PositionWork, PositionWorkCancelled
from backend.source_api import install_source_api
from backend.temporal_api import install_temporal_api
from data.ephemeris import Ephemeris
from data.source_registry import REGISTRY
from data.temporal_index import DISK_PROFILE, MAX_BYTES, MAX_MEMBERS, MAX_SECTORS, TemporalIndex, ensure_real


def install_position_api(app, etag_matches, registry=REGISTRY, engine_factory=None, work_limits=None,
                         temporal_index_factory=None):
    ready = Event()
    temporal_index = None
    index_lock = Lock()

    def get_index():
        nonlocal temporal_index
        with index_lock:
            root = os.environ.get('ASTROVERSE_PHYSICAL_PATH') if (temporal_index_factory is None
                                                                  and registry is REGISTRY) else None
            if root:
                from data.physical_publication import open_publication
                selected = open_publication(root)
                if temporal_index is None or temporal_index.path != selected.path:
                    temporal_index = TemporalIndex(selected.path, expected_profile=DISK_PROFILE, registry=selected)
            elif temporal_index is None:
                temporal_index = temporal_index_factory() if temporal_index_factory else ensure_real(registry=registry)
            return temporal_index

    cache = ByteLRU(1024 * 1024)
    lock = Lock()
    engine = None
    engine_revision = None
    work = PositionWork(**(work_limits or {}))
    app.state.position_work = work

    @app.middleware('http')
    async def position_trace(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith('/api/positions/v1/'):
            for name in ('X-Astroverse-Client','X-Astroverse-Selection','X-Astroverse-Request'):
                value = request.headers.get(name,'')
                if re.fullmatch(r'[A-Za-z0-9._:-]{1,128}',value):
                    response.headers[name] = value
            if 'X-Astroverse-Request' not in response.headers:
                response.headers['X-Astroverse-Request'] = uuid4().hex
        return response

    @asynccontextmanager
    async def lifespan(app):
        nonlocal engine
        try:
            await asyncio.to_thread(get_index)
            ready.set()
            yield
        finally:
            ready.clear()
            await asyncio.to_thread(work.close)
            with lock:
                if engine is not None:
                    engine.close()
                    engine = None

    router = APIRouter(prefix='/api/positions/v1', lifespan=lifespan)

    @contextmanager
    def open_snapshot():
        try:
            with get_index().snapshot() as snapshot:
                yield snapshot
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            raise HTTPException(503, 'Temporal publication unavailable', headers={'Cache-Control': 'no-store'}) from exc

    install_source_api(app, etag_matches, open_snapshot, registry)

    @app.get('/api/physics/health')
    def physics_health(response: Response):
        if not ready.is_set():
            raise HTTPException(503, 'Physics service not ready', headers={'Cache-Control': 'no-store'})
        with open_snapshot():
            response.headers['Cache-Control'] = 'no-store'
            return {'status': 'ok'}

    @router.get('/contract')
    def get_contract(request: Request):
        with open_snapshot() as snapshot:
            model_contract = dict(snapshot.metadata['coordinates'])
            model_contract['temporal_revision'] = snapshot.metadata['temporal_revision']
            model_contract['temporal_selection'] = {
                'max_sectors': MAX_SECTORS, 'max_members_per_sector': MAX_MEMBERS,
                'max_candidate_members': MAX_SECTORS * MAX_MEMBERS, 'max_response_bytes': MAX_BYTES,
            }
        payload, etag = json_publication(model_contract)
        return publication_response(request, etag_matches, payload, etag)

    def compute(at, jd_tdb, ids, cancelled, snapshot=None):
        nonlocal engine, engine_revision
        def check():
            if cancelled is not None and cancelled.is_set():
                raise PositionWorkCancelled()
        check()
        # Poll the engine lock so disconnected callers cannot wait indefinitely.
        while not lock.acquire(timeout=.025):
            check()
        try:
            check()
            selected = snapshot.registry if snapshot is not None and snapshot.registry is not None else registry
            try:
                if engine is None or engine_revision != selected.revision:
                    if engine is not None:
                        engine.close()
                        engine = None
                    engine = engine_factory() if engine_factory else Ephemeris(registry=selected)
                    engine_revision = selected.revision
            except (OSError, ValueError) as exc:
                raise HTTPException(503, 'Verified ephemeris unavailable', headers={'Cache-Control': 'no-store'}) from exc
            check()
            # Parsing and interval validation precede validators, including *.
            try:
                key = (selected.revision, at, jd_tdb, tuple(ids) if ids is not None else None)
                payload = cache.get(key)
                if payload is None:
                    kwargs = {'registry': snapshot.registry_view(), 'check':check} if selected is not registry else {}
                    result = engine.evaluate(at=at, jd_tdb=jd_tdb, ids=ids, **kwargs)
                    check()
                    payload = encode_json(result)
                    if len(payload) > MAX_BYTES:
                        raise HTTPException(413, 'Position response exceeds byte limit')
                    check()
                    cache.put(key, payload)
            except (ValueError, OverflowError) as exc:
                raise HTTPException(422, detail={'code': 'unsupported_simulation_time', 'message': str(exc)}) from exc
            except OSError as exc:
                raise HTTPException(503, 'Verified ephemeris unavailable', headers={'Cache-Control': 'no-store'}) from exc
        finally:
            lock.release()
        check()
        return json.loads(payload)

    install_temporal_api(router, etag_matches, work, get_index, compute)

    app.include_router(router)
