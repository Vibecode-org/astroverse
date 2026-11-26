import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTimeEngine } from '../hooks/useTimeEngine.js';
import TimeControls from '../components/controls/TimeControls.jsx';
import ObjectList from '../components/ui/ObjectList.jsx';
import PhysicalScene from './PhysicalScene.jsx';
import { useVerifiedFrame } from './useVerifiedFrame.js';
import { mergePhysicalSearch } from './catalogIdentity.js';
import { SectorStore } from '../data/sectorStore.js';

const REGISTRY_PAGE_SIZE = 128;
const SOLAR_REGISTRY_LIMIT = REGISTRY_PAGE_SIZE * 4;
const NO_BODY_MODELS = new Map();

const numericSeries = (data, min, max) => Array.isArray(data) && data.length >= min
  && data.length <= max && data.every(Number.isFinite);

function validRingModel(model) {
  const {rings, shape, orientation} = model;
  if (rings == null) return true;
  if (model.id !== 'saturn' || model.target !== 699 || !shape || orientation?.frame !== 'IAU_SATURN'
      || typeof rings.source_id !== 'string' || !Array.isArray(rings.bands) || rings.bands.length !== 3)
    return false;
  let edge = Math.max(...shape.axes_km);
  for (const [index, band] of rings.bands.entries()) {
    if (band?.id !== ['c', 'b', 'a'][index] || !Number.isFinite(band.inner_radius_km)
        || !Number.isFinite(band.outer_radius_km) || band.inner_radius_km < edge
        || band.outer_radius_km <= band.inner_radius_km
        || (band.id === 'a' && band.inner_radius_km === edge)) return false;
    edge = band.outer_radius_km;
  }
  return true;
}

function validVisualModel(model) {
  const {shape, size, orientation, surface} = model;
  return (!shape || numericSeries(shape.axes_km, 3, 3) && shape.axes_km.every(axis => axis > 0))
    && (!size || Number.isFinite(size.mean_radius_km) && size.mean_radius_km > 0)
    && (!orientation || orientation.kind === 'iau_pck'
      && ['pole_ra_deg','pole_dec_deg','prime_meridian_deg'].every(key => numericSeries(orientation[key], 1, 3))
      && Array.isArray(orientation.phase_angles_deg) && orientation.phase_angles_deg.length <= 128
      && orientation.phase_angles_deg.every(series => numericSeries(series, 1, 3))
      && ['phase_ra_deg','phase_dec_deg','phase_meridian_deg']
        .every(key => numericSeries(orientation[key], 0, orientation.phase_angles_deg.length)))
    && (!surface || /^[0-9a-f]{64}$/.test(surface.sha256)
      && surface.url === `/planet-textures/${surface.sha256}/${model.id}.jpg`)
    && validRingModel(model);
}

async function loadBodyModels(signal, revision, bodies) {
  const response = await fetch('/api/visuals/v1/solar-system', {signal});
  if (!response.ok) throw new Error(`Модели поверхности: HTTP ${response.status}`);
  const data = await response.json();
  if (data.version !== 'visuals/1' || data.registry_revision !== revision
      || !Array.isArray(data.objects) || data.objects.length !== bodies.length
      || !Array.isArray(data.sources) || data.sources.length > 128)
    throw new Error('Модели поверхности не соответствуют реестру положений');
  const records = new Map(data.objects.map(row => [row.id, row]));
  const sources = new Map(data.sources.map(source => [source.id, source]));
  if (records.size !== bodies.length || bodies.some(body => records.get(body.id)?.target !== body.target)
      || !data.objects.every(model => validVisualModel(model) && (!model.rings || sources.has(model.rings.source_id))))
    throw new Error('Идентификаторы моделей поверхности не соответствуют реестру положений');
  return {revision, records, sources};
}

async function registryPage(params, signal) {
  const response = await fetch(`/api/sources/v1/objects?${params}`, {signal});
  if (!response.ok) throw new Error(`Реестр: HTTP ${response.status}`);
  const page = await response.json();
  if (page.version !== 'sources/1' || !Array.isArray(page.objects) || page.objects.length > REGISTRY_PAGE_SIZE)
    throw new Error('Некорректный реестр');
  return page;
}

