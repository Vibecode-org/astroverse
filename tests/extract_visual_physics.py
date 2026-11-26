"""Build the pinned visual metadata input and optional independent CSPICE fixture."""

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path


PCK_ID = "naif-pck00011"
PCK_URL = "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/pck/pck00011.tpc"
PCK_SHA256 = "3dff7b1dbeceaa01f25467767d3fa25816051c85d162d1edf04acb310ee28bb1"
REFERENCE_EPOCHS_TDB = [2451544.5, 2451545.0, 2455197.75, 2461344.5, 2462502.499]
AXIS_TOLERANCE_RAD = 1e-6
SOLAR_REGISTRY = Path(__file__).resolve().parents[1] / "data/ephemeris/solar-registry.sqlite"


def source(source_id, title, url, revision, notes, sha256=None):
    return dict(id=source_id, title=title, url=url, revision=revision,
                sha256=sha256, license=None, notes=notes)


SOURCES = [
    source(PCK_ID, "NAIF generic text PCK pck00011", PCK_URL, "2022-12-27",
           "Reference ellipsoids and full generic IAU body orientation series in J2000/TDB. "
           "Earth uses generic IAU_EARTH without measured UT1 or polar motion. Lunar orientation "
           "includes the PCK terms and uses IAU_MOON. Giant-planet cloud patterns drift in the "
           "reference frames, and solar rotation varies with latitude. Small-body spheres in "
           "the PCK may approximate size estimates in the cited reference.", PCK_SHA256),
    source("jpl-ssd-planet-physical", "JPL SSD Planetary Physical Parameters",
           "https://ssd.jpl.nasa.gov/planets/phys_par.html", "retrieved 2026-11-23",
           "Pinned values from the volumetric mean radius, V(1,0), and geometric albedo columns."),
    source("jpl-ssd-satellite-physical", "JPL SSD Planetary Satellite Physical Parameters",
           "https://ssd.jpl.nasa.gov/sats/phys_par/", "retrieved 2026-11-23",
           "Pinned volumetric mean radii from the satellite table."),
    source("nasa-nssdc-moon-fact", "NASA NSSDC Moon Fact Sheet",
           "https://nssdc.gsfc.nasa.gov/planetary/factsheet/moonfact.html", "retrieved 2026-11-23",
           "Pinned visual geometric albedo and V(1,0)."),
    source("nasa-nssdc-jovian-fact", "NASA NSSDC Jovian Satellite Fact Sheet",
           "https://nssdc.gsfc.nasa.gov/planetary/factsheet/joviansatfact.html", "retrieved 2026-11-23",
           "Pinned visual geometric albedos of selected Jovian satellites."),
    source("nasa-nssdc-saturnian-fact", "NASA NSSDC Saturnian Satellite Fact Sheet",
           "https://nssdc.gsfc.nasa.gov/planetary/factsheet/saturniansatfact.html", "retrieved 2026-11-23",
           "Pinned visual geometric albedos of selected Saturnian satellites."),
    source("nasa-nssdc-uranian-fact", "NASA NSSDC Uranian Satellite Fact Sheet",
           "https://nssdc.gsfc.nasa.gov/planetary/factsheet/uraniansatfact.html", "retrieved 2026-11-23",
           "Pinned visual geometric albedos of the five major Uranian satellites."),
    source("nasa-nssdc-neptunian-fact", "NASA NSSDC Neptunian Satellite Fact Sheet",
           "https://nssdc.gsfc.nasa.gov/planetary/factsheet/neptuniansatfact.html", "retrieved 2026-11-23",
           "Pinned visual geometric albedos of selected Neptunian satellites."),
    source("iau-2015-b3", "IAU 2015 Resolution B3 Nominal Conversion Constants",
           "https://www.iau.org/static/resolutions/IAU2015_English.pdf", "2015 B3",
           "Nominal solar photospheric radius and bolometric luminosity."),
]

