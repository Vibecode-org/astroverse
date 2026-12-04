import { BufferAttribute, BufferGeometry, Points, ShaderMaterial, Vector3 } from 'three';
import { AU_KM } from './bodyPhysics.js';
import { physicalOffset } from './coordinates.js';
import { magnitudeFlux, pointSignal, pointSpreadDiameter } from './skyPhotometry.js';

const HEADER_BYTES = 24;
const ROW_BYTES = 40;
export const MAX_SKY_ROWS = 20000;
const MAX_BYTES = HEADER_BYTES + MAX_SKY_ROWS * ROW_BYTES;

export function decodeStellarSky(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (bytes.byteLength < HEADER_BYTES || view.getUint32(0) !== 0x4156534b
      || view.getUint16(4, true) !== 1 || view.getUint16(6, true) !== ROW_BYTES)
    throw new Error('Некорректная версия каталога звёзд');
  const count = view.getUint32(8, true);
  const photometry = view.getUint32(12, true);
  const epoch = view.getFloat64(16, true);
  if (!count || count > MAX_SKY_ROWS || bytes.byteLength !== HEADER_BYTES + ROW_BYTES * count
      || (photometry !== 1 && photometry !== 2) || !Number.isFinite(epoch) || Math.abs(epoch - 2451545) > 36525)
    throw new Error('Некорректные параметры каталога звёзд');
  const ids = new Uint32Array(count);
  const position = new Float32Array(count * 3);
  const motion = new Float32Array(count * 3);
  const parallax = new Float32Array(count);
  const style = new Float32Array(count * 2);
  const tint = new Float32Array(count * 3);
  const idSet = new Set();
  let minMagnitude = Infinity, maxMagnitude = -Infinity, motions = 0, parallaxes = 0;
  for (let i = 0; i < count; i++) {
    const base = HEADER_BYTES + ROW_BYTES * i;
    const id = view.getUint32(base, true);
    const f = offset => view.getFloat32(base + offset, true);
    const x = f(4), y = f(8), z = f(12);
    const dx = f(16), dy = f(20), dz = f(24);
    const magnitude = f(28), color = f(32), px = f(36);
    const finiteMotion = Number.isFinite(dx) && Number.isFinite(dy) && Number.isFinite(dz);
    if (!id || idSet.has(id) || !Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)
        || Math.abs(Math.hypot(x, y, z) - 1) > 2e-6
        || (finiteMotion ? Math.hypot(dx, dy, dz) > 0.01 : !(Number.isNaN(dx) && Number.isNaN(dy) && Number.isNaN(dz)))
        || !(magnitude >= -10 && magnitude <= 20) || (!Number.isNaN(color) && !Number.isFinite(color))
        || (!Number.isNaN(px) && !(px > 0 && px <= 0.001))) throw new Error('Некорректная запись каталога звёзд');
    idSet.add(id);
    ids[i] = id;
    // ICRS -> render X,Z,-Y. Motion uses the same axes and Julian years.
    position.set([x, z, -y], i * 3);
    if (finiteMotion) {
      motion.set([dx, dz, -dy], i * 3);
      motions++;
    }
    if (!Number.isNaN(px)) {
      parallax[i] = px;
      parallaxes++;
    }
    const signal = pointSignal(magnitudeFlux(magnitude));
    style.set([pointSpreadDiameter(signal), signal], i * 2);
    // A modest display tint from the catalog color index.
    const warm = Number.isNaN(color) ? 0.5 : Math.max(0, Math.min(1, (color + 0.4) / 2.5));
    tint.set([0.78 + 0.22 * warm, 0.88 + 0.06 * warm, 1 - 0.30 * warm], i * 3);
    minMagnitude = Math.min(minMagnitude, magnitude);
    maxMagnitude = Math.max(maxMagnitude, magnitude);
  }
  return { ids, position, motion, parallax, style, tint, count, epoch, photometry,
    minMagnitude, maxMagnitude, motions, parallaxes };
}

export async function loadStellarSky(signal) {
  const response = await fetch('/api/stellar-sky', { signal });
  if (!response.ok || !response.body) throw new Error(`Каталог звёзд: HTTP ${response.status}`);
  const buffer = new Uint8Array(MAX_BYTES);
  let size = 0;
  const reader = response.body.getReader();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value.length > MAX_BYTES - size) throw new Error('Превышен размер каталога звёзд');
      buffer.set(value, size);
      size += value.length;
    }
  } finally {
    await reader.cancel();
  }
  return decodeStellarSky(buffer.subarray(0, size));
}

