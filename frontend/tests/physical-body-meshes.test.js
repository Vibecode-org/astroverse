import { it, expect, vi } from 'vitest';
import * as THREE from 'three';
import { BODY_LOD, createBodyMeshes } from '../src/physical/bodyMeshes.js';
import { createPhysicalLayer } from '../src/physical/physicalLayer.js';

const radiusKm = 6371;
const radius = radiusKm / 100000;
const model = {
  id: 'earth', shape: null, size: { mean_radius_km: radiusKm },
  photometry: { geometric_albedo: 0.4 },
  orientation: {
    kind: 'iau_pck', frame: 'IAU_EARTH', pole_ra_deg: [0], pole_dec_deg: [90], prime_meridian_deg: [190.147, 360.9856235],
    phase_angles_deg: [], phase_ra_deg: [], phase_dec_deg: [], phase_meridian_deg: [],
  },
};
const models = new Map([['earth', model]]);
const rows = [{ id: 'earth', position: [0, 0, 0] }];
const frame = { jd_tdb: 2451545, sunPositionKm: [1e8, 0, 0] };
const coordinates = { representation: 'simulation_position', unit: 'km', reference_system: 'ICRF',
  origin: 'solar_system_barycenter', time_scale: 'TDB', corrections: 'NONE' };
const relative = () => [0, 0, 0];
const body = layer => layer.inspect().bodies.find(entry => entry.id === 'earth');
const sun = { id: 'sun', size: { mean_radius_km: 695700 }, photometry: { luminosity_w: 3.828e26 } };
const surface = { url: '/test-earth.jpg', sha256: 'earth', width: 2, height: 1 };
const textured = new Map([['earth', { ...model, surface }]]);
const saturnRings = {
  source_id: 'nasa-saturn-rings',
  bands: [
    { id: 'c', inner_radius_km: 74658, outer_radius_km: 91975 },
    { id: 'b', inner_radius_km: 91975, outer_radius_km: 117507 },
    { id: 'a', inner_radius_km: 122340, outer_radius_km: 136780 },
  ],
};
const saturn = {
  id: 'saturn', shape: { axes_km: [60268, 60268, 54364] }, rings: saturnRings,
  orientation: {
    ...model.orientation, frame: 'IAU_SATURN', pole_ra_deg: [40.589, -0.036], pole_dec_deg: [83.537, -0.004],
    prime_meridian_deg: [38.90, 810.7939024],
  },
};

function camera(radiusPx) {
  const camera = new THREE.PerspectiveCamera(50, 1, 0.00001, 1e8);
  const focalLength = 300 * camera.projectionMatrix.elements[5];
  camera.position.z = radius * Math.hypot(1, focalLength / radiusPx);
  camera.lookAt(0, 0, 0);
  camera.updateMatrixWorld();
  return camera;
}

it('admits physical disks using angular size with hysteresis and keeps the accepted center', () => {
  const scene = new THREE.Scene();
  const layer = createBodyMeshes(scene);
  layer.update(frame, rows, relative, models);
  expect(layer.inspect().resources).toEqual({ geometries: 0, materials: 0, textures: 0 });
  for (const [projectedRadius, visible] of [[7, false], [9, true], [6, true], [4, false]]) {
    layer.tick(camera(projectedRadius), 600);
    expect(layer.visible('earth')).toBe(visible);
    expect(body(layer).radiusPx).toBeCloseTo(projectedRadius);
    expect(body(layer).center).toEqual([0, 0, 0]);
    expect(body(layer).sunDirection).toEqual([1, 0, -0]);
  }
  expect(layer.inspect().resources).toEqual({ geometries: 1, materials: 0, textures: 0 });
  layer.update({ ...frame, synthetic: true }, rows, relative, models);
  expect(layer.inspect().meshes).toBe(0);
  layer.dispose();
  expect(scene.children).toHaveLength(0);
});

