import React from 'react';
import { render, renderHook, act, waitFor, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import * as THREE from 'three';
import { useVerifiedFrame } from '../src/physical/useVerifiedFrame.js';
import PhysicalScene from '../src/physical/PhysicalScene.jsx';

const stages = vi.hoisted(() => ({ latest: null, fail: false, builds: 0 }));
vi.mock('../src/scene/stage.js', () => ({ createStage: el => {
  if (stages.fail) throw new Error('no WebGL');
  stages.builds++;
  const state = { scene: new THREE.Scene(), camera: new THREE.PerspectiveCamera(),
    renderer: { render: vi.fn(), dispose: vi.fn(), setSize: vi.fn(), domElement: document.createElement('canvas') },
    controls: { target: new THREE.Vector3(), update: vi.fn(), dispose: vi.fn() } };
  state.camera.position.set(0,8,12);
  el.appendChild(state.renderer.domElement); stages.latest=state; return state;
} }));
const at = '2026-11-06T00:00:00.000Z';
const frame = { version:'positions/1', revision:'r1', sector:'solar:verified', evaluated_at: at, jd_tdb:2461350,
  coordinates: { representation:'simulation_position',unit:'km',reference_system:'ICRF',origin:'solar_system_barycenter',corrections:'NONE',time_scale:'TDB',revision:'r1' },
  objects: [{ id:'earth',position:[1e8,0,0],status:'computed' },{ id:'moon',position:[1e8+300000,0,0],status:'computed' }] };
function reply(body,ok=true,status=200) { return {ok,status,json:async()=>body}; }

describe('verified time requests', () => {
  it('hides stale positions immediately, ignores cancelled requests and displays explicit failures', async () => {
    let pending;
    const fetcher=vi.fn().mockResolvedValueOnce(reply(frame)).mockImplementationOnce(()=>new Promise(resolve=>{pending=resolve;}))
      .mockResolvedValueOnce(reply({...frame,evaluated_at:'2026-11-06T00:00:02.000Z'}));
    vi.stubGlobal('fetch',fetcher);
    const {result,rerender,unmount}=renderHook(({date})=>useVerifiedFrame(date),{initialProps:{date:new Date(at)}});
    await waitFor(()=>expect(result.current.frame).toEqual(frame));
    rerender({date:new Date('2026-11-06T00:00:01Z')}); expect(result.current.frame).toBe(null);
    rerender({date:new Date('2026-11-06T00:00:02Z')});
    await waitFor(()=>expect(result.current.frame?.evaluated_at).toContain('00:00:02'));
    await act(async()=>pending(reply({...frame,evaluated_at:'2026-11-06T00:00:01Z'})));
    expect(result.current.frame.evaluated_at).toContain('00:00:02');
    expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true); unmount();
  });
  it('reports invalid dates, contract mismatches, HTTP and network errors without old coordinates', async () => {
    for (const [answer,message] of [[reply({...frame,evaluated_at:'2000-01-01T00:00:00Z'}),'другому моменту'],
      [reply({version:'v2'}),'контракт'], [reply({detail:{message:'outside interval'}},false,422),'outside interval'],
      [reply({},false,503),'HTTP 503'],
      [{ok:false,status:502,json:async()=>{throw new Error('HTML gateway response');}},'HTTP 502'],
      [{ok:true,status:200,json:async()=>{throw new Error('bad JSON');}},'Некорректный ответ']]) {
      vi.stubGlobal('fetch',vi.fn().mockResolvedValue(answer));
      const hook=renderHook(()=>useVerifiedFrame(new Date(at)));
      await waitFor(()=>expect(hook.result.current.error).toContain(message));
      expect(hook.result.current.frame).toBe(null);hook.unmount();
    }
    vi.stubGlobal('fetch',vi.fn().mockRejectedValue(new Error('offline')));
    const hook=renderHook(()=>useVerifiedFrame(new Date(at)));
    await waitFor(()=>expect(hook.result.current.error).toBe('offline'));hook.unmount();
    vi.stubGlobal('fetch',vi.fn().mockRejectedValue(new DOMException('cancelled','AbortError')));
    const aborted=renderHook(()=>useVerifiedFrame(new Date(at)));
    await act(async()=>{}); expect(aborted.result.current.error).toBe(null); aborted.unmount();
  });
});

