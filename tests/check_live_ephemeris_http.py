"""Check the legacy Horizons endpoint over real HTTP with a gated fake upstream.

Run from the repository root with `python -m tests.check_live_ephemeris_http --report /tmp/live-http.json`.
Both servers listen on ephemeral loopback ports. Catalog writes stay in a temp dir.
"""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
from threading import Event, Lock, Thread
import urllib.parse
import urllib.request
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import uvicorn

from data.physical_publication import BOOTSTRAP_ROOT
from data.streaming_catalog import build_streaming_index


LIVE = "/api/live-ephemeris"
CLIENTS = 48
UTC_START = datetime(2026, 12, 9, 23, 58, tzinfo=timezone.utc)
VECTOR = {"x": 1.0, "y": 3.0, "z": 2.0}


class Horizons(ThreadingHTTPServer):
    request_queue_size = 128

    def __init__(self):
        super().__init__(("127.0.0.1", 0), HorizonsHandler)
        self.lock = Lock()
        self.release = Event()
        self.calls = []
        self.active = self.peak = 0
        self.fail = set()

    def record(self):
        with self.lock:
            return self.calls.copy(), self.peak, self.active

    def reset(self, *, failed=()):
        with self.lock:
            assert self.active == 0
            self.release.clear()
            self.calls.clear()
            self.peak = 0
            self.fail = set(failed)


class HorizonsHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        command = params["COMMAND"][0].strip("'")
        day = params["START_TIME"][0].strip("'")
        upstream = self.server
        with upstream.lock:
            upstream.calls.append((command, day))
            upstream.active += 1
            upstream.peak = max(upstream.peak, upstream.active)
        try:
            if not upstream.release.wait(timeout=8) or command in upstream.fail:
                self.send_error(503)
                return
            body = json.dumps({"result": "$$SOE\n 1, date, 1, 2, 3, 0, 0, 0,\n$$EOE\n"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            with upstream.lock:
                upstream.active -= 1


class ObserveHTTP:
    """Track requests accepted by Uvicorn, independent of handler scheduling."""

    def __init__(self, app):
        self.app = app
        self.accepted = 0
        self.disconnect_status = None
        self.disconnected_done = Event()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == LIVE:
            self.accepted += 1
            if scope["query_string"] == b"disconnect=1":
                async def observe_response(message):
                    if message['type'] == 'http.response.start':
                        self.disconnect_status = message['status']
                    await send(message)

                try:
                    return await self.app(scope, receive, observe_response)
                finally:
                    self.disconnected_done.set()
        return await self.app(scope, receive, send)


async def until(predicate, seconds, reason):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not predicate():
        assert loop.time() < deadline, reason
        await asyncio.sleep(.01)


async def get(client, route):
    started = asyncio.get_running_loop().time()
    response = await client.get(route)
    elapsed = asyncio.get_running_loop().time() - started
    assert response.status_code == 200, (route, response.status_code, response.text)
    return response.json(), elapsed


async def probe_protected_api(client, jd_tdb):
    routes = (
        "/api/health",
        "/api/objects?scale=solar",
        "/api/search?q=earth",
        f"/api/positions/v1/objects/earth?jd_tdb={jd_tdb}",
    )
    probes = await asyncio.wait_for(asyncio.gather(*(get(client, route) for route in routes)), timeout=1.5)
    health, catalog, search, physical = (payload for payload, _ in probes)
    assert health == {"status": "ok", "objects": 2}
    assert {item["id"] for item in catalog} == {"earth", "sun"}
    assert [item["id"] for item in search] == ["earth"]
    assert physical["objects"][0]["position"] is not None
    return dict(zip(routes, (elapsed for _, elapsed in probes)))


async def check(base_port, server, observer, upstream, clock, report):
    base = f"http://127.0.0.1:{base_port}"
    await until(lambda: server.started, 20, "API did not start")
    async with httpx.AsyncClient(base_url=base, timeout=7, trust_env=False) as client:
        # Let the first (soon disconnected) caller start the network slot.
        _, writer = await asyncio.open_connection("127.0.0.1", base_port)
        writer.write(b"GET /api/live-ephemeris?disconnect=1 HTTP/1.1\r\nHost: localhost\r\n\r\n")
        await writer.drain()
        await until(lambda: upstream.record()[2] > 0, 2, "fake Horizons was never reached")

        cold = asyncio.gather(*(get(client, LIVE) for _ in range(CLIENTS)))
        try:
            await until(lambda: observer.accepted == CLIENTS + 1, 1.5, "burst did not reach Uvicorn")
            writer.close()
            await writer.wait_closed()
            report["protected_durations_seconds"] = await probe_protected_api(client, 2451545)
            await until(observer.disconnected_done.is_set, 1, "disconnected request still waiting")
            assert observer.disconnect_status == 499, observer.disconnect_status
            report['disconnect_asgi_status'] = observer.disconnect_status
            assert upstream.record() == ([("Earth", "2026-12-09")], 1, 1), upstream.record()
            report["disconnected_handler_finished_while_horizons_busy"] = True

            cold_responses = await cold
            assert all(
                payload["positions"] == {} and payload["timestamp"] is None
                and "refreshing" in payload["source"] and elapsed < 3
                for payload, elapsed in cold_responses
            ), cold_responses
            still_waiting, _ = await get(client, LIVE)
            assert still_waiting == cold_responses[0][0]
            assert upstream.record() == ([("Earth", "2026-12-09")], 1, 1), upstream.record()
            report["cold_waiters"] = len(cold_responses)
            report["max_cold_wait_seconds"] = max(t for _, t in cold_responses)
            # The second source request must use the first one's date across UTC midnight.
            clock[0] += timedelta(minutes=3)
        finally:
            writer.close()
            await writer.wait_closed()
            upstream.release.set()
            await asyncio.gather(cold, return_exceptions=True)

        fresh, _ = await get(client, LIVE)
        assert fresh["positions"] == {"earth": VECTOR, "sun": VECTOR}
        assert fresh["timestamp"] == UTC_START.isoformat()
        assert upstream.record() == ([("Earth", "2026-12-09"), ("Sun", "2026-12-09")], 1, 0)
        report["cold_upstream"] = upstream.record()[0]

        upstream.reset(failed={"Earth", "Sun"})
        clock[0] += timedelta(hours=2)
        expired = asyncio.gather(*(get(client, LIVE) for _ in range(8)))
        try:
            await until(lambda: upstream.record()[2] > 0, 2, "expired refresh did not start")
            report["protected_during_failed_refresh_seconds"] = await probe_protected_api(client, 2451545.25)
            expired_responses = await expired
            assert upstream.record() == ([("Earth", "2026-12-10")], 1, 1)
            for payload, elapsed in expired_responses:
                assert payload["positions"] == fresh["positions"] and payload["timestamp"] == fresh["timestamp"]
                assert "refreshing" in payload["source"] and "cached" in payload["source"] and elapsed < 3
        finally:
            upstream.release.set()
            await asyncio.gather(expired, return_exceptions=True)
        unavailable, _ = await get(client, LIVE)
        assert unavailable["positions"] == fresh["positions"] and unavailable["timestamp"] == fresh["timestamp"]
        assert "unavailable" in unavailable["source"] and "cached" in unavailable["source"]
        report["expired_waiters"] = len(expired_responses)
        report["max_expired_wait_seconds"] = max(t for _, t in expired_responses)
        report["failed_upstream"] = upstream.record()[0]

        clock[0] += timedelta(seconds=299)
        suppressed, _ = await get(client, LIVE)
        assert suppressed == unavailable
        assert upstream.record() == ([("Earth", "2026-12-10"), ("Sun", "2026-12-10")], 1, 0)

        upstream.reset(failed={"Sun"})
        upstream.release.set()
        clock[0] += timedelta(seconds=1)
        partial, _ = await get(client, LIVE)
        assert partial["positions"] == {"earth": VECTOR}
        assert partial["timestamp"] == clock[0].isoformat() and "partial" in partial["source"]
        cached, _ = await get(client, LIVE)
        assert cached["positions"] == partial["positions"] and cached["timestamp"] == partial["timestamp"]
        assert "partial" in cached["source"] and "cached" in cached["source"]
        assert upstream.record() == ([("Earth", "2026-12-10"), ("Sun", "2026-12-10")], 1, 0)
        report["partial_upstream"] = upstream.record()[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = {}
    with TemporaryDirectory(prefix="astroverse-live-http-") as directory, Horizons() as upstream:
        database = Path(directory) / "catalog.sqlite"
        build_streaming_index(database, None, objects=iter([
            dict(id="earth", name="Earth", kind="planet", scale="solar", parent="sun", jpl_command="Earth"),
            dict(id="sun", name="Sun", kind="star", scale="solar", jpl_command="Sun"),
        ]))
        with patch.dict("os.environ", {
            "ASTROVERSE_CATALOG_MODE": "published",
            "ASTROVERSE_SECTOR_PATH": str(database),
            "ASTROVERSE_PHYSICAL_PATH": str(BOOTSTRAP_ROOT),
            "ASTROVERSE_RATE_EPHEMERIS": "0",
        }):
            from backend import catalog as api
            from backend.app import app

            clock = [UTC_START]
            transport = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def fake_urlopen(request, *, timeout):
                source = urllib.parse.urlsplit(request.full_url)
                assert source.hostname == "ssd-api.jpl.nasa.gov", source
                replacement = urllib.request.Request(
                    f"http://127.0.0.1:{upstream.server_port}/?{source.query}",
                    headers=dict(request.header_items()),
                )
                return transport.open(replacement, timeout=timeout)

            observer = ObserveHTTP(app)
            with socket.socket() as endpoint, patch.object(api, "utcnow", side_effect=lambda: clock[0]), \
                    patch("urllib.request.urlopen", side_effect=fake_urlopen):
                endpoint.bind(("127.0.0.1", 0))
                port = endpoint.getsockname()[1]
                server = uvicorn.Server(uvicorn.Config(observer, log_level="warning", lifespan="on"))
                api_thread = Thread(target=server.run, kwargs={"sockets": [endpoint]}, daemon=True)
                upstream_thread = Thread(target=upstream.serve_forever, daemon=True)
                upstream_thread.start()
                api_thread.start()
                try:
                    asyncio.run(check(port, server, observer, upstream, clock, report))
                    report["status"] = "passed"
                except Exception as error:
                    report["status"] = "failed"
                    report["error"] = repr(error)
                    raise
                finally:
                    upstream.release.set()
                    server.should_exit = True
                    api_thread.join(12)
                    upstream.shutdown()
                    args.report.write_text(json.dumps(report, indent=2) + "\n")
                assert not api_thread.is_alive(), "API did not stop"
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
