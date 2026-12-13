"""Conditional delivery of bounded physical publications."""

import hashlib
import json

from fastapi import HTTPException, Response


def encode_json(value):
    return json.dumps(value, separators=(',', ':'), allow_nan=False).encode()


def json_publication(value, max_bytes=None, overflow=None):
    payload = encode_json(value)
    if max_bytes is not None and len(payload) > max_bytes:
        raise HTTPException(413, overflow)
    return payload, f'"{hashlib.sha256(payload).hexdigest()}"'


def publication_response(request, etag_matches, payload, etag, *, media_type='application/json', headers=None):
    headers = {'ETag': etag, 'Cache-Control': 'public, max-age=0, must-revalidate', **(headers or {})}
    if etag_matches(request.headers.get('if-none-match'), etag):
        return Response(status_code=304, headers=headers)
    return Response(payload, media_type=media_type, headers=headers)
