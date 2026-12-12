import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTimeEngine } from '../hooks/useTimeEngine.js';
import TimeControls from '../components/controls/TimeControls.jsx';
import ObjectList from '../components/ui/ObjectList.jsx';
import PhysicalScene from './PhysicalScene.jsx';
import { useVerifiedFrame } from './useVerifiedFrame.js';
import { mergePhysicalSearch } from './catalogIdentity.js';
import { SectorStore } from '../data/sectorStore.js';
import { isRealRegistry, registryPage, registryRows, REGISTRY_PAGE_SIZE, RegistryRevisionChanged, useResidentRegistry } from './registry.js';

const EMPTY_ROWS = [];
const FIRST_PAGE = [0];
const REGISTRY_RECHECK_MS = 1000;

export default function PhysicalApp() {
  const [presentedFrame,setPresentedFrame]=useState(null);
  const [profile, setProfile] = useState(null);
  const [nowMode, setNowMode] = useState(true);
  const [timeGeneration, setTimeGeneration] = useState(0);
  const time = useTimeEngine({ nowMode });
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(null);
  const [pages, setPages] = useState(FIRST_PAGE);
  const [searchPages, setSearchPages] = useState(FIRST_PAGE);
  const offset = pages.at(-1), searchOffset = searchPages.at(-1);
  const [search, setSearch] = useState(null);
  const [registryError, setRegistryError] = useState(null);
  const [searchError, setSearchError] = useState(null);
  const [selection, setSelected] = useState(null);
  const activeRegistry = useRef({revision:null, refreshSequence:0});
  const [refreshSequence, setRefreshSequence] = useState(0);
  const onRegistryConflict = useCallback(revision => {
    if (!revision || activeRegistry.current.revision !== revision) return;
    const next = activeRegistry.current.refreshSequence + 1;
    activeRegistry.current = {revision:null, refreshSequence:next};
    setPages(FIRST_PAGE);
    setSearchPages(FIRST_PAGE);
    setRefreshSequence(next);
    setTimeGeneration(value => value + 1);
  }, []);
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
  const solarOverview = isRealRegistry(profile);
  const anchor = overview && solarOverview ? 'sun' : centerId;
  const { frame:receivedFrame, error, errorCode } = useVerifiedFrame(time.simDate, neighborhood, anchor, {continuous:!time.isPaused,
    generation:timeGeneration, profile, presentedFrame, narrowOverview:overview && solarOverview});
  const pageConfirmed = page?.refreshSequence === refreshSequence;
  const confirmedPage = pageConfirmed ? page : null;
  const refreshingRegistry = page != null && !pageConfirmed;
  const currentRevision = confirmedPage?.revision;
  const frameRevision = receivedFrame?.registry_revision;
  const candidateRevision = frameRevision && frameRevision !== currentRevision ? frameRevision : null;
  const frame = refreshingRegistry || (solarOverview && frameRevision !== currentRevision) ? null : receivedFrame;
  const displayFrame = solarOverview
    ? (frame === presentedFrame ? presentedFrame : null)
    : (frame?.objects?.length > 4096 ? presentedFrame : frame);
  const bodies = confirmedPage?.rows ?? EMPTY_ROWS;
  // Search also merges catalog rows, which can change while a registry hash is inactive.
  const matchingSearch = !refreshingRegistry && search?.q === query.trim() && search.offset === searchOffset
    && search.page === confirmedPage ? search : null;
  const searchBodies = matchingSearch?.verified ?? EMPTY_ROWS;
  const known = useMemo(() => new Map([...bodies, ...searchBodies].map(row => [row.id,row])), [bodies, searchBodies]);
  const selectedId = selection?.id;
  const residentIds = useMemo(() => {
    if (!solarOverview || frame?.synthetic === true) return EMPTY_ROWS;
    const ids = [anchor, ...Object.keys(frame?.skyPositionsKm ?? frame?.sky_positions_km ?? {})];
    if (frame?.sunPositionKm || frame?.sun_position_km) ids.push('sun');
    for (const row of frame?.objects ?? []) ids.push(row.id);
    return ids;
  }, [anchor, frame, solarOverview]);
  const selectedHint = selectedId && (known.get(selectedId) ?? selection);
  const selectedRegistryId = selectedHint?.verifiedRegistry ? selectedId : null;
  const metadataIds = useMemo(() => selectedRegistryId ? [...residentIds, selectedRegistryId] : residentIds,
    [residentIds, selectedRegistryId]);
  const { state:resident, error:visualsError } = useResidentRegistry(
    solarOverview ? currentRevision : null, metadataIds, selectedRegistryId, onRegistryConflict);
  const anchorUnavailable = solarOverview && errorCode === 'anchor_position_unavailable';
  const anchorMetadata = resident.rows.get(anchor);
  const anchorResolved = resident.requested.has(anchor);
  // An unsupported anchor cannot reveal a new revision in a position response.
  const confirmedMissingAnchor = anchorMetadata?.model_id === null || (anchorResolved && !anchorMetadata);
  const recheckAnchor = solarOverview && !frame && (confirmedMissingAnchor || (anchorUnavailable && !anchorResolved));
  const sceneBodies = useMemo(() => {
    const records = new Map([...known].filter(([,row]) => row.registryRevision === currentRevision));
    for (const [id,row] of resident.rows) records.set(id,row);
    return [...records.values()];
  }, [known, resident.rows, currentRevision]);
  const selectionConfirmed = !selection?.verifiedRegistry || !page
    || pageConfirmed && selection.registryRevision === currentRevision;
  const selected = selectedId && (resident.rows.get(selectedId) ?? known.get(selectedId)
    ?? (selectionConfirmed ? selection : null));
  const supported = row => row?.verifiedRegistry && row.registryRevision === currentRevision && row.model_id !== null;
  const bodyModels = solarOverview ? resident.visuals : null;
  const selectedModel = resident.models.get(selected?.model_id)
    ?? matchingSearch?.models.find(model => model.id === selected?.model_id)
    ?? confirmedPage?.models.find(model => model.id === selected?.model_id);
  const cardId = selected?.card_id ?? (selected && !selected.verifiedRegistry ? selected.id : null);
  const onSceneError = useCallback((message, phase = 'frame') => {
    if (phase === 'initialization') setInitializationError(message);
    else if (phase === 'stellar') setStellarError(message);
    else setSceneError(message);
  }, []);
  const setManualDate = useCallback(value => { setTimeGeneration(v=>v+1); setNowMode(false); time.setSimDate(value); }, [time.setSimDate]);
  const setSimulationRate = value => {
    setTimeGeneration(v=>v+1);
    setNowMode(false);
    time.setTimeMultiplier(value);
  };
  const onNow = () => {
    setTimeGeneration(v=>v+1); setNowMode(true); time.setTimeMultiplier(1); time.setIsPaused(false); time.setSimDate(new Date());
  };

  useEffect(() => {
    const loadingPage = !pageConfirmed || page.offset !== offset;
    const verifyNow = candidateRevision || anchorUnavailable;
    if (!loadingPage && !verifyNow && !recheckAnchor) return undefined;

    const controller = new AbortController();
    const registryAtRequest = activeRegistry.current;
    const currentOffset = loadingPage && pageConfirmed ? offset : 0;
    const params = new URLSearchParams({limit:String(REGISTRY_PAGE_SIZE)});
    if (loadingPage && currentRevision) params.set('revision', currentRevision);
    if (currentOffset > 0) params.set('offset', String(currentOffset));
    let timer;
    const isCurrent = () => !controller.signal.aborted && registryAtRequest === activeRegistry.current;
    const load = async () => {
      if (!isCurrent()) return;
      try {
        const data = await registryPage(params, controller.signal);
        if (!isCurrent()) return;
        const changed = page && data.revision !== page.revision;
        if (!loadingPage && !changed) {
          setRegistryError(null);
          if (candidateRevision) {
            // The late frame belongs to another publication. Retry at the
            // selected time, with a delay while the two endpoints disagree.
            timer = setTimeout(() => {
              if (isCurrent()) setTimeGeneration(value => value + 1);
            }, REGISTRY_RECHECK_MS);
          } else if (recheckAnchor) timer = setTimeout(load, REGISTRY_RECHECK_MS);
          return;
        }
        activeRegistry.current = {...registryAtRequest, revision:data.revision};
        // A hash can return after rollback. Discard frames requested before
        // confirmation and retry even if the simulation clock is paused.
        if (page && (!pageConfirmed || changed)) setTimeGeneration(value => value + 1);
        setProfile(data.profile || null);
        if (data.profile === 'synthetic-s100k' && !page) { setCenterId('synthetic-origin'); setOverview(true); }
        if (currentOffset !== offset) setPages(FIRST_PAGE);
        if (changed) setSearchPages(FIRST_PAGE);
        setPage({...data, offset:currentOffset, refreshSequence, rows:registryRows(data), models:data.models ?? []});
        setRegistryError(null);
      } catch (error) {
        if (!isCurrent() || error.name === 'AbortError') return;
        if (error instanceof RegistryRevisionChanged) onRegistryConflict(error.revision);
        else {
          setRegistryError(error.message);
          if (!loadingPage && (candidateRevision || recheckAnchor)) timer = setTimeout(load, REGISTRY_RECHECK_MS);
        }
      }
    };
    if (loadingPage || verifyNow) load();
    else timer = setTimeout(load, REGISTRY_RECHECK_MS);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [page, pageConfirmed, currentRevision, offset, refreshSequence, candidateRevision, anchorUnavailable,
    recheckAnchor, onRegistryConflict]);

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/health', { signal: controller.signal }).then(r => r.json()).then(data => setTotal(data.objects)).catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const q = query.trim();
    if (!q) { setSearch(null); setSearchError(null); return undefined; }
    setSearchError(null);
    if (refreshingRegistry) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      const params = new URLSearchParams({limit:String(REGISTRY_PAGE_SIZE), q});
      if (currentRevision) params.set('revision', currentRevision);
      if (searchOffset > 0) params.set('offset', String(searchOffset));
      const catalog = searchOffset === 0 ? fetch(`/api/search?q=${encodeURIComponent(q)}`, {signal:controller.signal})
        .then(async response => {
          if (!response.ok) throw new Error(`Поиск: HTTP ${response.status}`);
          return response.json();
        }) : Promise.resolve([]);
      Promise.allSettled([catalog, registryPage(params, controller.signal)])
        .then(([catalogResult, registryResult]) => {
          if (controller.signal.aborted) return;
          if (registryResult.reason instanceof RegistryRevisionChanged) throw registryResult.reason;
          if (registryResult.status === 'rejected' && (catalogResult.status === 'rejected' || searchOffset > 0))
            throw catalogResult.reason ?? registryResult.reason;
          const result = registryResult.value;
          const verified = result ? registryRows(result) : [];
          setSearch({q, offset:searchOffset, page:confirmedPage, nextOffset:result?.next_offset,
            rows:mergePhysicalSearch(q, searchOffset === 0 ? bodies : [], verified, catalogResult.value ?? []),
            verified, models:result?.models ?? []});
        })
        .catch(err => {
          if (controller.signal.aborted || err.name === 'AbortError') return;
          if (err instanceof RegistryRevisionChanged) onRegistryConflict(err.revision);
          else setSearchError(err.message);
        });
    }, 300);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [query, bodies, confirmedPage, currentRevision, refreshingRegistry, searchOffset, onRegistryConflict]);

  useEffect(() => {
    setCard(null); setCardError(null);
    if (!cardId) return undefined;
    const controller = new AbortController();
    store.current.object(cardId, controller.signal)
      .then(result => { if (!controller.signal.aborted) setCard(result); })
      .catch(err => { if (!controller.signal.aborted && err.name !== 'AbortError') setCardError(err.message); });
    return () => controller.abort();
  }, [cardId, selectedId]);

  const focus = id => {
    setNeighborhood(null);
    setCenterId(id);
    setOverview(false);
    setFocusVersion(value => value + 1);
  };
  const select = row => {
    setSelected(row);
    if (!flying && supported(row)) focus(row.id);
  };
  const refocus = () => {
    setFlying(false);
    focus(supported(selected) ? selected.id : centerId);
  };
  const changeFlightSpeed=factor=>{
    sceneRef.current?.flight.changeSpeed(factor);
    if(sceneRef.current)setFlightStatus(sceneRef.current.flight.inspect());
  };
  const pick = id => {
    const knownRow = resident.rows.get(id) ?? known.get(id);
    const located = displayFrame?.objects.find(body => body.id === id && body.position);
    const onSky = id === 'sun'
      ? displayFrame?.sunPositionKm ?? displayFrame?.sun_position_km
      : (displayFrame?.skyPositionsKm ?? displayFrame?.sky_positions_km)?.[id];
    if (knownRow) select(knownRow);
    else if (located || onSky) select({...located, id, name:id, verifiedRegistry:true, registryRevision:currentRevision});
  };
  const skyPosition = !solarOverview ? null : selected?.id === 'sun'
    ? displayFrame?.sunPositionKm ?? displayFrame?.sun_position_km
    : (displayFrame?.skyPositionsKm ?? displayFrame?.sky_positions_km)?.[selected?.id];
  const position = displayFrame?.objects.find(row => row.id === selected?.id && row.position)?.position ?? skyPosition;
  const selectedParent = selected?.parent_id && (resident.rows.get(selected.parent_id) ?? known.get(selected.parent_id));
  const visual = bodyModels?.get(selectedId);
  const surfaceSource = visual?.surface && resident.sources.get(visual.surface.source_id);
  const ringSource = visual?.rings && resident.sources.get(visual.rings.source_id);
  const sourcesLabel = solarOverview ? 'NASA/JPL' : confirmedPage?.models.map(model => model.source).join(' · ');
  const activeBody = resident.rows.get(anchor) ?? known.get(anchor);
  const utcInterval = (resident.models.get(activeBody?.model_id)
    ?? confirmedPage?.models.find(model=>model.id===activeBody?.model_id)
    ?? matchingSearch?.models.find(model=>model.id===activeBody?.model_id))?.utc_interval
    ?? displayFrame?.coordinates?.utc_interval;
  const searchActive = Boolean(query.trim());
  const currentOffset = searchActive ? searchOffset : confirmedPage?.offset ?? 0;
  const nextOffset = searchActive ? matchingSearch?.nextOffset : confirmedPage?.next_offset;
  const setListPages = searchActive ? setSearchPages : setPages;
  const rows = searchActive ? matchingSearch?.rows ?? EMPTY_ROWS : bodies;
  const gaps = Array.isArray(selected?.gaps) ? selected.gaps : EMPTY_ROWS;
  return <div className="app physicalApp">
    <header className="topbar">
      <div className="brand"><div className="logo">✦</div><div><b>ASTROVERSE</b><small>{profile === 'synthetic-s100k' ? 'SYNTHETIC S-100k · НЕ НАБЛЮДЕНИЯ' : 'ПРОВЕРЕННЫЕ ПОЛОЖЕНИЯ'}</small></div></div>
      <TimeControls {...time} setSimDate={setManualDate} setTimeMultiplier={setSimulationRate} onNow={onNow} />
      <a href="?scene=legacy" className="legacyLink">Иллюстративный вид</a>
    </header>
    <aside className="sidebar glass">
      <div className="controlBlock"><b>{bodies.slice(0,5).map(body => body.name).join(' · ')}{bodies.length > 5 && ` · ещё ${bodies.length-5}`}</b><p>{sourcesLabel} · геометрические центры</p>
        <p>В каталоге: {total ?? '…'}. В реестре положений: {confirmedPage?.position_total ?? confirmedPage?.total ?? bodies.length} тел.</p>
        <button className="viewBtn" onClick={() => {setFlying(false);setNeighborhood(null);if(profile==='synthetic-s100k')setCenterId('synthetic-origin');setOverview(value => !value);}}>{overview ? 'Окрестность тела' : 'Обзор системы'}</button>
        {stellarError && solarOverview && <p role="status">{stellarError}</p>}
        {visualsError && <p role="alert">{visualsError}</p>}
      </div>
      <input className="physicalSearch" aria-label="Поиск по всему каталогу" value={query} onChange={e => {setQuery(e.target.value);setSearchPages(FIRST_PAGE);}} placeholder="Поиск по всему каталогу…" />
      {registryError && <p role="alert">{registryError}</p>}
      {searchError && <p role="alert">{searchError}</p>}
      <ObjectList key={`${searchActive}:${currentOffset}`} displayObjects={rows} selected={selected} setSelected={select} loading={false} />
      {(currentOffset > 0 || nextOffset != null) && <div className="controlBlock">
        <button className="viewBtn" disabled={currentOffset === 0}
          onClick={() => setListPages(current => current.at(-1) === currentOffset ? current.slice(0, -1) : current)}>Предыдущая страница</button>
        <button className="viewBtn" disabled={!Number.isSafeInteger(nextOffset) || nextOffset <= currentOffset}
          onClick={() => setListPages(current => current.at(-1) === currentOffset ? [...current,nextOffset] : current)}>Следующая страница</button>
      </div>}
      {query.trim() && <small>До 500 совпадений. Неподтверждённые тела доступны в карточках.</small>}
      <div className="controlBlock"><label>Дата UTC
        <input type="datetime-local" aria-label="Дата UTC" step="1" value={time.simDate.toISOString().slice(0,19)}
          onChange={e => { const date = new Date(e.target.value+'Z'); if (Number.isFinite(date.getTime())) { time.setIsPaused(true); setManualDate(date); } }} />
      </label><p>{utcInterval ? `UTC: ${utcInterval[0].slice(0,10)} ≤ дата < ${utcInterval[1].slice(0,10)}.`
        : 'Поддержанный UTC-интервал опубликован в реестре.'} Вне диапазона центры скрыты.</p></div>
    </aside>
      <div className="controlBlock navigationHelp glass">
        <button className="viewBtn" disabled={!flying && solarOverview && !frame}
          onClick={()=>setFlying(value=>!value)}>{flying?'Завершить полёт':'Свободный полёт'}</button>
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
    <PhysicalScene bodies={sceneBodies} bodyModels={bodyModels} frame={frame} centerId={anchor} overview={overview} solarOverview={solarOverview} focusVersion={focusVersion} onError={onSceneError} sceneRef={sceneRef} onNeighborhood={setNeighborhood} selectedId={selectedId} onPick={pick} flying={flying} onFlightStatus={setFlightStatus} onPresented={setPresentedFrame} />
    <div className="physicalStatus glass" role="status">
      <div>{time.simDate.toISOString()} · {!time.isPaused && nowMode && time.timeMultiplier === 1 ? 'Сейчас' : 'Симуляция'}</div>
      {initializationError || sceneError || error ? <div role="alert">{initializationError || sceneError || error}</div>
        : <div>{displayFrame ? (time.isPaused ? 'Положения вычислены на этот момент' : 'Положения вычислены на момент кадра') : 'Вычисление положений…'}</div>}
      {displayFrame?.localOverview && <div>Показаны опоры планет и ближайшие к Солнцу секторы.</div>}
      {overview && solarOverview && displayFrame?.query?.origin_km && <div>Показаны опоры планет. Секторы загружаются в окрестности камеры.</div>}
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
        {gaps.filter(gap => gap?.tdb_jd?.length === 2 && gap.tdb_jd.every(Number.isFinite) && typeof gap.reason === 'string')
          .map((gap, index) => <p key={index}>Пробел покрытия JD TDB [{gap.tdb_jd.join(', ')}). {gap.reason}</p>)}
        {surfaceSource && <p>Карта: <a href={surfaceSource.url} target="_blank" rel="noreferrer">{surfaceSource.title}</a></p>}
        {ringSource && <p>Размеры колец: <a href={ringSource.url} target="_blank" rel="noreferrer">{ringSource.title}</a></p>}
        {card && <><p>{card.object.description}</p><p>Координаты каталога: {card.coordinates.status}. Эпоха: {card.coordinates.source_epoch ?? 'неизвестна'}.</p></>}
        {cardError && <p role="alert">{cardError}</p>}
        <p>Абсолютная погрешность отдельного вектора не предоставлена. Метаданные модели и временные границы опубликованы в реестре.</p>
      </div>
      <div className="source">Источник положения: {supported(selected) ? (selectedModel?.source || 'Источник в реестре') : 'нет подтверждённой эфемериды'}</div>
    </section>}
  </div>;
}
