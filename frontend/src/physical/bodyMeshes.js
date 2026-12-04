import * as THREE from 'three';
import { AU_KM, bodyOrientation, lambertPhase, solarIllumination } from './bodyPhysics.js';
import { angularRadiusPx, bodyAxesKm, BODY_LOD, markerAppearance } from './physicalAppearance.js';
import { createSolarCoverageMaterial, createSurfaceMaterial } from './surfaceMaterial.js';
import { createSurfaceTextures } from './surfaceTextures.js';
import { createSaturnRings, outerRingRadiusKm } from './saturnRings.js';
import { KM_PER_RENDER_UNIT } from './coordinates.js';

export { BODY_LOD };

const unitSphere = new THREE.Sphere(new THREE.Vector3(), 1);
const SOLAR_VISIBILITY_RAYS = Array.from({ length: 24 }, (_, index) => {
  const azimuth = index * Math.PI * (3 - Math.sqrt(5));
  const radius = Math.sqrt((index + 0.5) / 24);
  return [radius * Math.cos(azimuth), radius * Math.sin(azimuth)];
});

function subpixelSolarProjection(center, radius, focalX, focalY) {
  const depth = -center.z;
  if (depth <= radius) return null;
  const tangentDepth = Math.sqrt((depth - radius) * (depth + radius));
  const minor = radius / tangentDepth;
  // A sphere seen off axis projects to an ellipse in the camera's focal plane.
  const eccentricity = Math.hypot(center.x, center.y);
  const major = minor * Math.hypot(1, eccentricity / tangentDepth);
  if (major * 2 * Math.max(focalX, focalY) >= 1) return null;
  const centerScale = depth / (tangentDepth * tangentDepth);
  return {
    areaPx2: Math.PI * major * minor * focalX * focalY,
    centerX: center.x * centerScale,
    centerY: center.y * centerScale,
    cos: eccentricity ? center.x / eccentricity : 1,
    sin: eccentricity ? center.y / eccentricity : 0,
    major, minor,
  };
}

