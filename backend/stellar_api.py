"""Deliver one bounded, independently revisioned stellar background catalog."""

from functools import cache
import sqlite3
import struct

from fastapi import HTTPException, Request, Response

from data.stellar_catalog import PATH, SOURCE_ID, payload


def install_stellar_api(app, etag_matches, path=PATH):
    @cache
    def publication():
        encoded, revision = payload(path)
        return encoded, f'"{revision}"'

    @app.get('/api/stellar-sky')
    def stellar_sky(request: Request):
        try:
            encoded, etag = publication()
        except (OSError, ValueError, TypeError, OverflowError, sqlite3.Error, struct.error) as exc:
            raise HTTPException(503, 'Stellar catalog unavailable', headers={'Cache-Control': 'no-store'}) from exc
        headers = {'ETag': etag, 'Cache-Control': 'public, max-age=0, must-revalidate',
                   'X-Astroverse-Stellar-Source': SOURCE_ID}
        if etag_matches(request.headers.get('if-none-match'), etag):
            return Response(status_code=304, headers=headers)
        return Response(encoded, media_type='application/octet-stream', headers=headers)
