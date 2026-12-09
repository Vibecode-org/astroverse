import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import PhysicalApp from '../src/physical/PhysicalApp.jsx';

const mocks = vi.hoisted(() => ({ time:null, scene:null, drawn:[] }));
vi.mock('../src/hooks/useTimeEngine.js', () => ({ useTimeEngine:() => mocks.time }));
vi.mock('../src/physical/PhysicalScene.jsx', () => ({ default:props => {
  mocks.scene = props;
  mocks.drawn.push(props.frame);
  return <main className="viewport" />;
} }));

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

const response = (body, status = 200) => ({ok:status === 200, status, json:async () => body});
const first = 'registry-a', second = 'registry-b';
const earth = {id:'earth', name:'Земля', kind:'planet', model_id:'planet'};
const ceres = {id:'ceres', name:'Церера', kind:'asteroid', model_id:'small-body'};

function positions(revision, at, anchor, position) {
  return {
    version:'positions/1', revision, registry_revision:revision, sector:`physical:${anchor}`,
    evaluated_at:at, jd_tdb:2461350,
    coordinates:{representation:'simulation_position', unit:'km', reference_system:'ICRF',
      origin:'solar_system_barycenter', corrections:'NONE', time_scale:'TDB', revision},
    objects:[{id:anchor, status:'computed', position}],
  };
}