describe('physical scene lifetime', () => {
  it('keeps one renderer through time, residency and origin changes, then disposes it', () => {
    vi.stubGlobal('requestAnimationFrame',vi.fn(()=>42)); vi.stubGlobal('cancelAnimationFrame',vi.fn());
    const sceneRef={current:null}, onError=vi.fn(); stages.builds=0;
    const view=render(<PhysicalScene frame={frame} centerId="earth" overview={false} onError={onError} sceneRef={sceneRef}/>);
    expect(stages.builds).toBe(1); expect(sceneRef.current.frames).toBe(1);
    const layer=sceneRef.current.layer;
    view.rerender(<PhysicalScene frame={frame} centerId="moon" overview onError={onError} sceneRef={sceneRef}/>);
    expect(stages.builds).toBe(1);expect(sceneRef.current.layer).toBe(layer);
    const renderer=stages.latest.renderer;
    for(const count of [9,129,1,129]) {
      const synthetic={...frame,objects:Array.from({length:count},(_,i)=>({id:`synthetic-${i}`,status:'computed',position:[i,0,0]}))};
      view.rerender(<PhysicalScene frame={synthetic} bodies={synthetic.objects.map(row=>({...row,color:'#ffffff'}))} centerId="synthetic-0" overview onError={onError} sceneRef={sceneRef}/>);
      expect(stages.latest.renderer).toBe(renderer);expect(stages.builds).toBe(1);
    }
    stages.latest.camera.position.set(999,888,777);
    view.rerender(<PhysicalScene frame={frame} centerId="moon" overview focusVersion={1} onError={onError} sceneRef={sceneRef}/>);
    expect(stages.latest.camera.position.toArray()).toEqual([0,1800,2400]);
    act(()=>window.dispatchEvent(new Event('resize')));expect(stages.latest.renderer.setSize).toHaveBeenCalled();
    view.rerender(<PhysicalScene frame={{version:'v2'}} centerId="earth" onError={onError} sceneRef={sceneRef}/>);
    expect(onError).toHaveBeenCalled();expect(layer.inspect().rows).toHaveLength(0);
    view.unmount();expect(sceneRef.current).toBe(null);expect(stages.latest.renderer.dispose).toHaveBeenCalledOnce();
    expect(stages.latest.controls.dispose).toHaveBeenCalledOnce();expect(cancelAnimationFrame).toHaveBeenCalledWith(42);
  });
  it('reports initialization errors and cleans up partial resources', () => {
    stages.fail=true;
    const onError=vi.fn(), sceneRef={current:null};
    const view=render(<PhysicalScene frame={null} onError={onError} sceneRef={sceneRef}/>);
    expect(onError).toHaveBeenCalledWith('no WebGL','initialization');view.unmount(); stages.fail=false;
  });

  it('fits the physical radius in the narrower camera axis and takes a sunlit approach once per focus', () => {
    vi.stubGlobal('requestAnimationFrame', vi.fn(() => 42));
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const sceneRef = { current: null }, onError = vi.fn();
    const eastSun = [frame.objects[0].position[0] + 1e8, 0, 0];
    const bodyModels = new Map([['earth', { size: { mean_radius_km: 6371 } }]]);
    const props = { frame: { ...frame, sunPositionKm: eastSun }, bodyModels, centerId: 'earth', onError, sceneRef };
    const view = render(<PhysicalScene {...props} />);
    const { camera, layer, renderer } = sceneRef.current;
    const radius = 6371 / 100000;
    const projectedFraction = camera.projectionMatrix.elements[5] * radius
      / Math.sqrt(camera.position.lengthSq() - radius ** 2);
    expect(projectedFraction).toBeCloseTo(0.62);
    expect(camera.position.clone().normalize().x).toBeCloseTo(Math.cos(Math.PI / 6));
    const orbitEye = camera.position.clone().multiplyScalar(2);
    camera.position.copy(orbitEye);
    fireEvent.wheel(view.container.querySelector('.viewport'));
    view.rerender(<PhysicalScene {...props} frame={{ ...frame, jd_tdb: frame.jd_tdb + 1, sunPositionKm: [0, 1e8, 0] }} />);
    expect(camera.position.toArray()).toEqual(orbitEye.toArray());
    expect(layer.inspect().rows.map(row => row.position)).toEqual(frame.objects.map(row => row.position));
    expect(sceneRef.current.renderer).toBe(renderer);
    view.unmount();
  });

  it('keeps the last ordinary view during idle RAFs and redraws mutations, resize and restored context', () => {
    let next;
    vi.stubGlobal('requestAnimationFrame', vi.fn(callback => { next = callback; return 42; }));
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const sceneRef = { current: null }, onError = vi.fn(), onPresented = vi.fn();
    const props = { frame, centerId: 'earth', onError, sceneRef, onPresented };
    const view = render(<PhysicalScene {...props} />);
    const state = sceneRef.current;
    const raf = () => act(() => next(performance.now()));
    raf();
    expect(onPresented).toHaveBeenLastCalledWith(frame);
    const initial = state.drawnFrames;
    state.camera.position.x += Number.EPSILON;
    raf();
    raf();
    expect(state.drawnFrames).toBe(initial);
    expect(state.frames).toBeGreaterThan(state.drawnFrames);

    state.camera.position.x += 1e-6;
    raf();
    expect(state.drawnFrames).toBe(initial + 1);
    act(() => window.dispatchEvent(new Event('resize')));
    raf();
    expect(state.drawnFrames).toBe(initial + 2);

    const canvas = state.renderer.domElement;
    canvas.dispatchEvent(new Event('webglcontextlost'));
    const moved = { ...frame, jd_tdb: frame.jd_tdb + 1, evaluated_at: '2026-11-07T00:00:00Z' };
    view.rerender(<PhysicalScene {...props} frame={moved} />);
    raf();
    expect(state.drawnFrames).toBe(initial + 2);
    expect(onPresented).toHaveBeenLastCalledWith(frame);
    canvas.dispatchEvent(new Event('webglcontextrestored'));
    raf();
    expect(state.drawnFrames).toBe(initial + 3);
    expect(onPresented).toHaveBeenLastCalledWith(moved);

    view.rerender(<PhysicalScene {...props} frame={{ ...moved, synthetic: true }} />);
    raf();
    raf();
    expect(state.drawnFrames).toBe(initial + 5);
    expect(state.renderer.render).toHaveBeenCalledTimes(state.drawnFrames);
    view.unmount();
  });

  it('redraws an unchanged ordinary view when a verified texture finishes decoding', async () => {
    let next, finishDecode;
    vi.stubGlobal('requestAnimationFrame', vi.fn(callback => { next = callback; return 42; }));
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    vi.stubGlobal('crypto', { subtle: { digest: async () => new Uint8Array(32) } });
    const jpegHeader = new Uint8Array([0xff, 0xd8, 0xff, 0xc0, 0, 8, 8, 0, 2, 0, 4, 1]);
    vi.stubGlobal('fetch', vi.fn(async () => new Response(jpegHeader)));
    vi.stubGlobal('createImageBitmap', vi.fn(() => new Promise(resolve => { finishDecode = resolve; })));
    const sceneRef = { current: null }, onError = vi.fn();
    const surface = { url: '/planet-textures/earth.jpg', sha256: '0'.repeat(64), width: 4, height: 2 };
    const bodyModels = new Map([['earth', { size: { mean_radius_km: 6371 }, surface }]]);
    const view = render(<PhysicalScene {...{ frame, bodyModels, centerId: 'earth', onError, sceneRef }} />);
    const state = sceneRef.current;
    const raf = () => act(() => next(performance.now()));
    raf();
    await waitFor(() => expect(finishDecode).toBeTypeOf('function'));
    const initial = state.drawnFrames;
    raf();
    expect(state.drawnFrames).toBe(initial);
    const bitmap = { width: 4, height: 2, close: vi.fn() };
    await act(async () => finishDecode(bitmap));
    raf();
    expect(state.drawnFrames).toBe(initial + 1);
    const mesh = state.scene.getObjectByName('physical-body:earth');
    expect(mesh.material.uniforms.surface.value.image).toBe(bitmap);
    raf();
    expect(state.drawnFrames).toBe(initial + 1);
    view.unmount();
  });
});

