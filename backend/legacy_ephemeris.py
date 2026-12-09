"""Compatibility Horizons day-start vectors with bounded background refresh.

This render-coordinate endpoint remains separate from requested-time positions/1.
The application supplies the clock, transport and catalog targets.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import math
from threading import Lock
import urllib.parse
import urllib.request

from data.runtime_catalog import DiskCatalog


logger = logging.getLogger(__name__)
HORIZONS_SOCKET_TIMEOUT = 10.0
MAX_HORIZONS_RESPONSE_BYTES = 1024 * 1024


def fetch_jpl_vector(cmd: str, *, at: datetime, urlopen):
    """Запрашивает у NASA JPL вектор (X, Y, Z) в а.е. относительно центра Солнца (@10)"""
    base_url = "https://ssd-api.jpl.nasa.gov/horizons.api"
    now_str = at.strftime("%Y-%m-%d")

    params = {
        "format": "json",
        "COMMAND": f"'{cmd}'",
        "OBJ_DATA": "NO",
        "MAKE_EPHEM": "YES",
        "EPHEM_TYPE": "VECTORS",
        "CENTER": "'@10'",  # Солнце-центрическая система
        "START_TIME": f"'{now_str}'",
        "STOP_TIME": f"'{now_str} 00:01'",
        "STEP_SIZE": "'1d'",
        "CSV_FORMAT": "YES",
        "OUT_UNITS": "AU-D",
        "VEC_TABLE": "2",
        "VEC_CORR": "NONE",
        "REF_PLANE": "ECLIPTIC",
    }
    url = f"{base_url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={'User-Agent': 'Astroverse/1.0'})

    with urlopen(req, timeout=HORIZONS_SOCKET_TIMEOUT) as resp:
        body = resp.read(MAX_HORIZONS_RESPONSE_BYTES + 1)
        if len(body) > MAX_HORIZONS_RESPONSE_BYTES:
            return None
        res = json.loads(body.decode('utf-8'))
        text = res.get("result", "")
        if not isinstance(text, str):
            return None
        _, start, remainder = text.partition("$$SOE")
        block, end, _ = remainder.partition("$$EOE")
        if not start or not end:
            return None
        line = next((line for line in block.splitlines() if line.strip()), None)
        if line is None:
            return None
        try:
            fields = next(csv.reader([line]))
            if len(fields) < 5:
                return None
            x, y, z = (float(value.strip()) for value in fields[2:5])
        except (ValueError, csv.Error):
            return None
        if all(math.isfinite(value) for value in (x, y, z)):
            # Three.js uses Y as the vertical axis; JPL uses Z.
            return {"x": x, "y": z, "z": y}
    return None


def solar_ephemeris_targets(catalog):
    """Read only solar candidates without decoding every catalog object."""
    if isinstance(catalog, DiskCatalog):
        with catalog.snapshot() as index:
            for item in index.select(scale="solar"):
                if item.get("jpl_command"):
                    yield item["id"], item["jpl_command"]
    else:
        for item in catalog:
            if item["scale"] == "solar" and item.get("jpl_command"):
                yield item["id"], item["jpl_command"]


@dataclass(frozen=True)
class _Snapshot:
    timestamp: datetime
    positions: dict[str, dict[str, float]]
    partial: bool


async def _wait_for_disconnect(receive):
    while (await receive())["type"] != "http.disconnect":
        pass


class LegacyEphemeris:
    def __init__(self, *, utcnow, fetch, targets, timeout=2.0, failure_ttl=300.0):
        self._utcnow = utcnow
        self._fetch = fetch
        self._targets = targets
        self._timeout = timeout
        self._failure_ttl = failure_ttl
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="legacy-horizons")
        self._lock = Lock()
        self._refreshing = None
        self._snapshot = None
        self._failed_at = None

    def close(self):
        self._executor.shutdown(wait=True)

    def _payload(self, *, status=None, cached=False):
        snapshot = self._snapshot
        labels = []
        if status:
            labels.append(status)
        if snapshot and snapshot.partial:
            labels.append("partial")
        if snapshot and cached:
            labels.append("cached")
        source = (
            f"NASA JPL Horizons ({', '.join(labels)})"
            if labels else "NASA JPL Horizons Live Ephemeris"
        )
        return {
            "timestamp": snapshot.timestamp.isoformat() if snapshot else None,
            "positions": snapshot.positions if snapshot else {},
            "source": source,
        }

    def _refresh(self, started):
        positions = {}
        try:
            # Release the SQLite read snapshot before contacting Horizons.
            targets = list(self._targets())
        except Exception:
            logger.exception("Could not read legacy Horizons targets")
            targets = []

        for body_id, command in targets:
            try:
                vector = self._fetch(command, at=started)
                if vector is not None:
                    positions[body_id] = vector
            except Exception as error:
                logger.warning("JPL Horizons error for %s: %s", body_id, error)

        with self._lock:
            if positions:
                self._snapshot = _Snapshot(started, positions, len(positions) != len(targets))
                self._failed_at = None
                return self._payload()
            self._failed_at = self._utcnow()
            return self._payload(status="unavailable", cached=True)

    def _cached(self, now):
        if self._snapshot and (now - self._snapshot.timestamp).total_seconds() < 3600:
            return self._payload(cached=True)
        if self._failed_at and (now - self._failed_at).total_seconds() < self._failure_ttl:
            return self._payload(status="unavailable", cached=True)
        return None

    async def read(self, receive):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        with self._lock:
            now = self._utcnow()
            cached = self._cached(now)
            if cached is not None:
                return cached
            if self._refreshing is None or self._refreshing.done():
                self._refreshing = self._executor.submit(self._refresh, now)
            refresh = self._refreshing

        # Caller deadlines and disconnects neither cancel nor register retained
        # callbacks on the worker future. Admission uses its actual completion.
        disconnected = asyncio.create_task(_wait_for_disconnect(receive))
        try:
            while not refresh.done():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    with self._lock:
                        return self._cached(self._utcnow()) or self._payload(status="refreshing", cached=True)
                done, _ = await asyncio.wait((disconnected,), timeout=min(0.025, remaining))
                if disconnected in done:
                    disconnected.result()
                    return None
            return refresh.result()
        finally:
            disconnected.cancel()
            await asyncio.gather(disconnected, return_exceptions=True)

