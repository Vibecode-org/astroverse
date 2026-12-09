import asyncio
import logging
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

ROOT = Path(__file__).resolve().parents[1]
# Support `uvicorn app:app` from backend/ both locally and in Docker.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data.catalog import (
    catalog_path, encode_binary_catalog, encode_binary_catalog_v2,
)
from backend.prepare_runtime import ensure_runtime
from backend.byte_cache import ByteLRU
from backend.catalog_responses import disk_objects as _disk_objects
from backend.legacy_ephemeris import (
    LegacyEphemeris, fetch_jpl_vector as _fetch_jpl_vector,
    solar_ephemeris_targets as _solar_ephemeris_targets,
)
from data.runtime_catalog import DiskCatalog

# Uvicorn configures its own loggers, leaving library INFO records disabled.
# Keep the separately measured O(N) startup check visible under ordinary CMD.
runtime_logger = logging.getLogger("data.runtime_catalog")
runtime_logger.setLevel(logging.INFO)
if not runtime_logger.hasHandlers():
    runtime_logger.addHandler(logging.StreamHandler())

DATA_PATH = catalog_path()
CATALOG = DiskCatalog(ensure_runtime(DATA_PATH))

@asynccontextmanager
async def lifespan(app):
    worker = app.state.legacy_ephemeris
    try:
        yield
    finally:
        await asyncio.to_thread(worker.close)
        app.state.legacy_ephemeris = new_legacy_ephemeris()


app = FastAPI(title="Astroverse API", version="0.4.0", lifespan=lifespan)

# В обычной схеме frontend и API живут на одном origin (nginx проксирует /api),
# поэтому CORS не нужен. Список разрешённых origin задаётся явно через env:
# ASTROVERSE_CORS_ORIGINS=https://example.org,http://localhost:5173
# Wildcard + credentials не используется: браузеры такой ответ всё равно отвергают.
CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("ASTROVERSE_CORS_ORIGINS", "").split(",")
    if origin.strip()
]
if CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET"],
        allow_headers=["*"],
    )


# In-memory injection remains available to existing embedders/tests. Production
# uses DiskCatalog, prebuilt binary blobs and a separate byte-bounded cache.
BINARY_CACHE = OrderedDict()
BINARY_CACHE_MAX = int(os.environ.get("ASTROVERSE_BINARY_CACHE_ENTRIES", "8") or 0)
BINARY_CACHE_BYTES = int(os.environ.get("ASTROVERSE_BINARY_CACHE_BYTES", "8388608"))
SERIALIZED_CACHE = ByteLRU(BINARY_CACHE_BYTES)
LEGACY_FILTER_MAX_OBJECTS = 4096
LEGACY_FILTER_MAX_BYTES = 8 * 1024 * 1024

# Fixed-window rate limits per client IP, disabled with 0. Generous defaults:
# a page load fetches the catalog once, and the smoke suite reloads the page a
# handful of times per run.
RATE_LIMIT_RULES = {
    "/api/objects": (int(os.environ.get("ASTROVERSE_RATE_OBJECTS", "600") or 0), 60.0),
    "/api/search": (int(os.environ.get("ASTROVERSE_RATE_SEARCH", "600") or 0), 60.0),
    "/api/live-ephemeris": (int(os.environ.get("ASTROVERSE_RATE_EPHEMERIS", "20") or 0), 60.0),
}

# The compact search endpoint exists because the binary v2 catalog carries
# ids/names but not descriptions. It returns only the fields the object list
# needs; full metadata is still available from /api/objects/{id}.
SEARCH_LIMIT = int(os.environ.get("ASTROVERSE_SEARCH_LIMIT", "500") or 0)
SEARCH_FIELDS = ("name", "latin", "description", "facts", "mythology", "history")
RATE_LIMIT_STATE = {}

# Only used for explicit in-memory injection. Production search text and ID
# indexes live in SQLite and never populate this Python index.
_CATALOG_INDEX = {"catalog": None, "by_id": {}, "haystacks": []}


def build_catalog_index(items):
    """id → object plus one lowercase searchable blob per object.

    Fields are joined with a newline so a query cannot match across two fields.
    A search box cannot produce a newline, so this keeps the old per-field
    semantics without allocating six strings per object.
    """
    by_id = {}
    haystacks = []
    for item in items:
        by_id.setdefault(item["id"], item)
        haystacks.append("\n".join(str(item.get(f) or "") for f in SEARCH_FIELDS).lower())
    return by_id, haystacks


