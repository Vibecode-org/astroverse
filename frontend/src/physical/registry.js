import { useEffect, useMemo, useRef, useState } from 'react';
import { validPositionId } from './sectorFrame.js';

export const REGISTRY_PAGE_SIZE = 128;
export const isRealRegistry = profile => profile === 'solar-verified' || profile === 'physical-registry';
const RESPONSE_LIMIT = 256 * 1024;
const QUERY_LIMIT = 7000;
const EMPTY = {rows:new Map(), models:new Map(), visuals:new Map(), sources:new Map(), requested:new Set()};

export class RegistryRevisionChanged extends Error {
  constructor(revision) {
    super('Ревизия реестра изменилась');
    this.revision = revision;
  }
}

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
  const {shape, size, orientation, surface, photometry} = model;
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
    && (!photometry || (photometry.geometric_albedo == null || Number.isFinite(photometry.geometric_albedo) && photometry.geometric_albedo >= 0)
      && (photometry.absolute_v_mag == null || Number.isFinite(photometry.absolute_v_mag))
      && (photometry.luminosity_w == null || Number.isFinite(photometry.luminosity_w) && photometry.luminosity_w > 0))
    && validRingModel(model);
}

export function registryRows(page) {
  return page.objects.map(row => ({...row, verifiedRegistry:true, registryRevision:page.revision}));
}

async function readPage(response, signal) {
  if (Number(response.headers?.get('Content-Length')) > RESPONSE_LIMIT) throw new Error('Превышен размер страницы реестра');
  if (!response.body?.getReader) return response.json();
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let data = '', bytes = 0;
  try {
    for (;;) {
      const part = await reader.read();
      if (signal.aborted) throw new DOMException('cancelled', 'AbortError');
      if (part.done) break;
      bytes += part.value.byteLength;
      if (bytes > RESPONSE_LIMIT) throw new Error('Превышен размер страницы реестра');
      data += decoder.decode(part.value, {stream:true});
    }
    return JSON.parse(data + decoder.decode());
  } finally {
    await reader.cancel();
  }
}

