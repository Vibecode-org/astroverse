import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import PhysicalApp from '../src/physical/PhysicalApp.jsx';

const registry = {version:'sources/1', objects:[['sun','Солнце'],['mercury','Меркурий'],['venus','Венера'],['earth','Земля'],['moon','Луна']].map(([id,name])=>({id,name,kind:'planet',color:'#ffffff'}))};

const mocks=vi.hoisted(()=>({ time:null, positions:{frame:null,error:null}, scene:null, card:vi.fn() }));
vi.mock('../src/hooks/useTimeEngine.js',()=>({useTimeEngine:()=>mocks.time}));
vi.mock('../src/physical/useVerifiedFrame.js',()=>({useVerifiedFrame:()=>mocks.positions}));
vi.mock('../src/physical/PhysicalScene.jsx',()=>({default:props=>{mocks.scene=props;return <main className="viewport"/>;}}));
vi.mock('../src/data/sectorStore.js',()=>({SectorStore:class { object(...args){return mocks.card(...args);} }}));

beforeEach(()=>{
  mocks.time={simDate:new Date('2026-11-06T00:00:00Z'),timeMultiplier:1,isPaused:false,
    setSimDate:vi.fn(),setTimeMultiplier:vi.fn(),setIsPaused:vi.fn()};
  mocks.positions={frame:{objects:[{id:'earth',position:[1,2,3]}]},error:null};
  mocks.card.mockReset().mockResolvedValue({object:{id:'remote',description:'Full card'},coordinates:{status:'unverified',source_epoch:null}});
  vi.stubGlobal('fetch',vi.fn(async path=>({ok:true,status:200,json:async()=>path==='/api/health'?{objects:3471}:path.startsWith('/api/sources/')?registry:[{id:'remote',name:'Remote',kind:'star'}]})));
});

