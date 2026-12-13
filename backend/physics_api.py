"""Register the same physical scene routes in standalone and combined deployments."""

from backend.http_api import etag_matches
from backend.position_api import install_position_api
from backend.stellar_api import install_stellar_api
from backend.visual_api import install_visual_api


def install_physics_api(app):
    install_position_api(app, etag_matches)
    install_stellar_api(app, etag_matches)
    install_visual_api(app, etag_matches)