async function loadRegistry(signal, expectedRevision) {
  const params = new URLSearchParams({limit:String(REGISTRY_PAGE_SIZE)});
  if (expectedRevision) params.set('revision', expectedRevision);
  const registry = await registryPage(params, signal);
  const {revision, total} = registry;
  if (expectedRevision && revision !== expectedRevision) throw new Error('Ревизия реестра изменилась');
  if (registry.profile !== 'solar-verified' || registry.next_offset == null) return registry;
  if (total > SOLAR_REGISTRY_LIMIT) throw new Error('Превышен лимит солнечного реестра');
  const objects = [...registry.objects];
  const models = new Map((registry.models || []).map(model => [model.id, model]));
  if (!revision || !Number.isSafeInteger(total)) throw new Error('Некорректные метаданные реестра');
  params.set('revision', revision);
  for (let offset = registry.next_offset; offset != null;) {
    if (offset !== objects.length || offset <= 0 || offset >= total)
      throw new Error('Некорректная страница реестра');
    params.set('offset', String(offset));
    const page = await registryPage(params, signal);
    if (page.revision !== revision || page.total !== total || !page.objects.length)
      throw new Error('Некорректная страница реестра');
    objects.push(...page.objects);
    for (const model of page.models || []) models.set(model.id, model);
    offset = page.next_offset;
  }
  if (objects.length !== total || new Set(objects.map(row => row.id)).size !== total)
    throw new Error('Некорректный состав реестра');
  return {...registry, objects, models:[...models.values()], next_offset:null};
}