describe('physical experience',()=>{
  it('leaves Now when time is redirected and only reenters it on the explicit Now button', async()=>{
    render(<PhysicalApp/>);
    await screen.findByText('Солнце');
    const status = screen.getByRole('status');
    expect(status.textContent).toContain('· Сейчас');
    fireEvent.click(screen.getByTitle('Обратный ход времени'));
    expect(status.textContent).toContain('· Симуляция');
    fireEvent.click(screen.getByText('Сейчас'));
    expect(status.textContent).toContain('· Сейчас');
  });

  it('shows the active source UTC interval from registry metadata',async()=>{
    const data={...registry,models:[{id:'de440',utc_interval:['2000-01-01T00:00:00Z','2027-06-28T00:00:00Z']}],
      objects:registry.objects.map(row=>({...row,model_id:'de440'}))};
    vi.stubGlobal('fetch',vi.fn(async path=>({ok:true,json:async()=>path.startsWith('/api/sources/')?data:{objects:3471}})));
    render(<PhysicalApp/>);
    await screen.findByText(/2000-01-01 ≤ дата < 2027-06-28/);
    expect(screen.queryByText(/2026-12-31/)).toBe(null);
  });
  it('loads no full catalog, offers a far view and only focuses verified centers',async()=>{
    render(<PhysicalApp/>);
    await screen.findByText(/В каталоге: 3471/);
    expect(fetch.mock.calls.map(c=>c[0])).toEqual(['/api/sources/v1/objects?limit=128','/api/health']);
    expect(mocks.scene.centerId).toBe('earth');
    fireEvent.click(screen.getByText('Обзор системы'));expect(mocks.scene.overview).toBe(true);
    fireEvent.click(screen.getByText('Луна'));expect(mocks.scene.centerId).toBe('moon');expect(mocks.scene.overview).toBe(false);
    const focusVersion=mocks.scene.focusVersion; fireEvent.click(screen.getAllByText('Луна')[0]);
    expect(mocks.scene.focusVersion).toBe(focusVersion+1);
    expect(mocks.card).not.toHaveBeenCalled();expect(screen.getByText('Положение не загружено для выбранной области или даты')).toBeTruthy();
    fireEvent.click(screen.getByText('×'));expect(screen.queryByText('Положение не загружено для выбранной области или даты')).toBe(null);
    fireEvent.click(screen.getByText('Земля'));expect(screen.getByText(/ICRF XYZ, км/)).toBeTruthy();
    fireEvent.click(screen.getByText('Сейчас'));expect(mocks.time.setSimDate).toHaveBeenCalledWith(expect.any(Date));
    expect(mocks.time.setTimeMultiplier).toHaveBeenCalledWith(1);expect(mocks.time.setIsPaused).toHaveBeenCalledWith(false);
    fireEvent.click(screen.getByText('+1 день'));expect(mocks.time.setSimDate).toHaveBeenCalledWith(expect.any(Function));
    fireEvent.change(screen.getByLabelText('Дата UTC'),{target:{value:'2020-01-01T12:34'}});
    expect(mocks.time.setIsPaused).toHaveBeenCalledWith(true);
    expect(mocks.time.setSimDate).toHaveBeenCalledWith(new Date('2020-01-01T12:34Z'));
    fireEvent.change(screen.getByLabelText('Дата UTC'),{target:{value:''}});
    expect(screen.getByText('Иллюстративный вид').getAttribute('href')).toBe('?scene=legacy');
  });
  it('lists five supported bodies and focuses the new planets with computed positions', async()=>{
    mocks.positions={frame:{objects:[{id:'mercury',position:[1,2,3]},{id:'venus',position:[4,5,6]}]},error:null};
    render(<PhysicalApp/>);
    await screen.findByText(/В каталоге: 3471/);
    await waitFor(()=>expect(document.querySelectorAll('.objectRow')).toHaveLength(5));
    expect(screen.getByText(/В реестре положений: 5 тел/)).toBeTruthy();
    for (const [name,id] of [['Меркурий','mercury'],['Венера','venus']]) {
      fireEvent.click(screen.getAllByText(name)[0]);
      expect(mocks.scene.centerId).toBe(id);expect(mocks.scene.overview).toBe(false);
      expect(screen.getByText('Положение вычислено на момент кадра')).toBeTruthy();
      expect(screen.getByText(/ICRF XYZ, км/)).toBeTruthy();
    }
    expect(mocks.card).not.toHaveBeenCalled();
  });
  it('loads later solar registry pages on request and focuses a moon retrieved by search', async()=>{
    const mars={id:'mars',name:'Марс',kind:'planet',color:'#ffffff',parent_id:'sun'};
    const phobos={id:'moon-mars-i',name:'Phobos',kind:'moon',color:'#ffffff',parent_id:'mars'};
    const sun={...registry.objects[0],kind:'star'};
    const first=[mars,...Array.from({length:127},(_,i)=>({id:`moon-${i}`,name:`Satellite ${i}`,kind:'moon'}))];
    const page={version:'sources/1',profile:'solar-verified',total:130,revision:'solar-revision'};
    vi.stubGlobal('fetch',vi.fn(async path=>{
      if (path==='/api/health') return {ok:true,json:async()=>({objects:3471})};
      if (path.startsWith('/api/search')) return {ok:false,status:503};
      const params=new URL(path,'http://localhost').searchParams;
      if (params.has('id')) return {ok:true,json:async()=>({...page,objects:
        [sun,mars,phobos].filter(row=>params.getAll('id').includes(row.id))})};
      const rows=params.has('q')?[phobos]:params.has('offset')?[sun,phobos]:first;
      return {ok:true,json:async()=>({...page,objects:rows,next_offset:rows===first?128:null})};
    }));
    render(<PhysicalApp/>);
    await screen.findByText(/В реестре положений: 130 тел/);
    expect(fetch.mock.calls.some(([path])=>path.includes('offset='))).toBe(false);
    fireEvent.click(screen.getByText('Следующая страница'));
    await screen.findByRole('button',{name:/^Phobos/});
    expect(fetch.mock.calls.map(([path])=>path)).toContain('/api/sources/v1/objects?limit=128&revision=solar-revision&offset=128');
    fireEvent.click(screen.getByText('Обзор системы'));
    expect(mocks.scene.centerId).toBe('sun');
    fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:'Phobos'}});
    fireEvent.click(await screen.findByText('Phobos'));
    expect(mocks.scene.centerId).toBe(phobos.id);
    expect(mocks.scene.overview).toBe(false);
    expect(await screen.findByText('Родительское тело: Марс')).toBeTruthy();
  });
  it('uses the presented frame for a Sun picked without changing the free-flight anchor', async()=>{
    const revision = 'solar-revision';
    const sun = { id: 'sun', name: 'Солнце', kind: 'star', target: 10 };
    const earth = { id: 'earth', name: 'Земля', kind: 'planet', target: 399 };
    const first = { registry_revision: revision, evaluated_at: '2026-11-06T00:00:00Z',
      objects: [{ id: 'earth', position: [1, 2, 3] }], sunPositionKm: [10, 20, 30] };
    const second = { ...first, evaluated_at: '2026-11-06T00:00:01Z', sunPositionKm: [40, 50, 60] };
    const response = value => ({ ok: true, json: async () => value });
    mocks.positions = { frame: first, error: null };
    vi.stubGlobal('fetch', vi.fn(async path => {
      if (path === '/api/health') return response({ objects: 3471 });
      const ids = new URL(path,'http://localhost').searchParams.getAll('id');
      const objects = ids.length ? [sun,earth].filter(row=>ids.includes(row.id)) : [sun,earth];
      return response({version:'sources/1',profile:'solar-verified',revision,objects,
        ...(ids.length && {visuals:{version:'visuals/1',registry_revision:revision,sources:[],objects}})});
    }));
    const view = render(<PhysicalApp />);
    await waitFor(() => expect(mocks.scene.bodyModels.get('sun')).toEqual(sun));
    const startFlight = screen.getByRole('button', { name: 'Свободный полёт' });
    mocks.positions = { frame:null, error:null };
    view.rerender(<PhysicalApp />);
    expect(startFlight.disabled).toBe(true);
    mocks.positions = { frame:first, error:null };
    view.rerender(<PhysicalApp />);
    expect(startFlight.disabled).toBe(false);
    fireEvent.click(startFlight);
    act(() => mocks.scene.onPick('sun'));
    expect(mocks.scene.centerId).toBe('earth');
    expect(mocks.scene.selectedId).toBe('sun');
    expect(screen.queryByText(/ICRF XYZ, км/)).toBeNull();
    act(() => mocks.scene.onPresented(first));
    expect(screen.getByText('ICRF XYZ, км: 10.000, 20.000, 30.000')).toBeTruthy();
    mocks.positions = { frame: second, error: null };
    view.rerender(<PhysicalApp />);
    expect(screen.queryByText(/ICRF XYZ, км/)).toBeNull();
    act(() => mocks.scene.onPresented(second));
    expect(screen.getByText('ICRF XYZ, км: 40.000, 50.000, 60.000')).toBeTruthy();
    mocks.positions = { frame:null, error:null };
    view.rerender(<PhysicalApp />);
    expect(screen.getByRole('button', { name: 'Завершить полёт' }).disabled).toBe(false);
  });
  it('resolves either language to the same moon while keeping its namesake asteroid', async()=>{
    const dione={id:'moon-saturn-iv',name:'Dione',kind:'moon',identity_type:'body_center',target:604,parent_id:'saturn'};
    const saturn={id:'saturn',name:'Saturn',kind:'planet',target:699};
    const russian={id:'dione',name:'Диона',kind:'moon',scale:'solar'};
    const asteroid={id:'106_dione',name:'106 Dione',latin:'106 Dione',kind:'asteroid',scale:'solar'};
    const response=data=>({ok:true,json:async()=>data});
    vi.stubGlobal('fetch',vi.fn(async path=>{
      const {pathname,searchParams}=new URL(path,'http://localhost');
      const query=searchParams.get('q');
      if (pathname==='/api/health') return response({objects:3471});
      if (pathname==='/api/search') return response(query==='Диона'?[russian]:[russian,asteroid]);
      const objects=query ? (query==='Dione'?[dione]:[]) : [dione,saturn];
      return response({version:'sources/1',revision:'current',objects});
    }));
    render(<PhysicalApp/>);
    const search=screen.getByLabelText('Поиск по всему каталогу');
    fireEvent.change(search,{target:{value:'Диона'}});
    await waitFor(()=>expect(document.querySelectorAll('.objectRow')).toHaveLength(1));
    fireEvent.click(screen.getByRole('button',{name:/^Dione/}));
    expect(mocks.scene.centerId).toBe(dione.id);
    expect(screen.getByText('Родительское тело: Saturn')).toBeTruthy();
    expect(mocks.card).not.toHaveBeenCalled();
    fireEvent.change(search,{target:{value:'Dione'}});
    await screen.findByRole('button',{name:/^106 Dione/});
    expect(screen.getAllByRole('button',{name:/^Dione/})).toHaveLength(1);
    expect(screen.queryByRole('button',{name:/^Диона/})).toBeNull();
    expect(mocks.scene.bodies.filter(row=>row.id===dione.id)).toHaveLength(1);
    fireEvent.click(screen.getByRole('button',{name:/^106 Dione/}));
    expect(mocks.card.mock.calls[0][0]).toBe(asteroid.id);
    expect(mocks.scene.centerId).toBe(dione.id);
  });
  it('shows one catalog card for numbered Ceres without granting it a physical focus', async()=>{
    const curated={id:'ceres',name:'Церера',kind:'dwarf_planet',scale:'solar'};
    const numbered={id:'1_ceres',name:'1 Ceres',latin:'1 Ceres',kind:'asteroid',scale:'solar'};
    const response=data=>({ok:true,json:async()=>data});
    vi.stubGlobal('fetch',vi.fn(async path=>{
      const {pathname,searchParams}=new URL(path,'http://localhost');
      const query=searchParams.get('q');
      if (pathname==='/api/health') return response({objects:3471});
      if (pathname==='/api/search') return response(query==='ceres'?[numbered,curated]:[numbered]);
      return response({...registry,objects:query?[]:registry.objects});
    }));
    render(<PhysicalApp/>);
    const search=screen.getByLabelText('Поиск по всему каталогу');
    fireEvent.change(search,{target:{value:'ceres'}});
    fireEvent.click(await screen.findByRole('button',{name:/^Церера/}));
    expect(screen.queryByRole('button',{name:/^1 Ceres/})).toBeNull();
    expect(mocks.card.mock.calls[0][0]).toBe(curated.id);
    expect(mocks.scene.selectedId).toBe(curated.id);
    fireEvent.change(search,{target:{value:'1 Ceres'}});
    fireEvent.click(await screen.findByRole('button',{name:/^1 Ceres/}));
    expect(mocks.card.mock.calls[1][0]).toBe(numbered.id);
    expect(mocks.scene.selectedId).toBe(curated.id);
    expect(mocks.scene.centerId).toBe('earth');
  });
  it('uses one confirmed physical Ceres identity with incomplete visual data', async()=>{
    const ceres={id:'ceres',name:'Церера',kind:'dwarf_planet',target:20000001,identity_type:'body_center',
      model_id:'ceres-orbit',card_id:'ceres',aliases:['1 Ceres','1_ceres'],parent_id:'sun'};
    const sun={...registry.objects[0],kind:'star',model_id:'de440'};
    const revision='small-bodies-release';
    const frame={registry_revision:revision,evaluated_at:'2026-11-06T00:00:00Z',objects:[{id:'ceres',position:[1,2,3]}]};
    mocks.positions={frame,error:null};
    const all=[sun,ceres], reply=data=>({ok:true,json:async()=>data});
    vi.stubGlobal('fetch',vi.fn(async path=>{
      const {pathname,searchParams}=new URL(path,'http://localhost');
      if (pathname==='/api/health') return reply({objects:3471});
      if (pathname==='/api/search') return reply([{id:'1_ceres',name:'1 Ceres',kind:'asteroid',scale:'solar'}]);
      const ids=searchParams.getAll('id');
      const objects=ids.length ? all.filter(row=>ids.includes(row.id)) : searchParams.has('q') ? [ceres] : [sun];
      return reply({version:'sources/1',profile:'physical-registry',revision,objects,
        ...(ids.length && {visuals:{version:'visuals/1',registry_revision:revision,objects:[],sources:[]}})});
    }));
    render(<PhysicalApp/>);
    await screen.findByText(/В каталоге: 3471/);
    await waitFor(()=>expect(mocks.scene.bodies.some(row=>row.id==='ceres')).toBe(true));
    act(()=>mocks.scene.onPresented(frame));
    act(()=>mocks.scene.onPick('ceres'));
    expect(screen.getByRole('heading',{name:'Церера'})).toBeTruthy();
    expect(mocks.scene.centerId).toBe('ceres');
    expect(mocks.scene.bodyModels.has('ceres')).toBe(false);
    fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:'1 Ceres'}});
    await screen.findByRole('button',{name:/^Церера/});
    expect(screen.queryByRole('button',{name:/^1 Ceres/})).toBeNull();
    expect(screen.getByText('ICRF XYZ, км: 1.000, 2.000, 3.000')).toBeTruthy();
    expect(mocks.card.mock.calls[0][0]).toBe('ceres');
    expect(fetch.mock.calls.some(([url])=>url.includes('/visuals/'))).toBe(false);
  });
  it('binds visual models to the same registry, discards stale fetches and keeps positions on a visual failure', async()=>{
    const first = 'solar-first', second = 'solar-second';
    const earth = {id:'earth',name:'Земля',target:399,kind:'planet'};
    const sha256 = 'a'.repeat(64);
    const model = {id:'earth',target:399,shape:{axes_km:[6378,6378,6357]},size:{mean_radius_km:6371},
      orientation:{kind:'iau_pck',pole_ra_deg:[0],pole_dec_deg:[90],prime_meridian_deg:[0],phase_angles_deg:[[0,1]],
        phase_ra_deg:[1],phase_dec_deg:[0],phase_meridian_deg:[0]},
      surface:{url:`/planet-textures/${sha256}/earth.jpg`,sha256,source_id:'earth-map'}};
    let release = first, resolveFirst, firstSignal;
    const position = {objects:[{id:'earth',position:[1,2,3]}],registry_revision:first};
    const response = data => ({ok:true,json:async()=>data});
    mocks.positions = {frame:position,error:null};
    vi.stubGlobal('fetch',vi.fn(async (path, {signal})=>{
      if (path==='/api/health') return response({objects:3471});
      const page={version:'sources/1',profile:'solar-verified',total:1,revision:release,objects:[earth]};
      if (!new URL(path,'http://localhost').searchParams.has('id')) return response(page);
      if (release===first) {
        firstSignal = signal;
        return new Promise(done=>{resolveFirst=done;});
      }
      return response({...page,visuals:{version:'visuals/1',registry_revision:second,objects:[model],
        sources:[{id:'earth-map',url:'https://maps.example/earth',title:'Earth map'}]}});
    }));
    const view = render(<PhysicalApp/>);
    await waitFor(()=>expect(resolveFirst).toBeTypeOf('function'));
    release = second;
    mocks.positions = {frame:{...position,registry_revision:second},error:null};
    view.rerender(<PhysicalApp/>);
    await waitFor(()=>expect(mocks.scene.bodyModels.get('earth')).toEqual(model));
    expect(firstSignal.aborted).toBe(true);
    await act(async()=>resolveFirst(response({version:'sources/1',revision:first,objects:[earth]})));
    fireEvent.click(screen.getByRole('button',{name:/Земля/}));
    expect(screen.getByRole('link',{name:'Earth map'}).getAttribute('href')).toBe('https://maps.example/earth');
    expect(screen.getByText(/Средний радиус/)).toBeTruthy();

    release = 'solar-third';
    mocks.positions = {frame:{...position,registry_revision:release},error:null};
    view.rerender(<PhysicalApp/>);
    await screen.findByText(/Модели поверхности не соответствуют реестру/);
    expect(mocks.scene.frame).toBe(mocks.positions.frame);
    expect(mocks.scene.bodyModels.size).toBe(0);
  });
  it.each([
    ['ceres', 'Церера', 'sun', 'Солнце'],
    ['vesta', 'Веста', 'moon', 'Луна'],
  ])('focuses %s replacement before a new frame without accepting a stale frame', async (disabledId, disabledName, nextId, nextName) => {
    const initialRevision = 'initial-registry';
    const newRevision = 'updated-registry';
    const earth = {id:'earth', name:'Земля', kind:'planet', model_id:'planet'};
    const previous = {id:disabledId, name:disabledName, kind:'asteroid', model_id:'asteroid'};
    const next = {id:nextId, name:nextName, kind:nextId === 'sun' ? 'star' : 'moon', model_id:'planet'};
    const mars = {id:'mars', name:'Марс', kind:'planet', model_id:'planet'};
    const oldFrame = {registry_revision:initialRevision, evaluated_at:'2026-11-06T00:00:00Z',
      objects:[{id:'earth', position:[1, 2, 3]}]};
    let revision = initialRevision;
    const response = data => ({ok:true, json:async()=>data});
    mocks.positions = {frame:oldFrame, error:null};
    vi.stubGlobal('fetch', vi.fn(async path => {
      if (path === '/api/health') return response({objects:3471});
      const params = new URL(path, 'http://localhost').searchParams;
      if (params.has('revision') && params.get('revision') !== revision) return {ok:false, status:409};
      const rows = revision === initialRevision ? [earth, previous, next]
        : [earth, {...previous, model_id:null}, next, mars];
      const ids = params.getAll('id');
      const objects = ids.length ? rows.filter(row => ids.includes(row.id)) : rows;
      return response({version:'sources/1', profile:'physical-registry', revision, objects});
    }));

    const view = render(<PhysicalApp />);
    const previousButton = await screen.findByRole('button', {name:new RegExp('^'+disabledName)});
    fireEvent.click(screen.getByRole('button', {name:new RegExp('^'+nextName)}));
    expect(mocks.scene.centerId).toBe(nextId);

    revision = newRevision;
    fireEvent.click(previousButton);
    expect(mocks.scene.centerId).toBe(disabledId);
    await screen.findByRole('button', {name:/^Марс/});
    mocks.positions = {frame:null, error:null};
    view.rerender(<PhysicalApp />);
    const focusVersion = mocks.scene.focusVersion;
    fireEvent.click(screen.getByRole('button', {name:new RegExp('^'+disabledName)}));
    expect(mocks.scene.focusVersion).toBe(focusVersion);
    fireEvent.click(screen.getByRole('button', {name:new RegExp('^'+nextName)}));
    expect(mocks.scene.centerId).toBe(nextId);
    expect(mocks.scene.focusVersion).toBe(focusVersion + 1);
    expect(mocks.scene.frame).toBeNull();

    // A delayed frame for the rejected revision must not become visible again.
    const delayed = {...oldFrame, objects:[{id:nextId, position:[99, 99, 99]}]};
    mocks.positions = {frame:delayed, error:null};
    view.rerender(<PhysicalApp />);
    act(() => mocks.scene.onPresented(delayed));
    expect(mocks.scene.frame).toBeNull();
    expect(screen.queryByText(/ICRF XYZ, км:/)).toBeNull();
    fireEvent.click(screen.getByRole('button', {name:/^Марс/}));
    expect(mocks.scene.centerId).toBe('mars');

    const current = {...oldFrame, registry_revision:newRevision,
      objects:[{id:'mars', position:[4, 5, 6]}]};
    mocks.positions = {frame:current, error:null};
    view.rerender(<PhysicalApp />);
    act(() => mocks.scene.onPresented(current));
    expect(mocks.scene.frame).toBe(current);
    expect(screen.getByText('ICRF XYZ, км: 4.000, 5.000, 6.000')).toBeTruthy();
  });
  it('restores focus and positions when an unpinned refresh confirms a rejected revision', async () => {
    const revision = 'original-registry';
    const rows = registry.objects.map(row => ({...row, model_id:'de440'}));
    const oldFrame = {registry_revision:revision, evaluated_at:'2026-11-06T00:00:00Z',
      objects:[{id:'earth', position:[1, 2, 3]}]};
    const reply = data => ({ok:true, json:async () => data});
    const registryResponse = objects => reply({version:'sources/1', profile:'physical-registry', revision, objects});
    let activeRevision = revision;
    let resolveRefresh;
    mocks.positions = {frame:oldFrame, error:null};
    vi.stubGlobal('fetch', vi.fn(async path => {
      if (path === '/api/health') return reply({objects:3471});
      const {searchParams} = new URL(path, 'http://localhost');
      const pinned = searchParams.get('revision');
      if (pinned && pinned !== activeRevision) return {ok:false, status:409};
      if (!pinned && activeRevision !== revision) return new Promise(resolve => { resolveRefresh = resolve; });
      const ids = searchParams.getAll('id');
      return registryResponse(ids.length ? rows.filter(row => ids.includes(row.id)) : rows);
    }));

    const view = render(<PhysicalApp />);
    const sunButton = await screen.findByRole('button', {name:/^Солнце/});
    activeRevision = 'replacement-registry';
    fireEvent.click(sunButton);
    await waitFor(() => expect(resolveRefresh).toBeTypeOf('function'));
    expect(mocks.scene.frame).toBeNull();

    mocks.positions = {frame:null, error:null};
    view.rerender(<PhysicalApp />);
    activeRevision = revision;
    await act(async () => resolveRefresh(registryResponse(rows)));
    fireEvent.click(screen.getByRole('button', {name:/^Луна/}));
    expect(mocks.scene.centerId).toBe('moon');
    expect(mocks.scene.frame).toBeNull();

    const currentFrame = {...oldFrame, objects:[{id:'moon', position:[4, 5, 6]}]};
    mocks.positions = {frame:currentFrame, error:null};
    view.rerender(<PhysicalApp />);
    act(() => mocks.scene.onPresented(currentFrame));
    expect(mocks.scene.frame).toBe(currentFrame);
    expect(screen.getByText('ICRF XYZ, км: 4.000, 5.000, 6.000')).toBeTruthy();
  });
  it('finds unloaded cards through sectors, keeps them unknown and cancels old selections',async()=>{
    render(<PhysicalApp/>);
    fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:'remote'}});
    fireEvent.click(await screen.findByText('Remote'));
    expect(mocks.scene.centerId).toBe('earth');
    await screen.findByText('Full card');expect(mocks.card).toHaveBeenCalledWith('remote',expect.any(AbortSignal));
    expect(screen.getByText(/Координаты каталога: unverified/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:''}});
    await screen.findByText('Солнце');
    fireEvent.click(screen.getByText('Солнце'));expect(mocks.scene.centerId).toBe('sun');
    expect(mocks.card.mock.calls[0][1].aborted).toBe(true);
  });
  it('shows source epoch when provided, and explicit HTTP, card and position errors',async()=>{
    mocks.positions={frame:null,error:'unsupported time'};
    const view=render(<PhysicalApp/>);expect(screen.getByText('unsupported time')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:'remote'}});
    fireEvent.click(await screen.findByText('Remote'));
    mocks.card.mockRejectedValueOnce(new Error('sector limit'));
    fireEvent.click(screen.getByText('×'));fireEvent.click(screen.getByText('Remote'));
    await screen.findByText('sector limit');
    act(()=>mocks.scene.onError('lost WebGL'));expect(screen.getByText('lost WebGL')).toBeTruthy();
    view.unmount();
    vi.stubGlobal('fetch',vi.fn(async path=>({ok:false,status:503,json:async()=>({objects:1})})));
    render(<PhysicalApp/>);fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:'fail'}});
    await screen.findByText('Поиск: HTTP 503');
  });
  it('ignores late cards and aborted search responses',async()=>{
    let resolve;
    mocks.card.mockImplementationOnce(()=>new Promise(done=>{resolve=done;}));
    const view=render(<PhysicalApp/>);
    fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:'remote'}});
    fireEvent.click(await screen.findByText('Remote'));
    fireEvent.click(screen.getByText('×'));
    await act(async()=>resolve({object:{description:'late'},coordinates:{status:'unknown',source_epoch:'epoch'}}));
    expect(screen.queryByText('late')).toBe(null);
    view.unmount();
    vi.stubGlobal('fetch',vi.fn().mockRejectedValue(new DOMException('aborted','AbortError')));
    render(<PhysicalApp/>);fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:'cancel'}});
    await act(async()=>new Promise(done=>setTimeout(done,350)));
    expect(screen.queryAllByRole('alert')).toHaveLength(0);
  });
});

