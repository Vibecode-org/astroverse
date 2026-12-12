import { useEffect, useRef } from 'react';
import { Vector3 } from 'three';
import { createStage } from '../scene/stage.js';
import { frameReadyAt } from './sectorManager.js';
import { KM_PER_RENDER_UNIT, physicalOffset } from './coordinates.js';
import { createFlight } from './flight.js';
import { bodyOrientation, solarIllumination } from './bodyPhysics.js';
import { focusRadiusKm } from './physicalAppearance.js';
import { outerRingRadiusKm } from './saturnRings.js';
import { createStellarSky, loadStellarSky } from './stellarSky.js';

export { createPhysicalLayer } from './physicalLayer.js';
import { createPhysicalLayer } from './physicalLayer.js';

const SOLAR_OVERVIEW_RADIUS_KM = 5e9;
const LOCAL_FLIGHT_RADIUS_KM = 3e6;
const DEFAULT_NEAR = 0.00001;
const DEFAULT_MIN_DISTANCE = 0.0001;
const BODY_FRAME_FRACTION = 0.62;
const MIN_RING_VIEW_LATITUDE = Math.PI / 10;
const POSE_ROUNDOFF = 16 * Number.EPSILON;

// OrbitControls converts between Cartesian and spherical coordinates even at rest.
// Compare with the last submitted pose so accumulated motion still triggers a draw.
const sameComponent = (a, b) => Math.abs(a - b) <= POSE_ROUNDOFF * Math.max(1, Math.abs(a), Math.abs(b));

function sameCameraPose(camera, position, quaternion) {
  const sign = camera.quaternion.dot(quaternion) < 0 ? -1 : 1;
  return sameComponent(camera.position.x, position.x) && sameComponent(camera.position.y, position.y)
    && sameComponent(camera.position.z, position.z)
    && sameComponent(camera.quaternion.x, sign * quaternion.x) && sameComponent(camera.quaternion.y, sign * quaternion.y)
    && sameComponent(camera.quaternion.z, sign * quaternion.z) && sameComponent(camera.quaternion.w, sign * quaternion.w);
}

function solarOverviewDistance(camera) {
  const vertical = camera.fov * Math.PI / 360;
  const halfAngle = Math.atan(Math.tan(vertical) * Math.min(1, camera.aspect));
  return SOLAR_OVERVIEW_RADIUS_KM / (KM_PER_RENDER_UNIT * Math.sin(halfAngle)) * 1.05;
}

function bodyFocusDistance(camera, radius) {
  const halfAngle = Math.atan(BODY_FRAME_FRACTION / Math.max(
    camera.projectionMatrix.elements[0], camera.projectionMatrix.elements[5],
  ));
  return radius / Math.sin(halfAngle);
}

function applyBodyFocus(state) {
  const request = state.bodyFocus;
  const { camera, controls, props } = state;
  if (!request || request.id !== props.centerId || state.reference || state.flight.enabled || props.frame?.synthetic === true) return;
  const model = props.bodyModels?.get(request.id);
  const radiusKm = focusRadiusKm(model);
  if (!radiusKm) return;
  const rings = model.rings;
  const framingRadius = (rings ? outerRingRadiusKm(rings) : radiusKm) / KM_PER_RENDER_UNIT;

  let direction = null;
  if (!request.oriented) {
    const frame = props.frame;
    const row = frame?.objects.find(body => body.id === request.id && body.status === 'computed');
    const sun = frame?.objects.find(body => body.id === 'sun' && body.status === 'computed')?.position ?? frame?.sunPositionKm;
    const light = solarIllumination(row?.position, sun)?.direction;
    if (light) {
      const pole = new Vector3(0, 1, 0);
      const orientation = bodyOrientation(model.orientation, frame.jd_tdb);
      if (orientation) pole.applyQuaternion(orientation);
      direction = light.applyAxisAngle(pole, Math.PI / 6);
      if (rings && orientation) {
        const latitude = direction.dot(pole);
        const minimum = Math.sin(MIN_RING_VIEW_LATITUDE);
        // Choose a camera latitude that reveals the ring plane, including near equinox.
        if (Math.abs(latitude) < minimum) {
          direction.addScaledVector(pole, -latitude).normalize().multiplyScalar(Math.cos(MIN_RING_VIEW_LATITUDE));
          direction.addScaledVector(pole, latitude < 0 ? -minimum : minimum);
        }
      }
      request.oriented = true;
    }
  }

  if (request.radius !== framingRadius || direction) {
    const globeRadius = radiusKm / KM_PER_RENDER_UNIT;
    request.radius = framingRadius;
    const distance = bodyFocusDistance(camera, framingRadius);
    camera.near = Math.min(DEFAULT_NEAR, globeRadius * 0.05);
    camera.updateProjectionMatrix();
    controls.minDistance = globeRadius + camera.near * 2;
    direction ??= camera.position.clone().sub(controls.target).normalize();
    camera.position.copy(controls.target).addScaledVector(direction, distance);
    controls.update();
  }
}

