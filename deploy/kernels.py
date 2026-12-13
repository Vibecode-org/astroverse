"""Use verified Git LFS objects for Docker builds without duplicating them in the checkout."""

import argparse
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile

POINTER = re.compile(rb"version https://git-lfs.github.com/spec/v1\noid sha256:([a-f0-9]{64})\nsize ([0-9]+)\n")


def verify(path, size, digest):
    if path.is_file() and not path.is_symlink() and path.stat().st_size == size:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == digest:
                return
    raise SystemExit(f"Missing or modified kernel {path}. Check local changes and run git lfs fetch.")


def process(root, cache, *, compact=False):
    changes = []
    for path in sorted((root / "data/ephemeris").glob("solar-*.bsp")):
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f"Expected regular file {path}")
        if compact:
            raw = subprocess.check_output(["git", "show", ":" + path.relative_to(root).as_posix()], cwd=root)
        elif path.stat().st_size < 1024:
            raw = path.read_bytes()
        else:
            continue  # Expanded checkout, validated by the publication verifier.
        match = POINTER.fullmatch(raw)
        if not match:
            raise SystemExit(f"Invalid Git LFS pointer for {path}")
        digest, size = match[1].decode(), int(match[2])
        source = cache / digest[:2] / digest[2:4] / digest
        verify(source, size, digest)
        if compact:
            if path.stat().st_size == len(raw) and path.read_bytes() == raw:
                continue
            verify(path, size, digest)
        changes.append((path, raw, source, path.stat()))

    # All local files and their offline recovery copies have passed SHA-256.
    for path, raw, source, before in changes:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            if compact:
                stream.write(raw)
            else:
                with source.open("rb") as data:
                    shutil.copyfileobj(data, stream)
        try:
            if path.stat() != before:
                raise SystemExit(f"Kernel changed during verification: {path}")
            temporary.chmod(0o644)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"{len(changes)} Git LFS kernels {'compacted' if compact else 'expanded'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["compact", "expand"])
    parser.add_argument("--cache", type=Path, default=Path(".git/lfs/objects"))
    args = parser.parse_args()
    process(Path.cwd(), args.cache, compact=args.action == "compact")
