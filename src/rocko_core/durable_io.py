"""Centralized durable atomic writes with fsync, POSIX_FADV_DONTNEED eviction, and dir fsync."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any, BinaryIO, Callable

from . import safe_fs

LARGE_FILE_THRESHOLD_BYTES = 4 * 1024 * 1024  # 4 MiB


def _fsync_directory(directory: Path) -> None:
    """Best-effort POSIX directory fsync after atomic os.replace."""
    if os.name == "nt":
        return
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        dfd = os.open(directory, os.O_RDONLY | o_dir | o_nofollow)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def evict_page_cache(fd_or_path: Any, *, min_bytes: int = LARGE_FILE_THRESHOLD_BYTES) -> bool:
    """Drop Linux/WSL2 page cache for files >= min_bytes via POSIX_FADV_DONTNEED."""
    if not (hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED")):
        return False
    try:
        if isinstance(fd_or_path, (str, os.PathLike)):
            p = Path(fd_or_path)
            if safe_fs.is_symlink_or_reparse(p) or not p.is_file():
                return False
            if p.stat().st_size < min_bytes:
                return False
            o_nofollow = getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(p, os.O_RDONLY | o_nofollow)
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                return True
            finally:
                os.close(fd)
        fd = fd_or_path if isinstance(fd_or_path, int) else fd_or_path.fileno()
        if os.fstat(fd).st_size >= min_bytes:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            return True
    except (OSError, ValueError, AttributeError):
        return False
    return False


def atomic_write_stream(
    dest: str | os.PathLike[str],
    writer_fn: Callable[[BinaryIO], None],
    *,
    fsync_threshold: int = LARGE_FILE_THRESHOLD_BYTES,
    always_fsync: bool = False,
    suffix: str = ".tmp",
) -> int:
    """Write via atomic sibling temp -> flush -> fsync (>= threshold) -> POSIX_FADV_DONTNEED -> replace.

    Uses os.fstat().st_size (not tell()) and re-validates destination before os.replace.
    Always cleans up the sibling temp file on any error.
    """
    safe_dest = safe_fs.validate_safe_path(dest)
    safe_dest.parent.mkdir(parents=True, exist_ok=True)
    safe_fs.check_no_symlinks_on_ancestors(safe_dest)
    fd, tmp_name = tempfile.mkstemp(dir=str(safe_dest.parent), prefix=".tmp_", suffix=suffix)
    tmp_path = Path(tmp_name)
    closed = False
    try:
        with os.fdopen(fd, "wb") as fh:
            closed = True
            writer_fn(fh)
            fh.flush()
            final_size = int(os.fstat(fh.fileno()).st_size)
            is_large = final_size >= fsync_threshold
            if always_fsync or is_large:
                os.fsync(fh.fileno())
            if is_large:
                evict_page_cache(fh.fileno(), min_bytes=fsync_threshold)
        # Re-verify no symlink/reparse point replaced the target or parent before publication
        safe_fs.check_no_symlinks_on_ancestors(safe_dest)
        os.replace(tmp_path, safe_dest)
        if always_fsync or is_large:
            _fsync_directory(safe_dest.parent)
        return final_size
    except BaseException:
        if not closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_bytes(
    dest: str | os.PathLike[str],
    data: bytes | bytearray | memoryview,
    *,
    fsync_threshold: int = LARGE_FILE_THRESHOLD_BYTES,
    always_fsync: bool = False,
) -> int:
    """Durably publish bytes via sibling temp file with fsync & page-cache eviction for >= 4 MiB."""
    buf = memoryview(data)

    def _write(fh: BinaryIO) -> None:
        chunk_size = 1 << 20
        for off in range(0, len(buf), chunk_size):
            fh.write(buf[off : off + chunk_size])

    return atomic_write_stream(
        dest,
        _write,
        fsync_threshold=fsync_threshold,
        always_fsync=always_fsync,
        suffix=Path(dest).suffix + ".tmp",
    )


def atomic_write_text(
    dest: str | os.PathLike[str],
    text: str,
    *,
    encoding: str = "utf-8",
    always_fsync: bool = False,
) -> int:
    return atomic_write_bytes(dest, text.encode(encoding), always_fsync=always_fsync)


def atomic_write_json(
    dest: str | os.PathLike[str],
    payload: Any,
    *,
    indent: int | None = 2,
    sort_keys: bool = True,
    always_fsync: bool = True,
) -> int:
    raw = (
        json.dumps(payload, indent=indent, sort_keys=sort_keys, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    return atomic_write_bytes(dest, raw, always_fsync=always_fsync)