function currentFlightChart(state) {
  const {frame, centerId} = state.props;
  const query = frame?.query;
  if (!state.chartReady || !frame || !centerId || (query?.anchor && query.anchor !== centerId)) return null;

  const origin = state.layer.chartOrigin();
  const atOrigin = position => Array.isArray(position) && position.length === 3
    && position.every((value, axis) => value === origin[axis]);
  // The synthetic barycentric origin is defined even without a resident body.
  if (frame.synthetic === true && centerId === 'synthetic-origin' && atOrigin([0, 0, 0]))
    return {position:[...origin], path:null, offset:[0, 0, 0]};

  const anchor = query?.anchor === centerId ? query.anchor_position_km : null;
  if (!atOrigin(anchor) && !frame.objects.some(row =>
    row.id === centerId && row.status === 'computed' && atOrigin(row.position))) return null;
  const chart = state.layer.cameraChart(centerId);
  return atOrigin(chart.position) ? chart : null;
}

function enterFlight(state) {
  if (state.flight.enabled) return;
  const radius = state.fullSolarOverview ? LOCAL_FLIGHT_RADIUS_KM
    : Math.max(LOCAL_FLIGHT_RADIUS_KM, state.camera.position.distanceTo(state.controls.target) * 2e5);
  if (!state.reference) {
    const chart = currentFlightChart(state);
    if (!chart) return;
    state.bodyFocus = null;
    state.reference = {...chart, radius, cameraOffset:physicalOffset(state.camera.position)};
    state.apply();
  } else if (!state.fullSolarOverview) {
    state.reference.radius = Math.max(state.reference.radius, radius);
  }
  state.flight.setEnabled(true);
}