def catalog_index():
    catalog = CATALOG
    if isinstance(catalog, DiskCatalog):
        raise RuntimeError("Disk catalogs must use SQLite queries, not the in-memory catalog index")
    if _CATALOG_INDEX["catalog"] is not catalog:
        by_id, haystacks = build_catalog_index(catalog)
        _CATALOG_INDEX.update(catalog=catalog, by_id=by_id, haystacks=haystacks)
    return _CATALOG_INDEX["by_id"], _CATALOG_INDEX["haystacks"]


def matching_items(query):
    """Objects whose name/latin/description/facts/mythology/history contain `query`."""
    query = query.strip().lower()
    if not query:
        return []
    if isinstance(CATALOG, DiskCatalog):
        with CATALOG.snapshot() as index:
            return list(index.select(q=query, limit=LEGACY_FILTER_MAX_OBJECTS))
    _, haystacks = catalog_index()
    return [item for item, blob in zip(CATALOG, haystacks) if query in blob]


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    rule = RATE_LIMIT_RULES.get(request.url.path)
    if rule and rule[0] > 0:
        client = request.client.host if request.client else "unknown"
        now = time.monotonic()
        window = RATE_LIMIT_STATE.get((client, request.url.path))
        if window is None or now - window[0] >= rule[1]:
            window = [now, 0]
            RATE_LIMIT_STATE[(client, request.url.path)] = window
        window[1] += 1
        if window[1] > rule[0]:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too Many Requests"},
                headers={"Retry-After": str(int(rule[1]))},
            )
        if len(RATE_LIMIT_STATE) > 4096:
            for key, (started, _) in list(RATE_LIMIT_STATE.items()):
                if now - started >= rule[1]:
                    RATE_LIMIT_STATE.pop(key, None)
    return await call_next(request)


def binary_payload(format_version, q, kind, scale, items) -> bytes:
    """Encode and memoize a binary response for one format/filter combination."""
    key = (format_version, q or "", kind or "", scale or "", CATALOG_REVISION)
    cached = BINARY_CACHE.get(key)
    if cached is not None:
        BINARY_CACHE.move_to_end(key)
        return cached
    encoder = encode_binary_catalog_v2 if format_version == "v2" else encode_binary_catalog
    data = encoder(items)
    if BINARY_CACHE_MAX > 0 and len(data) <= BINARY_CACHE_BYTES:
        BINARY_CACHE[key] = data
        while (len(BINARY_CACHE) > BINARY_CACHE_MAX
               or sum(len(value) for value in BINARY_CACHE.values()) > BINARY_CACHE_BYTES):
            BINARY_CACHE.popitem(last=False)
    return data


def catalog_revision(path=DATA_PATH):
    """Cheap stamp of the catalog file: any rebuild changes size and mtime."""
    try:
        stat = path.stat()
        return f"{stat.st_size}-{stat.st_mtime_ns}"
    except OSError:
        return "0"


CATALOG_REVISION = catalog_revision()
# Runtime disk responses use content revisions from a transaction snapshot.
CACHE_CONTROL = "public, max-age=0, must-revalidate"


def response_etag(version, q=None, kind=None, scale=None):
    # HTTP header values are latin-1: a Cyrillic query must be percent-encoded
    # before it can appear in the validator.
    query = urllib.parse.quote(q or "", safe="")
    return f'"{CATALOG_REVISION}-{version}-{query}-{kind or ""}-{scale or ""}"'


def etag_matches(header, etag):
    """True if an `If-None-Match` header contains `etag` (weak or strong)."""
    if not header:
        return False
    if header.strip() == "*":
        return True
    return any(
        part.strip().removeprefix("W/") == etag for part in header.split(",")
    )


from backend.sector_api import install_sector_api

install_sector_api(app, CATALOG, etag_matches,
                   int(os.environ.get("ASTROVERSE_SECTOR_CACHE_BYTES", "8388608")))


def disk_objects(request, q, kind, scale, version):
    return _disk_objects(
        request, q, kind, scale, version, catalog=CATALOG, cache=SERIALIZED_CACHE,
        etag_matches=etag_matches, cache_control=CACHE_CONTROL,
        max_objects=LEGACY_FILTER_MAX_OBJECTS, max_bytes=LEGACY_FILTER_MAX_BYTES,
    )

def utcnow():
    """Single clock entry point, patched in tests to exercise cache expiry."""
    return datetime.now(timezone.utc)


def fetch_jpl_vector(cmd: str, *, at: datetime | None = None):
    """Legacy Horizons vector; preserve the application clock injection point."""
    return _fetch_jpl_vector(cmd, at=at if at is not None else utcnow(), urlopen=urllib.request.urlopen)

