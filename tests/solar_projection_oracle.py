"""Independent perspective and ray tests for the geometric solar disk.

Camera space is (right, up, forward); CSS pixel coordinates start at top left.
All three components of a position must use the same linear unit. The solar
silhouette takes kilometres and uses the nominal IAU photospheric radius.
https://www.iau.org/static/resolutions/IAU2015_English.pdf (Resolution B3)
"""

from math import atan2, degrees, dist, hypot, radians, sqrt, tan


SUN_RADIUS_KM = 695_700.0
KM_PER_RENDER_UNIT = 100_000.0
CENTER_TOLERANCE_CSS_PX = 0.5
SILHOUETTE_TOLERANCE_CSS_PX = 0.5
RASTER_DIAMETER_TOLERANCE_CSS_PX = 1.0
OCCLUSION_LIMB_MARGIN_CSS_PX = 2.0


def dot(first, second):
    return sum(a * b for a, b in zip(first, second, strict=True))


def cross(first, second):
    a, b, c = first
    x, y, z = second
    return (b*z-c*y, c*x-a*z, a*y-b*x)


def unit(vector):
    length = hypot(*vector)
    return tuple(component / length for component in vector)


def angle_rad(first, second):
    return atan2(hypot(*cross(first, second)), dot(first, second))


def rotate(vector, quaternion):
    xyz, w = quaternion[:3], quaternion[3]
    extra = cross(xyz, vector)
    correction = cross(xyz, extra)
    return tuple(a + 2*(w*b+c) for a, b, c in zip(vector, extra, correction, strict=True))


def inverse_quaternion(quaternion):
    x, y, z, w = quaternion
    return (-x, -y, -z, w)


def render_position(position_km, origin_km):
    x, y, z = (a-b for a, b in zip(position_km, origin_km, strict=True))
    return (x / KM_PER_RENDER_UNIT, z / KM_PER_RENDER_UNIT, -y / KM_PER_RENDER_UNIT)


def camera_space(point, camera_position, camera_quaternion):
    offset = tuple(a-b for a, b in zip(point, camera_position, strict=True))
    x, y, z = rotate(offset, inverse_quaternion(camera_quaternion))
    return (x, y, -z)


def focal_css(viewport_css, fov_deg):
    return viewport_css[1] / (2 * tan(radians(fov_deg) / 2))


def ray_css(pixel_css, viewport_css, fov_deg):
    width, height = viewport_css
    x, y = pixel_css
    focal = focal_css(viewport_css, fov_deg)
    return unit(((x - width/2)/focal, (height/2 - y)/focal, 1.0))


def ray_direction_render(pixel_css, viewport_css, fov_deg, camera_quaternion):
    x, y, z = ray_css(pixel_css, viewport_css, fov_deg)
    return rotate((x, y, -z), camera_quaternion)


def solar_silhouette(center_camera_km, viewport_css, fov_deg):
    """Exact screen extrema of a sphere entirely in front of the eye plane."""
    x, y, z = center_camera_km
    radius = SUN_RADIUS_KM
    if z <= radius:
        raise ValueError('solar disk must lie entirely in front of the eye plane')
    width, height = viewport_css
    focal = focal_css(viewport_css, fov_deg)
    denominator = (z-radius)*(z+radius)

    # A tangent from the eye to the circle in each principal projection plane.
    def tangent_bounds(component):
        middle = component * z / denominator
        half = radius * sqrt(component**2 + denominator) / denominator
        return middle - half, middle + half

    left, right = tangent_bounds(x)
    lower, upper = tangent_bounds(y)
    left, right = width/2 + focal*left, width/2 + focal*right
    top, bottom = height/2 - focal*upper, height/2 - focal*lower
    distance = hypot(x, y, z)
    return {
        'center_css': (width/2 + focal*x/z, height/2 - focal*y/z),
        'limb_center_css': ((left+right)/2, (top+bottom)/2),
        'bounds_css': (left, top, right, bottom),
        'diameter_css': (right-left, bottom-top),
        'angular_radius_deg': degrees(atan2(radius, sqrt((distance-radius)*(distance+radius)))),
        'camera_distance_km': distance,
    }


def solar_scan_limits(center_camera_km, viewport_css, fov_deg, fixed_css, *, horizontal):
    """Exact solar limb crossings along one row or column of CSS pixels."""
    x, y, z = center_camera_km
    width, height = viewport_css
    radius = SUN_RADIUS_KM
    if z <= radius:
        raise ValueError('solar disk must lie entirely in front of the eye plane')
    focal = focal_css(viewport_css, fov_deg)
    variable, fixed = (x, y) if horizontal else (y, x)
    q = (height/2-fixed_css)/focal if horizontal else (fixed_css-width/2)/focal

    # Expand ||C × (p, q, 1)||² = R² ||(p, q, 1)||² at the tangent.
    leading = fixed**2 + (z-radius)*(z+radius)
    linear_half = -variable * (fixed*q + z)
    constant = (fixed-z*q)**2 + (variable**2-radius**2)*(1+q*q)
    discriminant = linear_half**2 - leading*constant
    if discriminant < 0:
        return None
    center = -linear_half / leading
    half = sqrt(discriminant) / leading
    if horizontal:
        return (width/2 + focal*(center-half), width/2 + focal*(center+half))
    return (height/2 - focal*(center+half), height/2 - focal*(center-half))


def ray_sphere_distance(center, direction, radius=SUN_RADIUS_KM):
    """First positive ray hit from the eye, in the same units as radius."""
    direction = unit(direction)
    projection = dot(center, direction)
    perpendicular = hypot(*cross(center, direction))
    if perpendicular > radius:
        return None
    reach = sqrt((radius-perpendicular)*(radius+perpendicular))
    far = projection + reach
    if far <= 0:
        return None
    distance = hypot(*center)
    if distance < radius:
        return far
    near = (distance-radius)*(distance+radius) / far
    return near if near > 0 else far


def ray_ellipsoid_distance(camera_position, direction, center, axes, quaternion):
    """First positive ray hit against an oriented ellipsoid, for depth order."""
    inv = inverse_quaternion(quaternion)
    relative_center = tuple(a-b for a, b in zip(center, camera_position, strict=True))
    scaled_center = tuple(a/b for a, b in zip(rotate(relative_center, inv), axes, strict=True))
    scaled_ray = tuple(a/b for a, b in zip(rotate(unit(direction), inv), axes, strict=True))
    distance = ray_sphere_distance(scaled_center, scaled_ray, radius=1.0)
    return None if distance is None else distance / hypot(*scaled_ray)


def projection_center_error(silhouette, actual_css):
    return dist(silhouette['center_css'], actual_css)