it('recovers fresh paused frames and focus after the replacement registry fully settles', async () => {
  mocks.time = {simDate:new Date('2026-11-06T00:00:00Z'), isPaused:true, timeMultiplier:1};
  mocks.drawn = [];
  const oldCatalogRow = {id:'old-star', name:'late-1 Прежняя звезда', kind:'star'};
  const newCatalogRow = {id:'new-star', name:'late-1 Новая звезда', kind:'star'};
  let refreshedCatalog;
  let active = first, verification, successor, delayedSearch, delayedPosition, earlyFrame, newPosition = [1, 2, 3];
  const fetcher = vi.fn(async (path, { signal }) => {
    const url = new URL(path, 'http://localhost');
    const params = url.searchParams;
    if (url.pathname === '/api/health') return response({objects:3471});
    if (url.pathname === '/api/search') {
      if (params.get('q') === 'unconfirmed' && active === second) return response(null, 503);
      if (params.get('q') !== 'late-1') return response([]);
      if (!refreshedCatalog) return response([oldCatalogRow]);
      if (active === second) return response([newCatalogRow]);
      refreshedCatalog.signal = signal;
      return refreshedCatalog.promise.then(() => response([newCatalogRow]));
    }
    if (url.pathname === '/api/positions/v1/nearby') {
      const anchor = params.get('anchor');
      const frame = positions(active, params.get('at'), anchor, earlyFrame ? [99, 99, 99] : newPosition);
      const manifest = {...frame, objects:[], sectors:[{id:frame.sector, revision:active, object_count:1}]};
      if (active === second && delayedPosition) {
        delayedPosition.signal = signal;
        return delayedPosition.promise.then(() => response(manifest));
      }
      if (active === second && anchor === ceres.id)
        return response({detail:{code:'anchor_position_unavailable', message:'Церера недоступна'}}, 422);
      if (earlyFrame) earlyFrame();
      return response(manifest);
    }
    if (url.pathname.startsWith('/api/positions/v1/sectors/physical%3A')) {
      const anchor = url.pathname.split('%3A')[1];
      const position = earlyFrame ? [99, 99, 99] : newPosition;
      return response(positions(params.get('revision'), params.get('at'), anchor, position));
    }
    if (url.pathname !== '/api/sources/v1/objects') throw new Error('Unexpected request: ' + path);
    const pin = params.get('revision');
    if (pin && pin !== active) return response(null, 409);
    const ids = params.getAll('id');
    const query = params.get('q');
    const row = active === second ? {...ceres, name:ids.length ? 'Церера B' : 'Церера в списке B', model_id:null} : ceres;
    const objects = ids.length ? [earth, row].filter(body => ids.includes(body.id)) : query ? [] : [earth, row];
    const page = {version:'sources/1', profile:'physical-registry', revision:active, objects};
    if (!pin && !query && !ids.length && active === second && successor) {
      successor.signal = signal;
      return successor.promise.then(() => response(page));
    }
    if (!pin && !query && !ids.length && active === first && verification) {
      verification.signal = signal;
      return verification.promise.then(() => response(page));
    }
    if (query === 'unconfirmed' && active === second) return response(null, 503);
    if (query?.startsWith('late-') && active === second) {
      delayedSearch.signal = signal;
      return delayedSearch.promise.then(() => response({...page, objects:[{...row, name:`${query} Просроченная строка B`}]}));
    }
    return response(page);
  });
  vi.stubGlobal('fetch', fetcher);

  const view = render(<PhysicalApp />);
  const search = screen.getByLabelText('Поиск по всему каталогу');
  fireEvent.click(await screen.findByRole('button', {name:/^Церера/}));
  const showPosition = async (position) => {
    await waitFor(() => expect(mocks.scene.frame?.objects[0].position).toEqual(position));
    act(() => mocks.scene.onPresented(mocks.scene.frame));
    expect(screen.getByText('ICRF XYZ, км: ' + position.map(value => value.toFixed(3)).join(', '))).toBeTruthy();
  };
  await showPosition(newPosition);
  fireEvent.change(search, {target:{value:'late-1'}});
  await screen.findByText(oldCatalogRow.name);
  refreshedCatalog = deferred();

  for (const cycle of [1, 2]) {
    active = second;
    if (cycle === 1) successor = deferred();
    fireEvent.change(search, {target:{value:`conflict-${cycle}`}});
    if (successor) {
      await waitFor(() => expect(successor.signal).toBeDefined());
      fireEvent.change(search, {target:{value:'unconfirmed'}});
      await act(async () => new Promise(resolve => setTimeout(resolve, 350)));
      expect(fetcher.mock.calls.some(([path]) => path.includes('q=unconfirmed'))).toBe(false);
      expect(screen.queryByRole('heading', {name:'Церера'})).toBeNull();
      expect(mocks.scene.bodies).toHaveLength(0);
      expect(mocks.scene.selectedId).toBe(ceres.id);
      const confirmed = successor;
      successor = null;
      await act(async () => confirmed.resolve());
    }
    await screen.findByRole('heading', {name:'Церера B'});
    await screen.findByText('Церера недоступна');
    expect(mocks.scene.bodies.find(row => row.id === ceres.id)).toMatchObject({registryRevision:second, model_id:null});
    expect(screen.getByRole('button', {name:'Наблюдать опорное тело'})).toBeTruthy();
    expect(mocks.scene.frame).toBeNull();
    expect(screen.queryByText(/ICRF XYZ, км:/)).toBeNull();
    expect(screen.getByText(/Церера в списке B/)).toBeTruthy();

    delayedSearch = deferred();
    fireEvent.change(search, {target:{value:`late-${cycle}`}});
    await waitFor(() => expect(delayedSearch.signal).toBeDefined());

    if (cycle === 2) {
      delayedPosition = deferred();
      act(() => mocks.scene.onNeighborhood({offset:[0, 0, 0], radius:3e6}));
      await waitFor(() => expect(delayedPosition.signal).toBeDefined());
    }
    verification = deferred();
    active = first;
    const framesBeforeRollback = mocks.drawn.length;
    if (cycle === 1) {
      earlyFrame = vi.fn();
      mocks.time = {...mocks.time, simDate:new Date('2026-11-06T00:00:01Z')};
      view.rerender(<PhysicalApp />);
      await waitFor(() => expect(earlyFrame).toHaveBeenCalled());
    }
    await waitFor(() => expect(verification.signal).toBeDefined(), {timeout:2500});
    expect(mocks.drawn.slice(framesBeforeRollback).filter(Boolean)).toHaveLength(0);
    expect(screen.getByRole('heading', {name:'Церера B'})).toBeTruthy();

    newPosition = [cycle + 3, cycle + 4, cycle + 5];
    const confirmed = verification;
    verification = null;
    earlyFrame = null;
    await act(async () => confirmed.resolve());
    if (cycle === 1) {
      expect(screen.queryByText(oldCatalogRow.name)).toBeNull();
      await waitFor(() => expect(refreshedCatalog.signal).toBeDefined());
      await act(async () => refreshedCatalog.resolve());
      expect(await screen.findByText(newCatalogRow.name)).toBeTruthy();
    }
    await showPosition(newPosition);
    expect(screen.getByRole('heading', {name:'Церера'})).toBeTruthy();
    expect(mocks.scene.selectedId).toBe(ceres.id);
    const priorFocus = mocks.scene.focusVersion;
    fireEvent.click(screen.getByRole('button', {name:'Наблюдать Церера'}));
    expect(mocks.scene.centerId).toBe(ceres.id);
    expect(mocks.scene.focusVersion).toBe(priorFocus + 1);
    await act(async () => {
      delayedSearch.resolve();
      delayedPosition?.resolve();
    });
    expect(delayedSearch.signal.aborted).toBe(true);
    if (delayedPosition) expect(delayedPosition.signal.aborted).toBe(true);
    expect(screen.queryByText(/Просроченная строка B/)).toBeNull();
    expect(mocks.scene.frame.objects[0].position).toEqual(newPosition);
    expect(mocks.drawn.slice(framesBeforeRollback).filter(Boolean).every(frame =>
      frame.registry_revision === first && frame.objects[0].position[0] === newPosition[0])).toBe(true);
  }
});

