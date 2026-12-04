import { afterEach, expect, it, vi } from 'vitest';
import { Color, PerspectiveCamera, Scene } from 'three';
import { AU_KM } from '../src/physical/bodyPhysics.js';
import { createStellarSky, decodeStellarSky, loadStellarSky, MAX_SKY_ROWS } from '../src/physical/stellarSky.js';
import { magnitudeFlux, pointSignal } from '../src/physical/skyPhotometry.js';

const epoch = 2457389;
const bright = [25, 0.6, 0.8, 0, 0, 0, 1e-6, -1.1, 0.02, 1e-6];
const faint = [26, 0, 0, 1, NaN, NaN, NaN, 6.5, NaN, NaN];
function catalog(rows = [bright, faint]) {
  const bytes = new Uint8Array(24 + 40 * rows.length);
  const view = new DataView(bytes.buffer);
  view.setUint32(0, 0x4156534b);
  view.setUint16(4, 1, true);
  view.setUint16(6, 40, true);
  view.setUint32(8, rows.length, true);
  view.setUint32(12, 2, true);
  view.setFloat64(16, epoch, true);
  rows.forEach(([id, ...floats], index) => {
    view.setUint32(24 + index * 40, id, true);
    floats.forEach((value, field) => view.setFloat32(28 + index * 40 + field * 4, value, true));
  });
  return bytes;
}

afterEach(() => vi.unstubAllGlobals());

it('decodes magnitude ordering, ICRS axes and unknown motion/parallax without inventing a position', () => {
  const data = decodeStellarSky(catalog());
  expect(data).toMatchObject({ count: 2, epoch, photometry: 2, motions: 1, parallaxes: 1 });
  expect(data.ids).toEqual(new Uint32Array([25, 26]));
  expect(data.position).toEqual(new Float32Array([0.6, 0, -0.8, 0, 1, -0]));
  expect(data.motion).toEqual(new Float32Array([0, 1e-6, -0, 0, 0, 0]));
  expect(data.parallax).toEqual(new Float32Array([1e-6, 0]));
  expect(data.style[1]).toBeGreaterThan(10 * data.style[3]);
  expect(data.style[0]).toBeGreaterThan(data.style[2]);
  expect(pointSignal(0)).toBe(0);
  expect(pointSignal(Infinity)).toBe(1);
  expect(magnitudeFlux(5)).toBe(0.01);
});

it('rejects invalid lengths, unknown contracts, corrupted astrometry and duplicate IDs', () => {
  for (const [offset, value] of [[0, 0], [8, MAX_SKY_ROWS + 1], [12, 3]]) {
    const bytes = catalog();
    new DataView(bytes.buffer).setUint32(offset, value, true);
    expect(() => decodeStellarSky(bytes)).toThrow();
  }
  expect(() => decodeStellarSky(catalog().subarray(0, -1))).toThrow();
  expect(() => decodeStellarSky(catalog([bright, bright]))).toThrow();
  for (const [field, value] of [[1, Infinity], [2, 0.5], [4, 0.5], [5, NaN],
    [7, 99], [8, Infinity], [9, -0.1]]) {
    const row = [...bright];
    row[field] = value;
    expect(() => decodeStellarSky(catalog([row]))).toThrow();
  }
});

it('bounds the binary download and detects publication failure', async () => {
  const data = catalog();
  const stream = parts => new ReadableStream({ start(controller) {
    for (const part of parts) controller.enqueue(part);
    controller.close();
  } });
  const fetch = vi.fn();
  vi.stubGlobal('fetch', fetch);
  fetch.mockResolvedValueOnce(new Response(stream([data.subarray(0, 25), data.subarray(25)])));
  expect((await loadStellarSky(new AbortController().signal)).count).toBe(2);
  fetch.mockResolvedValueOnce(new Response(stream([new Uint8Array(MAX_SKY_ROWS * 40 + 25)])));
  await expect(loadStellarSky()).rejects.toThrow('размер');
  fetch.mockResolvedValueOnce(new Response('', { status: 503 }));
  await expect(loadStellarSky()).rejects.toThrow('503');
});

it('submits one directional batch and preserves the physical observer through a chart shift', () => {
  const scene = new Scene();
  scene.background = new Color(0x010206);
  const sky = createStellarSky(scene);
  const camera = new PerspectiveCamera();
  expect(sky.tick(epoch, [0, 0, 0], camera, 1)).toBe(false);
  sky.install(decodeStellarSky(catalog()));
  const batch = scene.getObjectByName('physical-stellar-sky');
  expect(batch.visible).toBe(false);
  expect(sky.tick(epoch + 365.25, [0, 0, AU_KM], camera, 2)).toBe(true);
  expect(batch.renderOrder).toBeLessThan(0);
  expect(batch.material).toMatchObject({ depthTest: false, depthWrite: false });
  expect(batch.geometry.index.array).toEqual(new Uint16Array([1, 0]));
  expect(batch.material.uniforms.elapsedYears.value).toBe(1);
  expect(batch.material.uniforms.pixelRatio.value).toBe(2);
  expect(batch.material.uniforms.observerAU.value.toArray()).toEqual([0, 1, -0]);
  expect(sky.inspect()).toMatchObject({ count: 2, visible: true, bufferBytes: 100 });
  camera.position.y = 0.75;
  expect(sky.tick(epoch + 365.25, [0, 0, AU_KM - 75000], camera, 2)).toBe(false);
  expect(sky.tick(null, [0, 0, 0], camera, 2)).toBe(true);
  expect(batch.visible).toBe(false);
  const release = vi.spyOn(batch.geometry, 'dispose');
  sky.dispose();
  sky.dispose();
  expect(release).toHaveBeenCalledOnce();
  expect(sky.inspect()).toBeNull();
  expect(scene.children).toEqual([]);
});