# Values transcribed from the source-specific columns cited above. V(1,0) is the
# V magnitude at one AU observer and solar distances and zero phase angle.
PLANETS = {
    "mercury": (199, 2439.4, 0.106, -0.60),
    "venus": (299, 6051.8, 0.65, -4.47),
    "earth": (399, 6371.0084, 0.367, -3.86),
    "mars": (499, 3389.50, 0.150, -1.52),
    "jupiter": (599, 69911, 0.52, -9.40),
    "saturn": (699, 58232, 0.47, -8.88),
    "uranus": (799, 25362, 0.51, -7.19),
    "neptune": (899, 24622, 0.41, -6.87),
}
SATELLITE_MEAN_RADII = {
    301: 1737.4, 401: 11.08, 402: 6.2,
    501: 1821.49, 502: 1560.80, 503: 2631.20, 504: 2410.30, 505: 83.50,
    506: 85.00, 514: 49.30, 515: 8.20, 516: 21.50,
    601: 198.20, 602: 252.10, 603: 531.10, 604: 561.40, 605: 763.50,
    606: 2574.76, 607: 135.00, 608: 734.30, 609: 106.50, 610: 89.2,
    611: 58.2, 612: 18.0, 615: 15.1, 616: 43.1, 617: 40.6, 618: 14.0,
    701: 578.9, 702: 584.7, 703: 788.9, 704: 761.4, 705: 235.8,
    801: 1352.60, 802: 170.00, 803: 29.00, 804: 40.00, 805: 74.00,
    806: 79.00, 807: 96.00, 808: 208.00,
}
SATELLITE_ALBEDOS = {
    "nasa-nssdc-moon-fact": {301: 0.12},
    "nasa-nssdc-jovian-fact": {501: 0.62, 502: 0.68, 503: 0.44, 504: 0.19,
                              505: 0.09, 514: 0.05, 515: 0.10, 516: 0.06},
    "nasa-nssdc-saturnian-fact": {601: 0.6, 602: 1.0, 603: 0.8, 604: 0.7,
                                  605: 0.7, 606: 0.22, 607: 0.3},
    "nasa-nssdc-uranian-fact": {701: 0.39, 702: 0.21, 703: 0.27, 704: 0.23, 705: 0.32},
    "nasa-nssdc-neptunian-fact": {801: 0.72, 802: 0.16, 803: 0.07, 804: 0.09,
                                   805: 0.09, 806: 0.08, 807: 0.09, 808: 0.10, 814: 0.10},
}


def pck_variables(pck_path):
    raw = pck_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PCK_SHA256:
        raise ValueError(f"Incorrect SHA-256 for {pck_path}; expected {PCK_SHA256}")
    # Text sections include superseded examples. Only \begindata statements
    # populate the SPICE kernel pool, and the last assignment takes precedence.
    sections = re.split(r"^\s*\\begin(data|text)\s*$", raw.decode("ascii"), flags=re.M)
    variables = {}
    for section_kind, section in zip(sections[1::2], sections[2::2]):
        if section_kind != "data":
            continue
        for key, value in re.findall(r"^\s*(BODY\w+)\s*=\s*(\([^)]*\)|[^\n]+)", section, re.M):
            numbers = value.strip().strip("()").replace(",", " ").split()
            variables[key] = [float(n.replace("D", "E")) for n in numbers]
    return variables


def pck_orientation(variables, body_name, target):
    body_key = f"BODY{target}"
    base = {field: variables.get(f"{body_key}_{key}") for field, key in (
        ("pole_ra_deg", "POLE_RA"), ("pole_dec_deg", "POLE_DEC"), ("prime_meridian_deg", "PM"),
    )}
    if any(coefficients is None for coefficients in base.values()):
        return None
    system_key = f"BODY{target // 100}"
    phase_fields = {
        "phase_ra_deg": variables.get(f"{body_key}_NUT_PREC_RA", []),
        "phase_dec_deg": variables.get(f"{body_key}_NUT_PREC_DEC", []),
        "phase_meridian_deg": variables.get(f"{body_key}_NUT_PREC_PM", []),
    }
    phase_count = max(map(len, phase_fields.values()))
    stride = int(variables.get(f"{system_key}_MAX_PHASE_DEGREE", [1])[0]) + 1
    phase_coefficients = variables.get(f"{system_key}_NUT_PREC_ANGLES", [])
    if phase_count * stride > len(phase_coefficients) or len(phase_coefficients) % stride:
        raise ValueError(f"Missing or malformed PCK phases for {body_name}")
    phases = [phase_coefficients[index:index + stride] for index in range(0, phase_count * stride, stride)]
    return dict(kind="iau_pck", frame=f"IAU_{body_name.upper()}", **base,
                phase_angles_deg=phases, **phase_fields, source_id=PCK_ID, accuracy_deg=None)


def visual_row(variables, body_id, body_name, target, radius=None, size_source=None,
               albedo=None, absolute_v_mag=None, luminosity_w=None, photometry_source=None):
    axes = variables.get(f"BODY{target}_RADII")
    return dict(
        id=body_id, target=target,
        shape=dict(kind="ellipsoid", axes_km=axes, source_id=PCK_ID) if axes else None,
        size=dict(mean_radius_km=radius, source_id=size_source) if radius is not None else None,
        orientation=pck_orientation(variables, body_name, target),
        photometry=dict(geometric_albedo=albedo, absolute_v_mag=absolute_v_mag,
                        luminosity_w=luminosity_w, source_id=photometry_source) if photometry_source else None,
    )