it('loads only a returned verified sector and evicts it in an empty camera neighborhood', async () => {
  const near={offset:[0,0,0],radius:2e6};
  const fetcher=vi.fn().mockResolvedValueOnce(reply({...frame,objects:[],sectors:[{id:'solar:verified',revision:frame.revision}]}))
    .mockResolvedValueOnce(reply(frame)).mockResolvedValueOnce(reply({...frame,objects:[],sectors:[]}));
  vi.stubGlobal('fetch',fetcher);
  const hook=renderHook(({area})=>useVerifiedFrame(new Date(at),area,'earth'),{initialProps:{area:near}});
  await waitFor(()=>expect(hook.result.current.frame?.objects).toHaveLength(2));
  expect(fetcher.mock.calls[0][0]).toContain('/nearby?'); expect(fetcher.mock.calls[0][0]).toContain('anchor=earth');
  expect(fetcher.mock.calls[1][0]).toContain('/sectors/solar%3Averified?');
  hook.rerender({area:{offset:[1e12,0,0],radius:1}});
  expect(hook.result.current.frame).toBe(null);
  await waitFor(()=>expect(hook.result.current.frame?.objects).toHaveLength(0));
  expect(fetcher).toHaveBeenCalledTimes(3);hook.unmount();
});

it('holds a whole solar frame across camera admission without retaining it across an explicit date', async () => {
  const near = {offset:[0,0,0],radius:2e6};
  const farther = {offset:[0,0,500000],radius:2e6};
  const manifest = {...frame,objects:[],sectors:[{id:frame.sector,revision:frame.revision}]};
  let discover;
  const fetcher = vi.fn().mockResolvedValueOnce(reply(manifest)).mockResolvedValueOnce(reply(frame))
    .mockImplementationOnce(()=>new Promise(resolve=>{discover=resolve;}))
    .mockImplementation(()=>new Promise(()=>{}));
  vi.stubGlobal('fetch',fetcher);
  const hook = renderHook(({area,date})=>useVerifiedFrame(new Date(date),area,'earth',{profile:'solar-verified'}),
    {initialProps:{area:near,date:at}});
  await waitFor(()=>expect(hook.result.current.frame?.objects).toHaveLength(2));
  const before = hook.result.current.frame;
  hook.rerender({area:farther,date:at});
  await waitFor(()=>expect(discover).toBeTypeOf('function'));
  expect(hook.result.current.frame).toBe(before);
  expect(hook.result.current.metrics.residentObjects).toBe(2);
  expect(fetcher.mock.calls[2][0]).toContain('include_sun=true');
  await act(async()=>discover(reply({...manifest,sectors:[]})));
  await waitFor(()=>expect(hook.result.current.frame?.objects).toHaveLength(0));
  hook.rerender({area:farther,date:'2026-11-06T00:00:01Z'});
  expect(hook.result.current.frame).toBe(null);
});

it.each([false, true])('evicts the previous Sun view during a mode switch (continuous: %s)', async continuous => {
  let releaseOverview;
  const fetcher = vi.fn().mockResolvedValueOnce(reply(frame))
    .mockImplementationOnce(() => new Promise(resolve => { releaseOverview = resolve; }))
    .mockResolvedValueOnce(reply({...frame, jd_tdb:frame.jd_tdb + 1}));
  vi.stubGlobal('fetch', fetcher);
  const hook = renderHook(({overview}) => useVerifiedFrame(new Date(at), null, 'sun',
    {profile:'physical-registry', continuous, narrowOverview:overview}), {initialProps:{overview:false}});
  await waitFor(() => expect(hook.result.current.frame).toEqual(frame));
  hook.rerender({overview:true});
  expect(hook.result.current.frame).toBeNull();
  await waitFor(() => expect(releaseOverview).toBeTypeOf('function'));
  hook.rerender({overview:false});
  expect(hook.result.current.frame).toBeNull();
  await waitFor(() => expect(hook.result.current.frame?.jd_tdb).toBe(frame.jd_tdb + 1));
  await act(async () => releaseOverview(reply(frame)));
  expect(hook.result.current.frame.jd_tdb).toBe(frame.jd_tdb + 1);
});