it('picks ellipsoid surfaces away from centers, rebases linearly and evicts stale rows', () => {
  const layer = createBodyMeshes(new THREE.Scene());
  const view = camera(80);
  layer.update(frame, rows, relative, models);
  layer.tick(view, 600);
  expect(layer.pick(view, 340, 300, 600, 600)?.id).toBe('earth');
  layer.rebase(new THREE.Vector3(1, 2, 3));
  expect(body(layer).center).toEqual([-1, -2, -3]);
  layer.update(null, [], relative, models);
  expect(layer.pick(view, 300, 300, 600, 600)).toBeNull();
  expect(layer.inspect().visible).toEqual([]);
  layer.dispose();
});

it('evicts invisible sphere texture loads and closes decodes that complete after cancellation', async () => {
  let finish, signal;
  const bitmap = { width: 2, height: 1, close: vi.fn() };
  const scene = new THREE.Scene();
  const layer = createBodyMeshes(scene, { decodeSurface: (_asset, requestSignal) => {
    signal = requestSignal;
    return new Promise(resolve => { finish = resolve; });
  } });
  layer.update(frame, rows, relative, textured);
  layer.tick(camera(80), 600);
  expect(body(layer).texture).toBe('loading');
  layer.tick(camera(4), 600);
  expect(signal.aborted).toBe(true);
  finish(bitmap);
  await vi.waitFor(() => expect(bitmap.close).toHaveBeenCalledOnce());
  expect(body(layer).texture).toBe('idle');
  expect(layer.inspect().resources.textures).toBe(0);
  layer.dispose();
  expect(scene.children).toHaveLength(0);
});

it('keeps fallback geometry when maps fail and disposes valid maps after frame eviction', async () => {
  const bitmap = { width: 2, height: 1, close: vi.fn() };
  const decodeSurface = vi.fn().mockRejectedValueOnce(new Error('map unavailable')).mockResolvedValueOnce(bitmap);
  const scene = new THREE.Scene();
  const layer = createBodyMeshes(scene, { decodeSurface });
  layer.update(frame, rows, relative, textured);
  layer.tick(camera(80), 600);
  await vi.waitFor(() => expect(body(layer).texture).toBe('failed'));
  expect(layer.visible('earth')).toBe(true);
  layer.tick(camera(4), 600);
  layer.tick(camera(80), 600);
  await vi.waitFor(() => expect(body(layer).texture).toBe('loaded'));
  layer.tick(camera(80), 600);
  const texture = scene.children[0].material.uniforms.surface.value;
  expect(texture.colorSpace).toBe(THREE.SRGBColorSpace);
  const dispose = vi.spyOn(texture, 'dispose');
  layer.update(null, [], relative, textured);
  expect(dispose).toHaveBeenCalledOnce();
  expect(bitmap.close).toHaveBeenCalledOnce();
  layer.dispose();
});

it('bounds admitted surfaces even when many large models share a frustum', () => {
  const scene = new THREE.Scene();
  const layer = createBodyMeshes(scene);
  const manyRows = Array.from({ length: 30 }, (_, i) => ({ id: 'p' + i, position: [0, 0, 0] }));
  const manyModels = new Map(manyRows.map(row => [row.id, model]));
  layer.update(frame, manyRows, relative, manyModels);
  layer.tick(camera(80), 600);
  expect(layer.inspect().meshes).toBe(BODY_LOD.meshes);
  expect(scene.children).toHaveLength(BODY_LOD.meshes);
  layer.dispose();
  expect(scene.children).toHaveLength(0);
});