it.each([200, 503])('retries a paused frame after stale positions and an initial registry HTTP %i', async status => {
  const initialDate = new Date('2026-11-06T00:00:00Z');
  const requestedDate = new Date('2026-11-06T00:00:01Z');
  const newPosition = [4, 5, 6];
  const staleSector = deferred();
  let active = first, restored = false, registryChecks = 0;
  mocks.time = {simDate:initialDate, isPaused:true, timeMultiplier:1};
  mocks.drawn = [];
  vi.stubGlobal('fetch', vi.fn(async (path, {signal}) => {
    const url = new URL(path, 'http://localhost');
    const params = url.searchParams;
    if (url.pathname === '/api/health') return response({objects:3471});
    if (url.pathname === '/api/sources/v1/objects') {
      if (restored && !params.has('revision') && ++registryChecks === 1 && status === 503)
        return response(null, status);
      return response({version:'sources/1', profile:'physical-registry', revision:active, objects:[earth]});
    }
    if (url.pathname === '/api/positions/v1/nearby') {
      const frame = positions(active, params.get('at'), earth.id, [0, 0, 0]);
      return response({...frame, objects:[], sectors:[{id:frame.sector, revision:active, object_count:1}]});
    }
    if (url.pathname === '/api/positions/v1/sectors/physical%3Aearth') {
      const at = params.get('at'), revision = params.get('revision');
      if (revision === second) {
        staleSector.signal = signal;
        await staleSector.promise;
        return response(positions(second, at, earth.id, [99, 99, 99]));
      }
      return response(positions(revision, at, earth.id, at === initialDate.toISOString() ? [1, 2, 3] : newPosition));
    }
    throw new Error('Unexpected request: ' + path);
  }));
  const view = render(<PhysicalApp />);
  await screen.findByRole('button', {name:/^Земля/});
  await waitFor(() => expect(mocks.scene.frame?.evaluated_at).toBe(initialDate.toISOString()));

  active = second;
  mocks.time = {...mocks.time, simDate:requestedDate};
  view.rerender(<PhysicalApp />);
  await waitFor(() => expect(staleSector.signal).toBeDefined());
  expect(staleSector.signal.aborted).toBe(false);
  active = first;
  restored = true;
  await act(async () => staleSector.resolve());
  await waitFor(() => expect(registryChecks).toBe(1));
  expect(mocks.scene.frame).toBeNull();
  if (status === 503) await screen.findByText('Реестр: HTTP 503');

  await waitFor(() => {
    expect(mocks.scene.frame?.evaluated_at).toBe(requestedDate.toISOString());
    expect(mocks.scene.frame?.objects[0].position).toEqual(newPosition);
  }, {timeout:3000});
  expect(registryChecks).toBe(status === 503 ? 2 : 1);
  expect(mocks.drawn.some(frame => frame?.registry_revision === second)).toBe(false);
  expect(screen.queryByText('Реестр: HTTP 503')).toBeNull();
});

it('rechecks the registry on pause when the anchor error arrives without resident metadata', async () => {
  const date = new Date('2026-11-06T00:00:00Z');
  const unavailable = deferred();
  let active = first, confirmations = 0;
  mocks.time = {simDate:date, isPaused:true, timeMultiplier:1};
  mocks.drawn = [];
  vi.stubGlobal('fetch', vi.fn(async path => {
    const url = new URL(path, 'http://localhost');
    const params = url.searchParams;
    if (url.pathname === '/api/health') return response({objects:3471});
    if (url.pathname === '/api/search') return response([]);
    if (url.pathname === '/api/sources/v1/objects') {
      const pin = params.get('revision');
      if (pin && pin !== active) return response(null, 409);
      if (active === second && params.has('id')) return response(null, 503);
      if (active === second && !pin) confirmations++;
      const row = active === second ? {...earth, model_id:null} : earth;
      return response({version:'sources/1', profile:'physical-registry', revision:active, objects:[row]});
    }
    if (url.pathname === '/api/positions/v1/nearby') {
      if (active === second) {
        await unavailable.promise;
        return response({detail:{code:'anchor_position_unavailable', message:'Земля недоступна'}}, 422);
      }
      return response(positions(first, params.get('at'), earth.id, [1, 2, 3]));
    }
    throw new Error('Unexpected request: ' + path);
  }));
  render(<PhysicalApp />);
  fireEvent.click(await screen.findByRole('button', {name:/^Земля/}));
  await waitFor(() => expect(mocks.scene.frame?.registry_revision).toBe(first));

  active = second;
  const search = screen.getByLabelText('Поиск по всему каталогу');
  fireEvent.change(search, {target:{value:'switch'}});
  await screen.findByText('Реестр: HTTP 503');
  expect(mocks.scene.bodies).toEqual([expect.objectContaining({id:earth.id, model_id:null, registryRevision:second})]);
  fireEvent.change(search, {target:{value:''}});
  const checksBeforeAnchorError = confirmations;
  await act(async () => unavailable.resolve());
  await screen.findByText('Земля недоступна');
  await waitFor(() => expect(confirmations).toBe(checksBeforeAnchorError + 1));
  expect(mocks.scene.frame).toBeNull();

  active = first;
  await waitFor(() => expect(mocks.scene.frame?.registry_revision).toBe(first), {timeout:2500});
  expect(mocks.scene.frame.evaluated_at).toBe(date.toISOString());
  expect(screen.getByRole('button', {name:'Наблюдать Земля'})).toBeTruthy();
  expect(screen.queryByText('Реестр: HTTP 503')).toBeNull();
});