it('publishes camera neighborhood changes without rebuilding the renderer', () => {
  vi.stubGlobal('requestAnimationFrame',vi.fn(()=>21));vi.stubGlobal('cancelAnimationFrame',vi.fn());
  const onNeighborhood=vi.fn(),sceneRef={current:null},onError=vi.fn();
  const view=render(<PhysicalScene frame={frame} centerId="earth" overview={false} onError={onError} sceneRef={sceneRef} onNeighborhood={onNeighborhood}/>);
  expect(onNeighborhood).toHaveBeenCalledOnce();
  const [{offset,radius}]=onNeighborhood.mock.calls[0];
  expect(offset).toEqual([0,-1200000,800000]);expect(radius).toBeGreaterThan(2e6);
  const tick=requestAnimationFrame.mock.calls[0][0];
  act(()=>tick());expect(onNeighborhood).toHaveBeenCalledOnce();
  stages.latest.camera.position.set(100000000,0,0);act(()=>tick());
  expect(onNeighborhood).toHaveBeenCalledTimes(2);
  view.unmount();
});

const near={offset:[0,0,0],radius:2e6};
it('does not turn permanent parameter/date errors into retries on every continuous tick',async()=>{
 const fetcher=vi.fn().mockResolvedValue(reply({detail:{message:'unsupported date'}},false,422));
 vi.stubGlobal('fetch',fetcher);const start=Date.parse(at);
 const hook=renderHook(({ms,generation=0})=>useVerifiedFrame(new Date(ms),null,'earth',{continuous:true,generation}),{initialProps:{ms:start}});
 await waitFor(()=>expect(hook.result.current.error).toBe('unsupported date'));
 for(let i=1;i<=10;i++)await act(async()=>hook.rerender({ms:start+i*100}));
 expect(fetcher).toHaveBeenCalledOnce();expect(hook.result.current.frame).toBe(null);
 fetcher.mockResolvedValue(reply({...frame,evaluated_at:new Date(start+86400000).toISOString()}));
 await act(async()=>hook.rerender({ms:start+86400000,generation:1}));
 await waitFor(()=>expect(hook.result.current.frame?.evaluated_at).toBe(new Date(start+86400000).toISOString()));
 hook.unmount();
});
const revised=revision=>({...frame,revision,coordinates:{...frame.coordinates,revision}});
const manifest=value=>({...value,objects:[],sectors:[{id:'solar:verified',revision:value.revision}]});

it('narrows an overflowing real overview before loading sectors and keeps sky references',async()=>{
  const publish={...frame,registry_revision:'solar-current'};
  const discovery={...manifest(publish),query:{anchor:'sun'},sun_position_km:[0,0,0],sky_positions_km:{earth:[1e8,0,0]}};
  const fetcher=vi.fn().mockResolvedValueOnce(reply({detail:{code:'temporal_candidate_overflow'}},false,413))
    .mockResolvedValueOnce(reply(discovery)).mockResolvedValueOnce(reply(publish));
  vi.stubGlobal('fetch',fetcher);
  const area={offset:[1e9,0,0],radius:9e9};
  const hook=renderHook(()=>useVerifiedFrame(new Date(at),area,'sun',{profile:'physical-registry',narrowOverview:true}));
  await waitFor(()=>expect(hook.result.current.frame?.localOverview).toBe(true));
  const [wide,local,sector]=fetcher.mock.calls.map(([url])=>new URL(url,'http://localhost'));
  expect(wide.searchParams.get('radius')).toBe('9000000000');
  expect(local.searchParams.get('radius')).toBe('3000000');
  expect(local.searchParams.get('dx')).toBe('0');
  expect(local.searchParams.get('include_sky')).toBe('true');
  expect(sector.searchParams.get('revision')).toBe(publish.revision);
  expect(hook.result.current.frame.skyPositionsKm).toEqual(discovery.sky_positions_km);
  hook.unmount();
});

it('clears an anchor coverage gap and resumes frames as continuous time crosses it',async()=>{
  const milliseconds=Date.parse(at);
  const fetcher=vi.fn().mockResolvedValueOnce(reply({detail:{code:'anchor_position_unavailable',message:'coverage gap'}},false,422))
    .mockResolvedValueOnce(reply({...frame,evaluated_at:new Date(milliseconds+10000).toISOString()}));
  vi.stubGlobal('fetch',fetcher);
  const hook=renderHook(({ms})=>useVerifiedFrame(new Date(ms),null,'asteroid',{profile:'physical-registry',continuous:true}),
    {initialProps:{ms:milliseconds}});
  await waitFor(()=>expect(hook.result.current.error).toBe('coverage gap'));
  expect(hook.result.current.frame).toBeNull();
  expect(new URL(fetcher.mock.calls[0][0],'http://localhost').searchParams.get('radius')).toBe('3000000');
  hook.rerender({ms:milliseconds+10000});
  await waitFor(()=>expect(hook.result.current.frame?.evaluated_at).toBe(new Date(milliseconds+10000).toISOString()));
  hook.unmount();
});

it.each(['different-body-revision','HTTP409'])('rediscovers and pins the whole selection after %s',async failure=>{
  const next=revised('r2');
  const fetcher=vi.fn().mockResolvedValueOnce(reply(manifest(frame)))
    .mockResolvedValueOnce(failure==='HTTP409'?reply({detail:{code:'position_revision_changed'}},false,409):reply(next))
    .mockResolvedValueOnce(reply(manifest(next))).mockResolvedValueOnce(reply(next));
  vi.stubGlobal('fetch',fetcher);
  const hook=renderHook(()=>useVerifiedFrame(new Date(at),near));
  await waitFor(()=>expect(hook.result.current.frame?.revision).toBe('r2'));
  expect(fetcher).toHaveBeenCalledTimes(4);
  expect(fetcher.mock.calls[1][0]).toContain('revision=r1');
  expect(fetcher.mock.calls[2][0]).toContain('/nearby?');
  expect(fetcher.mock.calls[3][0]).toContain('revision=r2');
  expect(hook.result.current.error).toBe(null);hook.unmount();
});