// Scene-owned resources and canonical-equivalent chart centers. The marker layer
// keeps one slot per row irrespective of which representation it draws.
export function createBodyMeshes(scene, { decodeSurface } = {}) {
  const entries = new Map();
  const surfaces = createSurfaceTextures(decodeSurface);
  const frustum = new THREE.Frustum();
  const projectionView = new THREE.Matrix4();
  const sphere = new THREE.Sphere();
  const raycaster = new THREE.Raycaster();
  const localRay = new THREE.Ray();
  const hit = new THREE.Vector3();
  const observer = new THREE.Vector3();
  const occluderOffset = new THREE.Vector3();
  const sampleDirection = new THREE.Vector3();
  const scale = new THREE.Vector3();
  const ndc = new THREE.Vector2();
  const deviceViewport = new THREE.Vector2();
  const quaternion = new THREE.Quaternion();
  const sunCenter = new THREE.Vector3();
  const auRender = AU_KM / KM_PER_RENDER_UNIT;
  const occluderTransforms = Array.from({ length: BODY_LOD.meshes }, () => new THREE.Matrix4());
  let active = [];
  let geometry = null;
  let compactSolarGeometry = null;
  let solarCoverageGeometry = null;
  let solarCoverageMaterial = null;
  let exposure = 1;
  let hasSunCenter = false;

  function detachRings(entry) {
    if (!entry.rings) return;
    scene.remove(entry.rings.mesh);
    entry.rings.dispose();
    entry.rings = null;
  }

  function detach(entry) {
    if (!entry.mesh) return;
    detachRings(entry);
    scene.remove(entry.mesh);
    entry.surfaceMaterial?.dispose();
    entry.surfaceMaterial = null;
    surfaces.release(entry.surface);
    entry.surface = null;
    entry.mesh = null;
    entry.detailed = false;
    entry.subpixel = false;
  }

  function updateGeometry(entry) {
    const threshold = entry.detailed ? BODY_LOD.exitRadiusPx : BODY_LOD.enterRadiusPx;
    const subpixel = entry.solarProjection != null;
    const detailed = !subpixel && (!entry.solarDisk || entry.radiusPx >= threshold);
    if (entry.mesh && entry.detailed === detailed && entry.subpixel === subpixel) return false;
    const bodyGeometry = subpixel ? (solarCoverageGeometry ??= new THREE.PlaneGeometry(2, 2)) : detailed
      ? (geometry ??= new THREE.SphereGeometry(1, 96, 48))
      : (compactSolarGeometry ??= new THREE.SphereGeometry(1, 32, 16));
    const material = subpixel ? (solarCoverageMaterial ??= createSolarCoverageMaterial())
      : (entry.surfaceMaterial ??= createSurfaceMaterial(entry));
    if (!entry.mesh) {
      const mesh = new THREE.Mesh(bodyGeometry, material);
      mesh.name = `physical-body:${entry.id}`;
      mesh.frustumCulled = false;
      scene.add(mesh);
      entry.mesh = mesh;
    } else {
      entry.mesh.geometry = bodyGeometry;
      entry.mesh.material = material;
    }
    entry.detailed = detailed;
    entry.subpixel = subpixel;
    if (detailed && entry.model.surface?.url) {
      entry.surface = surfaces.acquire(entry.model.surface);
    } else {
      surfaces.release(entry.surface);
      entry.surface = null;
    }
    return true;
  }

  function transform(entry) {
    entry.mesh.position.copy(entry.center);
    entry.mesh.quaternion.copy(entry.orientation ?? quaternion);
    entry.mesh.scale.copy(entry.scale);
    entry.mesh.updateMatrixWorld(true);
    entry.inverse.copy(entry.mesh.matrixWorld).invert();
    entry.rings?.setPose(entry.center, entry.orientation);
  }

  function intersects(entry, from, direction, maxDistance = Infinity) {
    localRay.origin.copy(from).applyMatrix4(entry.inverse);
    if (localRay.origin.lengthSq() <= 1) return Infinity;
    localRay.direction.copy(direction).transformDirection(entry.inverse);
    if (!localRay.intersectSphere(unitSphere, hit)) return Infinity;
    const distance = hit.applyMatrix4(entry.mesh.matrixWorld).distanceTo(from);
    return distance < maxDistance ? distance : Infinity;
  }

  function visibleSolarArea(sun, camera) {
    const projection = sun.solarProjection;
    observer.subVectors(sun.center, camera.position);
    const distance = observer.length();
    observer.divideScalar(distance);
    const coneSlope = sun.radius / Math.sqrt((distance - sun.radius) * (distance + sun.radius));
    const occluders = active.filter(entry => {
      if (entry === sun) return false;
      occluderOffset.subVectors(entry.center, camera.position);
      const along = occluderOffset.dot(observer);
      if (along < -entry.radius || along - entry.radius > distance + sun.radius) return false;
      const reach = entry.radius + Math.max(0, along + entry.radius) * coneSlope;
      return occluderOffset.addScaledVector(observer, -along).lengthSq() <= reach * reach;
    });
    if (!occluders.length) return projection.areaPx2;

    // Test rays inside the source before reconstruction can move its light to
    // destination pixels outside the foreground limb.
    const { centerX, centerY, major, minor, cos, sin } = projection;
    let visibleRays = 0;
    for (const [x, y] of SOLAR_VISIBILITY_RAYS) {
      const slopeX = centerX + major * x * cos - minor * y * sin;
      const slopeY = centerY + major * x * sin + minor * y * cos;
      sampleDirection.set(slopeX, slopeY, -1).transformDirection(camera.matrixWorld);
      const solarDistance = intersects(sun, camera.position, sampleDirection);
      const nearDistance = camera.near * Math.hypot(slopeX, slopeY, 1);
      if (!Number.isFinite(solarDistance) || solarDistance < nearDistance) continue;
      if (occluders.every(entry => {
        const hitDistance = intersects(entry, camera.position, sampleDirection, solarDistance);
        return hitDistance === Infinity || hitDistance < nearDistance;
      })) visibleRays++;
    }
    return projection.areaPx2 * (visibleRays / SOLAR_VISIBILITY_RAYS.length);
  }

  function occludes(camera, center, excludeId) {
    observer.subVectors(center, camera.position);
    const distance = observer.length();
    if (!(distance > 0)) return false;
    observer.divideScalar(distance);
    const view = camera.matrixWorldInverse.elements;
    const depthFactor = -(view[2] * observer.x + view[6] * observer.y + view[10] * observer.z);
    return active.some(entry => {
      if (!entry.mesh || entry.id === excludeId) return false;
      const hitDistance = intersects(entry, camera.position, observer, distance);
      return Number.isFinite(hitDistance) && hitDistance * depthFactor >= camera.near;
    });
  }

  return {
    update(frame, rows, relative, models) {
      const live = new Set();
      hasSunCenter = false;
      exposure = 1;
      if (frame && frame.synthetic !== true && models?.size) {
        const residentSun = rows.find(row => row.id === 'sun');
        const sun = residentSun?.position ?? frame.sunPositionKm ?? frame.sun_position_km;
        if (Array.isArray(sun) && sun.length === 3 && sun.every(Number.isFinite)) {
          sunCenter.fromArray(relative(residentSun ?? { id: 'sun', position: sun }));
          hasSunCenter = true;
        }
        // The accepted solar reference supplies a photosphere without adding a
        // resident sector row. A resident Sun already represents this same ID.
        const solarModel = models.get('sun');
        const hasSolarReference = !residentSun && hasSunCenter && (solarModel?.shape || solarModel?.size);
        const renderRows = hasSolarReference ? rows.concat({ id: 'sun', position: sun }) : rows;
        for (const row of renderRows) {
          const model = models.get(row.id);
          if (!model || !(model.shape || model.size || model.photometry)) continue;
          live.add(row.id);
          const orientation = bodyOrientation(model.orientation, frame.jd_tdb);
          const axes = bodyAxesKm(model, Boolean(orientation));
          scale.fromArray(axes ?? [0, 0, 0]).divideScalar(KM_PER_RENDER_UNIT);
          let entry = entries.get(row.id);
          if (entry && (entry.model !== model || !entry.scale.equals(scale))) {
            detach(entry);
            entries.delete(row.id);
            entry = null;
          }
          if (!entry) {
            entry = {
              id: row.id, model, center: new THREE.Vector3(), scale: scale.clone(),
              inverse: new THREE.Matrix4(), radius: Math.max(scale.x, scale.y, scale.z),
              radiusKm: model.size?.mean_radius_km ?? (axes ? Math.cbrt(axes[0] * axes[1] * axes[2]) : null),
              solarDisk: row.id === 'sun' && axes !== null,
              mesh: null, surface: null, detailed: false, radiusPx: 0, phase: null,
            };
            entries.set(row.id, entry);
          }
          entry.center.fromArray(relative(row));
          entry.orientation = orientation;
          entry.light = solarIllumination(row.position, sun);
          entry.ringModel = row.id === 'saturn' && orientation && entry.radius > 0 ? model.rings : null;
          entry.ringRadius = entry.ringModel ? outerRingRadiusKm(entry.ringModel) / KM_PER_RENDER_UNIT : 0;
          if (!entry.ringModel) detachRings(entry);
          if (entry.mesh) transform(entry);
        }
      }
      for (const [id, entry] of entries) {
        if (!live.has(id)) {
          detach(entry);
          entries.delete(id);
        }
      }
      active = active.filter(entry => entry.mesh);
    },

    tick(camera, height, pixelRatio = 1) {
      if (!entries.size) return false;
      camera.updateMatrixWorld();
      frustum.setFromProjectionMatrix(projectionView.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse));
      const focalLength = height * camera.projectionMatrix.elements[5] / 2;
      deviceViewport.set(Math.floor(Math.round(height * camera.aspect) * pixelRatio), Math.floor(height * pixelRatio));
      const focalX = deviceViewport.x * camera.projectionMatrix.elements[0] / 2;
      const focalY = deviceViewport.y * camera.projectionMatrix.elements[5] / 2;
      // A local observer adapts to the solar flux at the eye. Selection and
      // chart changes cannot alter the gain for the same physical observer.
      exposure = hasSunCenter
        ? THREE.MathUtils.clamp(camera.position.distanceToSquared(sunCenter) / (auRender * auRender), 1 / 64, 1024)
        : 1;
      const candidates = [];
      let changed = false;

      for (const entry of entries.values()) {
        observer.subVectors(camera.position, entry.center);
        const distance = observer.length();
        entry.distance = distance;
        entry.radiusPx = angularRadiusPx(entry.radius, distance, focalLength);
        entry.phase = entry.light && distance > 0
          ? Math.acos(THREE.MathUtils.clamp(observer.dot(entry.light.direction) / distance, -1, 1)) : null;
        entry.appearance = markerAppearance(entry.radiusPx, distance, entry.model, entry.light, lambertPhase(entry.phase), entry.radiusKm);

        const threshold = entry.mesh ? BODY_LOD.exitRadiusPx : BODY_LOD.enterRadiusPx;
        if (!entry.solarDisk && entry.radiusPx < threshold) continue;
        sphere.set(entry.center, Math.max(entry.radius, entry.ringRadius));
        if (!frustum.intersectsSphere(sphere)) continue;
        entry.solarProjection = entry.solarDisk && entry.radiusPx * 2 * pixelRatio < 1
          ? subpixelSolarProjection(observer.copy(entry.center).applyMatrix4(camera.matrixWorldInverse), entry.radius, focalX, focalY)
          : null;
        candidates.push(entry);
      }

      candidates.sort((a, b) => Number(b.solarDisk) - Number(a.solarDisk)
        || b.radiusPx - a.radiusPx || Number(Boolean(b.mesh)) - Number(Boolean(a.mesh))
        || (a.id < b.id ? -1 : 1));
      candidates.length = Math.min(candidates.length, BODY_LOD.meshes);
      for (const entry of active) {
        if (!candidates.includes(entry)) {
          detach(entry);
          changed = true;
        }
      }
      active = candidates;
      active.forEach((entry, index) => {
        if (updateGeometry(entry)) changed = true;
        if (entry.ringModel && !entry.rings) {
          entry.rings = createSaturnRings(entry.ringModel);
          scene.add(entry.rings.mesh);
          changed = true;
        }
        transform(entry);
        entry.rings?.updateLight(entry.light, exposure, camera);
        occluderTransforms[index].copy(entry.inverse);
        const uniforms = entry.mesh.material.uniforms;
        if (entry.subpixel) return;
        const texture = entry.surface?.texture ?? null;
        if (uniforms.surface.value !== texture) {
          uniforms.surface.value = texture;
          uniforms.hasMap.value = Boolean(texture);
          changed = true;
        }
        uniforms.illuminated.value = Boolean(entry.light);
        if (entry.light) {
          uniforms.sunDirection.value.copy(entry.light.direction);
          uniforms.incidentLight.value = entry.light.irradianceAt1Au * exposure;
        }
      });
      const subpixelSun = entries.get('sun');
      if (subpixelSun?.subpixel) {
        const uniforms = solarCoverageMaterial.uniforms;
        uniforms.viewportPx.value.copy(deviceViewport);
        uniforms.radius.value = subpixelSun.radius;
        uniforms.areaPx2.value = visibleSolarArea(subpixelSun, camera);
      }
      return changed;
    },

    rebase(delta) {
      if (hasSunCenter) sunCenter.sub(delta);
      for (const entry of entries.values()) {
        entry.center.sub(delta);
        if (entry.mesh) transform(entry);
      }
    },

    ids: () => entries.keys(),
    get: id => entries.get(id),
    visible: id => Boolean(entries.get(id)?.mesh),
    occludes,
    occluders: () => ({ count: active.length, transforms: occluderTransforms }),

    pick(camera, x, y, width, height) {
      raycaster.setFromCamera(ndc.set(x / width * 2 - 1, 1 - y / height * 2), camera);
      const ray = raycaster.ray;
      const view = camera.matrixWorldInverse.elements;
      const depthFactor = -(view[2] * ray.direction.x + view[6] * ray.direction.y + view[10] * ray.direction.z);
      let best = null;
      for (const entry of active) {
        if (!entry.mesh) continue;
        const distance = intersects(entry, ray.origin, ray.direction);
        if (!Number.isFinite(distance)) continue;
        const depth = distance * depthFactor;
        if (depth >= camera.near && depth <= camera.far && (!best || depth < best.depth)) {
          best = { id: entry.id, distance, depth };
        }
      }
      return best;
    },

    inspect: () => {
      const { textures, ...textureLoads } = surfaces.inspect();
      const ringMeshes = active.filter(entry => entry.rings).length;
      return {
        meshes: active.length, ringMeshes, visible: active.map(entry => entry.id), exposure,
        resources: {
          geometries: Number(Boolean(geometry)) + Number(Boolean(compactSolarGeometry)) + Number(Boolean(solarCoverageGeometry)) + ringMeshes,
          materials: active.filter(entry => entry.surfaceMaterial).length + Number(Boolean(solarCoverageMaterial)) + ringMeshes,
          textures,
        },
        textureLoads,
        bodies: [...entries.values()].map(entry => {
          const registration = entry.model.surface?.registration;
          const preciseRegistration = registration && entry.orientation
            && registration.frame === entry.model.orientation?.frame
            && registration.longitude_direction != null && registration.longitude_at_u0_deg != null
            && registration.latitude_type != null && registration.north_at_top != null
            && registration.accuracy_deg != null;
          return {
            id: entry.id, radiusKm: entry.radiusKm, axesKm: entry.scale.toArray().map(axis => axis * KM_PER_RENDER_UNIT),
            center: entry.center.toArray(), quaternion: entry.orientation?.toArray() ?? null,
            sunDirection: entry.light?.direction.toArray() ?? null,
            irradianceAt1Au: entry.light?.irradianceAt1Au ?? null, phase: entry.phase, radiusPx: entry.radiusPx,
            diameterPx: entry.appearance?.diameterPx ?? null, brightness: entry.appearance?.brightness ?? null,
            relativeFlux: entry.appearance?.relativeFlux ?? null, visible: Boolean(entry.mesh),
            solarRepresentation: entry.solarDisk && entry.mesh
              ? (entry.subpixel ? 'subpixel' : entry.detailed ? 'detailed' : 'compact') : null,
            solarCoverageAreaPx2: entry.subpixel ? entry.solarProjection.areaPx2 : null,
            solarVisibleCoverageAreaPx2: entry.subpixel ? solarCoverageMaterial.uniforms.areaPx2.value : null,
            texture: entry.surface?.state ?? (entry.model.surface ? 'idle' : 'missing'),
            textureError: entry.surface?.error ?? null,
            registration: entry.model.surface ? (preciseRegistration ? 'registered' : 'approximate') : 'missing',
            rings: entry.rings?.inspect() ?? null,
          };
        }),
      };
    },

    dispose() {
      for (const entry of entries.values()) detach(entry);
      entries.clear();
      active = [];
      surfaces.dispose();
      geometry?.dispose();
      geometry = null;
      compactSolarGeometry?.dispose();
      compactSolarGeometry = null;
      solarCoverageGeometry?.dispose();
      solarCoverageGeometry = null;
      solarCoverageMaterial?.dispose();
      solarCoverageMaterial = null;
      hasSunCenter = false;
      exposure = 1;
    },
  };
}