it('uses synthetic registry membership and marker metadata beyond five without a body-specific branch', async()=>{
  const synthetic={version:'sources/1',total:300,next_offset:128,models:[{id:'test',source:'Synthetic test provider'}],
    objects:Array.from({length:9},(_,i)=>({id:`synthetic-${i}`,name:`Synthetic ${i}`,kind:'planet',color:'#aa0000',model_id:'test'}))};
  vi.stubGlobal('fetch',vi.fn(async path=>({ok:true,json:async()=>path.startsWith('/api/sources/')?synthetic:{objects:3471}})));
  render(<PhysicalApp/>);
  fireEvent.click(await screen.findByText('Synthetic 8'));
  expect(document.querySelector('.controlBlock b').textContent).toContain('ещё 4');
  expect(mocks.scene.centerId).toBe('synthetic-8');
  expect(mocks.scene.bodies.find(row=>row.id==='synthetic-8').color).toBe('#aa0000');
  expect(mocks.card).not.toHaveBeenCalled();
  expect(screen.getByText(/В реестре положений: 300 тел/)).toBeTruthy();
  expect(screen.getByText('Источник положения: Synthetic test provider')).toBeTruthy();
});

it('reports malformed registry pages without inventing default bodies',async()=>{
  vi.stubGlobal('fetch',vi.fn(async path=>({ok:true,json:async()=>path.startsWith('/api/sources/')?{version:'sources/1',objects:Array(129).fill({})}:{objects:3471}})));
  render(<PhysicalApp/>);
  await screen.findByText('Некорректный реестр');
  expect(document.querySelectorAll('.objectRow')).toHaveLength(0);
});

