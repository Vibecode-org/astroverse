import React from 'react';
import { act, render } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { PerspectiveCamera, Scene, Vector3 } from 'three';
import PhysicalScene from '../src/physical/PhysicalScene.jsx';
import { physicalOffset } from '../src/physical/coordinates.js';

vi.mock('../src/scene/stage.js', () => ({createStage: element => {
  const renderer = {domElement:document.createElement('canvas'), render:vi.fn(), setSize:vi.fn(), dispose:vi.fn()};
  element.appendChild(renderer.domElement);
  return {
    scene:new Scene(), camera:new PerspectiveCamera(50, 1.5),
    controls:{target:new Vector3(), update:vi.fn(), dispose:vi.fn()},
    renderer,
  };
}}));
vi.mock('../src/physical/stellarSky.js', () => ({
  createStellarSky:() => ({tick:() => false, install:vi.fn(), dispose:vi.fn()}),
  loadStellarSky:async () => null,
}));

const earth = [1e8, -2e8, 3e7];
const sun = [1e6, 2e6, -3e6];
const positions = {
  version:'positions/1', revision:'r1', sector:'solar:verified',
  evaluated_at:'2026-11-06T00:00:00.000Z', jd_tdb:2461350,
  coordinates:{representation:'simulation_position', unit:'km', reference_system:'ICRF',
    origin:'solar_system_barycenter', corrections:'NONE', time_scale:'TDB', revision:'r1'},
  objects:[{id:'earth', position:earth, status:'computed'}],
};
const earthFrame = {...positions, query:{anchor:'earth', anchor_position_km:earth}};
const sunFrame = {...positions, query:{anchor:'sun', anchor_position_km:sun}};

function setupScene() {
  let draw;
  vi.stubGlobal('requestAnimationFrame', vi.fn(callback => { draw = callback; return 1; }));
  vi.stubGlobal('cancelAnimationFrame', vi.fn());
  const sceneRef = {current:null};
  return {sceneRef, onError:vi.fn(), onNeighborhood:vi.fn(), tick:ms => act(() => draw(ms))};
}

function physicalEye(state, movingOrigin) {
  const offset = physicalOffset(state.camera.position);
  return state.reference
    ? state.reference.position.map((axis, index) => axis + state.reference.offset[index] + offset[index])
    : movingOrigin.map((axis, index) => axis + offset[index]);
}

it('waits for the new anchor before handing the camera to flight', () => {
  const harness = setupScene();
  const props = {solarOverview:true, sceneRef:harness.sceneRef, onError:harness.onError, onNeighborhood:harness.onNeighborhood};
  const view = render(<PhysicalScene {...props} frame={earthFrame} centerId="earth" />);
  const state = harness.sceneRef.current;
  const renderer = state.renderer;
  harness.tick(1000);
  view.rerender(<PhysicalScene {...props} frame={null} centerId="sun" overview />);
  view.rerender(<PhysicalScene {...props} frame={null} centerId="sun" overview flying />);
  harness.tick(1100);
  expect(state.flight.enabled).toBe(false);
  expect(state.reference).toBeNull();
  expect(harness.onNeighborhood.mock.lastCall[0].origin).toBeUndefined();

  view.rerender(<PhysicalScene {...props} frame={earthFrame} centerId="sun" overview flying />);
  expect(state.flight.enabled).toBe(false);
  const expectedEye = physicalEye(state, sun);
  view.rerender(<PhysicalScene {...props} frame={sunFrame} centerId="sun" overview flying />);
  expect(state.flight.enabled).toBe(true);
  expect(state.reference.position).toEqual(sun);
  expect(physicalEye(state)).toEqual(expectedEye);
  harness.tick(1200);
  expect(harness.onNeighborhood.mock.lastCall[0].origin).toEqual(expectedEye);
  expect(state.renderer).toBe(renderer);
});

it('keeps a local fixed window and the same eye when leaving overview flight after an unavailable frame', () => {
  const harness = setupScene();
  const props = {solarOverview:true, sceneRef:harness.sceneRef, onError:harness.onError, onNeighborhood:harness.onNeighborhood,
    frame:sunFrame, centerId:'sun', overview:true};
  const view = render(<PhysicalScene {...props} />);
  const state = harness.sceneRef.current;
  harness.tick(1000);
  expect(harness.onNeighborhood.mock.lastCall[0].radius).toBeGreaterThan(3e6);
  const expectedEye = physicalEye(state, sun);

  view.rerender(<PhysicalScene {...props} flying />);
  harness.tick(1100);
  const fixedWindow = harness.onNeighborhood.mock.lastCall[0];
  expect(fixedWindow).toEqual({origin:expectedEye, offset:physicalOffset(new Vector3()), radius:3e6});
  expect(state.flight.enabled).toBe(true);

  view.rerender(<PhysicalScene {...props} frame={null} flying />);
  view.rerender(<PhysicalScene {...props} frame={null} />);
  expect(state.flight.enabled).toBe(false);
  expect(state.controls.enabled).toBe(true);
  harness.tick(1200);
  act(() => window.dispatchEvent(new Event('resize')));
  harness.tick(1300);
  expect(physicalEye(state)).toEqual(expectedEye);
  expect(harness.onNeighborhood.mock.lastCall[0]).toEqual(fixedWindow);
  expect(state.reference.radius).toBe(3e6);

  const recovered = {...sunFrame, query:{anchor:'sun', origin_km:expectedEye}};
  view.rerender(<PhysicalScene {...props} frame={recovered} />);
  expect(state.layer.inspect().origin).toEqual(expectedEye);
  view.rerender(<PhysicalScene {...props} frame={recovered} flying />);
  harness.tick(1400);
  expect(state.flight.enabled).toBe(true);
  expect(physicalEye(state)).toEqual(expectedEye);
  expect(harness.onNeighborhood.mock.lastCall[0]).toEqual(fixedWindow);
  expect(state.reference.radius).toBe(3e6);
});
