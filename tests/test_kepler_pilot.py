"""Offline checks for the independent Horizons comparison tool."""

from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from data.orbit_catalog import build_catalog, FIELDS, SIGNATURE
from tests import verify_kepler_pilot as pilot


HEADER = """Target body name: 1 Ceres (A801 AA) {source: JPL#48}
Center body name: Sun (10) {source: DE441}
Center-site name: BODY CENTER
Output units    : KM-S
Output type     : GEOMETRIC cartesian states
Reference frame : Ecliptic of J2000.0
JDTDB, Calendar Date, X, Y, Z,
$$SOE
2461200.5, example, 1, 2, 3,
$$EOE"""


def response(result):
    return BytesIO(json.dumps({
        "signature": {"source": "NASA/JPL Horizons API", "version": "1.3"},
        "result": result,
    }).encode())


class PilotTest(unittest.TestCase):
    def test_compare_only_matching_solutions_and_geometric_vectors(self):
        with patch.object(pilot, "urlopen", return_value=response(HEADER)):
            _, _, vectors = pilot.horizons("1", "JPL 48", [2461200.5])
            self.assertEqual(vectors, [(2461200.5, (1, 2, 3))])
        for before, after in (("JPL#48", "JPL#49"), ("1 Ceres", "11 Example"),
                              ("Sun (10)", "Earth (399)"), ("BODY CENTER", "Station"),
                              ("KM-S", "AU-D"), ("GEOMETRIC", "APPARENT"),
                              ("Ecliptic of J2000.0", "ICRF"), ("JDTDB", "JDUT"),
                              ("2461200.5", "2461201.5"), (", 3,", ", NaN,")):
            with self.subTest(field=before), patch.object(
                    pilot, "urlopen", return_value=response(HEADER.replace(before, after))):
                with self.assertRaises(ValueError):
                    pilot.horizons("1", "48", [2461200.5])

    def test_report_does_not_replace_input_or_existing_files(self):
        with TemporaryDirectory() as folder, patch.object(pilot, "check") as check:
            db = Path(folder) / "pilot.sqlite"
            db.write_bytes(b"original")
            alias = db.with_suffix(".json")
            alias.hardlink_to(db)
            for path in (db, alias):
                with patch("sys.argv", ["pilot", str(db), "--report", str(path)]), \
                        redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    pilot.main()
            check.assert_not_called()
            self.assertEqual(db.read_bytes(), b"original")

    def test_full_report_from_a_synthetic_circular_orbit(self):
        with TemporaryDirectory() as folder:
            source, db, report = (Path(folder) / name for name in ("source", "db", "report"))
            source.write_text(json.dumps({
                "signature": SIGNATURE, "fields": FIELDS, "count": 1,
                "data": [[20000001, "1", "48", 2461200.5, "J2000", 1, 0, 0, 0, 0, 0, 1]],
            }))
            build_catalog(source, db)
            rows = [(2461200.5 + days, (149597870.7, 0., 0.)) for days in pilot.OFFSETS_DAYS]
            with patch("sys.argv", ["pilot", str(db), "--report", str(report)]), \
                    patch.object(pilot, "horizons", return_value=("fixture", "digest", rows)), \
                    redirect_stdout(StringIO()):
                pilot.main()
            result = json.loads(report.read_text())
            self.assertEqual(result["sbdb"]["modeled"], 1)
            self.assertEqual(result["max_error_km_by_offset_days"]["0"], 0)
            self.assertGreater(result["max_error_km_by_offset_days"]["30"], 0)
