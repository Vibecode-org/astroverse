"""Single-process development and offline acceptance entry point."""

import sys
from pathlib import Path

# Keep `uvicorn app:app` from backend/ available to existing deployments.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.catalog import create_catalog_app
from backend.physics_api import install_physics_api

app = create_catalog_app()
install_physics_api(app)