it('suppresses picking for a marker hidden behind the ellipsoid and handles markers in front', () => {
  const scene = new THREE.Scene();
  const layer = createPhysicalLayer(scene);
  const planet = { ...rows[0], status: 'computed' };
  const moon = { id: 'tiny', position: [0, 5000, 0], status: 'computed' };
  const view = camera(80);
  const update = object => {
    layer.update({ ...frame, version: 'positions/1', coordinates, objects: [planet, object] },
      'earth', false, null, [], 'tiny', null, models);
    layer.tick(view, 1, 600);
  };
  update(moon);
  expect(layer.pick(view, 300, 300, 600, 600)).toBe('earth');
  expect(scene.getObjectByName('physical-selection')?.visible).toBeFalsy();
  expect(layer.stats().assignments[1]).toMatchObject({ diameterPx: 2 });
  expect(layer.inspect().rows[1].position).toEqual([0, 5000, 0]);
  update({ ...moon, position: [0, -8000, 0] });
  expect(layer.pick(view, 300, 300, 600, 600)).toBe('tiny');
  expect(scene.getObjectByName('physical-selection')?.visible).toBe(true);
  layer.dispose();
});

it('uses one physical Sun across reference and sector frames, with depth, frustum and selection handling', () => {
  const scene = new THREE.Scene();
  const layer = createPhysicalLayer(scene);
  const earth = { id: 'earth', status: 'computed', position: [1234567, -2345678, 3456789] };
  const distanceKm = 149597870.7;
  const sunPositionKm = earth.position.map((value, axis) => value + (axis === 1 ? distanceKm : 0));
  const local = { ...frame, version: 'positions/1', coordinates, objects: [earth], sunPositionKm };
  const visualModels = new Map([...models, ['sun', sun]]);
  const view = camera(80);
  const solarCenter = new THREE.Vector3(0, 0, -distanceKm / 100000);
  const aimAtSun = x => {
    view.position.set(x, 0, radius * 5);
    view.lookAt(solarCenter);
    layer.tick(view, 1, 600);
  };
  const update = (next, reference = null) => layer.update(next, 'earth', false, null, [], 'sun', reference, visualModels);
  const pick = (x = 300) => layer.pick(view, x, 300, 600, 600);

  update(local);
  aimAtSun(radius * 2);
  const mesh = scene.getObjectByName('physical-body:sun');
  expect(layer.stats().slots).toBe(1);
  expect(layer.inspect().rows).toEqual([{ id: 'earth', position: earth.position }]);
  expect(mesh.position.distanceTo(solarCenter)).toBeLessThan(1e-10);
  expect(mesh.scale.distanceTo(new THREE.Vector3().setScalar(695700 / 100000))).toBeLessThan(1e-12);
  expect(mesh.material.depthTest && mesh.material.depthWrite).toBe(true);
  expect(layer.stats().l2.bodies.find(entry => entry.id === 'sun')).toMatchObject({
    visible: true, solarRepresentation: 'compact', relativeFlux: expect.any(Number),
  });
  expect(pick()).toBe('sun');
  expect(scene.getObjectByName('physical-selection')?.visible).toBe(true);

  const chart = layer.cameraChart('earth');
  chart.offset = [125000, -250000, 10000];
  const shift = new THREE.Vector3(1.25, 0.1, 2.5);
  layer.rebase(chart.offset);
  view.position.sub(shift);
  view.lookAt(solarCenter.clone().sub(shift));
  layer.tick(view, 1, 600);
  const rebasedCenter = mesh.position.clone();
  expect(pick()).toBe('sun');
  update(local, chart);
  layer.tick(view, 1, 600);
  expect(mesh.position.distanceTo(rebasedCenter)).toBeLessThan(1e-10);
  expect(pick()).toBe('sun');
  update(local);

  aimAtSun(radius);
  expect(pick(299)).toBe('earth');
  expect(pick(301)).toBe('sun');
  aimAtSun(0);
  expect(pick()).toBe('earth');
  expect(scene.getObjectByName('physical-selection').visible).toBe(false);

  update({ ...local, objects: [...local.objects, { id: 'sun', status: 'computed', position: sunPositionKm }] });
  aimAtSun(radius * 2);
  expect(scene.getObjectByName('physical-body:sun')).toBe(mesh);
  const assignment = layer.stats().assignments.find(entry => entry.id === 'sun');
  expect(assignment.level).toBe(2);
  expect(scene.children.find(object => object.isPoints).geometry.attributes.level.getX(assignment.slot)).toBeLessThan(0);
  expect(pick()).toBe('sun');

  view.lookAt(0, 0, 1);
  layer.tick(view, 1, 600);
  expect(scene.getObjectByName('physical-body:sun')).toBeUndefined();
  expect(pick()).toBeNull();
  expect(scene.getObjectByName('physical-selection').visible).toBe(false);

  update({ ...local, sunPositionKm: undefined });
  aimAtSun(radius * 2);
  expect(layer.stats().l2.bodies.map(entry => entry.id)).toEqual(['earth']);
  expect(pick()).toBeNull();
  layer.dispose();
  expect(scene.children).toHaveLength(0);
});

