"""Common HTTP policy, with no catalog or physics imports."""

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware


def create_app(title, *, lifespan=None):
    app = FastAPI(title=title, version="0.4.0", lifespan=lifespan)
    origins = [origin.strip() for origin in os.getenv("ASTROVERSE_CORS_ORIGINS", "").split(",")
               if origin.strip()]
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True,
                           allow_methods=["GET"], allow_headers=["*"])
    return app


def etag_matches(header, etag):
    """Match wildcard, weak and list validators on GET."""
    if not header:
        return False
    return header.strip() == "*" or any(
        part.strip().removeprefix("W/") == etag for part in header.split(",")
    )
