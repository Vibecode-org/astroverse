import { Color, ShaderMaterial, Vector2, Vector3 } from 'three';

const SUN_TINT = '#fff5d5';

export function createSurfaceMaterial(entry) {
  const registration = entry.model.surface?.registration;
  const longitudeSign = registration?.longitude_direction === 'west' ? -1 : 1;
  const longitudeOffset = (registration?.longitude_at_u0_deg ?? -180) / 360;
  const geometricAlbedo = entry.model.photometry?.geometric_albedo;
  const fallbackReflectance = geometricAlbedo == null ? 1 : Math.min(1, 1.5 * geometricAlbedo);
  return new ShaderMaterial({
    toneMapped: false,
    uniforms: {
      surface: { value: null }, hasMap: { value: false },
      tint: { value: new Color(entry.id === 'sun' ? SUN_TINT : '#a5a5a5') },
      axes: { value: entry.scale.clone().divideScalar(entry.radius) },
      sunDirection: { value: new Vector3() }, incidentLight: { value: 1 },
      fallbackReflectance: { value: fallbackReflectance },
      emissive: { value: entry.id === 'sun' }, illuminated: { value: false },
      longitudeSign: { value: longitudeSign }, longitudeOffset: { value: longitudeOffset },
      northAtTop: { value: registration?.north_at_top !== false },
      graphicLatitude: { value: registration?.latitude_type === 'planetographic' },
    },
    vertexShader: `#include <common>
      #include <logdepthbuf_pars_vertex>
      uniform vec3 axes, sunDirection;
      uniform float longitudeSign, longitudeOffset;
      uniform bool northAtTop, graphicLatitude;
      varying vec2 surfaceUv;
      varying vec4 normalAndLight;
      void main() {
        vec3 mapNormal = normalize(graphicLatitude ? position / axes : position * axes);
        // Only triaxial surfaces need a longitude correction. Keep the seam
        // at the two UV edges so interpolation cannot run across the globe.
        float adjustment = 0.;
        if (abs(axes.x - axes.z) > 0.000001 && abs(position.y) < 0.999999) {
          float nominal = atan(-position.z, position.x);
          float corrected = atan(-mapNormal.z, mapNormal.x);
          adjustment = (mod(corrected - nominal + PI, 2. * PI) - PI) / (2. * PI);
        }
        float u = longitudeSign * (uv.x - 0.5 + adjustment) - longitudeOffset;
        float v = asin(clamp(mapNormal.y, -1., 1.)) / PI + 0.5;
        surfaceUv = vec2(u, northAtTop ? v : 1. - v);
        vec3 viewNormal = normalMatrix * normal;
        vec3 light = (viewMatrix * vec4(sunDirection, 0.)).xyz;
        // The dot product with the constant light direction commutes with interpolation.
        normalAndLight = vec4(viewNormal, dot(viewNormal, light));
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.);
        #include <logdepthbuf_vertex>
      }`,
    fragmentShader: `#include <common>
      #include <logdepthbuf_pars_fragment>
      uniform sampler2D surface;
      uniform vec3 tint;
      uniform float fallbackReflectance, incidentLight;
      uniform bool hasMap, illuminated, emissive;
      varying vec2 surfaceUv;
      varying vec4 normalAndLight;
      void main() {
        #include <logdepthbuf_fragment>
        float incidence = emissive ? 1. : illuminated
          ? max(0., normalAndLight.w * inversesqrt(dot(normalAndLight.xyz, normalAndLight.xyz))) * incidentLight : 0.55;
        vec3 shaded = vec3(0.);
        if (hasMap) {
          // Compute gradients before the varying branch so the terminator keeps the same mip selection.
          vec2 dx = dFdx(surfaceUv), dy = dFdy(surfaceUv);
          if (incidence > 0.) shaded = textureGrad(surface, surfaceUv, dx, dy).rgb * incidence;
        } else {
          shaded = tint * incidence * (illuminated && !emissive ? fallbackReflectance : 1.);
        }
        gl_FragColor = vec4(shaded, 1.);
        #include <colorspace_fragment>
      }`,
  });
}

export function createSolarCoverageMaterial() {
  return new ShaderMaterial({
    transparent: true,
    premultipliedAlpha: true,
    depthWrite: false,
    toneMapped: false,
    uniforms: {
      viewportPx: { value: new Vector2() },
      radius: { value: 0 },
      areaPx2: { value: 0 },
      tint: { value: new Color(SUN_TINT) },
    },
    vertexShader: `#include <common>
      #include <logdepthbuf_pars_vertex>
      uniform vec2 viewportPx;
      uniform float radius;
      varying vec2 centerPx;
      void main() {
        vec4 center = modelViewMatrix * vec4(0., 0., 0., 1.);
        vec4 clip = projectionMatrix * center;
        vec2 ndc = clip.xy / clip.w;
        centerPx = (ndc * .5 + .5) * viewportPx;
        // Depth of the photosphere on the central ray, including logarithmic depth.
        center.xyz *= 1. - radius / length(center.xyz);
        gl_Position = projectionMatrix * center;
        // Include complete pixel cells; the fragment weights determine coverage.
        gl_Position.xy = (ndc + 4. * position.xy / viewportPx) * gl_Position.w;
        #include <logdepthbuf_vertex>
      }`,
    fragmentShader: `#include <logdepthbuf_pars_fragment>
      uniform float areaPx2;
      uniform vec3 tint;
      varying vec2 centerPx;
      void main() {
        vec2 weight = max(vec2(0.), 1. - abs(floor(gl_FragCoord.xy) + .5 - centerPx));
        float coverage = areaPx2 * weight.x * weight.y;
        if (coverage <= 0.) discard;
        #include <logdepthbuf_fragment>
        // Convert the covered linear emission to the framebuffer color space.
        gl_FragColor = vec4(tint * coverage, coverage);
        #include <colorspace_fragment>
      }`,
  });
}