it('keeps the subpixel Sun and nearby foreground markers selectable at their own centers', () => {
  const scene = new THREE.Scene();
  const layer = createPhysicalLayer(scene);
  const resident = { id: 'sun', status: 'computed', position: [0, 0, 0] };
  const value = { ...frame, version: 'positions/1', coordinates, objects: [resident] };
  const visualModels = new Map([['sun', sun]]);
  const update = next => layer.update(next, 'sun', true, null, [], null, null, visualModels);
  update(value);
  const view = camera(80);
  view.position.set(0, 0, 58000);
  view.lookAt(0, 0, 0);
  layer.tick(view, 1, 600);
  const mesh = scene.getObjectByName('physical-body:sun');
  const solar = layer.stats().l2.bodies[0];
  expect(solar.solarRepresentation).toBe('subpixel');
  expect(solar.solarCoverageAreaPx2).toBeCloseTo(Math.PI * solar.radiusPx ** 2, 12);
  expect(solar.radiusPx * 2).toBeLessThan(1);
  expect(mesh.scale.x).toBeCloseTo(695700 / 100000, 12);
  const coverageMaterial = mesh.material, coverageGeometry = mesh.geometry;
  expect(coverageGeometry.attributes.position.count).toBe(4);
  expect(coverageMaterial).toMatchObject({ transparent: true, premultipliedAlpha: true, depthTest: true, depthWrite: false });
  expect(coverageMaterial.uniforms.viewportPx.value.toArray()).toEqual([600, 600]);
  expect(coverageMaterial.uniforms.areaPx2.value).toBe(solar.solarCoverageAreaPx2);
  expect(layer.pick(view, 304, 300, 600, 600)).toBe('sun');
  expect(layer.pick(view, 307, 300, 600, 600)).toBeNull();

  const focalLength = 300 * view.projectionMatrix.elements[0];
  const planet = { id: 'mercury', status: 'computed',
    position: [4 * (view.position.z - 1000) / focalLength * 100000, -1000 * 100000, 0] };
  update({ ...value, objects: [resident, planet] });
  layer.tick(view, 1, 600);
  expect(layer.pick(view, 300, 300, 600, 600)).toBe('sun');
  expect(layer.pick(view, 301, 300, 600, 600)).toBe('sun');
  expect(layer.pick(view, 303, 300, 600, 600)).toBe('mercury');
  expect(layer.pick(view, 304, 300, 600, 600)).toBe('mercury');

  update(value);
  const axisDepth = view.position.z, lateralOffset = 0.2 * axisDepth;
  view.position.x = lateralOffset;
  view.lookAt(lateralOffset, 0, 0);
  layer.tick(view, 1, 600);
  const tilt = Math.hypot(1, lateralOffset / Math.sqrt(axisDepth ** 2 - mesh.scale.x ** 2));
  expect(coverageMaterial.uniforms.areaPx2.value).toBeCloseTo(solar.solarCoverageAreaPx2 * tilt, 12);

  view.position.set(0, 0, mesh.scale.x * Math.hypot(1, focalLength / 0.35));
  view.lookAt(0, 0, 0);
  layer.tick(view, 1, 600);
  expect(mesh.geometry).toBe(coverageGeometry);
  layer.tick(view, 2, 600);
  expect(scene.getObjectByName('physical-body:sun')).toBe(mesh);
  expect(mesh.geometry).not.toBe(coverageGeometry);
  expect(layer.stats().l2.bodies[0].solarRepresentation).toBe('compact');
  expect(layer.stats().l2.bodies[0].solarCoverageAreaPx2).toBeNull();
  layer.tick(view, 1, 600);
  expect(mesh.geometry).toBe(coverageGeometry);
  const disposeGeometry = vi.spyOn(coverageGeometry, 'dispose');
  const disposeMaterial = vi.spyOn(coverageMaterial, 'dispose');
  layer.dispose();
  expect(disposeGeometry).toHaveBeenCalledOnce();
  expect(disposeMaterial).toHaveBeenCalledOnce();
});

