# Astroverse

React + Three.js / FastAPI, Docker. Read [ROADMAP](ROADMAP.md) for scope,
[TEST_COVERAGE](docs/TEST_COVERAGE.md) for evidence and [tests/README](tests/README.md)
for commands. Open only the contracts and source files needed for the task.

The catalog targets all known bodies as of each refresh. Record source coverage
and gaps. S-100k and a million records are milestones. Production body/model data
live in updateable SQLite. Build/startup require no full catalog JSON. JSON is
valid for APIs, fixtures and tools. Check consumers before removing fixtures,
configs or lockfiles. The pinned inventory and current publication are in [ROADMAP](ROADMAP.md).

## Team workflow

The lead delegates substantive work and may handle small isolated edits directly.
Use these four task names in stages within three worker slots:

- `physicist` owns ephemerides, source/time semantics and numerical criteria.
- `renderer` owns Three.js, scene integration, LOD/picking and GPU resources.
- `data` owns catalogs, SQLite, imports, provenance and reproducible generation.
- `reviewer` independently checks the integrated result after implementation.

Use `fork_turns: "none"`. Give each worker the objective, owned files, shared
contract and checks. Roles with no edits get a narrow contract or regression
check. Read report fields and source ranges relevant to the task. Return findings,
paths, checks and risks in ≤150 words with links to long logs. Reuse an existing
role within the session and release an implementation slot before review. The
lead assigns UI and cross-cutting APIs, resolves findings and reports checks
actually run. Delegate only the current task.

Agree interfaces before editing, with one writer per file and one Docker/browser
operator for shared checks, stack switches and publication. Use isolated QA data.

## Physical contract

- Real centers use the requested time, including Now. Declare frame, origin,
  units, epoch, time scale, source and accuracy from verified metadata. Unknown
  physics stays `null`.
- `positions/1` serves requested-time positions. `coordinates/1` serves snapshots.
  Legacy v2 serves render coordinates. Never feed snapshots or stale dates to
  the physical scene. Mark synthetic data and validate real positions numerically.
- Keep Float64 physical centers separate from GPU coordinates. Camera, floating
  origin and LOD preserve centers and distances. No nonlinear scale, display
  offsets or ID-derived phase. Shared resources and WeakMap catalog rows are
  immutable. Scene composition changes preserve the WebGLRenderer.
- Keep the checksum-pinned DE440s and 100 Horizons vectors. The five original
  centers are Sun 10, Earth 399, Moon 301, Mercury 199 and Venus 299. UTC is
  `[2000-01-01, 2027-06-28)` under IERS C72/table expiry. [Coordinate contract](docs/COORDINATES.md)

## Local workflow

`docker compose up --build -d` serves the ordinary stack on :5173. Use
`-w /app` for one-off commands without `uvicorn`. Backend :8000 is internal.
Use `make test` / `make coverage` and frontend `npm ci`, `npm run test:coverage`,
`npm run build`. `make scene SCENE=sectors|s100k|legacy` uses :5174. Use the
[paginated registry runner](tests/README.md#disk-physical-registry) for the
current physical publication. Never delete the ordinary volume for QA. Keep
fixtures, test sources, lockfiles, MCP and BSP. [Test isolation](tests/README.md)

| Area | Entry points |
|---|---|
| Catalog and SQLite | `data/catalog.py`, `catalog_schema.py`, `streaming_catalog.py`, `backend/prepare_runtime.py`, `backend/entrypoint.py`. Runtime `CATALOG` is `DiskCatalog`. Keep `catalog_index()` test-only. [Startup](docs/STARTUP.md) |
| Imports and publication | `data/import_sbdb.py`, `incremental_catalog.py`, `incremental_region.py`, `publication.py`; `physical_import.py`, `physical_publication.py`, `physical_registry.py` for modeled centers. [Snapshot import](docs/SECTORS.md) · [Physical publication](docs/PHYSICAL_STREAMING.md) |
| Source/time and scene | `data/source_registry.py`, `data/ephemeris.py`, `backend/position_api.py`, `backend/position_work.py`; `data/physical_hierarchy.py`, `frontend/src/physical/`. [Sources](docs/SOURCES.md) · [Hierarchy](docs/HIERARCHY.md) |
| Snapshot and legacy HTTP | `backend/sector_api.py`, `data/sectors.py`, `frontend/src/data/sectorStore.js`, `data/catalog_binary*.py`. Snapshot `at` returns 422. [Sectors](docs/SECTORS.md) · [Binary catalog](docs/BINARY_CATALOG.md) |

Position work has four slots, no backlog and an 8 s HTTP deadline. Timed-out
native work retains its slot until return. Full legacy routes stream. Preserve
weak/list/wildcard ETag semantics and percent-encoded queries. nginx gzip is
chunked. Assert encoding and decoded body.