it('limits revision-conflict recovery to one retry and leaves no stale positions',async()=>{
  const fetcher=vi.fn().mockResolvedValueOnce(reply(manifest(frame)))
    .mockResolvedValueOnce(reply({},false,409)).mockResolvedValueOnce(reply(manifest(frame)))
    .mockResolvedValueOnce(reply({},false,409));
  vi.stubGlobal('fetch',fetcher);
  const hook=renderHook(()=>useVerifiedFrame(new Date(at),near));
  await waitFor(()=>expect(hook.result.current.error).toContain('Ревизия'));
  expect(hook.result.current.frame).toBe(null);expect(fetcher).toHaveBeenCalledTimes(4);hook.unmount();
});

it('clears a frame error only after a valid frame, preserving renderer and initialization errors',()=>{
  vi.stubGlobal('requestAnimationFrame',vi.fn(()=>1));vi.stubGlobal('cancelAnimationFrame',vi.fn());
  const onError=vi.fn(),sceneRef={current:null};stages.builds=0;
  const view=render(<PhysicalScene frame={frame} centerId="earth" onError={onError} sceneRef={sceneRef}/>);
  const renderer=stages.latest.renderer;
  view.rerender(<PhysicalScene frame={{version:'v2'}} centerId="earth" onError={onError} sceneRef={sceneRef}/>);
  expect(onError.mock.lastCall).toEqual([expect.stringContaining('контракт'),'frame']);
  view.rerender(<PhysicalScene frame={null} centerId="earth" onError={onError} sceneRef={sceneRef}/>);
  expect(onError.mock.lastCall[0]).not.toBe(null);
  view.rerender(<PhysicalScene frame={frame} centerId="earth" onError={onError} sceneRef={sceneRef}/>);
  expect(onError.mock.lastCall).toEqual([null,'frame']);
  expect(stages.latest.renderer).toBe(renderer);expect(stages.builds).toBe(1);view.unmount();
});

it.each(['sector','tdb','registry'])('does not publish a response with a mismatched %s binding',async field=>{
  const bad={...frame, sector:field==='sector'?'other':frame.sector,
    jd_tdb:field==='tdb'?frame.jd_tdb+1:frame.jd_tdb,
    registry_revision:field==='registry'?'other':undefined};
  const fetcher=vi.fn().mockResolvedValueOnce(reply(manifest(frame))).mockResolvedValueOnce(reply(bad))
    .mockResolvedValueOnce(reply(manifest(frame))).mockResolvedValueOnce(reply(bad));
  vi.stubGlobal('fetch',fetcher);
  const hook=renderHook(()=>useVerifiedFrame(new Date(at),near));
  await waitFor(()=>expect(hook.result.current.error).toBeTruthy());
  expect(hook.result.current.frame).toBe(null);
  expect(fetcher).toHaveBeenCalledTimes(field==='registry'?4:2);hook.unmount();
});

it('retries an inconsistent manifest before any sector read',async()=>{
  const bad=manifest(frame);bad.sectors[0].revision='old';
  const fetcher=vi.fn().mockResolvedValueOnce(reply(bad)).mockResolvedValueOnce(reply(manifest(frame))).mockResolvedValueOnce(reply(frame));
  vi.stubGlobal('fetch',fetcher);
  const hook=renderHook(()=>useVerifiedFrame(new Date(at),near));
  await waitFor(()=>expect(hook.result.current.frame).toEqual(frame));
  expect(fetcher).toHaveBeenCalledTimes(3);expect(fetcher.mock.calls[1][0]).toContain('/nearby?');hook.unmount();
});

it('does not start a sector read for a cancelled manifest',async()=>{
  let finishOld;
  const next={...frame,evaluated_at:'2026-11-06T00:00:01.000Z'};
  const fetcher=vi.fn().mockImplementationOnce(()=>new Promise(resolve=>{finishOld=resolve;}))
    .mockResolvedValueOnce(reply(manifest(next))).mockResolvedValueOnce(reply(next));
  vi.stubGlobal('fetch',fetcher);
  const hook=renderHook(({date})=>useVerifiedFrame(date,near),{initialProps:{date:new Date(at)}});
  hook.rerender({date:new Date(next.evaluated_at)});
  await waitFor(()=>expect(hook.result.current.frame).toEqual(next));
  await act(async()=>finishOld(reply(manifest(frame))));
  expect(fetcher).toHaveBeenCalledTimes(3);expect(hook.result.current.frame).toEqual(next);hook.unmount();
});

it.each([
  value=>({...value,revision:''}),
  value=>({...value,revision:'x'.repeat(257)}),
  value=>({...value,coordinates:{...value.coordinates,revision:'wrong'}}),
  value=>({...value,sectors:null}),
  value=>({...value,sectors:[value.sectors[0],value.sectors[0]]}),
  value=>({...value,sectors:[{id:'',revision:value.revision}]}),
])('rejects malformed revision/manifest metadata without retrying',async corrupt=>{
  const fetcher=vi.fn().mockResolvedValue(reply(corrupt(manifest(frame))));vi.stubGlobal('fetch',fetcher);
  const hook=renderHook(()=>useVerifiedFrame(new Date(at),near));
  await waitFor(()=>expect(hook.result.current.error).toBeTruthy());
  expect(hook.result.current.frame).toBe(null);expect(fetcher).toHaveBeenCalledOnce();hook.unmount();
});

