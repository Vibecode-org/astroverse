"""Probe the local ASGI server independently of the host proxy settings."""

import sys
from urllib.request import ProxyHandler, build_opener


if __name__ == "__main__":
    with build_opener(ProxyHandler({})).open("http://127.0.0.1:8000" + sys.argv[1], timeout=4):
        pass
