import { KM_PER_RENDER_UNIT } from './coordinates.js';
import { AU_KM } from './bodyPhysics.js';
import { magnitudeFlux, pointSignal, pointSpreadDiameter } from './skyPhotometry.js';

const SOLAR_LUMINOSITY_W = 3.828e26;
const SUN_V_MAGNITUDE = -26.74;
export const UNKNOWN_MARKER = Object.freeze({ diameterPx: 2, brightness: 0.02 });
export const BODY_LOD = Object.freeze({
  enterRadiusPx: 8, exitRadiusPx: 5, meshes: 16,
  enterMarkerRadiusPx: 1.75, exitMarkerRadiusPx: 1.25,
});

export function bodyAxesKm(model, oriented) {
  const axes = model?.shape?.axes_km;
  if (axes && (oriented || axes.every(axis => axis === axes[0]))) {
    return [axes[0], axes[2], axes[1]];
  }
  const radius = model?.size?.mean_radius_km ?? (axes && Math.cbrt(axes[0] * axes[1] * axes[2]));
  return radius ? [radius, radius, radius] : null;
}

export function focusRadiusKm(model) {
  return model?.shape?.axes_km ? Math.max(...model.shape.axes_km) : model?.size?.mean_radius_km ?? null;
}

// Convert the physical angular radius to CSS pixels at the optical axis.
export function angularRadiusPx(radius, distance, focalLengthPx) {
  if (!radius) return 0;
  return distance <= radius ? Infinity : focalLengthPx * radius / Math.sqrt((distance - radius) * (distance + radius));
}

export function markerAppearance(radiusPx, distance, model, light, phaseFactor, radiusKm) {
  if (!model) return { ...UNKNOWN_MARKER, relativeFlux: null };
  const { geometric_albedo: albedo, absolute_v_mag: magnitude, luminosity_w: luminosity } = model.photometry ?? {};
  const distanceKm = distance * KM_PER_RENDER_UNIT;
  let relativeFlux = null;
  if (distanceKm > 0 && luminosity != null) {
    relativeFlux = luminosity / SOLAR_LUMINOSITY_W * (AU_KM / distanceKm) ** 2;
  } else if (distanceKm > 0 && light && phaseFactor != null) {
    if (magnitude != null) {
      relativeFlux = 10 ** (-0.4 * (magnitude - SUN_V_MAGNITUDE))
        * (AU_KM / distanceKm) ** 2 * light.irradianceAt1Au * phaseFactor;
    } else if (albedo != null && radiusKm) {
      relativeFlux = albedo * (radiusKm / distanceKm) ** 2 * light.irradianceAt1Au * phaseFactor;
    }
  }
  // Retain solar-normalized flux for diagnostics; map V=0 to the point display reference.
  const brightness = relativeFlux == null ? UNKNOWN_MARKER.brightness
    : pointSignal(relativeFlux / magnitudeFlux(-SUN_V_MAGNITUDE));
  const spread = relativeFlux == null ? UNKNOWN_MARKER.diameterPx : pointSpreadDiameter(brightness);
  const diameterPx = Math.max(spread, Math.min(BODY_LOD.enterRadiusPx * 2, radiusPx * 2));
  return { diameterPx, brightness, relativeFlux };
}