it('refreshes registry composition on a new position revision while preserving selection and scene props',async()=>{
  let registry={version:'sources/1',revision:'r1',models:[],objects:[{id:'earth',name:'Test Earth',kind:'planet',model_id:'test',color:'#ffffff'}]};
  vi.stubGlobal('fetch',vi.fn(async path=>({ok:true,json:async()=>path.startsWith('/api/sources/')?registry:{objects:3471}})));
  mocks.positions={frame:{registry_revision:'r1',objects:[]},error:null};
  const view=render(<PhysicalApp/>);
  fireEvent.click(await screen.findByText('Test Earth'));
  const focus=mocks.scene.focusVersion;
  registry={...registry,revision:'r2',objects:[...registry.objects,{id:'synthetic-added',name:'Synthetic Added',kind:'planet',model_id:'test',color:'#aa00ff'}]};
  mocks.positions={frame:{registry_revision:'r2',objects:[]},error:null};
  view.rerender(<PhysicalApp/>);
  await screen.findByText('Synthetic Added');
  expect(mocks.scene.bodies).toHaveLength(2);
  expect(mocks.scene.centerId).toBe('earth');expect(mocks.scene.focusVersion).toBe(focus);
  expect(fetch.mock.calls.filter(([url])=>url.startsWith('/api/sources/'))).toHaveLength(2);
  expect(mocks.card).not.toHaveBeenCalled();
  mocks.positions={frame:null,error:null}; view.rerender(<PhysicalApp/>);
  await act(async()=>{});
  expect(fetch.mock.calls.filter(([url])=>url.startsWith('/api/sources/'))).toHaveLength(2);
});

