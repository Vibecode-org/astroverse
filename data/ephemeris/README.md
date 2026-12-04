# DE440s asset

[de440s.bsp](https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440s.bsp)
is retained verbatim in Docker; verified offline at runtime, no download.
SHA-256: `c1c7feeab882263fc493a9d5a5b2ddd71b54826cdf65d8d17a76126b260a49f2`.
Attribution: [Park et al., AJ 161:105 (2021)](https://ssd.jpl.nasa.gov/doc/de440_de441.html);
[JPL use guidance](https://www.jpl.nasa.gov/jpl-image-use-policy/).

Opt-in centers 10/399/301/199/299; explicit body segments 1→199, 2→299,
no barycenter substitution. Geometric ICRF XYZ, SSB, km, TDB, corrections NONE;
source_epoch/absolute accuracy null. [API contract](../../docs/COORDINATES.md),
[Horizons evidence](../../docs/SOURCES.md).

The offline solar release uses `solar-registry.sqlite` and 19 additional
`solar-*.bsp` assets delivered through Git LFS. Run `git lfs pull` after updating
an existing checkout. The registry is the bounded source of body identities,
physical parents, explicit segment chains and per-model SHA-256 pins. Ordinary
Docker startup validates and indexes those assets offline. Five earlier
centers continue to use the DE440s file above.

The release report records original NASA/JPL source URLs, exact extracted
byte ranges, checksums, the JUP365 barycenter segment used for JUP347 and
the unchanged SAT480 asset. [Publication evidence](../../docs/reports/solar_system_verified_publication.json)

## Horizons small-body kernels

The source audit of 2026-11-26 selected Ceres (JPL#48, NAIF 20000001),
Pallas (JPL#74, 20000002), Vesta (JPL#36, 20000004) and Hygiea (JPL#129,
20000010). The three import manifests describe the initial publication,
the Hygiea addition and the wider Ceres SPK resource. The replacement
Ceres resource uses the same orbit solution JPL#48. Its native TDB coverage
extends from 1999-01-01 through 2032-01-01. The publication uses the API
interval for all four objects.

The kernels encode Sun-relative positions in km, NAIF frame 1 (J2000/ICRF)
and TDB seconds. The downloaded solutions use DE441 for the Sun. Astroverse
adds the Sun state from the pinned DE440s to produce geometric ICRF/SSB
positions. CSPICE independently evaluated the same compound chain.
Absolute trajectory uncertainty remains unknown. The receipt includes
raw and installed hashes, descriptor intervals and the exact source URLs.
The installed copies clear the requester field in the DAF comments and
preserve the scientific records and descriptors byte for byte.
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
