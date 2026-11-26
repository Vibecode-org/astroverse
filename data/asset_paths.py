"""Resolve bundled development data or the verified runtime release root."""

import os
from pathlib import Path


ASSET_ROOT = Path(os.environ.get('ASTROVERSE_RELEASE_ROOT') or Path(__file__).resolve().parents[1]).resolve()