def extract(pck_path, registry_path):
    variables = pck_variables(pck_path)
    objects = [visual_row(variables, "sun", "Sun", 10, 695700, "iau-2015-b3",
                          luminosity_w=3.828e26, photometry_source="iau-2015-b3")]
    objects.extend(visual_row(variables, body_id, body_id, target, radius, "jpl-ssd-planet-physical",
                              albedo, magnitude, photometry_source="jpl-ssd-planet-physical")
                   for body_id, (target, radius, albedo, magnitude) in PLANETS.items())
    uri = registry_path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        registry = [json.loads(payload) for (payload,) in db.execute("SELECT payload FROM bodies ORDER BY ordinal")]
    moon_albedos = {target: (albedo, source_id) for source_id, values in SATELLITE_ALBEDOS.items()
                   for target, albedo in values.items()}
    for moon in registry:
        if moon["kind"] != "moon":
            continue
        target = moon["target"]
        albedo, albedo_source = moon_albedos.get(target, (None, None))
        naif_name = "Moon" if target == 301 else moon["name"]
        row = visual_row(variables, moon["id"], naif_name, target,
                         SATELLITE_MEAN_RADII.get(target), "jpl-ssd-satellite-physical",
                         albedo, -0.08 if target == 301 else None, photometry_source=albedo_source)
        if any(row[key] for key in ("shape", "size", "orientation", "photometry")):
            objects.append(row)
    mandatory_targets = {10, 199, 299, 399, 499, 599, 699, 799, 899, 301, 501, 502, 503, 504}
    complete_targets = {row["target"] for row in objects
                        if all(row[key] for key in ("shape", "size", "orientation", "photometry"))}
    if not mandatory_targets <= complete_targets:
        raise ValueError("Missing sourced models for the Sun, planets, Moon or Galileans")
    return dict(sources=SOURCES, objects=objects)


def cspice_fixture(pck_path, objects):
    import spiceypy as spice

    fixture_objects = []
    spice.furnsh(str(pck_path))
    try:
        for row in objects:
            orientation = row["orientation"]
            axes_km = None
            if row["shape"]:
                _, kernel_axes = spice.bodvcd(row["target"], "RADII", 3)
                axes_km = kernel_axes.tolist()
                if row["shape"]["axes_km"] != axes_km:
                    raise ValueError(f"Extracted axes differ from the CSPICE kernel pool for {row['id']}")
            if orientation:
                icrf_axes = [spice.pxform(orientation["frame"], "J2000", (day - 2451545.0) * 86400).T.tolist()
                             for day in REFERENCE_EPOCHS_TDB]
                fixture_objects.append(dict(id=row["id"], orientation=orientation, axes_km=axes_km,
                                            icrf_axes=icrf_axes))
    finally:
        spice.kclear()
    return dict(cspice=spice.tkvrsn("TOOLKIT"), spiceypy=spice.__version__,
                source=PCK_URL, pck_sha256=PCK_SHA256, axis_tolerance_rad=AXIS_TOLERANCE_RAD,
                jd_tdb=REFERENCE_EPOCHS_TDB, objects=fixture_objects)


def write_cspice_fixture(output, fixture):
    # Keep each generated body's vectors together for diffs and inspection.
    objects = fixture.pop("objects")
    header = json.dumps(fixture, indent=2, allow_nan=False).removesuffix("\n}")
    rows = ",\n".join("    " + json.dumps(row, separators=(",", ":"), allow_nan=False) for row in objects)
    output.write_text(header + ',\n  "objects": [\n' + rows + "\n  ]\n}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pck", type=Path, help=f"Pinned source from {PCK_URL}")
    parser.add_argument("output", type=Path, help="Input JSON path for visual DB preparation")
    parser.add_argument("--registry", type=Path, default=SOLAR_REGISTRY, help="Immutable solar registry")
    parser.add_argument("--cspice-fixture", type=Path, help="Optional reference fixture; requires SpiceyPy 8.4.0")
    args = parser.parse_args()
    payload = extract(args.pck, args.registry)
    args.output.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    if args.cspice_fixture:
        write_cspice_fixture(args.cspice_fixture, cspice_fixture(args.pck, payload["objects"]))


if __name__ == "__main__":
    main()