it('removes hidden source coverage before subpixel filtering at an Earth limb', () => {
  const scene = new THREE.Scene();
  const layer = createPhysicalLayer(scene);
  const view = camera(80);
  const earthRadiusKm = 6378.1366, earthDepth = 5 * earthRadiusKm / 100000;
  const earth = { id: 'earth', status: 'computed', position: [0, 0, 0] };
  const visualModels = new Map([
    ['earth', { ...model, shape: { axes_km: [earthRadiusKm, earthRadiusKm, 6356.7519] } }],
    ['sun', sun],
  ]);
  const solarDepth = 58000;
  const radiusAtEarth = earthDepth * sun.size.mean_radius_km / 100000 / (earthDepth + solarDepth);
  expect(1.5 * radiusAtEarth * 300 * view.projectionMatrix.elements[5] / earthDepth).toBeLessThan(1);
  const measureAtLimb = relativeOffset => {
    view.position.set(-earthRadiusKm / 100000 + relativeOffset * radiusAtEarth, 0, earthDepth);
    view.lookAt(view.position.x, 0, 0);
    layer.update({ ...frame, version: 'positions/1', coordinates, objects: [earth],
      sunPositionKm: [view.position.x * 100000, solarDepth * 100000, 0] },
    'earth', false, null, [], null, null, visualModels);
    layer.tick(view, 1, 600);
    const solar = layer.stats().l2.bodies.find(entry => entry.id === 'sun');
    const uniforms = scene.getObjectByName('physical-body:sun').material.uniforms;
    expect(solar.solarRepresentation).toBe('subpixel');
    expect(solar.radiusPx * 2).toBeLessThan(0.5);
    expect(uniforms.areaPx2.value).toBe(solar.solarVisibleCoverageAreaPx2);
    return solar;
  };

  const hidden = measureAtLimb(1.5);
  expect(hidden.solarCoverageAreaPx2).toBeGreaterThan(0);
  expect(hidden.solarVisibleCoverageAreaPx2).toBe(0);
  expect(layer.pick(view, 300, 300, 600, 600)).toBe('earth');

  const partial = measureAtLimb(0);
  // The equatorial tangent divides this tiny disk approximately in half.
  expect(partial.solarVisibleCoverageAreaPx2 / partial.solarCoverageAreaPx2).toBeCloseTo(0.5, 1);

  const clear = measureAtLimb(-1.5);
  expect(clear.solarVisibleCoverageAreaPx2).toBe(clear.solarCoverageAreaPx2);
  expect(layer.pick(view, 300, 300, 600, 600)).toBe('sun');
  layer.dispose();
});

