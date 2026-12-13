"""Catalog, snapshot and legacy Horizons HTTP service."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import logging
import os
import urllib.request

from fastapi import HTTPException, Request, Response

from backend.byte_cache import ByteLRU
from backend.catalog_responses import disk_objects
from backend.http_api import create_app, etag_matches
from backend.legacy_ephemeris import (
    LegacyEphemeris, fetch_jpl_vector as _fetch_jpl_vector, solar_ephemeris_targets,
)
from backend.memory_catalog import MemoryCatalog
from backend.prepare_runtime import ensure_runtime
from backend.rate_limit import RateLimiter
from backend.sector_api import install_sector_api
from data.runtime_catalog import DiskCatalog


def utcnow():
    return datetime.now(timezone.utc)


def fetch_jpl_vector(cmd, *, at=None):
    return _fetch_jpl_vector(cmd, at=at if at is not None else utcnow(), urlopen=urllib.request.urlopen)


def search_row(item):
    return {"id": item["id"], "name": item["name"], "latin": item.get("latin") or "",
            "kind": item["kind"], "scale": item["scale"]}


def representation(request):
    accept = request.headers.get("accept", "")
    if (request.query_params.get("format", "").lower() == "v2"
            or "application/vnd.astroverse.catalog.v2" in accept):
        return "v2"
    return "v1" if "application/octet-stream" in accept else "json"


class CatalogService:
    """One reader, bounded response cache and request policy per application."""

    max_objects = 4096
    max_bytes = 8 * 1024 * 1024

    def __init__(self, catalog):
        self.catalog = catalog
        budget = int(os.getenv("ASTROVERSE_BINARY_CACHE_BYTES", "8388608"))
        self.cache = ByteLRU(budget)
        self.memory = None if isinstance(catalog, DiskCatalog) else MemoryCatalog(catalog, budget)
        self.search_limit = int(os.getenv("ASTROVERSE_SEARCH_LIMIT", "500") or 0)
        self.limiter = RateLimiter()

    def objects(self, request: Request, q: str | None = None, kind: str | None = None, scale: str | None = None):
        version = representation(request)
        if self.memory:
            return self.memory.objects(request, q, kind, scale, version)
        return disk_objects(
            request, q or None, kind or None, scale or None, version, catalog=self.catalog,
            cache=self.cache, etag_matches=etag_matches, cache_control="public, max-age=0, must-revalidate",
            max_objects=self.max_objects, max_bytes=self.max_bytes,
        )

    def search(self, q: str = ""):
        if not q.strip():
            return []
        if self.memory:
            rows = self.memory.matching_items(q)
            return [search_row(item) for item in (rows[:self.search_limit] if self.search_limit > 0 else rows)]
        with self.catalog.snapshot() as index:
            limit = min(self.search_limit, 500) if self.search_limit > 0 else 500
            key = ("search/1", index.metadata["catalog_revision"], q.strip().lower(), limit)

            def serialize():
                rows = [search_row(item) for item in index.select(q=q, limit=limit)]
                return json.dumps(rows, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()

            return Response(self.cache.get_or_build(key, serialize), media_type="application/json")

    def object_by_id(self, object_id: str):
        if self.memory:
            item = self.memory.by_id.get(object_id)
        else:
            with self.catalog.snapshot() as index:
                item = index.object(object_id)
        if item is None:
            raise HTTPException(404, "Object not found")
        return item

    def new_worker(self):
        return LegacyEphemeris(
            utcnow=lambda: utcnow(),
            fetch=lambda command, *, at: fetch_jpl_vector(command, at=at),
            targets=lambda: solar_ephemeris_targets(self.catalog),
        )

    @asynccontextmanager
    async def lifespan(self, app):
        try:
            yield
        finally:
            await asyncio.to_thread(app.state.legacy_ephemeris.close)
            app.state.legacy_ephemeris = self.new_worker()


def create_catalog_app(catalog=None):
    if catalog is None:
        logger = logging.getLogger("data.runtime_catalog")
        logger.setLevel(logging.INFO)
        if not logger.hasHandlers():
            logger.addHandler(logging.StreamHandler())
        catalog = DiskCatalog(ensure_runtime())
    service = CatalogService(catalog)
    app = create_app("Astroverse Catalog API", lifespan=service.lifespan)
    app.state.catalog_service = service
    app.state.legacy_ephemeris = service.new_worker()
    app.middleware("http")(service.limiter)
    if service.memory is None:
        install_sector_api(app, catalog, etag_matches, int(os.getenv("ASTROVERSE_SECTOR_CACHE_BYTES", "8388608")))

    @app.get("/api/health")
    def health():
        return {"status": "ok", "objects": len(catalog)}

    @app.get("/api/live-ephemeris")
    async def live_ephemeris(request: Request):
        result = await request.app.state.legacy_ephemeris.read(request.receive)
        return Response(status_code=499) if result is None else result

    app.get("/api/objects")(service.objects)
    app.get("/api/search")(service.search)
    app.get("/api/objects/{object_id}")(service.object_by_id)
    return app