it('clears recovered frame errors without hiding an initialization failure',async()=>{
  render(<PhysicalApp/>);await screen.findByText(/В каталоге: 3471/);
  act(()=>mocks.scene.onError('temporary frame error','frame'));
  expect(screen.getByText('temporary frame error')).toBeTruthy();
  act(()=>mocks.scene.onError(null,'frame'));
  expect(screen.queryByText('temporary frame error')).toBe(null);
  act(()=>mocks.scene.onError('no WebGL','initialization'));
  act(()=>mocks.scene.onError(null,'frame'));
  expect(screen.getByText('no WebGL')).toBeTruthy();
  act(()=>mocks.scene.onError(null,'initialization'));
  expect(screen.queryByText('no WebGL')).toBe(null);
  expect(screen.getByText('Положения вычислены на момент кадра')).toBeTruthy();
});

it('picks located IDs beyond the metadata page and refocuses known bodies at either LOD',async()=>{
 mocks.positions.frame.objects.push({id:'synthetic-tail',position:[4,5,6]});
 render(<PhysicalApp/>);await screen.findByText(/В каталоге: 3471/);
 act(()=>mocks.scene.onPick('synthetic-tail'));
 expect(screen.getByRole('heading',{name:'synthetic-tail'})).toBeTruthy();
 expect(mocks.scene.centerId).toBe('synthetic-tail');
 act(()=>mocks.scene.onPick('earth'));expect(mocks.scene.centerId).toBe('earth');
 act(()=>mocks.scene.onPick('missing'));expect(mocks.scene.centerId).toBe('earth');
});

