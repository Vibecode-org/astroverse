import { Color, DoubleSide, Float32BufferAttribute, MathUtils, Mesh, RingGeometry, ShaderMaterial, Vector3 } from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { KM_PER_RENDER_UNIT } from './coordinates.js';

const SEGMENTS = 192;
// Illustrative colors and alpha. The dense B ring dims most on its unlit face.
// NASA Cassini qualitative reference: PIA07055, A Full Sweep of Saturn's Rings.
const BAND_STYLE = {
  c: { color: '#a8a093', opacity: 0.38, oppositeGain: 0.82 },
  b: { color: '#e5d7ba', opacity: 0.85, oppositeGain: 0.075 },
  a: { color: '#cfc5b2', opacity: 0.68, oppositeGain: 0.46 },
};

export function outerRingRadiusKm(rings) {
  return Math.max(...rings.bands.map(band => band.outer_radius_km));
}

function ringGeometry(bands) {
  const parts = bands.map(band => {
    const { color, opacity, oppositeGain } = BAND_STYLE[band.id];
    const tint = new Color(color);
    const part = new RingGeometry(
      band.inner_radius_km / KM_PER_RENDER_UNIT,
      band.outer_radius_km / KM_PER_RENDER_UNIT,
      SEGMENTS,
    );
    // Three's default XY plane faces +Z. The IAU-oriented body plane is XZ with +Y north.
    part.rotateX(-Math.PI / 2);
    part.deleteAttribute('normal');
    part.deleteAttribute('uv');
    const count = part.getAttribute('position').count;
    const style = new Float32Array(count * 4);
    const tintOpacity = [tint.r, tint.g, tint.b, opacity];
    for (let i = 0; i < count; i++) style.set(tintOpacity, i * 4);
    part.setAttribute('bandStyle', new Float32BufferAttribute(style, 4));
    part.setAttribute('oppositeGain', new Float32BufferAttribute(new Float32Array(count).fill(oppositeGain), 1));
    return part;
  });
  const geometry = mergeGeometries(parts);
  for (const part of parts) part.dispose();
  return geometry;
}

export function createSaturnRings(model) {
  const geometry = ringGeometry(model.bands);
  const material = new ShaderMaterial({
    side: DoubleSide,
    transparent: true,
    forceSinglePass: true,
    depthTest: true,
    depthWrite: false,
    toneMapped: false,
    uniforms: { sunSide: { value: 0 }, directLight: { value: 0.55 } },
    vertexShader: `#include <common>
      #include <logdepthbuf_pars_vertex>
      attribute vec4 bandStyle;
      attribute float oppositeGain;
      varying vec4 ringStyle;
      varying float unlitGain;
      void main() {
        ringStyle = bandStyle;
        unlitGain = oppositeGain;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.);
        #include <logdepthbuf_vertex>
      }`,
    fragmentShader: `#include <logdepthbuf_pars_fragment>
      uniform float sunSide, directLight;
      varying vec4 ringStyle;
      varying float unlitGain;
      void main() {
        #include <logdepthbuf_fragment>
        bool litFace = sunSide == 0. || gl_FrontFacing == (sunSide > 0.);
        gl_FragColor = vec4(ringStyle.rgb * directLight * (litFace ? 1. : unlitGain), ringStyle.a);
        #include <colorspace_fragment>
      }`,
  });
  const mesh = new Mesh(geometry, material);
  mesh.name = 'physical-rings:saturn';
  const normal = new Vector3();
  const eye = new Vector3();
  let sunOpeningSine = null;
  let viewOpeningSine = null;

  return {
    mesh,
    setPose(center, rotation) {
      mesh.position.copy(center);
      mesh.quaternion.copy(rotation);
      normal.set(0, 1, 0).applyQuaternion(rotation);
    },
    updateLight(light, exposure, camera) {
      sunOpeningSine = light ? MathUtils.clamp(normal.dot(light.direction), -1, 1) : null;
      eye.subVectors(camera.position, mesh.position);
      viewOpeningSine = eye.lengthSq() > 0 ? MathUtils.clamp(normal.dot(eye.normalize()), -1, 1) : null;
      material.uniforms.sunSide.value = Math.sign(sunOpeningSine ?? 0);
      material.uniforms.directLight.value = light
        ? Math.min(1, 1.65 * Math.abs(sunOpeningSine) * light.irradianceAt1Au * exposure) : 0.55;
    },
    inspect: () => ({
      sourceId: model.source_id,
      bands: model.bands.map(band => ({ ...band })),
      outerRadiusKm: outerRingRadiusKm(model),
      center: mesh.position.toArray(),
      quaternion: mesh.quaternion.toArray(),
      normal: normal.toArray(),
      sunOpeningSine,
      viewOpeningSine,
      litFace: sunOpeningSine && viewOpeningSine ? sunOpeningSine * viewOpeningSine > 0 : null,
      directLight: material.uniforms.directLight.value,
    }),
    dispose() {
      geometry.dispose();
      material.dispose();
    },
  };
}
