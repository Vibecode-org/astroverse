"""Compare Earth's frontend orientation with NAIF CSPICE on fixed UTC dates.

Use SpiceyPy 8.4.0 (CSPICE N0067) and a checkout with frontend dependencies.
Obtain the NAIF kernels at the URLs in KERNELS. Pass --base for the accepted
epochs and visual publication from a running stack, or --browser-poses for
an ordered JSON array of at_utc, jd_tdb and quaternion (XYZW) browser samples.
"""

import argparse
from datetime import datetime, timezone
from hashlib import file_digest
import json
from math import atan2, cos, degrees, hypot, isfinite, radians, sin
from pathlib import Path
import sqlite3
from subprocess import run
from urllib.parse import urlencode
from urllib.request import urlopen

import spiceypy as spice

from solar_projection_oracle import angle_rad, rotate, unit


ROOT = Path(__file__).resolve().parents[1]
J2000 = 2_451_545.0
SECONDS_PER_DAY = 86_400.0
AXIS_TOLERANCE_RAD = 1e-6
TIME_TOLERANCE_SEC = 0.001
UNIT_TOLERANCE = 1e-12
REWIND_TOLERANCE_RAD = 1e-12
DATES_UTC = (
    '2000-01-01T12:00:00Z',
    '2010-01-01T06:00:00Z',
    '2024-03-20T03:06:00Z',
    '2026-11-25T12:34:56Z',
    '2026-11-25T18:34:56Z',
    '2026-11-25T12:34:56Z',
)
LAST_EOP_UTC = '2026-11-23T00:00:00Z'
NAIF = 'https://naif.jpl.nasa.gov/pub/naif/generic_kernels'
KERNELS = {
    'pck': (f'{NAIF}/pck/pck00011.tpc', '3dff7b1dbeceaa01f25467767d3fa25816051c85d162d1edf04acb310ee28bb1'),
    'lsk': (f'{NAIF}/lsk/naif0012.tls', '678e32bdb5a744117a467cd9601cd6b373f0e9bc9bbde1371d5eee39600a039b'),
    'itrf93': (f'{NAIF}/pck/earth_000101_270219_261123.bpc', 'cb6d919039ecfca8538990243a006039580374b41b3bf6ce5c93bf4d0e36e8ed'),
}
LOCAL_AXES = {'prime': (1, 0, 0), 'east_90': (0, 0, -1), 'north': (0, 1, 0)}
# Rounded geodetic coordinates serve as repeatable off-axis test directions.
# The separate map check compares independently sourced geographic features to pixels.
TEST_POINTS = {'greenwich': (0.0, 51.48), 'baja': (-112.3, 25.6),
               'hokkaido': (142.65, 43.6), 'madagascar': (45.2, -24.5)}

JS_POSES = """
import { bodyOrientation } from './src/physical/bodyPhysics.js';
let input = '';
for await (const chunk of process.stdin) input += chunk;
const { orientation, dates } = JSON.parse(input);
process.stdout.write(JSON.stringify(dates.map(jd => bodyOrientation(orientation, jd)?.toArray())));
"""


def parse_date(at_utc):
    value = datetime.fromisoformat(at_utc.replace('Z', '+00:00'))
    if value.utcoffset() is None:
        raise ValueError(f'UTC offset required for {at_utc}')
    return value.astimezone(timezone.utc)


def get_json(url):
    with urlopen(url, timeout=12) as response:
        return json.load(response)


def read_model(database, base):
    if base:
        publication = get_json(f'{base}/api/visuals/v1/solar-system')
        earth = next(row for row in publication['objects'] if row['id'] == 'earth' and row['target'] == 399)
        return earth['orientation'], earth['shape']['axes_km'], publication['revision']

    with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True) as db:
        shape, orientation = db.execute("SELECT shape,orientation FROM bodies WHERE id='earth' AND target=399").fetchone()
        revision, = db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()
    return json.loads(orientation), json.loads(shape)['axes_km'], revision


def frame_epoch(base, at_utc):
    frame = get_json(f'{base}/api/positions/v1/sectors/solar:verified?{urlencode({"at": at_utc})}')
    if (frame['version'] != 'positions/1' or frame['input_time_scale'] != 'UTC'
            or parse_date(frame['evaluated_at']) != parse_date(at_utc)
            or not any(row['id'] == 'earth' and row['target'] == 399 and row['status'] == 'computed'
                       for row in frame['objects'])):
        raise ValueError(f'Earth lacks the requested accepted frame at {at_utc}')
    return frame['jd_tdb']