it('coalesces 100ms clock ticks behind delayed responses instead of starving frames',async()=>{
  vi.useFakeTimers();let active=0,maxActive=0;
  const fetcher=vi.fn(url=>new Promise(resolve=>{
    active++;maxActive=Math.max(maxActive,active);
    setTimeout(()=>{active--;resolve(reply({...frame,evaluated_at:new URL(url,'http://test').searchParams.get('at')}));},250);
  }));vi.stubGlobal('fetch',fetcher);
  const start=Date.parse(at);
  const hook=renderHook(({ms,generation=0})=>useVerifiedFrame(new Date(ms),null,'earth',{continuous:true,generation}),{initialProps:{ms:start}});
  let accepted=0;
  for(let i=1;i<=15;i++) {
    await act(async()=>{await vi.advanceTimersByTimeAsync(100);});
    hook.rerender({ms:start+i*100});
    if(hook.result.current.frame) {
      accepted++;
      expect(Date.parse(hook.result.current.frame.evaluated_at)).toBeLessThanOrEqual(start+i*100);
      expect(hook.result.current.lagMs).toBe(start+i*100-Date.parse(hook.result.current.frame.evaluated_at));
    }
  }
  expect(accepted).toBeGreaterThan(8);expect(maxActive).toBe(1);expect(fetcher.mock.calls.length).toBeLessThan(8);
  hook.rerender({ms:start+86400000,generation:1});expect(hook.result.current.frame).toBe(null);
  await act(async()=>{await vi.advanceTimersByTimeAsync(300);});
  expect(hook.result.current.frame?.evaluated_at).toBe(new Date(start+86400000).toISOString());hook.unmount();
});

it('immediately hides a completed continuous frame on pause, anchor change or unsupported time',async()=>{
  const supported={...frame,coordinates:{...frame.coordinates,utc_interval:['2000-01-01T00:00:00Z','2027-01-01T00:00:00Z']}};
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce(reply(supported)).mockImplementation(()=>new Promise(()=>{})));
  const hook=renderHook(({date,continuous,anchor='earth'})=>useVerifiedFrame(date,null,anchor,{continuous}),{initialProps:{date:new Date(at),continuous:true}});
  await waitFor(()=>expect(hook.result.current.frame).toBeTruthy());
  hook.rerender({date:new Date('2027-01-01T00:00:00Z'),continuous:true});expect(hook.result.current.frame).toBe(null);
  hook.rerender({date:new Date(at),continuous:false});expect(hook.result.current.frame).toBe(null);
  hook.rerender({date:new Date(at),continuous:true,anchor:'moon'});expect(hook.result.current.frame).toBe(null);hook.unmount();
});

it('finishes both delayed manifest/sector legs during continuous jitter and cancels explicit jumps',async()=>{
  vi.useFakeTimers();let active=0,maxActive=0;const dates=[];
  const delays=[250,400,150,300];let request=0;
  vi.stubGlobal('fetch',vi.fn((url,{signal})=>new Promise((resolve,reject)=>{
    active++;maxActive=Math.max(maxActive,active);
    const params=new URL(url,'http://test').searchParams,date=params.get('at');dates.push(date);
    const value={...frame,evaluated_at:date};
    let done=false;
    const timer=setTimeout(()=>{if(done)return;done=true;active--;resolve(reply(url.includes('/nearby?')?manifest(value):value));},delays[request++%delays.length]);
    signal.addEventListener('abort',()=>{if(done)return;done=true;clearTimeout(timer);active--;reject(new DOMException('cancelled','AbortError'));},{once:true});
  })));
  const start=Date.parse(at);
  const hook=renderHook(({ms,generation=0})=>useVerifiedFrame(new Date(ms),near,'earth',{continuous:true,generation}),{initialProps:{ms:start}});
  let frames=0;
  for(let i=1;i<=30;i++){
    await act(async()=>{await vi.advanceTimersByTimeAsync(100);});hook.rerender({ms:start+i*100});
    if(hook.result.current.frame)frames++;
  }
  expect(frames).toBeGreaterThan(15);expect(maxActive).toBe(1);expect(request).toBeLessThan(15);
  hook.rerender({ms:start-86400000,generation:1});expect(hook.result.current.frame).toBe(null);
  await act(async()=>{await vi.advanceTimersByTimeAsync(800);});
  expect(hook.result.current.frame.evaluated_at).toBe(new Date(start-86400000).toISOString());
  hook.unmount();expect(active).toBe(0);
});

