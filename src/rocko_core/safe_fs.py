"""Safe off-C: path validation, lstat symlink/junction/reparse checks, and SQLite sidecar guards."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import re
import stat

_WINDOWS_C_RE = re.compile(r"^[cC]:")
_MNT_C_RE = re.compile(r"^/(?:mnt|cygdrive)/c(?:/|$)", re.IGNORECASE)
_DRIVE_REL_RE = re.compile(r"^[A-Za-z]:(?![/\\])")
_REPARSE_ATTR = 0x0400  # FILE_ATTRIBUTE_REPARSE_POINT
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class UnsafePathError(ValueError):
    """Raised when a path violates containment, off-C:, or symlink/reparse rules."""


def is_c_drive_string(raw: str) -> bool:
    norm = raw.strip().replace("\\", "/")
    if _WINDOWS_C_RE.match(norm):
        return True
    if _MNT_C_RE.match(norm):
        return True
    return False


def is_c_drive_path(path: Path) -> bool:
    if is_c_drive_string(os.fspath(path)):
        return True
    if getattr(path, "drive", "").lower() == "c:":
        return True
    parts = path.parts
    if (
        len(parts) >= 3
        and parts[0] in ("/", "\\")
        and parts[1].lower() in ("mnt", "cygdrive")
        and parts[2].lower() == "c"
    ):
        return True
    return False


def is_symlink_or_reparse(path: Path) -> bool:
    """Return True if path is a symlink/junction/reparse point; fails CLOSED on unexpected OSErrors."""
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        # Windows drive root / invalid syntax can raise ENOENT or ENOTDIR; fail closed on permission/IO errors!
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    reparse_tag = getattr(info, "st_reparse_tag", 0)
    if reparse_tag:
        return True
    file_attrs = getattr(info, "st_file_attributes", 0)
    if file_attrs and (file_attrs & _REPARSE_ATTR):
        return True
    return False


def check_no_symlinks_on_ancestors(path: Path) -> None:
    """Inspect every existing path component using lstat and reject links/reparse points."""
    abs_p = path.absolute()
    seen: set[Path] = set()
    for candidate in (path, *path.parents, abs_p, *abs_p.parents):
        if candidate in seen:
            continue
        seen.add(candidate)
        if is_symlink_or_reparse(candidate):
            raise UnsafePathError(f"Symlink or reparse point prohibited in path: {candidate}")


def _validate_path_segments(raw: str) -> None:
    segments = [seg for seg in re.split(r"[/\\]+", raw) if seg]
    for idx, seg in enumerate(segments):
        if idx == 0 and re.fullmatch(r"[A-Za-z]:", seg):
            continue
        if seg == "..":
            raise UnsafePathError("Path traversal ('..') is prohibited")
        if seg != "." and (seg.endswith(" ") or seg.endswith(".")):
            raise UnsafePathError(f"Ambiguous trailing space/dot path component prohibited: {seg!r}")
        stem = seg.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise UnsafePathError(f"Windows reserved device name prohibited: {seg!r}")


def validate_safe_path(
    path: str | os.PathLike[str],
    *,
    require_absolute: bool = False,
    allow_c_drive: bool = False,
) -> Path:
    """Validate path against off-C:, traversal, UNC, ADS, reserved names, control chars, and symlinks."""
    if isinstance(path, bool) or not isinstance(path, (str, os.PathLike)):
        raise ValueError("Invalid path value")
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Path must not be empty")
    if "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise ValueError("Path contains disallowed control characters")
    if raw.startswith(("\\\\", "//", "/\\", "\\/")):
        raise UnsafePathError("UNC and network share paths are prohibited")
    if _DRIVE_REL_RE.match(raw):
        raise UnsafePathError("Drive-relative paths are prohibited")
    colon_body = raw[2:] if re.match(r"^[A-Za-z]:", raw) else raw
    if ":" in colon_body:
        raise UnsafePathError("Alternate data streams / colons in path are prohibited")
    if not allow_c_drive and is_c_drive_string(raw):
        raise UnsafePathError("C: drive paths (/mnt/c, C:\\) are prohibited")
    _validate_path_segments(raw)
    if os.name != "nt" and "\\" in raw:
        raise UnsafePathError("Backslash paths are not permitted on POSIX")

    p = Path(raw)
    if require_absolute and not p.is_absolute():
        raise UnsafePathError("Path must be absolute")
    if not allow_c_drive and is_c_drive_path(p):
        raise UnsafePathError("C: drive paths (/mnt/c, C:\\) are prohibited")
    abs_p = p.absolute()
    if not allow_c_drive and is_c_drive_path(abs_p):
        raise UnsafePathError("C: drive paths (/mnt/c, C:\\) are prohibited")
    check_no_symlinks_on_ancestors(p)
    return abs_p


def validate_sqlite_path_and_sidecars(db_path: str | os.PathLike[str], *, allow_c_drive: bool = False) -> Path:
    """Validate SQLite database path and its -wal, -shm, -journal sidecars with lstat."""
    safe_db = validate_safe_path(db_path, allow_c_drive=allow_c_drive)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(safe_db) + suffix)
        if is_symlink_or_reparse(sidecar):
            raise UnsafePathError(f"Symlink or reparse point prohibited on SQLite sidecar: {sidecar.name}")
    return safe_db


def assert_within_root(target: Path, root: Path) -> Path:
    """Ensure target stays strictly inside root without symlinks or traversal."""
    safe_root = validate_safe_path(root)
    safe_target = validate_safe_path(target)
    if safe_target != safe_root and not safe_target.is_relative_to(safe_root):
        raise UnsafePathError(f"Path escapes approved root: {safe_target}")
    return safe_target
