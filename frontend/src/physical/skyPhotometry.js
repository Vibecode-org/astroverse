export const magnitudeFlux = magnitude => 10 ** (-0.4 * magnitude);

// A display response for unresolved sources. It compresses the large flux
// range while preserving ordering and leaving zero flux at zero brightness.
export function pointSignal(fluxAtMagnitudeZero) {
  const response = 0.6 * fluxAtMagnitudeZero ** 0.63;
  return response === Infinity ? 1 : response / (1 + response);
}

export function pointSpreadDiameter(signal) {
  return 1.8 + 1.6 * Math.sqrt(signal);
}
