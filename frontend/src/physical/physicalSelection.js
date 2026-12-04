import { Mesh, RingGeometry, ShaderMaterial, Vector2 } from 'three';

export function createPhysicalSelection(scene) {
  const geometry = new RingGeometry(0.5, 1, 64);
  const material = new ShaderMaterial({
    depthWrite: false,
    toneMapped: false,
    uniforms: { extent: { value: new Vector2() }, radius: { value: 0 } },
    vertexShader: `#include <common>
      #include <logdepthbuf_pars_vertex>
      uniform vec2 extent;
      uniform float radius;
      void main() {
        gl_Position = projectionMatrix * modelViewMatrix * vec4(0., 0., 0., 1.);
        float ringRadius = radius - (length(position.xy) < 0.75 ? 1.5 : 0.);
        gl_Position.xy += normalize(position.xy) * extent * ringRadius * gl_Position.w;
        #include <logdepthbuf_vertex>
      }`,
    fragmentShader: `#include <logdepthbuf_pars_fragment>
      void main() {
        #include <logdepthbuf_fragment>
        gl_FragColor = vec4(1., .78, .25, 1.);
        #include <colorspace_fragment>
      }`,
  });
  const ring = new Mesh(geometry, material);
  ring.name = 'physical-selection';
  ring.frustumCulled = false;
  ring.renderOrder = 1;
  scene.add(ring);
  return {
    show(center, radius, aspect, height) {
      ring.position.copy(center);
      material.uniforms.extent.value.set(2 / (aspect * height), 2 / height);
      material.uniforms.radius.value = radius;
      ring.visible = true;
    },
    hide() { ring.visible = false; },
    dispose() { scene.remove(ring); geometry.dispose(); material.dispose(); },
  };
}