export async function registryPage(params, signal) {
  const response = await fetch(`/api/sources/v1/objects?${params}`, {signal});
  if (!response.ok) {
    await response.body?.cancel();
    if (response.status === 409) throw new RegistryRevisionChanged(params.get('revision'));
    const error = new Error(`Реестр: HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  const page = await readPage(response, signal);
  if (signal.aborted) throw new DOMException('cancelled', 'AbortError');
  const ids = params.getAll('id');
  const maxRows = ids.length || REGISTRY_PAGE_SIZE;
  if (page.version !== 'sources/1' || !Array.isArray(page.objects) || page.objects.length > maxRows
      || page.objects.some(row => !validPositionId(row?.id) || typeof row.name !== 'string')
      || new Set(page.objects.map(row => row.id)).size !== page.objects.length
      || (page.models != null && (!Array.isArray(page.models) || page.models.length > maxRows)))
    throw new Error('Некорректный реестр');
  if (params.has('revision') && page.revision !== params.get('revision'))
    throw new RegistryRevisionChanged(params.get('revision'));
  return page;
}

function visualRecords(page) {
  if (!page.visuals) return EMPTY;
  const data = page.visuals;
  const sourceRows = data.sources ?? [];
  const rows = new Map(page.objects.map(row => [row.id, row]));
  if (data.version !== 'visuals/1' || data.registry_revision !== page.revision
      || !Array.isArray(data.objects) || data.objects.length > rows.size
      || !Array.isArray(sourceRows) || sourceRows.length > rows.size * 6)
    throw new Error('Модели поверхности не соответствуют реестру положений');
  const visuals = new Map(data.objects.map(row => [row.id, row]));
  const sources = new Map(sourceRows.map(source => [source.id, source]));
  if (visuals.size !== data.objects.length || !data.objects.every(model => rows.has(model.id)
      && (rows.get(model.id).target ?? null) === (model.target ?? null)
      && validVisualModel(model) && (!model.rings || sources.has(model.rings.source_id))))
    throw new Error('Идентификаторы моделей поверхности не соответствуют реестру положений');
  return {visuals, sources};
}

async function exactPages(ids, revision, signal) {
  const params = new URLSearchParams({limit:String(ids.length), revision});
  ids.forEach(id => params.append('id', id));
  if (params.toString().length <= QUERY_LIMIT || ids.length === 1) {
    try {
      const page = await registryPage(params, signal);
      if (page.objects.some(row => !ids.includes(row.id)))
        throw new Error('Несогласованный ID физического тела');
      if (page.next_offset == null) return [page];
      if (ids.length === 1) throw new Error('Неполная карточка физического тела');
    } catch (error) {
      if (error.status !== 413 || ids.length === 1) throw error;
    }
  }
  const mid = Math.floor(ids.length / 2);
  return [...await exactPages(ids.slice(0, mid), revision, signal),
    ...await exactPages(ids.slice(mid), revision, signal)];
}

function retain(previous, ids, revision) {
  const state = {revision, rows:new Map(), models:new Map(), visuals:new Map(), sources:new Map(), requested:new Set()};
  for (const id of ids) {
    if (previous.requested.has(id)) state.requested.add(id);
    const row = previous.rows.get(id), visual = previous.visuals.get(id);
    if (row) state.rows.set(id, row);
    if (row?.model_id && previous.models.has(row.model_id)) state.models.set(row.model_id, previous.models.get(row.model_id));
    if (visual) {
      state.visuals.set(id, visual);
      for (const key of ['shape','size','orientation','surface','photometry','rings']) {
        const sourceId = visual[key]?.source_id;
        if (previous.sources.has(sourceId)) state.sources.set(sourceId, previous.sources.get(sourceId));
      }
    }
  }
  return state;
}

async function loadExact(ids, selectedId, previous, revision, signal) {
  const knownParent = previous.rows.get(selectedId)?.parent_id;
  const state = retain(previous, knownParent ? [...ids, knownParent] : ids, revision);
  const fetchMissing = async requested => {
    const missing = requested.filter(id => !state.requested.has(id));
    for (let start = 0; start < missing.length; start += REGISTRY_PAGE_SIZE) {
      const batch = missing.slice(start, start + REGISTRY_PAGE_SIZE);
      for (const page of await exactPages(batch, revision, signal)) {
        for (const row of registryRows(page)) state.rows.set(row.id, row);
        for (const model of page.models ?? []) state.models.set(model.id, model);
        try {
          const visuals = visualRecords(page);
          for (const [id, row] of visuals.visuals) state.visuals.set(id, row);
          for (const [id, row] of visuals.sources) state.sources.set(id, row);
        } catch (error) {
          state.visualError = error.message;
        }
      }
      batch.forEach(id => state.requested.add(id));
    }
  };
  await fetchMissing(ids);
  const parentId = state.rows.get(selectedId)?.parent_id;
  if (parentId) await fetchMissing([parentId]);
  return state;
}

export function useResidentRegistry(revision, ids, selectedId, onConflict) {
  const key = useMemo(() => JSON.stringify([...new Set(ids)].sort()), [ids]);
  const previous = useRef(EMPTY);
  const [state, setState] = useState(EMPTY);
  const [error, setError] = useState(null);
  useEffect(() => {
    if (!revision) {
      previous.current = EMPTY;
      setState(EMPTY); setError(null);
      return undefined;
    }
    const controller = new AbortController();
    const prior = previous.current.revision === revision ? previous.current : EMPTY;
    setError(null);
    loadExact(JSON.parse(key), selectedId, prior, revision, controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        previous.current = data;
        setState(data);
        setError(data.visualError ?? null);
      })
      .catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof RegistryRevisionChanged) onConflict(err.revision);
        else setError(err.message);
      });
    return () => controller.abort();
  }, [revision, key, selectedId, onConflict]);
  return {state:state.revision === revision ? state : EMPTY, error};
}
