// The legacy solar catalog stores these moons under English slugs. The
// position registry identifies the same centers by NAIF target and parent.
const MOON_ALIASES = [
  ['phobos', 'Фобос', 'moon-mars-i', 401, 'mars'],
  ['deimos', 'Деймос', 'moon-mars-ii', 402, 'mars'],
  ['io', 'Ио', 'moon-jupiter-i', 501, 'jupiter'],
  ['europa', 'Европа', 'moon-jupiter-ii', 502, 'jupiter'],
  ['ganymede', 'Ганимед', 'moon-jupiter-iii', 503, 'jupiter'],
  ['callisto', 'Каллисто', 'moon-jupiter-iv', 504, 'jupiter'],
  ['amalthea', 'Амальтея', 'moon-jupiter-v', 505, 'jupiter'],
  ['mimas', 'Мимас', 'moon-saturn-i', 601, 'saturn'],
  ['enceladus', 'Энцелад', 'moon-saturn-ii', 602, 'saturn'],
  ['tethys', 'Тефия', 'moon-saturn-iii', 603, 'saturn'],
  ['dione', 'Диона', 'moon-saturn-iv', 604, 'saturn'],
  ['rhea', 'Рея', 'moon-saturn-v', 605, 'saturn'],
  ['titan', 'Титан', 'moon-saturn-vi', 606, 'saturn'],
  ['iapetus', 'Япет', 'moon-saturn-viii', 608, 'saturn'],
  ['miranda', 'Миранда', 'moon-uranus-v', 705, 'uranus'],
  ['ariel', 'Ариэль', 'moon-uranus-i', 701, 'uranus'],
  ['titania', 'Титания', 'moon-uranus-iii', 703, 'uranus'],
  ['triton', 'Тритон', 'moon-neptune-i', 801, 'neptune'],
].map(([catalogId, name, id, target, parentId]) => ({catalogId, name, id, target, parentId}));

const BY_CATALOG_ID = new Map(MOON_ALIASES.map(alias => [alias.catalogId, alias]));
const BY_PHYSICAL_ID = new Map(MOON_ALIASES.map(alias => [alias.id, alias]));
const fold = label => typeof label === 'string' ? label.normalize('NFC').toLowerCase() : '';

function hasMoonIdentity(body, alias) {
  return body?.kind === 'moon' && body.identity_type === 'body_center'
    && body.target === alias.target && body.parent_id === alias.parentId;
}

function matchRank(query, ...values) {
  const labels = values.map(fold);
  if (labels.includes(query)) return 0;
  return labels.some(value => value.includes(query)) ? 1 : 2;
}

function registryRank(query, body) {
  const alias = BY_PHYSICAL_ID.get(body.id);
  const verifiedAlias = alias && hasMoonIdentity(body, alias) ? alias : null;
  return matchRank(query, body.id, body.name, body.latin, verifiedAlias?.catalogId, verifiedAlias?.name,
    ...(Array.isArray(body.aliases) ? body.aliases : []));
}

function isCuratedCeres(row) {
  return row.id === 'ceres' && row.scale === 'solar' && row.kind === 'dwarf_planet';
}

export function mergePhysicalSearch(query, bodies, registryRows, catalogRows) {
  const folded = fold(query.trim());
  if (!folded) return bodies.slice(0, 500);

  const known = new Map([...bodies, ...registryRows].map(row => [row.id, row]));
  const catalogIdentities = new Map();
  for (const row of known.values()) {
    for (const id of Array.isArray(row.catalog_ids) ? row.catalog_ids : []) catalogIdentities.set(id, row);
    if (row.card_id) catalogIdentities.set(row.card_id, row);
  }
  const matches = new Map();
  function add(row, rank) {
    const prior = matches.get(row.id);
    if (!prior) matches.set(row.id, {row, rank});
    else prior.rank = Math.min(rank, prior.rank);
  }

  for (const row of registryRows) add(row, registryRank(folded, row));
  for (const row of bodies) {
    const rank = registryRank(folded, row);
    if (rank < 2) add(row, rank);
  }

  const curatedCeres = catalogRows.find(isCuratedCeres);
  for (const row of catalogRows) {
    const legacyRank = matchRank(folded, row.id, row.name, row.latin);
    const linked = row.scale === 'solar' && catalogIdentities.get(row.id);
    if (linked) {
      add(linked, Math.min(legacyRank, registryRank(folded, linked)));
      continue;
    }
    const sameId = known.get(row.id);
    if (row.scale === 'solar' && sameId?.kind === row.kind) {
      add(sameId, Math.min(legacyRank, registryRank(folded, sameId)));
      continue;
    }
    const alias = row.scale === 'solar' && row.kind === 'moon' ? BY_CATALOG_ID.get(row.id) : null;
    const physical = alias && known.get(alias.id);
    if (alias && hasMoonIdentity(physical, alias)) {
      add(physical, Math.min(legacyRank, registryRank(folded, physical)));
      continue;
    }
    if (row.id === '1_ceres' && row.scale === 'solar' && row.kind === 'asteroid') {
      // The numbered catalog entry is (1) Ceres. Its detail route still needs
      // the original ID when the curated entry wasn't returned by this query.
      const physicalCeres = known.get('ceres');
      const verifiedCeres = physicalCeres?.target === 20000001 && physicalCeres.identity_type === 'body_center'
        ? physicalCeres : null;
      add(verifiedCeres ?? curatedCeres ?? {...row, id:'ceres', card_id:row.id},
        Math.min(legacyRank, matchRank(folded, 'ceres')));
      continue;
    }
    add(row, legacyRank);
  }

  const ranked = [[], [], []];
  for (const {row, rank} of matches.values()) ranked[rank].push(row);
  return ranked.flat().slice(0, 500);
}
