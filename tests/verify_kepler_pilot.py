"""Measure an experimental two-body model against geometric Horizons vectors."""

import argparse
from contextlib import closing
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode
from urllib.request import urlopen

from data.kepler import position_km
from data.orbit_catalog import FORMAT, read_metadata


ENDPOINT = "https://ssd.jpl.nasa.gov/api/horizons.api"
OFFSETS_DAYS = (-1826, -365, -180, -30, 0, 30, 180, 365, 1826)
ELEMENTS = ("epoch", "a", "e", "i", "om", "w", "ma", "n")
MAX_BODIES = 24


def horizons(pdes, orbit_id, epochs):
    params = {
        "format": "json", "COMMAND": f"'{pdes};'", "CENTER": "500@10",
        "EPHEM_TYPE": "VECTORS", "REF_SYSTEM": "ICRF", "REF_PLANE": "ECLIPTIC",
        "OUT_UNITS": "KM-S", "VEC_CORR": "NONE", "VEC_TABLE": "1", "CSV_FORMAT": "YES",
        "TIME_TYPE": "TDB", "TLIST_TYPE": "JD",
        "TLIST": " ".join(f"'{jd:.9f}'" for jd in epochs),
    }
    url = ENDPOINT + "?" + urlencode(params, quote_via=quote)
    with urlopen(url, timeout=30) as reply:
        raw = reply.read(128 * 1024 + 1)
    if len(raw) > 128 * 1024:
        raise ValueError("Horizons response exceeds byte budget")
    document = json.loads(raw)
    signature = document.get("signature", {})
    if (signature.get("source") != "NASA/JPL Horizons API"
            or signature.get("version") not in {"1.2", "1.3"} or document.get("error")):
        raise ValueError("Unexpected Horizons response")
    result = document["result"]
    head, start, tail = result.partition("$$SOE")
    table, stop, _ = tail.partition("$$EOE")
    solution = re.fullmatch(r"(?:JPL )?(\d+)", orbit_id)
    if (not start or not stop or solution is None
            or not re.search(rf"^Target body name:\s+{pdes}\s+.*\{{source: JPL#{solution[1]}\}}", head, re.M)
            or not re.search(r"^Center body name:\s+Sun \(10\)", head, re.M)
            or not re.search(r"^Center-site name:\s+BODY CENTER\s*$", head, re.M)
            or not re.search(r"^Output type\s*:\s*GEOMETRIC cartesian states\s*$", head, re.M)
            or not re.search(r"^Reference frame\s*:\s*Ecliptic of J2000\.0", head, re.M)
            or not re.search(r"^Output units\s*:\s*KM-S\s*$", head, re.M) or "JDTDB," not in head):
        raise ValueError(f"Horizons target, orbit solution or coordinate contract mismatch for {pdes}")
    vectors = []
    for row in csv.reader(table.strip().splitlines()):
        jd = float(row[0])
        xyz = tuple(float(row[index]) for index in (2, 3, 4))
        if not all(map(math.isfinite, xyz)):
            raise ValueError("Nonfinite Horizons vector")
        vectors.append((jd, xyz))
    if [jd for jd, _ in vectors] != epochs:
        raise ValueError("Unexpected Horizons epochs")
    return url, sha256(raw).hexdigest(), vectors


def check(database):
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        source = read_metadata(db)
        if source.get("format") != FORMAT:
            raise ValueError("Expected an SBDB overview catalog")
        rows = db.execute("""
            SELECT * FROM orbits WHERE status='modeled' ORDER BY spkid LIMIT ?
        """, (MAX_BODIES + 1,)).fetchall()
    if not 0 < len(rows) <= MAX_BODIES:
        raise ValueError(f"Prepare a sample of 1–{MAX_BODIES} modeled asteroids")
    bodies, errors = [], {offset: [] for offset in OFFSETS_DAYS}
    for row in rows:
        if not re.fullmatch(r"[1-9][0-9]{0,8}", row["pdes"]):
            raise ValueError("The pilot uses numbered asteroids")
        elements = {key: row[key] for key in ELEMENTS}
        epochs = [elements["epoch"] + offset for offset in OFFSETS_DAYS]
        url, digest, vectors = horizons(row["pdes"], row["orbit_id"], epochs)
        comparisons = []
        for offset, (jd, reference) in zip(OFFSETS_DAYS, vectors, strict=True):
            actual = position_km(jd_tdb=jd, **elements)
            error = math.dist(actual, reference)
            errors[offset].append(error)
            comparisons.append({"jd_tdb": jd, "reference_km": reference, "kepler_km": actual, "error_km": error})
        bodies.append({"pdes": row["pdes"], "spkid": row["spkid"], "orbit_id": row["orbit_id"],
                       "elements": elements, "horizons_url": url, "horizons_sha256": digest, "vectors": comparisons})
        print(f"MPC {row['pdes']}: {len(vectors)} vectors, max {max(v['error_km'] for v in comparisons):,.0f} km",
              flush=True)
    return {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": "SBDB osculating elements, two-body propagation",
        "coordinates": {"frame": "J2000 IAU76/80 ecliptic", "origin": "Sun center", "unit": "km", "time_scale": "TDB"},
        "sbdb": source,
        "max_error_km_by_offset_days": {offset: max(values) for offset, values in errors.items()},
        "bodies": bodies,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists() or args.report.is_symlink():
        parser.error("--report requires a new file")
    with TemporaryDirectory(dir=args.report.parent) as temp:
        staged = Path(temp) / "report.json"
        report = check(args.database)
        staged.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
        # Publish atomically and never replace a file created during the queries.
        args.report.hardlink_to(staged)


if __name__ == "__main__":
    main()
