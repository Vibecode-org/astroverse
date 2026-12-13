"""Standalone requested-time physics service, independent of the catalog API."""

from backend.http_api import create_app
from backend.physics_api import install_physics_api


app = create_app("Astroverse Physics API")
install_physics_api(app)