@app.get("/api/health")
def health():
    return {"status": "ok", "objects": len(CATALOG)}

@app.get("/api/objects")
def objects(
    request: Request,
    q: str | None = None,
    kind: str | None = None,
    scale: str | None = None,
):
    accept = request.headers.get("accept", "")
    # v2 is explicit: `?format=v2` or the vendor media type. Plain
    # `Accept: application/octet-stream` stays on v1 for older clients.
    format_version = request.query_params.get("format", "").lower()
    wants_v2 = (
        format_version == "v2"
        or "application/vnd.astroverse.catalog.v2" in accept
    )
    wants_binary = wants_v2 or "application/octet-stream" in accept
    version = "v2" if wants_v2 else ("v1" if wants_binary else "json")

    if isinstance(CATALOG, DiskCatalog):
        return disk_objects(request, q or None, kind or None, scale or None, version)
    items = matching_items(q) if q else CATALOG
    if kind:
        items = [x for x in items if x["kind"] == kind]
    if scale:
        items = [x for x in items if x["scale"] == scale]

    etag = response_etag(version, q, kind, scale)
    headers = {
        "ETag": etag,
        "Cache-Control": CACHE_CONTROL,
        # The same URL answers JSON, v1 or v2 depending on `Accept`, so shared
        # caches must key on it as well.
        "Vary": "Accept",
    }
    if etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)

    if wants_binary:
        # `binary_payload` deliberately skips catalog validation: a filtered
        # subset has parents outside the subset, and validating it would raise
        # "unknown parent" and turn every filtered binary request into a 500.
        data = binary_payload(version, q, kind, scale, items)
        headers.update({
            "X-Object-Count": str(len(items)),
            "X-Catalog-Format": version,
        })
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers=headers,
        )
    return JSONResponse(content=items, headers=headers)


@app.get("/api/search")
def search(q: str = ""):
    """Compact search over the same six fields as `?q=` on `/api/objects`.

    The binary catalog intentionally omits long text, so the frontend asks the
    server when the query is non-empty and maps returned ids back to the
    objects it already has. An empty query returns an empty list.
    """
    if isinstance(CATALOG, DiskCatalog):
        if not q.strip():
            return []
        with CATALOG.snapshot() as index:
            limit = min(SEARCH_LIMIT if SEARCH_LIMIT > 0 else 500, 500)
            # Revision pins search results to this publication. Share the existing
            # filtered-response byte budget; never retain a full Python catalog.
            key = ("search/1", index.metadata["catalog_revision"], q.strip().lower(), limit)
            def serialize():
                rows = [{"id": item["id"], "name": item["name"], "latin": item.get("latin") or "",
                         "kind": item["kind"], "scale": item["scale"]}
                        for item in index.select(q=q, limit=limit)]
                return json.dumps(rows, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            return Response(SERIALIZED_CACHE.get_or_build(key, serialize), media_type="application/json")
    results = []
    for item in matching_items(q):
        results.append({
            "id": item["id"],
            "name": item["name"],
            "latin": item.get("latin") or "",
            "kind": item["kind"],
            "scale": item["scale"],
        })
        if SEARCH_LIMIT > 0 and len(results) >= SEARCH_LIMIT:
            break
    return results


@app.get("/api/objects/{object_id}")
def object_by_id(object_id: str):
    """Full metadata for one object (the compact list payload omits long text)."""
    if isinstance(CATALOG, DiskCatalog):
        with CATALOG.snapshot() as index:
            item = index.object(object_id)
    else:
        by_id, _ = catalog_index()
        item = by_id.get(object_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Object not found")
    return item


def solar_ephemeris_targets():
    return _solar_ephemeris_targets(CATALOG)


def new_legacy_ephemeris():
    return LegacyEphemeris(
        utcnow=lambda: utcnow(),
        fetch=lambda command, *, at: fetch_jpl_vector(command, at=at),
        targets=solar_ephemeris_targets,
    )


app.state.legacy_ephemeris = new_legacy_ephemeris()


@app.get("/api/live-ephemeris")
async def live_ephemeris(request: Request):
    result = await request.app.state.legacy_ephemeris.read(request.receive)
    if result is None:
        return Response(status_code=499)
    return result

# Physical positions have their own version; snapshot and render APIs keep their semantics.
from backend.position_api import install_position_api
from backend.stellar_api import install_stellar_api
from backend.visual_api import install_visual_api

install_position_api(app, etag_matches)
install_stellar_api(app, etag_matches)
install_visual_api(app, etag_matches)
