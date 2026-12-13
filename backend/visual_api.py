"""Bounded offline delivery of physical-scene visual metadata."""

from functools import cache
import json
import sqlite3

from fastapi import HTTPException, Request

from backend.physics_responses import publication_response
from data.solar_visuals import PATH, payload


def install_visual_api(app, etag_matches, path=PATH):
    @cache
    def publication():
        encoded = payload(path)
        return encoded, '"' + json.loads(encoded)['revision'] + '"'

    @app.get('/api/visuals/v1/solar-system')
    def solar_visuals(request: Request):
        try:
            encoded, etag = publication()
        except (OSError, ValueError, KeyError, TypeError, OverflowError, sqlite3.Error) as exc:
            raise HTTPException(503, 'Solar visual publication unavailable',
                                headers={'Cache-Control': 'no-store'}) from exc
        return publication_response(request, etag_matches, encoded, etag)
