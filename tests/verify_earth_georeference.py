"""Compare the published Earth JPEG against independent WGS 84 coastline geometry."""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
from zipfile import ZipFile


MANIFEST = Path(__file__).resolve().parents[1] / 'data/visual/surface-sources.json'
COASTLINE_URL = 'https://naturalearth.s3.amazonaws.com/10m_physical/ne_10m_coastline.zip'
COASTLINE_SHA256 = 'bfa04cdbcbef07ef90dfca1dabb48062eca29900a113df0f389303e255484017'
COASTLINE_MEMBER = 'ne_10m_coastline.shp'
WIDTH, HEIGHT = 2048, 1024
PIXELS_PER_DEGREE = WIDTH / 360
TOLERANCE_DEG = 0.5
MIN_COASTLINE_PX = 16
MIN_PEAK_RATIO = 1.05

# Each window bounds a named feature rather than individual hand-picked pixels.
# The diagnostics retain ambiguous or undersampled comparisons from candidate selection.
CONTROLS = {
    'Baja California peninsula': (-116, 22, -108.5, 29.2),
    'Iberian Atlantic capes': (-10, 36.5, -8.1, 38.5),
    'Senegal Cape Verde Peninsula': (-18.4, 13.9, -16.4, 15.9),
    'Hokkaido': (139.1, 41.1, 146.2, 46.1),
    'Cape York Peninsula': (141.2, -13.3, 144.6, -10.3),
    'Southwestern Australia': (113.1, -35.6, 118.7, -31.2),
    'Southern Madagascar': (42.8, -26, 47.6, -23),
    'Cape Agulhas': (17.5, -36.1, 22.5, -33.1),
    'Fiji Viti Levu': (176.8, -18.7, 179, -16.9),
    'New Zealand East Cape': (176.7, -39.3, 179, -36.5),
    'Aleutian Tanaga and Adak': (-179.5, 50.9, -175.5, 52.2),
    'Southern Wrangel Island': (-180, 70.75, -177, 71.4),
    'Chukotka coast east of antimeridian': (-179.95, 63.2, -175, 66),
    'Quebec Gaspé Peninsula': (-67, 47.9, -63.8, 49.8),
}
HELD_OUT = {
    'Anadyr Bay west of antimeridian': (176.5, 62, 179.95, 64.1),
    'Fiji Vanua Levu and Taveuni west': (178.6, -17.3, 180, -16),
    'Denmark Skagen': (8, 56.65, 11, 58),
    'Sri Lanka southern tip': (79.4, 5.5, 82.1, 7.3),
}
DIAGNOSTICS = {
    'Chukotka coast west of antimeridian': (175, 63.2, 179.95, 66.5),
    'Northern Wrangel Island': (-180, 71.2, -176.75, 71.8),
    'Northern Chukotka Vankarem': (176, 66.5, 179.95, 69),
    'Fiji Taveuni east of antimeridian': (-180, -17.2, -179.65, -16.5),
}


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def source_registration(path):
    data = path.read_bytes()
    order = {b'II': '<', b'MM': '>'}[data[:2]]
    signature, directory = struct.unpack_from(order + 'HI', data, 2)
    if signature != 42:
        raise ValueError('expected a standard GeoTIFF')
    formats = {256: 'H', 257: 'H', 33550: 'd', 33922: 'd', 34735: 'H'}
    tags = {}
    for entry in range(struct.unpack_from(order + 'H', data, directory)[0]):
        offset = directory + 2 + entry * 12
        tag, _, count, location = struct.unpack_from(order + 'HHII', data, offset)
        if tag in formats:
            values = order + formats[tag] * count
            tags[tag] = struct.unpack_from(values, data, offset + 8 if struct.calcsize(values) <= 4 else location)
    dimensions = [tags[256][0], tags[257][0]]
    east, south, _ = tags[33550]
    column, row, _, west, north, _ = tags[33922]
    geokeys = {}
    key_directory = tags[34735]
    for offset in range(4, len(key_directory), 4):
        key, location, count, value = key_directory[offset:offset + 4]
        if location == 0 and count == 1:
            geokeys[key] = value
    bounds = [west, north - south * dimensions[1], west + east * dimensions[0], north]
    if (dimensions != [5400, 2700] or column != 0 or row != 0 or east <= 0 or south <= 0
            or [geokeys.get(key) for key in (1024, 1025, 2048, 2054)] != [2, 1, 4326, 9102]
            or any(abs(value - target) > 1e-6 for value, target in zip(bounds, (-180, -90, 180, 90)))):
        raise ValueError('unexpected GeoTIFF projection or world extent')
    return {'dimensions_px': dimensions, 'epsg': 4326, 'raster_type': 'PixelIsArea',
            'bounds_west_south_east_north_deg': bounds, 'pixel_scale_deg': [east, south]}


