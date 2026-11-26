import { expect, it } from 'vitest';
import { PerspectiveCamera, Scene, Vector3 } from 'three';
import { AU_KM, bodyOrientation } from '../src/physical/bodyPhysics.js';
import { KM_PER_RENDER_UNIT, physicalOffset, renderPosition } from '../src/physical/coordinates.js';
import { createPhysicalLayer } from '../src/physical/physicalLayer.js';

const orientation = {
  kind: 'iau_pck', frame: 'IAU_SATURN', pole_ra_deg: [40.589, -0.036], pole_dec_deg: [83.537, -0.004],
  prime_meridian_deg: [38.90, 810.7939024], phase_angles_deg: [], phase_ra_deg: [],
  phase_dec_deg: [], phase_meridian_deg: [],
};
const saturn = {
  shape: { axes_km: [60268, 60268, 54364] }, orientation, photometry: { geometric_albedo: 0.499 },
  rings: { source_id: 'nasa-saturn-rings', bands: [
    { id: 'c', inner_radius_km: 74658, outer_radius_km: 91975 },
    { id: 'b', inner_radius_km: 91975, outer_radius_km: 117507 },
    { id: 'a', inner_radius_km: 122340, outer_radius_km: 136780 },
  ] },
};
const jdTdb = 2458962.0008;
const pole = new Vector3(0, 1, 0).applyQuaternion(bodyOrientation(orientation, jdTdb));
const ringAxis = new Vector3(1, 0, 0).projectOnPlane(pole).normalize();
const latitude = Math.PI / 9;
const upperSide = ringAxis.clone().multiplyScalar(Math.cos(latitude)).addScaledVector(pole, Math.sin(latitude));
const lowerSide = ringAxis.clone().multiplyScalar(Math.cos(latitude)).addScaledVector(pole, -Math.sin(latitude));
const sunDistanceKm = 9.5 * AU_KM;
const cameraDistance = 6;
const saturnPosition = [3e8, -5e8, 2e8];
const earthPosition = [1e8, 2e8, 3e7];
const solarDelta = physicalOffset(upperSide.clone().multiplyScalar(sunDistanceKm / KM_PER_RENDER_UNIT));
const sunPositionKm = saturnPosition.map((axis, index) => axis + solarDelta[index]);
const bodyModels = new Map([
  ['saturn', saturn], ['earth', { size: { mean_radius_km: 6371 } }],
  ['sun', { size: { mean_radius_km: 695700 }, photometry: { luminosity_w: 3.828e26 } }],
]);
const row = (id, position) => ({ id, status: 'computed', position });
const frame = {
  version: 'positions/1',
  coordinates: { representation: 'simulation_position', unit: 'km', reference_system: 'ICRF',
    origin: 'solar_system_barycenter', time_scale: 'TDB', corrections: 'NONE' },
  jd_tdb: jdTdb, sunPositionKm,
  objects: [row('saturn', saturnPosition), row('earth', earthPosition)],
};

function makeScene() {
  const scene = new Scene();
  const layer = createPhysicalLayer(scene);
  const camera = new PerspectiveCamera(50, 1, 0.00001, 1e12);
  function measure(direction) {
    layer.tick(camera, 1, 600);
    const mesh = scene.getObjectByName('physical-body:saturn');
    const light = mesh.material.uniforms;
    const entry = layer.stats().l2.bodies.find(body => body.id === 'saturn');
    const inverse = mesh.quaternion.clone().invert();
    const normal = direction.clone().applyQuaternion(inverse).divide(mesh.scale).divide(mesh.scale)
      .applyQuaternion(mesh.quaternion).normalize();
    return {
      phase: entry.phase, rawIrradiance: entry.irradianceAt1Au, rawMarkerFlux: entry.relativeFlux,
      lightDirection: light.sunDirection.value.clone(), incidenceCosine: normal.dot(light.sunDirection.value),
      displayedIncidentLight: light.incidentLight.value, rings: entry.rings,
    };
  }
  function observe(nextFrame, centerId, origin, direction, { overview = false, selected = null, reference = null } = {}) {
    layer.update(nextFrame, centerId, overview, null, [], selected, reference, bodyModels);
    const center = new Vector3().fromArray(renderPosition(saturnPosition, origin));
    camera.position.copy(center).addScaledVector(direction, cameraDistance);
    camera.lookAt(center);
    return measure(direction);
  }
  function rebase(deltaKm, direction) {
    layer.rebase(deltaKm);
    camera.position.sub(new Vector3().fromArray(renderPosition(deltaKm, [0, 0, 0])));
    return measure(direction);
  }
  return { layer, observe, rebase };
}

it('gives one physical eye pose the same Saturn illumination in focus, overview and flight', () => {
  const { layer, observe, rebase } = makeScene();
  const selected = observe(frame, 'saturn', saturnPosition, upperSide, { selected: 'saturn' });
  const overviewFrame = { ...frame, objects: [...frame.objects, row('sun', sunPositionKm)] };
  const approached = observe(overviewFrame, 'sun', sunPositionKm, upperSide, { overview: true });
  const reference = { ...layer.cameraChart('earth'), offset: [100123, -300456, 9999] };
  const flightOrigin = reference.position.map((value, axis) => value + reference.offset[axis]);
  const flight = observe(frame, 'earth', flightOrigin, upperSide, { reference });
  const rebasedFlight = rebase([125000, -250000, 10000], upperSide);

  const cameraToSunKm = sunDistanceKm - cameraDistance * KM_PER_RENDER_UNIT;
  const expectedGain = (cameraToSunKm / sunDistanceKm) ** 2;
  for (const sample of [selected, approached, flight, rebasedFlight]) {
    expect(sample.lightDirection.distanceTo(upperSide)).toBeLessThan(1e-12);
    expect(sample.rawIrradiance).toBeCloseTo(1 / 9.5 ** 2, 12);
    expect(sample.rawMarkerFlux).toBeCloseTo(selected.rawMarkerFlux, 12);
    expect(sample.phase).toBeCloseTo(0, 6);
    expect(sample.incidenceCosine).toBeGreaterThan(0.99);
    expect(sample.displayedIncidentLight).toBeCloseTo(expectedGain, 12);
    expect(sample.rings.litFace).toBe(true);
    expect(sample.rings.directLight).toBeCloseTo(1.65 * Math.sin(latitude) * expectedGain, 12);
  }
  layer.dispose();
});

it('keeps Saturn’s dark hemisphere and distinguishes the opposite ring face on its day side', () => {
  const { layer, observe } = makeScene();
  const reflectedSide = observe(frame, 'saturn', saturnPosition, upperSide);
  const oppositeSide = observe(frame, 'saturn', saturnPosition, lowerSide);
  const night = observe(frame, 'saturn', saturnPosition, upperSide.clone().negate());

  expect(reflectedSide.rings.sunOpeningSine).toBeCloseTo(Math.sin(latitude), 12);
  expect(reflectedSide.rings.viewOpeningSine).toBeCloseTo(Math.sin(latitude), 12);
  expect(reflectedSide.rings.litFace).toBe(true);
  expect(oppositeSide.rings.viewOpeningSine).toBeCloseTo(-Math.sin(latitude), 12);
  expect(oppositeSide.phase).toBeCloseTo(2 * latitude, 12);
  expect(oppositeSide.incidenceCosine).toBeGreaterThan(0.6);
  expect(oppositeSide.rings.litFace).toBe(false);
  expect(night.phase).toBeCloseTo(Math.PI, 6);
  expect(night.incidenceCosine).toBeLessThan(-0.99);
  expect(night.rings.litFace).toBe(false);
  layer.dispose();
});