export default function PhysicalApp() {
  const [presentedFrame,setPresentedFrame]=useState(null);
  const [profile, setProfile] = useState(null);
  const [nowMode, setNowMode] = useState(true);
  const [timeGeneration, setTimeGeneration] = useState(0);
  const time = useTimeEngine({ nowMode });
  const [query, setQuery] = useState('');
  const [bodies, setBodies] = useState([]);
  const [registryRevision, setRegistryRevision] = useState(null);
  const [models, setModels] = useState([]);
  const [supportedTotal, setSupportedTotal] = useState(0);
  const [searchBodies, setSearchBodies] = useState([]);
  const [searchModels, setSearchModels] = useState([]);
  const verifiedIds = useMemo(() => new Set(bodies.map(row => row.id)), [bodies]);
  const sceneBodies = useMemo(() => [...bodies, ...searchBodies.filter(row => !verifiedIds.has(row.id))],
    [bodies, searchBodies, verifiedIds]);
  const supported = row => verifiedIds.has(row.id) || (row.verifiedRegistry && row.registryRevision === registryRevision);
  const [registryError, setRegistryError] = useState(null);
  const [visuals, setVisuals] = useState(null);
  const [visualsError, setVisualsError] = useState(null);
  const [rows, setRows] = useState([]);
  const [searchError, setSearchError] = useState(null);
  const [selected, setSelected] = useState(null);
  const [card, setCard] = useState(null);
  const [cardError, setCardError] = useState(null);
  const [centerId, setCenterId] = useState('earth');
  const [overview, setOverview] = useState(false);
  const [focusVersion, setFocusVersion] = useState(0);
  const [flying,setFlying]=useState(false);
  const [flightStatus,setFlightStatus]=useState({speed:100000,held:0});
  const [sceneError, setSceneError] = useState(null);
  const [initializationError, setInitializationError] = useState(null);
  const [stellarError, setStellarError] = useState(null);
  const [total, setTotal] = useState(null);
  const sceneRef = useRef(null);
  const store = useRef(null);
  if (!store.current) store.current = new SectorStore();
  const [neighborhood, setNeighborhood] = useState(null);
  const solarOverview = profile === 'solar-verified' && verifiedIds.has('sun');
  const anchor = overview && solarOverview ? 'sun' : centerId;
  const { frame, error } = useVerifiedFrame(time.simDate, neighborhood, anchor, {continuous:!time.isPaused, generation:timeGeneration, profile, presentedFrame});
  const displayFrame = profile === 'solar-verified'
    ? (frame === presentedFrame ? presentedFrame : null)
    : (frame?.objects?.length > 4096 ? presentedFrame : frame);
  const lastRegistryRevision = useRef(null);
  if (frame?.registry_revision) lastRegistryRevision.current = frame.registry_revision;
  const positionRegistryRevision = lastRegistryRevision.current;
  const activeVisuals = visuals && visuals.revision === positionRegistryRevision ? visuals : null;
  const bodyModels = profile === 'solar-verified' ? activeVisuals?.records ?? NO_BODY_MODELS : null;
  const onSceneError = useCallback((message, phase = 'frame') => {
    if (phase === 'initialization') setInitializationError(message);
    else if (phase === 'stellar') setStellarError(message);
    else setSceneError(message);
  }, []);
  const setManualDate = useCallback(value => { setTimeGeneration(v=>v+1); setNowMode(false); time.setSimDate(value); }, [time.setSimDate]);
  const onNow = () => {
    setTimeGeneration(v=>v+1); setNowMode(true); time.setTimeMultiplier(1); time.setIsPaused(false); time.setSimDate(new Date());
  };

  useEffect(() => {
    if (positionRegistryRevision && positionRegistryRevision === registryRevision) return undefined;
    const controller = new AbortController();
    let cancelled = false;
    loadRegistry(controller.signal, positionRegistryRevision)
      .then(data => {
        if (cancelled) return;
        setProfile(data.profile || null);
        if(data.profile === 'synthetic-s100k') {setCenterId('synthetic-origin');setOverview(true);}
        setRegistryRevision(data.revision);
        setBodies(data.objects.map(row=>({...row, verifiedRegistry:true, registryRevision:data.revision})));
        setModels(data.models || []); setSupportedTotal(data.total ?? data.objects.length);
        setRegistryError(null); setSearchBodies([]); setSearchModels([]);
      }).catch(error => { if (!cancelled && error.name !== 'AbortError') setRegistryError(error.message); });
    return () => { cancelled = true; controller.abort(); };
  }, [positionRegistryRevision]);

  useEffect(() => {
    if (profile !== 'solar-verified' || !registryRevision || registryRevision !== positionRegistryRevision) return;
    const controller = new AbortController();
    setVisualsError(null);
    loadBodyModels(controller.signal, registryRevision, bodies)
      .then(data => { if (!controller.signal.aborted) setVisuals(data); })
      .catch(err => { if (!controller.signal.aborted) setVisualsError(err.message); });
    return () => controller.abort();
  }, [profile, registryRevision, positionRegistryRevision, bodies]);

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/health', { signal: controller.signal }).then(r => r.json()).then(data => setTotal(data.objects)).catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const q = query.trim();
    if (!q) { setRows(bodies); setSearchError(null); return undefined; }
    const controller = new AbortController();
    let cancelled = false;
    const timer = setTimeout(() => {
      const params = new URLSearchParams({limit:String(REGISTRY_PAGE_SIZE), q});
      if (registryRevision) params.set('revision', registryRevision);
      Promise.allSettled([fetch(`/api/search?q=${encodeURIComponent(q)}`, { signal: controller.signal })
        .then(async r => { if (!r.ok) throw new Error(`Поиск: HTTP ${r.status}`); return r.json(); }),
        registryPage(params, controller.signal)])
        .then(([catalogResult, registryResult]) => {
          if (catalogResult.status === 'rejected' && registryResult.status === 'rejected') throw catalogResult.reason;
          const catalog = catalogResult.value || [];
          const result = registryResult.value;
          const registry = result && (!registryRevision || result.revision === registryRevision) ? result : {objects:[]};
          const verified = registry.objects.map(row=>({...row, verifiedRegistry:true, registryRevision:registry.revision}));
          return {rows:mergePhysicalSearch(q, bodies, verified, catalog), verified, models:registry.models || []};
        })
        .then(data => { if (!cancelled) { setRows(data.rows); setSearchBodies(data.verified); setSearchModels(data.models); setSearchError(null); } })
        .catch(err => { if (!cancelled && err.name !== 'AbortError') { setRows([]); setSearchError(err.message); } });
    }, 300);
    return () => { cancelled = true; clearTimeout(timer); controller.abort(); };
  }, [query, bodies, registryRevision]);

  useEffect(() => {
    if (!selected || supported(selected)) { setCard(null); setCardError(null); return undefined; }
    const controller = new AbortController();
    let cancelled = false;
    setCard(null); setCardError(null);
    store.current.object(selected.card_id ?? selected.id, controller.signal)
      .then(result => { if (!cancelled) setCard(result); })
      .catch(err => { if (!cancelled && err.name !== 'AbortError') setCardError(err.message); });
    return () => { cancelled = true; controller.abort(); };
  }, [selected, registryRevision]);

  const select = row => {
    setSelected(row);
    if (!flying && supported(row)) { setCenterId(row.id); setOverview(false); setFocusVersion(value => value + 1); }
  };
  const refocus=()=>{
    setFlying(false);setCenterId(selected && supported(selected)?selected.id:centerId);
    setOverview(false);setFocusVersion(value=>value+1);
  };
  const changeFlightSpeed=factor=>{
    sceneRef.current?.flight.changeSpeed(factor);
    if(sceneRef.current)setFlightStatus(sceneRef.current.flight.inspect());
  };
  const pick = id => {
    const known = sceneBodies.find(body => body.id === id);
    const located = frame?.objects.find(body => body.id === id && body.position);
    if (known) select(known);
    else if (located) select({ ...located, name: id, verifiedRegistry: true, registryRevision });
  };
  const matchingSky = profile === 'solar-verified' && displayFrame?.registry_revision === registryRevision;
  const skyPosition = !matchingSky ? null : selected?.id === 'sun'
    ? displayFrame?.sunPositionKm ?? displayFrame?.sun_position_km
    : (displayFrame?.skyPositionsKm ?? displayFrame?.sky_positions_km)?.[selected?.id];
  const position = displayFrame?.objects.find(row => row.id === selected?.id && row.position)?.position
    ?? skyPosition;
  const selectedParent = selected?.parent_id && sceneBodies.find(row => row.id === selected.parent_id);
  const visual = bodyModels?.get(selected?.id);
  const surfaceSource = visual?.surface && activeVisuals.sources.get(visual.surface.source_id);
  const ringSource = visual?.rings && activeVisuals.sources.get(visual.rings.source_id);
  const sourcesLabel = profile === 'solar-verified' ? 'NASA/JPL' : models.map(model => model.source).join(' · ');
  const activeBody = sceneBodies.find(row=>row.id===anchor);
  const utcInterval = [...models,...searchModels].find(model=>model.id===activeBody?.model_id)?.utc_interval;
  return <div className="app physicalApp">
    <header className="topbar">
      <div className="brand"><div className="logo">✦</div><div><b>ASTROVERSE</b><small>{profile === 'synthetic-s100k' ? 'SYNTHETIC S-100k · НЕ НАБЛЮДЕНИЯ' : 'ПРОВЕРЕННЫЕ ПОЛОЖЕНИЯ'}</small></div></div>
      <TimeControls {...time} setSimDate={setManualDate} setTimeMultiplier={value=>{setTimeGeneration(v=>v+1);time.setTimeMultiplier(value);}} onNow={onNow} />
      <a href="?scene=legacy" className="legacyLink">Иллюстративный вид</a>
    </header>
    <aside className="sidebar glass">
      <div className="controlBlock"><b>{bodies.slice(0,5).map(body => body.name).join(' · ')}{bodies.length > 5 && ` · ещё ${bodies.length-5}`}</b><p>{sourcesLabel} · геометрические центры</p>
        <p>В каталоге: {total ?? '…'}. В реестре положений: {supportedTotal} тел.</p>
        <button className="viewBtn" onClick={() => {setFlying(false);if(profile==='synthetic-s100k')setCenterId('synthetic-origin');setOverview(value => !value);}}>{overview ? 'Окрестность тела' : 'Обзор системы'}</button>
        {stellarError && solarOverview && <p role="status">{stellarError}</p>}
        {visualsError && <p role="alert">{visualsError}</p>}
      </div>
      <input className="physicalSearch" aria-label="Поиск по всему каталогу" value={query} onChange={e => setQuery(e.target.value)} placeholder="Поиск по всему каталогу…" />
      {registryError && <p role="alert">{registryError}</p>}
      {searchError && <p role="alert">{searchError}</p>}
      <ObjectList displayObjects={rows} selected={selected} setSelected={select} loading={false} />
      {query.trim() && <small>До 500 совпадений. Неподтверждённые тела доступны в карточках.</small>}
      <div className="controlBlock"><label>Дата UTC
        <input type="datetime-local" aria-label="Дата UTC" step="1" value={time.simDate.toISOString().slice(0,19)}
          onChange={e => { const date = new Date(e.target.value+'Z'); if (Number.isFinite(date.getTime())) { time.setIsPaused(true); setManualDate(date); } }} />
      </label><p>{utcInterval ? `UTC: ${utcInterval[0].slice(0,10)} ≤ дата < ${utcInterval[1].slice(0,10)}.`
        : 'Поддержанный UTC-интервал опубликован в реестре.'} Вне диапазона центры скрыты.</p></div>
    </aside>
      <div className="controlBlock navigationHelp glass">
        <button className="viewBtn" onClick={()=>setFlying(value=>!value)}>{flying?'Завершить полёт':'Свободный полёт'}</button>
        <button className="viewBtn" onClick={refocus}>Наблюдать {selected && supported(selected)?selected.name:'опорное тело'}</button>
        {flying ? <>
          <p>W/S вперёд/назад · A/D вбок · R/F вверх/вниз. Стрелки: поворот · Q/E: крен. Мышь: поворот с перетаскиванием.</p>
          <p>+/−: скорость · Пробел: стоп. Движение пока клавиша зажата; отпускание останавливает. Нажмите на сцену для управления.</p>
          <p>Скорость хода: {flightStatus.speed.toLocaleString('ru-RU')} км/с (реальное время).</p>
          <button onClick={()=>changeFlightSpeed(.5)} aria-label="Уменьшить скорость полёта">−</button>
          <button onClick={()=>changeFlightSpeed(2)} aria-label="Увеличить скорость полёта">+</button>
          <button onClick={()=>sceneRef.current?.flight.stop()}>Стоп</button>
          <p>Выбор открывает карточку без перемещения. «Наблюдать» возвращает к телу и следует за ним во времени.</p>
        </> : <p>Мышь: орбита и масштаб. Свободный полёт: перемещение и вращение по трём осям. «Наблюдать» возвращает к телу.</p>}
      </div>
    <PhysicalScene bodies={sceneBodies} bodyModels={bodyModels} frame={frame} centerId={anchor} overview={overview} solarOverview={solarOverview} focusVersion={focusVersion} onError={onSceneError} sceneRef={sceneRef} onNeighborhood={setNeighborhood} selectedId={selected?.id} onPick={pick} flying={flying} onFlightStatus={setFlightStatus} onPresented={setPresentedFrame} />
    <div className="physicalStatus glass" role="status">
      <div>{time.simDate.toISOString()} · {!time.isPaused && nowMode && time.timeMultiplier === 1 ? 'Сейчас' : 'Симуляция'}</div>
      {initializationError || sceneError || error ? <div role="alert">{initializationError || sceneError || error}</div>
        : <div>{displayFrame ? (time.isPaused ? 'Положения вычислены на этот момент' : 'Положения вычислены на момент кадра') : 'Вычисление положений…'}</div>}
      {displayFrame && !time.isPaused && <div>Кадр UTC: {displayFrame.evaluated_at} · отставание от часов симуляции: {((time.simDate.getTime()-Date.parse(displayFrame.evaluated_at))/1000).toFixed(3)} с</div>}
      <small>ICRF · барицентр Солнечной системы · км · TDB. Неподтверждённые положения не показаны.</small>
    </div>
    {selected && <section className="infoPanel glass">
      <button className="close" onClick={() => setSelected(null)}>×</button>
      <div className="panelHeader"><h1>{selected.name}</h1></div>
      <div className="panelBody">
        {selectedParent && <p>Родительское тело: {selectedParent.name}</p>}
        <p>{position ? (time.isPaused ? 'Положение на выбранный момент вычислено' : 'Положение вычислено на момент кадра') : supported(selected)
          ? 'Положение не загружено для выбранной области или даты' : 'Положение на выбранный момент неизвестно'}</p>
        {position && !time.isPaused && <p>Момент положения UTC: {displayFrame.evaluated_at}</p>}
        {position && <p>ICRF XYZ, км: {position.map(v => v.toFixed(3)).join(', ')}</p>}
        {visual?.size && <p>Средний радиус: {visual.size.mean_radius_km.toLocaleString('ru-RU')} км.</p>}
        {surfaceSource && <p>Карта: <a href={surfaceSource.url} target="_blank" rel="noreferrer">{surfaceSource.title}</a></p>}
        {ringSource && <p>Размеры колец: <a href={ringSource.url} target="_blank" rel="noreferrer">{ringSource.title}</a></p>}
        {card && <><p>{card.object.description}</p><p>Координаты каталога: {card.coordinates.status}. Эпоха: {card.coordinates.source_epoch ?? 'неизвестна'}.</p></>}
        {cardError && <p role="alert">{cardError}</p>}
        <p>Абсолютная погрешность отдельного вектора не предоставлена. Метаданные модели и временные границы опубликованы в реестре.</p>
      </div>
      <div className="source">Источник положения: {supported(selected) ? ([...models,...searchModels].find(model=>model.id===selected.model_id)?.source || 'Источник в реестре') : 'нет подтверждённой эфемериды'}</div>
    </section>}
  </div>;
}
