"""Refresh isolation and cache semantics with a controlled Horizons transport."""

import asyncio
from datetime import datetime, timedelta, timezone
from io import BytesIO
from threading import Event
import unittest
from unittest.mock import Mock

from backend.legacy_ephemeris import (
    HORIZONS_SOCKET_TIMEOUT,
    MAX_HORIZONS_RESPONSE_BYTES,
    LegacyEphemeris,
    fetch_jpl_vector,
)


START = datetime(2026, 12, 9, 23, 58, tzinfo=timezone.utc)
EARTH = {"x": 1.0, "y": 2.0, "z": 3.0}
SUN = {"x": 0.0, "y": 0.0, "z": 0.0}
TARGETS = [("earth", "399"), ("sun", "10")]


async def connected():
    await asyncio.Future()


class LegacyEphemerisTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = START
        self.started = Event()
        self.release = Event()

    def worker(self, fetch, **kwargs):
        work = LegacyEphemeris(utcnow=lambda: self.now, fetch=fetch, targets=lambda: TARGETS, **kwargs)
        self.addCleanup(work.close)
        self.addCleanup(self.release.set)
        return work

    async def await_upstream(self):
        self.assertTrue(await asyncio.to_thread(self.started.wait, 1))

    async def test_cold_and_expired_callers_share_the_same_refresh(self):
        calls = []

        def fetch(command, *, at):
            calls.append((command, at))
            if command == "399":
                self.started.set()
                if not self.release.wait(3):
                    raise TimeoutError("test did not release Horizons")
            return EARTH if command == "399" else SUN

        work = self.worker(fetch)
        for offset in (0, 3600):
            with self.subTest(offset=offset):
                self.now = START + timedelta(seconds=offset)
                self.started.clear()
                self.release.clear()
                before = len(calls)
                requests = asyncio.gather(*(work.read(connected) for _ in range(8)))
                await self.await_upstream()
                self.assertEqual(calls[before:], [("399", self.now)])
                self.release.set()
                responses = await requests
                self.assertEqual(calls[before:], [("399", self.now), ("10", self.now)])
                self.assertTrue(all(item == responses[0] for item in responses))
                self.assertEqual(responses[0], {
                    "timestamp": self.now.isoformat(),
                    "positions": {"earth": EARTH, "sun": SUN},
                    "source": "NASA JPL Horizons Live Ephemeris",
                })
                self.assertIn("cached", (await work.read(connected))["source"])

    async def test_partial_results_do_not_mix_a_new_epoch_with_old_vectors(self):
        def fetch(command, *, at):
            if command == "399":
                return EARTH
            if at == START:
                return SUN
            return None

        work = self.worker(fetch)
        full = await work.read(connected)
        self.assertEqual(full["positions"], {"earth": EARTH, "sun": SUN})

        self.now += timedelta(hours=2)
        partial = await work.read(connected)
        self.assertEqual(partial["positions"], {"earth": EARTH})
        self.assertEqual(partial["timestamp"], self.now.isoformat())
        self.assertIn("partial", partial["source"])
        self.assertNotIn("cached", partial["source"])

        cached = await work.read(connected)
        self.assertEqual(cached["positions"], partial["positions"])
        self.assertEqual(cached["timestamp"], partial["timestamp"])
        self.assertIn("partial", cached["source"])
        self.assertIn("cached", cached["source"])

    async def test_total_failure_preserves_prior_epoch_and_retries_from_completion(self):
        calls = []
        failing = False

        def fetch(command, *, at):
            calls.append((command, at))
            if failing:
                if command == "399":
                    self.started.set()
                    if not self.release.wait(3):
                        raise TimeoutError("test did not release Horizons")
                raise OSError("fake transport failure")
            return EARTH if command == "399" else SUN

        work = self.worker(fetch)
        fresh = await work.read(connected)
        self.now += timedelta(hours=2)
        failing = True
        with self.assertLogs("backend.legacy_ephemeris", level="WARNING"):
            refresh = asyncio.create_task(work.read(connected))
            await self.await_upstream()
            # A long refresh must not use up the negative-cache TTL in advance.
            self.now += timedelta(seconds=400)
            self.release.set()
            unavailable = await refresh
        self.assertEqual(unavailable["positions"], fresh["positions"])
        self.assertEqual(unavailable["timestamp"], fresh["timestamp"])
        self.assertIn("unavailable", unavailable["source"])
        self.assertIn("cached", unavailable["source"])
        self.assertEqual(len(calls), 4)

        self.now += timedelta(seconds=299)
        self.assertEqual(await work.read(connected), unavailable)
        self.assertEqual(len(calls), 4)

        self.now += timedelta(seconds=1)
        failing = False
        retry = await work.read(connected)
        self.assertEqual(retry["timestamp"], self.now.isoformat())
        self.assertEqual(retry["source"], fresh["source"])
        self.assertEqual(len(calls), 6)

    async def test_total_failure_without_data_has_no_vector_timestamp(self):
        work = self.worker(lambda command, *, at: None)
        unavailable = await work.read(connected)
        self.assertEqual(unavailable["positions"], {})
        self.assertIsNone(unavailable["timestamp"])
        self.assertIn("unavailable", unavailable["source"])
        self.assertNotIn("cached", unavailable["source"])
        self.assertEqual(await work.read(connected), unavailable)

    async def test_catalog_failure_is_negatively_cached_without_contacting_horizons(self):
        def targets():
            raise OSError("fake catalog failure")

        fetch = Mock()
        with self.assertLogs("backend.legacy_ephemeris", level="ERROR") as logged:
            work = LegacyEphemeris(utcnow=lambda: self.now, fetch=fetch, targets=targets)
            self.addCleanup(work.close)
            unavailable = await work.read(connected)
            self.assertEqual(await work.read(connected), unavailable)
        self.assertEqual(len(logged.records), 1)
        fetch.assert_not_called()
        self.assertIn("unavailable", unavailable["source"])

    async def test_timeout_disconnect_and_cancellation_keep_slot_until_worker_returns(self):
        calls = []
        messages = asyncio.Queue()
        body_received = asyncio.Event()
        reader_cancelled = asyncio.Event()

        def fetch(command, *, at):
            calls.append((command, at))
            if command == "399":
                self.started.set()
                if not self.release.wait(3):
                    raise TimeoutError("test did not release Horizons")
            return EARTH if command == "399" else SUN

        async def receive():
            try:
                message = await messages.get()
                if message["type"] == "http.request":
                    body_received.set()
                return message
            finally:
                reader_cancelled.set()

        work = self.worker(fetch, timeout=.10)
        abandoned = asyncio.create_task(work.read(receive))
        await self.await_upstream()
        messages.put_nowait({"type": "http.request", "body": b"", "more_body": False})
        await asyncio.wait_for(body_received.wait(), timeout=1)
        self.assertFalse(abandoned.done())
        messages.put_nowait({"type": "http.disconnect"})
        self.assertIsNone(await abandoned)
        reader_cancelled.clear()
        reader_waiting = asyncio.Event()

        async def receive_until_cancelled():
            reader_waiting.set()
            return await receive()

        cancelled = asyncio.create_task(work.read(receive_until_cancelled))
        await asyncio.wait_for(reader_waiting.wait(), timeout=1)
        cancelled.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await cancelled
        self.assertTrue(reader_cancelled.is_set())

        timeout = await work.read(connected)
        self.assertIsNone(timeout["timestamp"])
        self.assertEqual(timeout["positions"], {})
        self.assertIn("refreshing", timeout["source"])
        self.assertEqual(await work.read(connected), timeout)
        self.assertEqual(calls, [("399", START)])

        self.now += timedelta(minutes=3)
        self.release.set()
        late = await work.read(connected)
        self.assertEqual(late["timestamp"], START.isoformat())
        self.assertEqual(late["positions"], {"earth": EARTH, "sun": SUN})
        self.assertEqual(calls, [("399", START), ("10", START)])


class HorizonsTransportTests(unittest.TestCase):
    def test_oversize_response_is_rejected_without_an_unbounded_read(self):
        body = BytesIO(b"X" * (MAX_HORIZONS_RESPONSE_BYTES + 10))
        read = Mock(wraps=body.read)
        body.read = read
        urlopen = Mock(return_value=body)
        self.assertIsNone(fetch_jpl_vector("399", at=START, urlopen=urlopen))
        self.assertEqual(urlopen.call_args.kwargs["timeout"], HORIZONS_SOCKET_TIMEOUT)
        read.assert_called_once_with(MAX_HORIZONS_RESPONSE_BYTES + 1)


if __name__ == "__main__":
    unittest.main()