export default function PhysicalScene({ frame, bodies = [], bodyModels = null, centerId, overview, solarOverview = false, onError, sceneRef, onNeighborhood, focusVersion = 0, selectedId = null, onPick, flying = false, onFlightStatus, onPresented }) {
  const neighborhoodRef = useRef(onNeighborhood);
  neighborhoodRef.current = onNeighborhood;
  const pickRef = useRef(onPick); pickRef.current = onPick;
  const statusRef = useRef(onFlightStatus); statusRef.current = onFlightStatus;
  const presentedRef=useRef(onPresented);presentedRef.current=onPresented;
  const mount = useRef(null);
  const fullSolarOverview = overview && solarOverview;
  useEffect(() => {
    let stage, layer, stellar, raf;
    const el = mount.current;
    try {
      stage = createStage(el, { far: 1e12, maxDistance: 4e7, solarCam: [0, 8, 12] });
      const { scene, camera, renderer, controls } = stage;
      for(const light of [stage.ambient,stage.focusLight,stage.sunLight])if(light)light.intensity=0;
      camera.near = DEFAULT_NEAR; camera.updateProjectionMatrix(); controls.minDistance = DEFAULT_MIN_DISTANCE;
      layer = createPhysicalLayer(scene);
      stellar = createStellarSky(scene);
      const flight=createFlight(camera,controls,el);
      const state = { ...stage, layer, stellar, flight, generation: 1, frames: 0, drawnFrames: 0,
        displayedAt:null, reference:null, rebases:0, stellarEpoch:null };
      sceneRef.current = state;
      const canvas = renderer.domElement;
      const drawnPosition = camera.position.clone();
      const drawnQuaternion = camera.quaternion.clone();
      const drawnProjection = camera.projectionMatrix.clone();
      let drawnWidth = 0, drawnHeight = 0, drawnCssHeight = 0;
      let forceDraw = true, contextLost = false;
      let lastStatus=0;
      const animate = (now=performance.now()) => {
        raf = requestAnimationFrame(animate);
        const start=performance.now();
        if(flight.enabled)flight.tick(now);else flight.updateOrbit();
        let rebased=false;
        if(state.reference && camera.position.length()>100){
          const shift=physicalOffset(camera.position);
          state.reference.offset=state.reference.offset.map((v,a)=>v+shift[a]);
          controls.target.sub(camera.position);camera.position.set(0,0,0);
          layer.rebase?.(shift);
          state.rebases++;rebased=true;
        }
        state.cameraMs=performance.now()-start;
        state.onCameraTiming?.(state.cameraMs);
        if(rebased)state.apply?.();
        const cssHeight = el.clientHeight || 600;
        const pixelRatio = renderer.getPixelRatio?.() || 1;
        const layerChanged = layer.tick(camera, pixelRatio, cssHeight);
        const skyChanged = stellar.tick(state.stellarEpoch, layer.chartOrigin(), camera, pixelRatio);
        // Maintain the flight and stress-rendering workloads. The ordinary orbit
        // view retains its composed image while waiting for an actual change.
        const draw = !contextLost && (forceDraw || state.pendingDisplay || layerChanged || skyChanged || flight.enabled
          || state.props?.frame?.synthetic === true || !sameCameraPose(camera, drawnPosition, drawnQuaternion)
          || !camera.projectionMatrix.equals(drawnProjection)
          || canvas.width !== drawnWidth || canvas.height !== drawnHeight || cssHeight !== drawnCssHeight);
        if (draw) {
          renderer.render(scene, camera);
          state.drawnFrames++;
          drawnPosition.copy(camera.position);
          drawnQuaternion.copy(camera.quaternion);
          drawnProjection.copy(camera.projectionMatrix);
          drawnWidth = canvas.width;
          drawnHeight = canvas.height;
          drawnCssHeight = cssHeight;
          forceDraw = false;
        }
        if(now-lastStatus>250){lastStatus=now;statusRef.current?.(flight.inspect());}
        if (draw && state.pendingDisplay) {
          const {frame, ready} = state.pendingDisplay;
          state.displayedAt = frame.evaluated_at;
          presentedRef.current?.(frame);
          state.onTiming?.({kind:'display', ms:performance.now()-ready, at:frame.evaluated_at});
          state.pendingDisplay = null;
        }
        if (neighborhoodRef.current) {
          const offset = physicalOffset(camera.position);
          const origin=state.reference?state.reference.position.map((v,a)=>v+state.reference.offset[a]):null;
          const orbitRadius = camera.position.distanceTo(controls.target) * 2e5;
          if(state.reference && !flight.enabled && !state.fullSolarOverview)
            state.reference.radius=Math.max(state.reference.radius,orbitRadius);
          const radius = state.reference ? state.reference.radius : Math.max(2e6, orbitRadius);
          const previousNeighborhood=state.previousNeighborhood;
          const changed = !previousNeighborhood
            || !!origin!==!!previousNeighborhood.origin
            || Math.hypot(...offset.map((v,a)=>v-previousNeighborhood.offset[a]+(origin?.[a]||0)-(previousNeighborhood.origin?.[a]||0))) > radius/8
            || Math.abs(radius/previousNeighborhood.radius-1) > .25;
          if (changed) {
            state.previousNeighborhood = origin?{ offset, radius, origin }:{offset,radius};
            state.neighborhood = state.previousNeighborhood;
            neighborhoodRef.current(state.previousNeighborhood);
          }
        }
        state.frames++;
      };
      animate();
      const resize = () => {
        const w = el.clientWidth || 800, h = el.clientHeight || 600;
        camera.aspect = w / h; camera.updateProjectionMatrix(); renderer.setSize(w, h);
        forceDraw = true;
        if (state.fullSolarOverview && !flight.enabled && !state.reference
            && camera.position.distanceTo(controls.target) < solarOverviewDistance(camera)) {
          camera.position.sub(controls.target).setLength(solarOverviewDistance(camera)).add(controls.target);
          controls.update();
        } else if(state.bodyFocus?.radius && !flight.enabled && !state.reference) {
          camera.position.sub(controls.target).setLength(bodyFocusDistance(camera,state.bodyFocus.radius)).add(controls.target);
          controls.update();
        }
      };
      window.addEventListener('resize', resize);
      state.resize = resize;
      let pointerStart = null, dragged = false;
      const pointerDown = event => {
        if (event.isPrimary === false) { dragged = true; state.bodyFocus = null; return; }
        pointerStart = [event.clientX, event.clientY]; dragged = event.button !== 0;
      };
      const pointerMove = event => {
        if (pointerStart && Math.hypot(event.clientX-pointerStart[0], event.clientY-pointerStart[1]) > 5) {
          dragged = true;
          state.bodyFocus = null;
        }
      };
      const pointerUp = () => { pointerStart = null; };
      const pointerCancel = () => { dragged = true; pointerUp(); };
      const manualZoom = () => { state.bodyFocus = null; };
      const lostContext = () => { contextLost = true; };
      const restoreContext = () => { contextLost = false; forceDraw = true; };
      const visibility = () => {
        pointerCancel();
        if (!document.hidden) forceDraw = true;
      };
      el.addEventListener('pointerdown', pointerDown);
      el.addEventListener('wheel', manualZoom, {passive:true});
      window.addEventListener('pointermove', pointerMove);
      window.addEventListener('pointerup', pointerUp);
      el.addEventListener('pointercancel', pointerCancel);
      window.addEventListener('blur',pointerCancel);
      document.addEventListener('visibilitychange',visibility);
      canvas.addEventListener('webglcontextlost',lostContext);
      canvas.addEventListener('webglcontextrestored',restoreContext);
      state.releaseInputs = () => {
        el.removeEventListener('pointerdown', pointerDown);
        el.removeEventListener('wheel', manualZoom);
        window.removeEventListener('pointermove', pointerMove);
        window.removeEventListener('pointerup', pointerUp);
        el.removeEventListener('pointercancel', pointerCancel);
        window.removeEventListener('blur',pointerCancel);
        document.removeEventListener('visibilitychange',visibility);
        canvas.removeEventListener('webglcontextlost',lostContext);
        canvas.removeEventListener('webglcontextrestored',restoreContext);
      };
      const pick = event => {
        if (dragged || event.button !== 0) return;
        const rect = el.getBoundingClientRect();
        const id = layer.pick(camera, event.clientX-rect.left, event.clientY-rect.top, rect.width, rect.height);
        if (id) pickRef.current?.(id);
      };
      el.addEventListener('click', pick); state.pick = pick;
      onError(null, 'initialization');
    } catch (error) { onError(error.message, 'initialization'); }
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', sceneRef.current?.resize);
      el.removeEventListener('click', sceneRef.current?.pick);
      sceneRef.current?.releaseInputs();sceneRef.current?.flight.dispose();
      stellar?.dispose();
      layer?.dispose();
      stage?.controls.dispose(); stage?.renderer.dispose(); stage?.renderer.domElement.remove();
      sceneRef.current = null;
    };
  }, [onError, sceneRef]);
  useEffect(() => {
    const stellar = sceneRef.current?.stellar;
    if (!solarOverview || !stellar) return;
    const controller = new AbortController();
    loadStellarSky(controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        stellar.install(data);
        onError(null, 'stellar');
      }).catch(error => {
        if (!controller.signal.aborted) onError(error.message, 'stellar');
      });
    return () => { controller.abort(); stellar.dispose(); };
  }, [solarOverview, onError, sceneRef]);
  useEffect(() => {
    const state = sceneRef.current;
    if (!state) return;
    state.props={frame,centerId,overview,bodies,selectedId,bodyModels};
    state.apply=()=>{
      const p=state.props;
      state.chartReady = false;
      if(state.reference)state.reference.cameraOffset=physicalOffset(state.camera.position);
      try{
        if(p.frame?.objects?.length>4096){
          state.stellarEpoch=null;
          const version=(state.applyVersion||0)+1;state.applyVersion=version;
          state.layer.prepare(p.frame,p.centerId,p.overview,state.neighborhood,p.bodies,p.selectedId,state.reference)
            .then(applied=>{
              if (!applied || version !== state.applyVersion || sceneRef.current !== state) return;
              state.chartReady = true;
              state.pendingDisplay = {frame:p.frame, ready:frameReadyAt.get(p.frame) ?? performance.now()};
              onError(null,'frame');
              if (state.flightRequested) enterFlight(state);
            })
            .catch(error=>{if(version===state.applyVersion){state.layer.update(null);state.displayedAt=null;presentedRef.current?.(null);onError(error.message,'frame');}});
          return false;
        }
        state.applyVersion=(state.applyVersion||0)+1;
        state.layer.update(p.frame,p.centerId,p.overview,state.neighborhood,p.bodies,p.selectedId,state.reference,p.bodyModels);
        state.stellarEpoch=p.frame && p.frame.synthetic!==true ? p.frame.jd_tdb : null;
        applyBodyFocus(state);
        state.chartReady = Boolean(p.frame);
        return true;
      }catch(error){state.stellarEpoch=null;state.layer.update(null);onError(error.message,'frame');return false;}
    };
    state.pendingDisplay = null;
    if(!frame)state.displayedAt = null;
    if(!frame)presentedRef.current?.(null);
    if(state.apply()){
      state.pendingDisplay = frame ? {frame, ready:frameReadyAt.get(frame) ?? performance.now()} : null;
      if (frame) onError(null, 'frame');
    }
  }, [frame, bodies, bodyModels, centerId, overview, sceneRef, onError, selectedId]);
  useEffect(() => {
    const state = sceneRef.current;
    if (!state) return;
    state.flight.setEnabled(false);
    state.flight.stop();state.reference=null;
    if(state.hasFocused){state.previousNeighborhood=null;state.neighborhood=null;}
    state.hasFocused=true;
    state.camera.up.set(0,1,0);
    state.camera.near=DEFAULT_NEAR;
    state.camera.updateProjectionMatrix();
    state.controls.minDistance=DEFAULT_MIN_DISTANCE;
    state.controls.target.set(0, 0, 0);
    state.fullSolarOverview = fullSolarOverview;
    state.bodyFocus = overview ? null : { id: centerId, oriented: false, radius: null };
    if (fullSolarOverview) {
      const { camera } = state;
      // Fit the solar neighborhood in the narrower camera axis with a margin for markers.
      const distance = solarOverviewDistance(camera);
      camera.position.set(0, 0.8 * distance, 0.6 * distance);
    } else {
      state.camera.position.set(...(overview ? (centerId === 'synthetic-origin' ? [0,8,24] : [0,1800,2400]) : [0,8,12]));
    }
    state.controls.update();
    if(state.props?.frame?.objects?.length>4096){
      state.pendingDisplay=null;state.displayedAt=null;presentedRef.current?.(null);
      state.layer.update(null);
    }
    state.apply?.();
  }, [overview, fullSolarOverview, centerId, focusVersion, sceneRef]);
  useEffect(() => {
    const state = sceneRef.current;
    if (!state) return;
    state.flightRequested = flying;
    if (flying) enterFlight(state);
    else state.flight.setEnabled(false);
  }, [flying, frame, centerId, overview, fullSolarOverview, focusVersion, sceneRef]);
  return <main ref={mount} className="viewport" tabIndex={0} aria-label="Проверенные геометрические центры" />;
}