it('does not pick or refocus after dragging the physical camera',()=>{
 vi.stubGlobal('requestAnimationFrame',vi.fn(()=>42));vi.stubGlobal('cancelAnimationFrame',vi.fn());
 const sceneRef={current:null},onPick=vi.fn(),onError=vi.fn();
 const view=render(<PhysicalScene frame={frame} centerId="earth" onError={onError} sceneRef={sceneRef} onPick={onPick}/>);
 vi.spyOn(sceneRef.current.layer,'pick').mockReturnValue('earth');
 const el=view.container.querySelector('.viewport');
 fireEvent(el,new MouseEvent('pointerdown',{clientX:50,clientY:50,button:0,bubbles:true}));
 fireEvent(el,new MouseEvent('pointermove',{clientX:100,clientY:50,bubbles:true}));
 fireEvent.pointerUp(el,{clientX:100,clientY:50});
 fireEvent.click(el,{clientX:100,clientY:50});
 expect(onPick).not.toHaveBeenCalled();
 fireEvent(el,new MouseEvent('pointerdown',{clientX:100,clientY:50,button:0,bubbles:true}));
 fireEvent.click(el,{clientX:100,clientY:50});expect(onPick).toHaveBeenCalledOnce();
 fireEvent.pointerCancel(el);fireEvent.click(el,{clientX:100,clientY:50});expect(onPick).toHaveBeenCalledOnce();
 fireEvent(el,new MouseEvent('pointerdown',{button:2,bubbles:true}));fireEvent.click(el,{button:2});expect(onPick).toHaveBeenCalledOnce();
 view.unmount();
});
it('does not acknowledge an obsolete frame after a failed apply before the next RAF',()=>{
 let next;vi.stubGlobal('requestAnimationFrame',vi.fn(fn=>{next=fn;return 1;}));
 vi.stubGlobal('cancelAnimationFrame',vi.fn());
 const sceneRef={current:null},onError=vi.fn();
 const view=render(<PhysicalScene frame={frame} centerId="earth" onError={onError} sceneRef={sceneRef}/>);
 const timing=vi.fn();sceneRef.current.onTiming=timing;
 view.rerender(<PhysicalScene frame={{version:'v2'}} centerId="earth" onError={onError} sceneRef={sceneRef}/>);
 act(()=>next());
 expect(timing).not.toHaveBeenCalled();expect(sceneRef.current.pendingDisplay).toBe(null);
 expect(sceneRef.current.displayedAt).toBe(null);view.unmount();
});

it('hands off flight, rebases without a projection jump, holds position over time and refocuses explicitly',()=>{
 let next;vi.stubGlobal('requestAnimationFrame',vi.fn(fn=>{next=fn;return 1;}));vi.stubGlobal('cancelAnimationFrame',vi.fn());
 const sceneRef={current:null},onError=vi.fn(),onNeighborhood=vi.fn(),onFlightStatus=vi.fn();
 const props={frame,centerId:'earth',onError,sceneRef,onNeighborhood,onFlightStatus,overview:true};
 const view=render(<PhysicalScene {...props}/>),state=sceneRef.current;
 // A normal overview position is well past the rebase threshold at entry.
 const before=state.layer.inspect(),eye=state.camera.position.clone();
 const beforeVector=new THREE.Vector3(...before.render.slice(3,6)).sub(eye);
 view.rerender(<PhysicalScene {...props} flying/>);expect(state.controls.enabled).toBe(false);
 act(()=>next(1000));expect(state.rebases).toBe(1);
 const after=state.layer.inspect(),afterVector=new THREE.Vector3(...after.render.slice(3,6)).sub(state.camera.position);
 expect(afterVector.distanceTo(beforeVector)).toBeLessThan(1e-3);expect(after.rows).toEqual(before.rows);
 expect(onNeighborhood.mock.calls.at(-1)[0].origin).toBeTruthy();expect(onFlightStatus).toHaveBeenCalled();
 const physicalEye=state.reference.position.map((v,a)=>v+state.reference.offset[a]);
 const moved={...frame,objects:frame.objects.map(row=>({...row,position:row.position.map(v=>v+1000)}))};
 view.rerender(<PhysicalScene {...props} frame={moved} flying/>);
 expect(state.reference.position.map((v,a)=>v+state.reference.offset[a])).toEqual(physicalEye);
 expect(state.camera.position.length()).toBe(0);
 view.rerender(<PhysicalScene {...props} frame={moved}/>);expect(state.controls.enabled).toBe(true);
 expect(state.reference).toBeTruthy();
 view.rerender(<PhysicalScene {...props} frame={moved} focusVersion={1}/>);
 expect(state.reference).toBe(null);expect(state.layer.inspect().origin).toEqual(moved.objects[0].position);
 expect(state.camera.position.toArray()).toEqual([0,1800,2400]);expect(stages.latest.renderer).toBe(state.renderer);
 view.rerender(<PhysicalScene {...props} frame={moved} focusVersion={1} flying/>);
 expect(state.reference.position).toEqual(moved.objects[0].position);expect(state.reference.offset).toEqual([0,0,0]);
 view.unmount();
});

it('preserves a zoomed-out Mercury loading reach across flight, rebase and exit',()=>{
 let next;vi.stubGlobal('requestAnimationFrame',vi.fn(fn=>{next=fn;return 1;}));vi.stubGlobal('cancelAnimationFrame',vi.fn());
 const sceneRef={current:null},onError=vi.fn(),onNeighborhood=vi.fn();
 const mercury={...frame,objects:[{id:'mercury',status:'computed',position:[3e7,4e7,1e6]}]};
 const props={frame:mercury,centerId:'mercury',onError,sceneRef,onNeighborhood};
 const view=render(<PhysicalScene {...props}/>),s=sceneRef.current;
 s.camera.position.set(0,800,1200);act(()=>next(1000));
 const orbitArea=onNeighborhood.mock.calls.at(-1)[0],eye=s.camera.position.clone();
 const origin=[...s.layer.inspect().origin];
 view.rerender(<PhysicalScene {...props} flying/>);act(()=>next(1100));
 const flightArea=onNeighborhood.mock.calls.at(-1)[0];
 expect(flightArea.radius).toBe(orbitArea.radius);expect(s.rebases).toBe(1);
 expect(flightArea.origin.map((v,a)=>v+flightArea.offset[a])).toEqual(origin.map((v,a)=>v+orbitArea.offset[a]));
 expect(s.layer.inspect().rows).toEqual(mercury.objects.map(({id,position})=>({id,position})));
 // Empty/loading/failed frames never prevent camera control or reset its chart.
 view.rerender(<PhysicalScene {...props} frame={null} flying/>);
 expect(s.flight.enabled).toBe(true);expect(s.reference.radius).toBe(orbitArea.radius);
 view.rerender(<PhysicalScene {...props} flying/>);
 view.rerender(<PhysicalScene {...props}/>);act(()=>next(1200));
 expect(s.reference.radius).toBe(orbitArea.radius);expect(s.camera.position.length()).toBe(0);
 s.camera.position.set(0,8000,12000);act(()=>next(1300));
 const wider=onNeighborhood.mock.calls.at(-1)[0].radius;expect(wider).toBeGreaterThan(orbitArea.radius);
 view.rerender(<PhysicalScene {...props} flying/>);act(()=>next(1400));
 expect(s.reference.radius).toBe(wider);expect(s.flight.enabled).toBe(true);
 expect(eye.length()).toBeGreaterThan(100);expect(onError).not.toHaveBeenCalledWith(expect.any(String),'frame');
 view.unmount();
});

