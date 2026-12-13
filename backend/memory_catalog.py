"""List-backed compatibility adapter for tests and small embedded catalogs."""

from collections import OrderedDict
import os
from urllib.parse import quote

from fastapi.responses import JSONResponse, Response

from backend.http_api import etag_matches
from data.catalog import catalog_path, encode_binary_catalog, encode_binary_catalog_v2
from data.runtime_catalog import DiskCatalog


SEARCH_FIELDS = ("name", "latin", "description", "facts", "mythology", "history")


def catalog_revision(path):
    try:
        stat = path.stat()
        return f"{stat.st_size}-{stat.st_mtime_ns}"
    except OSError:
        return "0"


def catalog_index(items):
    if isinstance(items, DiskCatalog):
        raise RuntimeError("Disk catalogs must use SQLite queries")
    by_id, haystacks = {}, []
    for item in items:
        by_id.setdefault(item["id"], item)
        # Newlines prevent accidental matches spanning multiple fields.
        haystacks.append("\n".join(str(item.get(f) or "") for f in SEARCH_FIELDS).lower())
    return by_id, haystacks


class MemoryCatalog:
    def __init__(self, items, budget):
        self.items = items
        self.by_id, self.haystacks = catalog_index(items)
        self.revision = catalog_revision(catalog_path())
        self.budget = budget
        self.max_entries = int(os.getenv("ASTROVERSE_BINARY_CACHE_ENTRIES", "8") or 0)
        self.cache = OrderedDict()

    def matching_items(self, query):
        query = query.strip().lower()
        return [item for item, blob in zip(self.items, self.haystacks) if query and query in blob]

    def binary_payload(self, version, q, kind, scale, items):
        key = (version, q or "", kind or "", scale or "", self.revision)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        encoder = encode_binary_catalog_v2 if version == "v2" else encode_binary_catalog
        data = encoder(items)
        if self.max_entries > 0 and len(data) <= self.budget:
            self.cache[key] = data
            while len(self.cache) > self.max_entries or sum(map(len, self.cache.values())) > self.budget:
                self.cache.popitem(last=False)
        return data

    def objects(self, request, q, kind, scale, version):
        items = self.matching_items(q) if q else self.items
        if kind:
            items = [item for item in items if item["kind"] == kind]
        if scale:
            items = [item for item in items if item["scale"] == scale]
        query = quote(q or "", safe="")
        etag = f'"{self.revision}-{version}-{query}-{kind or ""}-{scale or ""}"'
        headers = {"ETag": etag, "Cache-Control": "public, max-age=0, must-revalidate", "Vary": "Accept"}
        if etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)
        if version == "json":
            return JSONResponse(content=items, headers=headers)
        headers.update({"X-Object-Count": str(len(items)), "X-Catalog-Format": version})
        data = self.binary_payload(version, q, kind, scale, items)
        return Response(content=data, media_type="application/octet-stream", headers=headers)