export function createStellarSky(scene) {
  let points = null, catalog = null, needsDraw = false;
  const observer = new Vector3();
  return {
    install(data) {
      const geometry = new BufferGeometry();
      for (const [name, width] of [['position', 3], ['motion', 3], ['parallax', 1], ['style', 2], ['tint', 3]]) {
        geometry.setAttribute(name, new BufferAttribute(data[name], width));
      }
      const order = Uint16Array.from(data.ids, (_, index) => index);
      order.sort((a, b) => data.style[2 * a + 1] - data.style[2 * b + 1]);
      geometry.setIndex(new BufferAttribute(order, 1));
      const material = new ShaderMaterial({
        toneMapped: false, depthTest: false, depthWrite: false,
        uniforms: {
          elapsedYears: { value: 0 }, observerAU: { value: new Vector3() },
          pixelRatio: { value: 1 }, background: { value: scene.background.clone() },
        },
        vertexShader: `
          attribute vec3 motion, tint;
          attribute float parallax;
          attribute vec2 style;
          uniform float elapsedYears, pixelRatio;
          uniform vec3 observerAU;
          varying vec3 pointTint;
          void main() {
            vec3 direction = normalize(position + elapsedYears * motion) - parallax * observerAU;
            vec4 clip = projectionMatrix * vec4(mat3(viewMatrix) * direction, 1.);
            // Sky directions have no artificial render distance. Use the
            // camera rotation and clip behind the eye at the far plane.
            gl_Position = vec4(clip.xy, .999999 * clip.w, clip.w);
            gl_PointSize = style.x * pixelRatio;
            pointTint = tint * style.y;
          }`,
        fragmentShader: `
          uniform vec3 background;
          varying vec3 pointTint;
          void main() {
            vec2 offset = 2. * (gl_PointCoord - .5);
            float r2 = dot(offset, offset);
            if (r2 >= 1.) discard;
            float profile = exp(-3. * r2) * (1. - smoothstep(.45, 1., r2));
            gl_FragColor = vec4(background + profile * pointTint, 1.);
            #include <colorspace_fragment>
          }`,
      });
      this.dispose();
      points = new Points(geometry, material);
      points.frustumCulled = false;
      points.renderOrder = -1;
      points.name = 'physical-stellar-sky';
      points.visible = false;
      catalog = data;
      scene.add(points);
      needsDraw = true;
    },
    tick(jdTdb, origin, camera, pixelRatio) {
      const changed = needsDraw;
      needsDraw = false;
      if (!points) return changed;
      const isVisible = Number.isFinite(jdTdb);
      const visibilityChanged = points.visible !== isVisible;
      points.visible = isVisible;
      if (!isVisible) return changed || visibilityChanged;
      const uniforms = points.material.uniforms;
      const years = (jdTdb - catalog.epoch) / 365.25;
      const [dx, dy, dz] = physicalOffset(camera.position);
      observer.set(origin[0] + dx, origin[2] + dz, -(origin[1] + dy)).divideScalar(AU_KM);
      const baselineChanged = observer.distanceToSquared(uniforms.observerAU.value) > 1e-18;
      const updated = years !== uniforms.elapsedYears.value || baselineChanged || pixelRatio !== uniforms.pixelRatio.value;
      uniforms.elapsedYears.value = years;
      if (baselineChanged) uniforms.observerAU.value.copy(observer);
      uniforms.pixelRatio.value = pixelRatio;
      return changed || visibilityChanged || updated;
    },
    inspect: () => catalog && {
      count: catalog.count, epoch: catalog.epoch, photometry: catalog.photometry,
      minMagnitude: catalog.minMagnitude, maxMagnitude: catalog.maxMagnitude,
      motions: catalog.motions, parallaxes: catalog.parallaxes, visible: points.visible,
      bufferBytes: (catalog.position.length + catalog.motion.length + catalog.parallax.length
        + catalog.style.length + catalog.tint.length) * Float32Array.BYTES_PER_ELEMENT
        + points.geometry.index.array.byteLength,
    },
    dispose() {
      if (!points) return;
      scene.remove(points);
      points.geometry.dispose();
      points.material.dispose();
      points = null;
      catalog = null;
      needsDraw = true;
    },
  };
}
