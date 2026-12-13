"""LFS compaction never overwrites a local edit or an unverified recovery copy."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deploy.kernels import process


class KernelCacheTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cache = self.root / "cache"
        self.path = self.root / "data/ephemeris/solar-test.bsp"
        self.path.parent.mkdir(parents=True)
        self.data = b"fixture" * 512
        self.path.write_bytes(self.data)
        sha = hashlib.sha256(self.data).hexdigest()
        self.source = self.cache / sha[:2] / sha[2:4] / sha
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(self.data)
        self.pointer = (f"version https://git-lfs.github.com/spec/v1\noid sha256:{sha}\n"
                        f"size {len(self.data)}\n").encode()
        self.enterContext(patch("deploy.kernels.subprocess.check_output", return_value=self.pointer))

    def test_roundtrip(self):
        process(self.root, self.cache, compact=True)
        self.assertEqual(self.path.read_bytes(), self.pointer)
        process(self.root, self.cache)
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_local_modifications_and_bad_cache_stop_before_any_replacement(self):
        other = self.path.with_name("solar-z.bsp")
        other.write_bytes(b"x" * len(self.data))
        with self.assertRaises(SystemExit):
            process(self.root, self.cache, compact=True)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual(other.read_bytes(), b"x" * len(self.data))
        self.source.write_bytes(b"corrupt")
        with self.assertRaises(SystemExit):
            process(self.root, self.cache, compact=True)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.path.write_bytes(self.pointer)
        with self.assertRaises(SystemExit):
            process(self.root, self.cache)
        self.assertEqual(self.path.read_bytes(), self.pointer)
