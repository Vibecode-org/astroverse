import { Matrix4, Quaternion, Vector3 } from 'three';

const J2000 = 2451545;
const DAYS_PER_JULIAN_CENTURY = 36525;
// IAU 2012 Resolution B2, 149 597 870 700 m exactly.
export const AU_KM = 149597870.7;

const radians = degrees => (degrees % 360) * Math.PI / 180;
const polynomial = (coefficients, time) => coefficients.reduceRight((value, term) => value * time + term, 0);

/** Generic text PCK angles in degrees at this accepted JD TDB. */
export function bodyAngles(orientation, jdTdb) {
  if (orientation?.kind !== 'iau_pck' || !Number.isFinite(jdTdb)
      || jdTdb < 2451544.5 || jdTdb >= 2462502.5) return null;

  const days = jdTdb - J2000;
  const centuries = days / DAYS_PER_JULIAN_CENTURY;
  let ra = polynomial(orientation.pole_ra_deg, centuries);
  let dec = polynomial(orientation.pole_dec_deg, centuries);
  let w = polynomial(orientation.prime_meridian_deg, days);
  for (const [index, coefficients] of orientation.phase_angles_deg.entries()) {
    const phase = radians(polynomial(coefficients, centuries));
    const sinPhase = Math.sin(phase);
    ra += (orientation.phase_ra_deg[index] ?? 0) * sinPhase;
    dec += (orientation.phase_dec_deg[index] ?? 0) * Math.cos(phase);
    w += (orientation.phase_meridian_deg[index] ?? 0) * sinPhase;
  }
  return { ra, dec, w };
}

const renderVector = (x, y, z) => new Vector3(x, z, -y);

/**
 * The local sphere has +Y north, +X on the prime meridian and −Z at 90° E.
 * Three.js SphereGeometry UVs are u=.5 at 0°, u=.75 at 90° E and v=1 north.
 * This maps the IAU body-fixed basis through ICRF to the render basis.
 */
export function bodyOrientation(orientation, jdTdb) {
  const angles = bodyAngles(orientation, jdTdb);
  if (!angles) return null;

  const a = radians(angles.ra);
  const delta = radians(angles.dec);
  const w = radians(angles.w);
  const pole = new Vector3(Math.cos(delta) * Math.cos(a), Math.cos(delta) * Math.sin(a), Math.sin(delta));
  const node = new Vector3(-Math.sin(a), Math.cos(a), 0);
  const transverse = new Vector3().crossVectors(pole, node);
  const prime = node.clone().multiplyScalar(Math.cos(w)).addScaledVector(transverse, Math.sin(w));
  const west = node.multiplyScalar(Math.sin(w)).addScaledVector(transverse, -Math.cos(w));
  const matrix = new Matrix4().makeBasis(
    renderVector(prime.x, prime.y, prime.z),
    renderVector(pole.x, pole.y, pole.z),
    renderVector(west.x, west.y, west.z),
  );
  return new Quaternion().setFromRotationMatrix(matrix).normalize();
}

const finitePosition = position => Array.isArray(position) && position.length === 3 && position.every(Number.isFinite);

/** Parallel incident light from same-frame geometric body and Sun centers in ICRF km. */
export function solarIllumination(bodyPositionKm, sunPositionKm) {
  if (!finitePosition(bodyPositionKm) || !finitePosition(sunPositionKm)) return null;
  const [x, y, z] = sunPositionKm.map((component, index) => component - bodyPositionKm[index]);
  const distanceKm = Math.hypot(x, y, z);
  const irradianceAt1Au = (AU_KM / distanceKm) ** 2;
  if (!(distanceKm > 0) || !Number.isFinite(distanceKm) || !Number.isFinite(irradianceAt1Au)) return null;
  return {
    direction: renderVector(x / distanceKm, y / distanceKm, z / distanceKm),
    distanceKm,
    // Irradiance divided by the irradiance at 1 AU.
    irradianceAt1Au,
  };
}

/** Disk-integrated phase function for a Lambert sphere, normalized at full phase. */
export function lambertPhase(phaseRadians) {
  if (!Number.isFinite(phaseRadians) || phaseRadians < 0 || phaseRadians > Math.PI) return null;
  if (phaseRadians === Math.PI) return 0;
  return Math.max(0, (Math.sin(phaseRadians) + (Math.PI - phaseRadians) * Math.cos(phaseRadians)) / Math.PI);
}
