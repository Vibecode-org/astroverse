"""Approximate two-body propagation of elliptic SBDB elements for overview use."""

import math


AU_KM = 149_597_870.7


def _eccentric_anomaly(mean, e):
    """Solve E - e sin(E) = M on [-pi, pi] by bracketed Newton steps."""
    if mean == 0 or e == 0 or abs(mean) == math.pi:
        return mean
    # Odd symmetry gives a monotone, convex equation on [0, pi].
    target = abs(mean)
    # sin(E) <= min(1, E) also bounds tiny roots when e approaches one.
    lo, hi = target, min(math.pi, target + e, target / (1 - e))
    angle = hi
    for _ in range(80):
        if angle < 0.25:
            # E - sin(E) loses all significant digits close to perihelion.
            z = angle * angle
            excess = angle * z * (1/6 - z * (1/120 - z * (1/5040 - z * (
                1/362880 - z * (1/39916800 - z/6227020800)))))
            residual = (1 - e) * angle + e * excess - target
        else:
            residual = angle - e * math.sin(angle) - target
        slope = (1 - e) + 2 * e * math.sin(angle / 2) ** 2
        step = residual / slope
        if abs(step) <= 2 * math.ulp(angle) or hi - lo <= 2 * math.ulp(angle):
            return math.copysign(angle, mean)
        if residual > 0:
            hi = angle
        else:
            lo = angle
        candidate = angle - step
        angle = candidate if lo < candidate < hi else (lo + hi) / 2
    raise ValueError('Kepler equation did not converge')


def position_km(*, jd_tdb, epoch, a, e, i, om, w, ma, n) -> tuple[float, float, float]:
    """Return Sun-relative XYZ in the J2000 IAU76/80 ecliptic frame, in km.

    Both dates are JD TDB. Supply a in au, angles in degrees and the published
    mean motion n in degrees/day. Elements stay fixed apart from mean anomaly.
    This calculation provides no validity interval or perturbation corrections.
    """
    values = (jd_tdb, epoch, a, e, i, om, w, ma, n)
    try:
        if not all(type(v) in (float, int) and math.isfinite(v) for v in values):
            raise ValueError('Expected finite numeric elements and dates')
        if not (a > 0 and 0 <= e < 1 and 0 <= i <= 180 and n > 0):
            raise ValueError('Expected an elliptic orbit with positive mean motion')
        advance = n * (jd_tdb - epoch)
        scale = a * AU_KM
        if not math.isfinite(advance) or not math.isfinite(scale):
            raise ValueError('Orbital scale or phase overflow')
        phase = math.remainder(ma, 360) + math.remainder(advance, 360)
    except OverflowError as exc:
        raise ValueError('Orbital input exceeds floating-point range') from exc

    anomaly = _eccentric_anomaly(math.radians(math.remainder(phase, 360)), e)
    x = scale * ((1 - e) - 2 * math.sin(anomaly / 2) ** 2)
    y = scale * math.sqrt((1 - e) * (1 + e)) * math.sin(anomaly)

    # Perifocal plane to ecliptic axes: Rz(om) Rx(i) Rz(w).
    node = math.radians(math.remainder(om, 360))
    inclination = math.radians(i)
    peri = math.radians(math.remainder(w, 360))
    u = x * math.cos(peri) - y * math.sin(peri)
    v = x * math.sin(peri) + y * math.cos(peri)
    projected = v * math.cos(inclination)
    xyz = (u * math.cos(node) - projected * math.sin(node),
           u * math.sin(node) + projected * math.cos(node),
           v * math.sin(inclination))
    if not all(math.isfinite(value) for value in xyz):
        raise ValueError('Position exceeds floating-point range')
    return xyz