it('forwards fixed ICRF origin through the bounded manager rather than tracking a moving anchor',async()=>{
 const fetcher=vi.fn().mockResolvedValue(reply({...frame,objects:[],sectors:[]}));vi.stubGlobal('fetch',fetcher);
 const hook=renderHook(()=>useVerifiedFrame(new Date(at),{offset:[1,2,3],origin:[1e8,0,0],radius:3e6},'earth'));
 await waitFor(()=>expect(hook.result.current.frame?.objects).toHaveLength(0));
 expect(fetcher.mock.calls[0][0]).toContain('ox=100000000&oy=0&oz=0');hook.unmount();
});

it('waits for rendered large-frame acknowledgement while retaining the latest desired UTC',async()=>{
 const {PhysicalSectorManager}=await import('../src/physical/sectorManager.js');
 const load=vi.spyOn(PhysicalSectorManager.prototype,'load').mockImplementation(async({milliseconds})=>({
   ...frame,evaluated_at:new Date(milliseconds).toISOString(),objects:new Array(5000).fill(frame.objects[0])
 }));
 const start=Date.parse(at);
 const hook=renderHook(({ms,presented=null,generation=0})=>useVerifiedFrame(new Date(ms),null,'earth',{
   continuous:true,profile:'synthetic-s100k',presentedFrame:presented,generation
 }),{initialProps:{ms:start}});
 await waitFor(()=>expect(hook.result.current.frame?.objects.length).toBe(5000));
 const first=hook.result.current.frame;
 for(let i=1;i<=10;i++)hook.rerender({ms:start+i*100});
 await act(async()=>{});expect(load).toHaveBeenCalledTimes(1);
 hook.rerender({ms:start+1000,presented:first});
 await waitFor(()=>expect(load).toHaveBeenCalledTimes(2));
 await waitFor(()=>expect(hook.result.current.frame?.evaluated_at).toBe(new Date(start+1000).toISOString()));
 hook.rerender({ms:start+2000,presented:first});await act(async()=>{});expect(load).toHaveBeenCalledTimes(2);
 hook.rerender({ms:start+3000,presented:first,generation:1});
 await waitFor(()=>expect(load).toHaveBeenCalledTimes(3));hook.unmount();
});

it('acknowledges staged time only after render and preserves the published UTC while preparing',async()=>{
 let raf,finish;
 vi.stubGlobal('requestAnimationFrame',vi.fn(fn=>{raf=fn;return 42;}));vi.stubGlobal('cancelAnimationFrame',vi.fn());
 const sceneRef={current:null},onError=vi.fn(),onPresented=vi.fn();
 const props={centerId:'earth',overview:true,bodies:[],onError,onPresented,sceneRef};
 const view=render(<PhysicalScene {...props} frame={frame}/>);
 act(()=>raf(16));expect(sceneRef.current.displayedAt).toBe(at);expect(onPresented).toHaveBeenLastCalledWith(frame);
 vi.spyOn(sceneRef.current.layer,'prepare').mockImplementation(()=>new Promise(resolve=>{finish=resolve;}));
 const next={...frame,evaluated_at:'2026-11-06T00:00:01.000Z',objects:new Array(5000).fill(frame.objects[0])};
 view.rerender(<PhysicalScene {...props} frame={next}/>);
 act(()=>raf(32));expect(sceneRef.current.displayedAt).toBe(at);expect(onPresented).toHaveBeenLastCalledWith(frame);
 await act(async()=>finish(true));expect(sceneRef.current.displayedAt).toBe(at);
 expect(sceneRef.current.pendingDisplay.frame).toBe(next);
 view.rerender(<PhysicalScene {...props} frame={next} focusVersion={1}/>);
 expect(sceneRef.current.pendingDisplay).toBe(null);expect(sceneRef.current.displayedAt).toBe(null);
 await act(async()=>finish(true));
 act(()=>raf(48));expect(sceneRef.current.displayedAt).toBe(next.evaluated_at);expect(onPresented).toHaveBeenLastCalledWith(next);
 sceneRef.current.layer.prepare.mockRejectedValue(new Error('bad staging'));
 view.rerender(<PhysicalScene {...props} frame={{...next}}/>);
 await act(async()=>{});expect(sceneRef.current.displayedAt).toBe(null);expect(onPresented).toHaveBeenLastCalledWith(null);
 view.unmount();
});