def load_kernel(kind, path):
    url, expected = KERNELS[kind]
    with path.open('rb') as stream:
        actual = file_digest(stream, 'sha256').hexdigest()
    if actual != expected:
        raise ValueError(f'SHA-256 mismatch for {path}: {actual}')
    spice.furnsh(str(path.absolute()))
    return {'url': url, 'sha256': actual}


def local_axis(body_vector):
    x, y, z = body_vector
    return (x, z, -y)


def reference_axes(jd_tdb):
    """CSPICE body-to-J2000 matrix columns in Astroverse render axes."""
    matrix = spice.pxform('IAU_EARTH', 'J2000', (jd_tdb-J2000)*SECONDS_PER_DAY)
    return {key: local_axis(axis) for key, axis in zip(LOCAL_AXES, matrix.T, strict=True)}


def earth_geodetic_local(longitude_deg, latitude_deg, axes_km):
    """Ellipsoid position with the requested east longitude and normal latitude."""
    lon, lat = radians(longitude_deg), radians(latitude_deg)
    a, b, c = axes_km
    normal = (cos(lat)*cos(lon), cos(lat)*sin(lon), sin(lat))
    distance = hypot(a*normal[0], b*normal[1], c*normal[2])
    return local_axis((a*a*normal[0]/distance, b*b*normal[1]/distance, c*c*normal[2]/distance))


def application_poses(orientation, epochs):
    call = run(['node', '--input-type=module', '-e', JS_POSES], cwd=ROOT/'frontend', check=True,
               text=True, capture_output=True, input=json.dumps({'orientation': orientation, 'dates': epochs}))
    return json.loads(call.stdout)


def assess_pose(quaternion, et, earth_axes, high_precision):
    if quaternion is None or len(quaternion) != 4 or not all(isfinite(q) for q in quaternion):
        raise ValueError('expected a finite Earth pose in XYZW order')
    length_error = abs(hypot(*quaternion) - 1.0)
    matrix = spice.pxform('IAU_EARTH', 'J2000', et)
    expected_axes = {key: local_axis(axis) for key, axis in zip(LOCAL_AXES, matrix.T, strict=True)}
    actual_axes = {key: rotate(axis, quaternion) for key, axis in LOCAL_AXES.items()}
    axis_errors = {key: angle_rad(actual, expected_axes[key]) for key, actual in actual_axes.items()}
    expected_points, actual_points, point_errors = {}, {}, {}
    a, _, c = earth_axes
    for name, (lon, lat) in TEST_POINTS.items():
        fixed = spice.georec(radians(lon), radians(lat), 0.0, a, (a-c)/a)
        expected_points[name] = unit(local_axis(matrix @ fixed))
        actual = rotate(earth_geodetic_local(lon, lat, earth_axes), quaternion)
        actual_points[name] = unit(actual)
        point_errors[name] = angle_rad(actual, expected_points[name])

    result = {
        'quaternion_xyzw': quaternion, 'quaternion_unit_error': length_error,
        'cspice_axes_render': expected_axes, 'measured_axes_render': actual_axes, 'axis_error_rad': axis_errors,
        'cspice_point_directions_render': expected_points, 'measured_point_directions_render': actual_points,
        'point_error_rad': point_errors,
        'passed': length_error <= UNIT_TOLERANCE and max(*axis_errors.values(), *point_errors.values()) <= AXIS_TOLERANCE_RAD,
    }
    if high_precision:
        accurate = spice.pxform('ITRF93', 'J2000', et)
        scalar, *vector = spice.m2q(matrix.T @ accurate)
        result['itrf93_diagnostic'] = {
            'rotation_difference_deg': degrees(2*atan2(hypot(*vector), abs(scalar))),
            'axis_difference_deg': {key: degrees(angle_rad(first, second))
                                    for key, first, second in zip(LOCAL_AXES, matrix.T, accurate.T, strict=True)},
            'point_displacement_km': {
                name: float(hypot(*((matrix-accurate) @ spice.georec(radians(lon), radians(lat), 0.0, a, (a-c)/a))))
                for name, (lon, lat) in TEST_POINTS.items()},
        }
    return result