it('keeps the same Sun mesh while entering and leaving textured detail', () => {
  const scene = new THREE.Scene();
  const decodeSurface = vi.fn(() => new Promise(() => {}));
  const layer = createBodyMeshes(scene, { decodeSurface });
  layer.update(frame, [{ id: 'sun', position: [0, 0, 0] }], relative,
    new Map([['sun', { ...sun, surface }]]));
  const view = camera(80);
  const focalLength = 300 * view.projectionMatrix.elements[5];
  const fit = angularRadius => {
    view.position.z = sun.size.mean_radius_km / 100000 * Math.hypot(1, focalLength / angularRadius);
    layer.tick(view, 600);
  };
  fit(4);
  const mesh = scene.getObjectByName('physical-body:sun'), compact = mesh.geometry;
  expect(decodeSurface).not.toHaveBeenCalled();
  fit(9);
  expect(scene.getObjectByName('physical-body:sun')).toBe(mesh);
  expect(mesh.geometry).not.toBe(compact);
  expect(layer.inspect().bodies[0].solarRepresentation).toBe('detailed');
  expect(decodeSurface).toHaveBeenCalledOnce();
  fit(6);
  expect(mesh.geometry).not.toBe(compact);
  fit(4);
  expect(mesh.geometry).toBe(compact);
  expect(decodeSurface.mock.calls[0][1].aborted).toBe(true);
  expect(layer.inspect().bodies[0].solarRepresentation).toBe('compact');
  layer.dispose();
});

it('applies distance and phase to real marker appearance without moving the body', () => {
  const layer = createBodyMeshes(new THREE.Scene());
  layer.update({ ...frame, sunPositionKm: [0, -1e8, 0] }, rows, relative, models);
  const near = camera(5), far = camera(3);
  layer.tick(near, 600);
  const nearAppearance = body(layer);
  layer.tick(far, 600);
  const farAppearance = body(layer);
  expect(farAppearance.diameterPx).toBeLessThan(nearAppearance.diameterPx);
  expect(farAppearance.relativeFlux).toBeLessThan(nearAppearance.relativeFlux);
  expect(farAppearance.brightness).toBeLessThan(nearAppearance.brightness);
  expect(farAppearance.phase).toBe(0);
  far.position.negate();
  far.lookAt(0, 0, 0);
  layer.tick(far, 600);
  expect(body(layer).relativeFlux).toBe(0);
  expect(body(layer).phase).toBe(Math.PI);
  expect(body(layer).center).toEqual([0, 0, 0]);
  layer.dispose();
});

it('orients source-sized Saturn rings with the globe and leaves space for the Cassini Division', () => {
  const scene = new THREE.Scene();
  const layer = createBodyMeshes(scene);
  const center = new THREE.Vector3(4, -2, 3);
  const view = camera(80);
  view.position.copy(center).add(new THREE.Vector3(0, 5, 1));
  view.lookAt(center);
  layer.update({ ...frame, sunPositionKm: [0, 0, 1e9] }, [{ id: 'saturn', position: [0, 0, 0] }],
    () => center.toArray(), new Map([['saturn', saturn]]));
  layer.tick(view, 600);
  expect(layer.inspect().ringMeshes).toBe(1);
  const globe = scene.getObjectByName('physical-body:saturn');
  const ring = scene.getObjectByName('physical-rings:saturn');
  expect(ring.position.toArray()).toEqual(center.toArray());
  expect(ring.quaternion.toArray()).toEqual(globe.quaternion.toArray());
  expect(ring.material).toMatchObject({
    side: THREE.DoubleSide, forceSinglePass: true, transparent: true, depthTest: true, depthWrite: false,
  });
  ring.updateMatrixWorld(true);
  const pole = new THREE.Vector3(0, 1, 0).applyQuaternion(globe.quaternion);
  const radii = new Set();
  const positions = ring.geometry.getAttribute('position');
  for (let i = 0; i < positions.count; i++) {
    expect(positions.getY(i)).toBeCloseTo(0, 12);
    radii.add(Math.round(100000 * Math.hypot(positions.getX(i), positions.getZ(i))));
  }
  expect([...radii].sort((a, b) => a - b)).toEqual([74658, 91975, 117507, 122340, 136780]);
  function intersectsRing(radiusKm, side) {
    // Probe away from the duplicated vertices along the mesh's angular seam.
    const azimuth = 0.713;
    const radius = radiusKm / 100000;
    const point = new THREE.Vector3(radius * Math.cos(azimuth), 0, radius * Math.sin(azimuth))
      .applyQuaternion(ring.quaternion).add(center);
    const origin = point.clone().addScaledVector(pole, side * 5);
    return new THREE.Raycaster(origin, pole.clone().multiplyScalar(-side)).intersectObject(ring, false).length > 0;
  }
  for (const side of [1, -1]) {
    expect([80000, 105000, 119000, 130000].map(radius => intersectsRing(radius, side))).toEqual([true, true, false, true]);
  }
  const diagnostics = layer.inspect().bodies[0].rings;
  expect(diagnostics).toMatchObject({
    sourceId: saturnRings.source_id, bands: saturnRings.bands, outerRadiusKm: 136780, normal: pole.toArray(),
  });
  expect(diagnostics.sunOpeningSine).toBeCloseTo(pole.y);
  expect(diagnostics.viewOpeningSine).toBeGreaterThan(0);
  view.position.copy(center).addScaledVector(pole, -5);
  view.lookAt(center);
  layer.tick(view, 600);
  expect(layer.inspect().bodies[0].rings.viewOpeningSine).toBeCloseTo(-1);
  expect(layer.pick(view, 300, 300, 600, 600)?.id).toBe('saturn');
  const delta = new THREE.Vector3(1, 2, 3);
  layer.rebase(delta);
  expect(ring.position.toArray()).toEqual(center.sub(delta).toArray());
  expect(ring.position.toArray()).toEqual(globe.position.toArray());
  layer.dispose();
});

