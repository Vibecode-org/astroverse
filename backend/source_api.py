"""Paginated source metadata for one requested-time index snapshot."""

from fastapi import HTTPException, Query, Request

from backend.physics_responses import json_publication, publication_response
from data.temporal_index import DISK_PROFILE, MAX_BYTES


def _synthetic_page(snapshot, offset, limit, q, ids):
    if ids is None:
        rows = snapshot.db.execute(
            'SELECT id,n FROM bodies WHERE n>=? AND instr(id,?)>0 ORDER BY n LIMIT ?',
            (offset, q, limit + 1),
        ).fetchall()
    else:
        rows = [row for oid in dict.fromkeys(ids) if (row := snapshot.object(oid)) is not None]
    return {
        'version': 'sources/1', 'revision': snapshot.metadata['registry_revision'], 'synthetic': True,
        'objects': [
            {'id': row['id'], 'name': row['id'], 'kind': 'star', 'color': '#66bbff', 'model_id': 'synthetic-affine'}
            for row in rows[:limit]
        ],
        'models': [{'id': 'synthetic-affine', 'source': 'SYNTHETIC affine lattice; no measured astronomy'}],
        'total': snapshot.metadata['count'], 'next_offset': rows[limit - 1]['n'] + 1 if len(rows) > limit else None,
    }


def _registry_objects(registry, ids, metadata):
    objects = [row for oid in dict.fromkeys(ids) if (row := registry.object(oid)) is not None]
    result = {
        'version': 'sources/1', 'revision': metadata['registry_revision'], 'objects': objects,
        'models': [registry.model(mid) for mid in dict.fromkeys(row['model_id'] for row in objects)],
        'total': len(registry.targets), 'next_offset': None,
    }
    if metadata['profile'] == 'real-solar':
        from data.solar_visuals import read

        selected = {row['id']: row['target'] for row in objects}
        release = read(registry=registry)
        visual = [row for row in release['objects'] if selected.get(row['id']) == row['target']]
        sources = {part['source_id'] for row in visual for part in row.values()
                   if isinstance(part, dict) and 'source_id' in part}
        result['profile'] = 'solar-verified'
        result['visuals'] = dict(release, objects=visual,
                                 sources=[item for item in release['sources'] if item['id'] in sources])
    return result


def _source_page(snapshot, registry, offset, limit, q, revision, ids):
    profile = snapshot.metadata['profile']
    if profile not in (DISK_PROFILE, 'real-solar', 'synthetic-affine') and offset > 1_000_000:
        raise HTTPException(422, 'Registry offset exceeds legacy limit')
    if revision is not None and revision != snapshot.metadata['registry_revision']:
        raise HTTPException(409, 'Registry changed; restart paging', headers={'Cache-Control': 'no-store'})
    if profile == 'synthetic-affine':
        return _synthetic_page(snapshot, offset, limit, q, ids)
    if profile == DISK_PROFILE:
        from data.physical_registry import source_page

        result = source_page(snapshot.db, snapshot.metadata, offset, limit, q, ids=ids)
        if ids is not None:
            result['visuals'] = snapshot.registry_view().visual_page([row['id'] for row in result['objects']])
        return result
    if ids is not None:
        return _registry_objects(registry, ids, snapshot.metadata)
    if profile == 'real-solar':
        from data.real_temporal import source_page

        return source_page(snapshot.db, snapshot.metadata, offset, limit, q)
    return registry.page(offset, limit, q)


def install_source_api(app, etag_matches, open_snapshot, registry):
    @app.get('/api/sources/v1/objects')
    def sources(request: Request, offset: int = Query(0, ge=0, le=2**63-1),
                limit: int = Query(128, ge=1, le=128), q: str = Query('', max_length=128),
                revision: str | None = Query(None, max_length=64),
                id: list[str] | None = Query(None, max_length=128)):
        if id is not None and (q or offset or any(not 1 <= len(value) <= 128 for value in id)):
            raise HTTPException(422, 'Expected up to 128 exact IDs without q or offset')
        with open_snapshot() as snapshot:
            result = _source_page(snapshot, registry, offset, limit, q, revision, id)
        payload, etag = json_publication(result, MAX_BYTES, 'Registry page exceeds byte limit')
        return publication_response(request, etag_matches, payload, etag)
