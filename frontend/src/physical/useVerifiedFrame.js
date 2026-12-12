import { useEffect, useState, useRef } from 'react';

import { PhysicalSectorManager, S100K_LIMITS } from './sectorManager.js';
import { isRealRegistry } from './registry.js';

export function useVerifiedFrame(simDate, neighborhood = null, anchor = 'earth', {
  continuous = false, generation = 0, profile = null, presentedFrame = null, narrowOverview = false,
} = {}) {
  const largeSynthetic = profile === 'synthetic-s100k';
  const manager = useRef(null);
  if (!manager.current) manager.current = new PhysicalSectorManager({limits:largeSynthetic ? S100K_LIMITS : {}});
  useEffect(() => {manager.current.cancel(); manager.current = new PhysicalSectorManager({limits:largeSynthetic ? S100K_LIMITS : {}});}, [largeSynthetic]);
  const milliseconds = simDate.getTime();
  const neighborhoodKey = JSON.stringify(neighborhood);
  const contextKey = JSON.stringify([neighborhoodKey, anchor, continuous, generation, profile, narrowOverview]);
  const solar = isRealRegistry(profile);
  // A camera move at the same date may keep the last whole scene resident.
  // View mode, anchor, explicit date and playback changes invalidate the old frame.
  const retentionKey = solar ? JSON.stringify([anchor, narrowOverview, generation, continuous, continuous ? null : milliseconds]) : null;
  const [state, setState] = useState({ requested:null, frame:null, error:null });
  const [admitted, setAdmitted] = useState({ contextKey, milliseconds });
  const requestedMilliseconds = continuous && admitted.contextKey === contextKey ? admitted.milliseconds : milliseconds;
  useEffect(() => () => manager.current.cancel(), []);
  useEffect(() => { setAdmitted({contextKey, milliseconds}); }, [contextKey]);
  useEffect(() => {
    if (continuous && admitted.contextKey === contextKey && milliseconds !== admitted.milliseconds)
      manager.current.metrics.coalescedTicks++;
  }, [milliseconds, contextKey]);
  // One in-flight selection and one latest desired instant. Clock ticks do not
  // cancel useful work; explicit controls/context changes start a new generation.
  useEffect(() => {
    // Large frames have asynchronous staging. Do not outrun/cancel every
    // preparation when HTTP is faster than the renderer's bounded work.
    if (state.frame?.objects?.length > 4096 && state.frame !== presentedFrame) return;
    if (continuous && !state.permanent && state.contextKey === contextKey && state.requested === requestedMilliseconds
        && milliseconds !== requestedMilliseconds) setAdmitted({contextKey, milliseconds});
  }, [milliseconds, state, continuous, contextKey, requestedMilliseconds, presentedFrame]);
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    // Explicit contexts hide the old frame during render above; release its
    // state reference as well instead of retaining it throughout a slow load.
    setState(previous => {
      if (solar && previous.frame && previous.retentionKey === retentionKey) return previous;
      return (!continuous || previous.contextKey !== contextKey) && (previous.frame || previous.error)
        ? {requested:null, frame:null, error:null} : previous;
    });
    const load = async () => {
      const body = await manager.current.load({ milliseconds:requestedMilliseconds, neighborhood, anchor,
        signal:controller.signal, context:contextKey, retainPrevious:continuous || solar,
        retentionContext:retentionKey, includeSun:solar, narrowOverview });
      if (!cancelled) setState({ requested:requestedMilliseconds, contextKey, retentionKey, neighborhoodKey, anchor, frame:body, error:null });
    };
    load().catch(error => {
      if (!cancelled && error.name !== 'AbortError') setState({ requested: requestedMilliseconds, contextKey, neighborhoodKey, anchor,
        frame:null, error:error.message, errorCode:error.code, permanent:!!error.permanent });
    });
    return () => { cancelled = true; controller.abort(); };
  }, [requestedMilliseconds, contextKey]);
  const interval = state.frame?.coordinates.utc_interval;
  const supportedTime = !interval || (milliseconds >= Date.parse(interval[0]) && milliseconds < Date.parse(interval[1]));
  const eligible = (state.contextKey === contextKey || solar && state.frame && state.retentionKey === retentionKey) && supportedTime
    && (continuous || state.requested === milliseconds);
  const metrics = manager.current.inspect();
  return eligible ? { ...state, lagMs:milliseconds-state.requested, metrics } : { frame:null, error:null, lagMs:0, metrics };
}
