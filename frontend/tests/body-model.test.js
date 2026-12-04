import { describe, expect, it } from 'vitest';
import { SphereGeometry, Vector3 } from 'three';
import horizonCenters from '../../tests/fixtures/horizons_centers.json';
import cspice from '../../tests/fixtures/visual_body_cspice.json';
import { AU_KM, bodyAngles, bodyOrientation, lambertPhase, solarIllumination } from '../src/physical/bodyPhysics.js';

const orientations = Object.fromEntries(cspice.objects.map(({ id, orientation }) => [id, orientation]));
const render = ([x, y, z]) => new Vector3(x, z, -y);
const prime = new Vector3(1, 0, 0);
const east = new Vector3(0, 0, -1);
const north = new Vector3(0, 1, 0);
const required = ['sun', 'mercury', 'venus', 'earth', 'mars', 'jupiter', 'saturn', 'uranus', 'neptune', 'moon',
  'moon-jupiter-i', 'moon-jupiter-ii', 'moon-jupiter-iii', 'moon-jupiter-iv'];

describe('generic NAIF PCK body orientations', () => {
  it('agrees with CSPICE at each fixture date for all three physical axes', () => {
    expect(Object.keys(orientations)).toEqual(expect.arrayContaining(required));
    for (const { id, orientation, icrf_axes: icrfAxes } of cspice.objects) {
      for (const [index, jdTdb] of cspice.jd_tdb.entries()) {
        const q = bodyOrientation(orientation, jdTdb);
        expect(q.length()).toBeCloseTo(1, 14);
        for (const [axisIndex, local] of [prime, east, north].entries()) {
          const actual = local.clone().applyQuaternion(q);
          const expected = render(icrfAxes[index][axisIndex]);
          const error = Math.atan2(actual.clone().cross(expected).length(), actual.dot(expected));
          expect(error, `${id} axis ${axisIndex} at TDB ${jdTdb}`).toBeLessThan(cspice.axis_tolerance_rad);
        }
      }
    }
  });

  it('uses the accepted TDB epoch, signed periods and no accumulated rotation', () => {
    const start = 2451545;
    expect(bodyAngles(orientations.earth, start)).toEqual({ ra: 0, dec: 90, w: 190.147 });
    expect(bodyAngles(orientations.venus, start + 1).w - bodyAngles(orientations.venus, start).w)
      .toBeCloseTo(-1.4813688, 10);
    expect(bodyAngles(orientations.uranus, start + 1).w - bodyAngles(orientations.uranus, start).w)
      .toBeCloseTo(-501.1600928, 10);
    const before = bodyOrientation(orientations.moon, start).toArray();
    const after = bodyOrientation(orientations.moon, start + 1).toArray();
    expect(after).not.toEqual(before);
    expect(bodyOrientation(orientations.moon, start).toArray()).toEqual(before);
    for (const jdTdb of [NaN, 2451544.499, 2462502.5]) {
      expect(bodyOrientation(orientations.earth, jdTdb)).toBeNull();
    }
    expect(bodyOrientation(null, start)).toBeNull();
  });

  it('orients the lunar prime meridian within twelve degrees of the Earth direction over the Horizons dates', () => {
    const moonRows = horizonCenters.samples.find(({ id }) => id === 'moon').rows;
    const earthRows = horizonCenters.samples.find(({ id }) => id === 'earth').rows;
    for (const { jd_tdb: jdTdb, position } of moonRows) {
      const earth = earthRows.find(row => row.jd_tdb === jdTdb).position;
      const towardEarth = render(earth.map((component, index) => component - position[index]));
      const meridian = prime.clone().applyQuaternion(bodyOrientation(orientations.moon, jdTdb));
      expect(meridian.angleTo(towardEarth)).toBeLessThan(12 * Math.PI / 180);
    }
  });

  it('aligns actual Three.js sphere UVs with east-positive maps', () => {
    const geometry = new SphereGeometry(1, 8, 4);
    const { uv, position } = geometry.attributes;
    const sample = (u, v) => {
      for (let index = 0; index < uv.count; index++) {
        if (uv.getX(index) === u && uv.getY(index) === v) return new Vector3().fromBufferAttribute(position, index);
      }
      throw new Error(`No sphere UV sample at ${u},${v}`);
    };
    try {
      expect(sample(.5, .5).distanceTo(prime)).toBeLessThan(1e-7);
      expect(sample(.75, .5).distanceTo(east)).toBeLessThan(1e-7);
      // Three offsets the north-pole seam u by half of the longitude step.
      expect(sample(.5625, 1).distanceTo(north)).toBeLessThan(1e-7);
    } finally {
      geometry.dispose();
    }
  });
});

describe('geometric Sun illumination', () => {
  it('preserves the incident direction under a floating origin and uses inverse-square irradiance', () => {
    const light = solarIllumination([11, 22, 33], [14, 26, 33]);
    expect(light.direction.distanceTo(new Vector3(.6, 0, -.8))).toBeLessThan(1e-15);
    expect(light.distanceKm).toBe(5);
    expect(solarIllumination([11, 22, 33], [17, 30, 33]).irradianceAt1Au).toBe(light.irradianceAt1Au / 4);
    expect(solarIllumination([0, 0, 0], [0, AU_KM, 0]).irradianceAt1Au).toBe(1);
    expect(solarIllumination([1e8 + 11, 1e8 + 22, 1e8 + 33], [1e8 + 14, 1e8 + 26, 1e8 + 33])).toEqual(light);
    expect(solarIllumination([1, 2, 3], [1, 2, 3])).toBeNull();
    expect(solarIllumination(null, [0, 0, 0])).toBeNull();
    expect(solarIllumination([1, 2, 3], [0, 0, Infinity])).toBeNull();
  });

  it('has full, quarter and new-phase Lambert sphere values', () => {
    expect(lambertPhase(0)).toBe(1);
    expect(lambertPhase(Math.PI / 2)).toBeCloseTo(1 / Math.PI, 15);
    expect(lambertPhase(Math.PI)).toBe(0);
    expect(lambertPhase(-1)).toBeNull();
  });
});
