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