it('refocuses a picked registry search result beyond the first metadata page',async()=>{
 const remote={id:'verified-remote',name:'Remote verified',model_id:'de440'};
 vi.stubGlobal('fetch',vi.fn(async path=>({ok:true,status:200,json:async()=>path==='/api/health'?{objects:3471}:path.includes('/api/sources/')?path.includes('&q=')?{...registry,revision:'r1',objects:[remote]}:{...registry,revision:'r1'}:[]})));
 mocks.positions.frame.objects.push({id:remote.id,position:[4,5,6]});
 render(<PhysicalApp/>);await screen.findByText(/В каталоге: 3471/);
 fireEvent.change(screen.getByLabelText('Поиск по всему каталогу'),{target:{value:'verified-remote'}});
 await screen.findByText('Remote verified');
 act(()=>mocks.scene.onPick(remote.id));
 expect(mocks.scene.centerId).toBe(remote.id);
});
it('keeps scene metadata stable across clock-only renders',async()=>{
 const view=render(<PhysicalApp/>);await screen.findByText(/В каталоге: 3471/);
 const bodies=mocks.scene.bodies;
 mocks.time={...mocks.time,simDate:new Date('2026-11-06T00:00:01Z')};
 view.rerender(<PhysicalApp/>);expect(mocks.scene.bodies).toBe(bodies);
});