def verify(args):
    kernel_paths = {'pck': args.pck, 'lsk': args.lsk}
    if args.itrf93:
        kernel_paths['itrf93'] = args.itrf93
    kernels = {kind: load_kernel(kind, path) for kind, path in kernel_paths.items()}
    base = args.base.rstrip('/') if args.base else None
    orientation, axes_km, visual_revision = read_model(args.database, base)
    shell = spice.bodvrd('EARTH', 'RADII', 3)[1]
    if (orientation['frame'] != 'IAU_EARTH' or orientation['source_id'] != 'naif-pck00011'
            or orientation['accuracy_deg'] is not None or list(shell) != list(axes_km)):
        raise ValueError('visual publication disagrees with the pinned Earth orientation contract')

    utc_ets = [spice.str2et(at) for at in DATES_UTC]
    if args.browser_poses:
        observed = json.loads(args.browser_poses.read_text())
        if [parse_date(row['at_utc']) for row in observed] != [parse_date(date) for date in DATES_UTC]:
            raise ValueError(f'browser accepted dates must be {DATES_UTC}')
        epochs = [row['jd_tdb'] for row in observed]
        quaternions = [row['quaternion'] for row in observed]
        mode = 'browser accepted scene'
    else:
        epochs = [frame_epoch(base, at) for at in DATES_UTC] if base else [J2000+et/SECONDS_PER_DAY for et in utc_ets]
        quaternions = application_poses(orientation, epochs)
        mode = 'Node frontend using HTTP accepted epochs' if base else 'Node frontend using CSPICE-derived TDB epochs'

    rows = []
    for date, utc_et, jd, quaternion in zip(DATES_UTC, utc_ets, epochs, quaternions, strict=True):
        et = (jd-J2000)*SECONDS_PER_DAY
        utc_delta = et - utc_et
        pose = assess_pose(quaternion, et, axes_km, args.itrf93)
        row = {'at_utc': date, 'jd_tdb': jd, 'accepted_minus_cspice_et_seconds': utc_delta, **pose}
        if args.itrf93:
            row['itrf93_diagnostic']['eop_status'] = 'observed' if date <= LAST_EOP_UTC else 'predicted'
        row['passed'] &= abs(utc_delta) <= TIME_TOLERANCE_SEC
        rows.append(row)
    origin, forward, rewind = rows[-3:]
    actual = [row['measured_axes_render']['prime'] for row in (origin, forward, rewind)]
    oracle = [row['cspice_axes_render']['prime'] for row in (origin, forward)]
    motion_error = abs(angle_rad(*oracle) - angle_rad(*actual[:2]))
    rewind_error = max(angle_rad(origin['measured_axes_render'][key], rewind['measured_axes_render'][key])
                       for key in LOCAL_AXES)
    repeated_epoch = origin['jd_tdb'] == rewind['jd_tdb']
    return {
        'passed': all(row['passed'] for row in rows) and motion_error <= AXIS_TOLERANCE_RAD
        and rewind_error <= REWIND_TOLERANCE_RAD and repeated_epoch,
        'mode': mode, 'visual_revision': visual_revision, 'frame': 'IAU_EARTH', 'inertial_frame': 'J2000/ICRF',
        'model_accuracy_deg': None, 'shape_axes_km': axes_km, 'toolkit': spice.tkvrsn('TOOLKIT'),
        'kernels': kernels,
        'references': {
            'pxform': 'https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/cspice/pxform_c.html',
            'model_limits': 'https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/req/frames.html',
            'itrf93_comment': f'{NAIF}/pck/earth_000101_270219_261123.cmt',
        },
        'limitations': 'CSPICE IAU_EARTH checks agreement with the generic text PCK. Earth orientation '
        'in that model lacks measured UT1 and EOP corrections, including nutation and polar motion. '
        'ITRF93 differences are sampled diagnostics of model differences, with predictions after the '
        'last EOP datum. The regression thresholds do not represent absolute geolocation accuracy.',
        'thresholds': {'axis_and_test_point_rad': AXIS_TOLERANCE_RAD, 'utc_et_seconds': TIME_TOLERANCE_SEC,
                       'quaternion_unit_error': UNIT_TOLERANCE, 'rewind_axes_rad': REWIND_TOLERANCE_RAD},
        'test_points_lon_lat_deg': TEST_POINTS,
        'six_hour_prime_motion_deg': {'actual': degrees(angle_rad(*actual[:2])), 'cspice': degrees(angle_rad(*oracle))},
        'six_hour_prime_motion_error_rad': motion_error, 'rewind_axes_error_rad': rewind_error,
        'rewind_repeated_epoch': repeated_epoch, 'rows': rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pck', required=True, type=Path)
    parser.add_argument('--lsk', required=True, type=Path)
    parser.add_argument('--itrf93', type=Path)
    parser.add_argument('--database', type=Path, default=ROOT/'data/visual/solar-visuals.sqlite')
    parser.add_argument('--base', help='optional HTTP base URL for visual revision and accepted epochs')
    parser.add_argument('--browser-poses', type=Path)
    args = parser.parse_args()
    try:
        report = verify(args)
    finally:
        spice.kclear()
    print(json.dumps(report, indent=2, allow_nan=False))
    if not report['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
