"""Keep a reversible internal reconstruction within the stock decode budget."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from contextlib import closing

CHUNK_BYTES = 1 << 20
RESERVE_BYTES = 512 << 20


def available_bytes(directory: Path) -> int:
    return shutil.disk_usage(directory).free


def require_free(directory: Path, bytes_needed: int) -> None:
    free = available_bytes(directory)
    if free < bytes_needed + RESERVE_BYTES:
        raise ValueError(f"need {bytes_needed + RESERVE_BYTES} free bytes in {directory}, have {free}")


def sync_directory(directory: Path) -> None:
    if os.name == "posix":
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_receipt(path: Path, receipt: dict) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as output:
            temporary = Path(output.name)
            json.dump(receipt, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    sync_directory(path.parent)


def observe_storage(log: Path, phase: str, paths: dict[str, Path]) -> dict:
    files = {}
    for name, path in paths.items():
        if path.exists():
            state = path.stat()
            files[name] = dict(bytes=state.st_size, allocated_bytes=(
                state.st_blocks * 512 if hasattr(state, "st_blocks") else None))
    allocation = [item["allocated_bytes"] for item in files.values()]
    observation = dict(phase=phase, files=files, owned_logical_bytes=sum(x["bytes"] for x in files.values()),
                       owned_allocated_bytes=None if None in allocation else sum(allocation),
                       filesystem_free_bytes=shutil.disk_usage(log.parent).free)
    initial = not log.exists()
    with log.open("a") as output:
        output.write(json.dumps(observation) + "\n")
        output.flush()
        os.fsync(output.fileno())
    if initial:
        sync_directory(log.parent)
    return observation


def zstd_blocks(tool: str, path: Path, *, decompress: bool):
    options = ["-q", "-d", "-c"] if decompress else ["-q", "-1", "-T1", "-c"]
    with subprocess.Popen([tool, *options, "--", str(path)], stdout=subprocess.PIPE) as process:
        try:
            while block := process.stdout.read(CHUNK_BYTES):
                yield block
            if process.wait():
                raise ValueError(f"zstd {'validation' if decompress else 'compression'} failed for {path.name}")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def archive_for_reference(
    raw: Path, size: int, digest: str, tool: str, *, before_retire: Callable[[Path], None] | None = None,
) -> Path:
    """Publish a verified compressed copy before retiring the regular internal file."""
    directory = raw.parent
    state = raw.stat()
    if state.st_size != size:
        raise ValueError("internal reconstruction size changed before archival")
    free = available_bytes(directory)
    allocated = getattr(state, "st_blocks", (state.st_size + 511) // 512) * 512
    cap = min(free - RESERVE_BYTES, free + allocated - size - RESERVE_BYTES)
    if cap <= 0:
        raise ValueError("insufficient space for a reversible internal archive and required stock reconstruction")

    archive = raw.with_name(f"{raw.name}.zst")
    partial = archive.with_suffix(".zst.partial")
    receipt = archive.with_suffix(".zst.json")
    archive_hash = hashlib.sha256()
    compressed_bytes = 0
    output = partial.open("xb")
    try:
        with output:
            with closing(zstd_blocks(tool, raw, decompress=False)) as blocks:
                for block in blocks:
                    if compressed_bytes + len(block) > cap:
                        raise ValueError("internal archive exceeded the bound for subsequent stock reconstruction")
                    require_free(directory, len(block))
                    output.write(block)
                    archive_hash.update(block)
                    compressed_bytes += len(block)
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        partial.unlink()
        raise

    digest_readback = hashlib.sha256()
    raw_bytes = 0
    with closing(zstd_blocks(tool, partial, decompress=True)) as blocks:
        for block in blocks:
            raw_bytes += len(block)
            if raw_bytes > size:
                raise ValueError("internal archive decompressed beyond the pinned size")
            digest_readback.update(block)
    latest = raw.stat()
    if (raw_bytes != size or digest_readback.hexdigest() != digest or
            (state.st_dev, state.st_ino, state.st_mtime_ns, state.st_ctime_ns, state.st_size) !=
            (latest.st_dev, latest.st_ino, latest.st_mtime_ns, latest.st_ctime_ns, latest.st_size)):
        raise ValueError("internal archive round trip or original identity changed")

    os.link(partial, archive)
    sync_directory(directory)
    partial.unlink()
    write_receipt(receipt, dict(raw=raw.name, raw_bytes=size, raw_sha256=digest,
                                archive=archive.name, archive_bytes=compressed_bytes,
                                archive_sha256=archive_hash.hexdigest(), archive_limit_bytes=cap))
    if before_retire is not None:
        before_retire(archive)
    raw.unlink()
    sync_directory(directory)
    return archive