def coastlines(archive):
    with ZipFile(archive) as source:
        data = source.read(COASTLINE_MEMBER)
    offset = 100
    while offset < len(data):
        _, length = struct.unpack_from('>2i', data, offset)
        start = offset + 8
        offset = start + 2 * length
        kind, parts, points = struct.unpack_from('<i32x2i', data, start)
        if kind != 3:
            raise ValueError('expected Natural Earth coastline polylines')
        indexes = (*struct.unpack_from(f'<{parts}i', data, start + 44), points)
        first_point = start + 44 + 4 * parts
        coordinates = tuple(struct.iter_unpack('<2d', data[first_point:first_point + 16 * points]))
        for first, last in zip(indexes, indexes[1:]):
            yield coordinates[first:last]


def coastline_samples(archive, windows):
    samples = defaultdict(list)
    for line in coastlines(archive):
        for (lon, lat), (next_lon, next_lat) in zip(line, line[1:]):
            dx = (next_lon - lon) * PIXELS_PER_DEGREE
            dy = (lat - next_lat) * PIXELS_PER_DEGREE
            length = math.hypot(dx, dy)
            if not 0 < length < WIDTH / 2:
                continue
            steps = math.ceil(length / 0.5)
            for step in range(steps):
                t = (step + 0.5) / steps
                sample_lon = lon + (next_lon - lon) * t
                sample_lat = lat + (next_lat - lat) * t
                for name, (west, south, east, north) in windows.items():
                    if west <= sample_lon <= east and south <= sample_lat <= north:
                        samples[name].append(((sample_lon + 180) * PIXELS_PER_DEGREE - 0.5,
                                              (90 - sample_lat) * PIXELS_PER_DEGREE - 0.5,
                                              -dy / length, dx / length, length / steps))
    return samples


def rgb_image(path, edits=()):
    dimensions = subprocess.check_output(['magick', 'identify', '-format', '%w %h', str(path)], text=True)
    if dimensions != f'{WIDTH} {HEIGHT}':
        raise ValueError(f'expected {WIDTH}×{HEIGHT} image: {path}')
    return subprocess.check_output(['magick', str(path), *edits, '-depth', '8', 'rgb:-'])


def rgb_at(rgb, x, y):
    ix, iy = math.floor(x), math.floor(y)
    fx, fy = x - ix, y - iy
    a = (iy * WIDTH + ix % WIDTH) * 3
    b = (iy * WIDTH + (ix + 1) % WIDTH) * 3
    c, d = a + WIDTH * 3, b + WIDTH * 3
    return tuple((1 - fy) * ((1 - fx) * rgb[a + i] + fx * rgb[b + i])
                 + fy * ((1 - fx) * rgb[c + i] + fx * rgb[d + i]) for i in range(3))


def measure(rgb, coast, bounds):
    length = sum(weight for _, _, _, _, weight in coast)
    if length < MIN_COASTLINE_PX:
        return {'status': 'unresolved', 'coastline_length_px': round(length, 3)}

    def contrast(dx, dy):
        summed = 0
        for x, y, nx, ny, weight in coast:
            a = rgb_at(rgb, x + dx + 0.7 * nx, y + dy + 0.7 * ny)
            b = rgb_at(rgb, x + dx - 0.7 * nx, y + dy - 0.7 * ny)
            summed += math.dist(a, b) * weight
        return summed / length

    coarse = [(contrast(dx, dy), dx, dy) for dx in range(-5, 6) for dy in range(-5, 6)]
    _, cx, cy = max(coarse)
    peak, dx, dy = max(
        (contrast(cx + i / 10, cy + j / 10), cx + i / 10, cy + j / 10)
        for i in range(-7, 8) for j in range(-7, 8)
    )
    off_peak = max(score for score, x, y in coarse
                   if max(abs(x - dx), abs(y - dy)) > TOLERANCE_DEG * PIXELS_PER_DEGREE)
    ratio = peak / off_peak if off_peak else None
    lon_error, lat_error = dx / PIXELS_PER_DEGREE, -dy / PIXELS_PER_DEGREE
    west, south, east, north = bounds
    center_x = ((west + east) / 2 + 180) * PIXELS_PER_DEGREE - 0.5
    center_y = (90 - (south + north) / 2) * PIXELS_PER_DEGREE - 0.5
    x, y = min(((x, y) for x, y, _, _, _ in coast),
               key=lambda point: math.dist(point, (center_x, center_y)))
    return {
        'status': ('passed' if ratio is not None and ratio >= MIN_PEAK_RATIO
                   and max(abs(lon_error), abs(lat_error)) <= TOLERANCE_DEG else 'diagnostic_mismatch'),
        'coastline_length_px': round(length, 3),
        'reference_lon_lat_deg': [round((x + 0.5) / PIXELS_PER_DEGREE - 180, 6),
                                  round(90 - (y + 0.5) / PIXELS_PER_DEGREE, 6)],
        'expected_xy_px': [round(x, 3), round(y, 3)],
        'fit_delta_lon_lat_deg': [round(lon_error, 5), round(lat_error, 5)],
        'zero_offset_contrast': round(contrast(0, 0), 3),
        'peak_contrast': round(peak, 3),
        'peak_to_outside_tolerance_contrast_ratio': round(ratio, 3) if ratio is not None else None,
    }