it('allocates rings only for physical Saturn with orientation, follows globe LOD, and releases all ring resources', () => {
  const scene = new THREE.Scene();
  const layer = createBodyMeshes(scene);
  const saturnRows = [{ id: 'saturn', position: [0, 0, 0] }];
  const saturnModels = new Map([['saturn', saturn], ['earth', { ...model, rings: saturnRings }]]);
  function tickWithRadius(projectedRadius) {
    const view = camera(projectedRadius);
    view.position.multiplyScalar(60268 / radiusKm);
    layer.tick(view, 600);
  }
  layer.update(frame, saturnRows, relative, saturnModels);
  tickWithRadius(7);
  expect(layer.inspect().ringMeshes).toBe(0);
  tickWithRadius(9);
  const ring = scene.getObjectByName('physical-rings:saturn');
  const geometryDispose = vi.spyOn(ring.geometry, 'dispose');
  const materialDispose = vi.spyOn(ring.material, 'dispose');
  expect(layer.inspect().resources).toEqual({ geometries: 2, materials: 2, textures: 0 });
  tickWithRadius(6);
  expect(scene.getObjectByName('physical-rings:saturn')).toBe(ring);
  tickWithRadius(4);
  expect(geometryDispose).toHaveBeenCalledOnce();
  expect(materialDispose).toHaveBeenCalledOnce();
  expect(layer.inspect().ringMeshes).toBe(0);
  expect(layer.inspect().resources).toEqual({ geometries: 1, materials: 0, textures: 0 });
  tickWithRadius(9);
  const reloaded = scene.getObjectByName('physical-rings:saturn');
  expect(reloaded).toBeDefined();
  expect(reloaded).not.toBe(ring);
  layer.update({ ...frame, jd_tdb: 2470000 }, saturnRows, relative, saturnModels);
  tickWithRadius(9);
  expect(scene.getObjectByName('physical-rings:saturn')).toBeUndefined();
  layer.update(frame, rows, relative, saturnModels);
  layer.tick(camera(80), 600);
  expect(scene.getObjectByName('physical-body:earth')).toBeDefined();
  expect(scene.getObjectByName('physical-rings:saturn')).toBeUndefined();
  layer.dispose();
  expect(scene.children).toHaveLength(0);
});
