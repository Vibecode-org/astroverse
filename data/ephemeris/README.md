# Offline ephemeris assets

[de440s.bsp](https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440s.bsp)
is retained verbatim in Docker; verified offline at runtime, no download.
SHA-256: `c1c7feeab882263fc493a9d5a5b2ddd71b54826cdf65d8d17a76126b260a49f2`.
Attribution: [Park et al., AJ 161:105 (2021)](https://ssd.jpl.nasa.gov/doc/de440_de441.html);
[JPL use guidance](https://www.jpl.nasa.gov/jpl-image-use-policy/).

The five DE440s centers are Sun 10, Earth 399, Moon 301, Mercury 199 and Venus
299. Mercury and Venus use the explicit body segments 1→199 and 2→299.
[API contract](../../docs/COORDINATES.md) · [Horizons evidence](../../docs/SOURCES.md)

The solar baseline uses `solar-registry.sqlite` and 19 additional
`solar-*.bsp` assets delivered through Git LFS. Use `git lfs pull` for direct Python work or
[build from the LFS cache](../../docs/STARTUP.md#хранение-эфемерид) for Docker. The baseline pins body identities, physical parents,
segment chains and model SHA-256 hashes. The offline physics image includes
these assets and the active bootstrap in `data/physical`. Startup opens the
published SQLite revision from the runtime volume.
[Offline startup and publication](../../docs/STARTUP.md#публикация-физических-моделей)

The release report records original NASA/JPL source URLs, exact extracted
byte ranges, checksums, the JUP365 barycenter segment used for JUP347 and
the unchanged SAT480 asset. [Publication evidence](../../docs/reports/solar_system_verified_publication.json)

## Horizons small-body kernels

The 2026-11-26 source audit selected Ceres (JPL#48, NAIF 20000001), Pallas
(JPL#74, 20000002), Vesta (JPL#36, 20000004) and Hygiea (JPL#129, 20000010).
All four cover the API interval. The current Ceres asset retains JPL#48 and
has native TDB coverage from 1999-01-01 through 2032-01-01.

On 2026-12-12, [JPL SBDB and Horizons](pilot-belt-provenance.json) confirmed
(3) Juno (NAIF 20000003, JPL#144) and (5) Astraea (20000005, JPL#147).
Both main-belt kernels span JD 2451544.5–2462502.5 TDB. The
[import](pilot-add-belt.json) uses the [audited card links](pilot-card-identities.json).
[Acceptance](../../docs/reports/pilot_belt.json)

The type 21 kernels encode Sun-relative positions in km, NAIF frame 1
(J2000/ICRF) and TDB seconds. The Horizons solutions use DE441 for the Sun.
Astroverse adds the pinned DE440s Sun state to produce geometric ICRF/SSB
positions. CSPICE independently evaluated that compound chain. Absolute
trajectory uncertainty remains unknown. The receipt records the raw and
installed hashes, descriptor intervals and exact source URLs. The installed
copies clear the DAF requester field and preserve scientific records and
descriptors byte for byte.
[Horizons API](https://ssd-api.jpl.nasa.gov/doc/horizons.html#spk) ·
[NAIF SPK format](https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/req/spk.html) ·
[Source receipt](pilot-provenance.json) ·
[Numerical verification](../../docs/reports/pilot_ephemerides.json)

Prepare a new candidate on a machine with network access and the backend
Python dependencies. The output directory is a new local staging bundle.
Omit `--expect-solution` when intentionally accepting a newer Horizons
solution.

```sh
python -m tests.prepare_horizons_spk \
  --template data/ephemeris/pilot.json --body ceres \
  --start 1999-01-01 --stop 2032-01-01 \
  --expect-solution 'Horizons_SPK:JPL#48' --output /tmp/ceres-candidate
python -m data.physical_publication --root /path/to/physical publish \
  --import /tmp/ceres-candidate/manifest.json
```