it('selects/searches during flight without teleporting, and returns explicitly to observation',async()=>{
 render(<PhysicalApp/>);await screen.findByText('Луна');
 fireEvent.click(screen.getByText('Свободный полёт'));expect(mocks.scene.flying).toBe(true);
 const focus=mocks.scene.focusVersion;fireEvent.click(screen.getByText('Луна'));
 expect(mocks.scene.centerId).toBe('earth');expect(mocks.scene.focusVersion).toBe(focus);
 expect(screen.getByRole('heading',{name:'Луна'})).toBeTruthy();
 fireEvent.click(screen.getByLabelText('Увеличить скорость полёта'));
 fireEvent.click(screen.getByLabelText('Уменьшить скорость полёта'));fireEvent.click(screen.getByText('Стоп'));
 act(()=>mocks.scene.onFlightStatus({speed:200000,held:1}));expect(screen.getByText(/200.*000 км\/с/)).toBeTruthy();
 fireEvent.click(screen.getByText('Наблюдать Луна'));
 expect(mocks.scene.flying).toBe(false);expect(mocks.scene.centerId).toBe('moon');expect(mocks.scene.focusVersion).toBe(focus+1);
 fireEvent.click(screen.getByText('Свободный полёт'));fireEvent.click(screen.getByText('Завершить полёт'));
 expect(mocks.scene.flying).toBe(false);
});