def verify(source, image, coastline, negative_controls=False):
    manifest = json.loads(MANIFEST.read_text())
    surface = next(row['surface'] for row in manifest['objects'] if row['id'] == 'earth')
    provenance = next(row for row in manifest['sources'] if row['id'] == surface['source_id'])
    for path, expected in ((source, provenance['sha256']), (image, surface['sha256']), (coastline, COASTLINE_SHA256)):
        if sha256(path) != expected:
            raise ValueError(f'checksum mismatch: {path}')

    grid = source_registration(source)
    registration = surface['registration']
    if registration != {'frame': 'EPSG_4326', 'longitude_direction': 'east', 'longitude_at_u0_deg': -180,
                        'latitude_type': 'planetographic', 'north_at_top': True, 'accuracy_deg': None}:
        raise ValueError('surface registration does not match the verified GeoTIFF grid')
    windows = CONTROLS | HELD_OUT | DIAGNOSTICS
    samples = coastline_samples(coastline, windows)
    rgb = rgb_image(image)
    controls = [
        {'name': name, 'group': group, 'bounds_west_south_east_north_deg': bounds,
         **measure(rgb, samples[name], bounds)}
        for group, regions in (('landmark', CONTROLS), ('held_out', HELD_OUT), ('diagnostic', DIAGNOSTICS))
        for name, bounds in regions.items()
    ]
    required = [row for row in controls if row['group'] != 'diagnostic']
    passed = [row for row in required if row['status'] == 'passed']
    variants = {}
    if negative_controls:
        for name, transform in (('east_west_mirror', ('-flop',)),
                                ('north_south_mirror', ('-flip',)),
                                ('longitude_origin_shift_90deg', ('-roll', '+512+0'))):
            variant = rgb_image(image, transform)
            variants[name] = [key for key, bounds in CONTROLS.items()
                              if measure(variant, samples[key], bounds)['status'] != 'passed']

    return {
        'passed': len(passed) == len(required) and all(len(rejected) == len(CONTROLS)
                                                       for rejected in variants.values()),
        'map_source': {'url': provenance['url'], 'sha256': provenance['sha256'],
                       'credit': 'NASA Earth Observatory', 'license': provenance['license'],
                       'absolute_raster_accuracy_deg': None, **grid},
        'published_jpeg': {'url': surface['url'], 'sha256': surface['sha256'],
                           'bytes': image.stat().st_size, 'dimensions_px': [WIDTH, HEIGHT],
                           'angle_per_pixel_deg': 1 / PIXELS_PER_DEGREE, 'registration': registration},
        'reference': {'title': 'Natural Earth 1:10m coastline', 'url': COASTLINE_URL,
                      'version_in_archive': '5.0.0-pre9', 'sha256': COASTLINE_SHA256},
        'method': ('WGS 84 coastline samples are projected to JPEG pixel centers. Local translation maximizes '
                   'length-weighted RGB contrast along the normal to the coastline. Longitude wraps at 180°.'),
        'scope': ('Control fits measure correspondence to visible shoreline in the tested regions. '
                  'The fit estimates a regional image translation, with diagnostics for low sample coverage '
                  'and regions where the strongest raster edge does not match the reference coastline. '
                  'The angular pixel spacing and control residuals do not certify global absolute accuracy.'),
        'tolerance_per_coordinate_deg': TOLERANCE_DEG,
        'minimum_coastline_length_px': MIN_COASTLINE_PX,
        'minimum_peak_contrast_ratio': MIN_PEAK_RATIO,
        'required_controls_passed': len(passed),
        'required_controls_total': len(required),
        'max_required_fit_delta_lon_lat_deg': [max(abs(row['fit_delta_lon_lat_deg'][axis]) for row in passed)
                                               for axis in (0, 1)] if passed else None,
        'negative_controls_rejections': variants,
        'controls': controls,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path, help='Pinned NASA GeoTIFF')
    parser.add_argument('--image', required=True, type=Path, help='Published JPEG')
    parser.add_argument('--coastline', required=True, type=Path, help='Pinned Natural Earth archive')
    parser.add_argument('--negative-controls', action='store_true')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    result = verify(args.source, args.image, args.coastline, args.negative_controls)
    encoded = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.report is None:
        print(encoded, end='')
    else:
        args.report.write_text(encoded, encoding='utf-8')
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
