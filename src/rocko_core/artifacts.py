"""Artifact Exchange v1 receipt creation and integrity verification."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any
import uuid

from . import durable_io, safe_fs

ARTIFACT_SCHEMA_VERSION = 1
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")


def stream_sha256(path: Path) -> tuple[int, str]:
    safe_p = safe_fs.validate_safe_path(path)
    if safe_fs.is_symlink_or_reparse(safe_p) or not safe_p.is_file():
        raise FileNotFoundError(f"Not a regular file: {safe_p}")
    h = hashlib.sha256()
    total = 0
    with safe_p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            total += len(chunk)
            h.update(chunk)
        durable_io.evict_page_cache(fh)
    return total, h.hexdigest()


def build_artifact_receipt(
    file_path: Path,
    *,
    app_root: Path,
    producer: str = "rocko-3d-studio",
    kind: str = "mesh.glb",
    revision: int = 1,
    license_id: str = "user-provided",
    parent_ids: list[str] | None = None,
    artifact_id: str | None = None,
) -> dict[str, Any]:
    safe_file = safe_fs.validate_safe_path(file_path)
    safe_root = safe_fs.validate_safe_path(app_root)
    if not safe_file.is_relative_to(safe_root):
        raise safe_fs.UnsafePathError("Artifact file escapes application root")
    size, digest = stream_sha256(safe_file)
    rel = safe_file.relative_to(safe_root).as_posix()
    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "artifact_id": artifact_id or f"art_{uuid.uuid4().hex[:16]}",
        "producer": producer,
        "kind": kind,
        "sha256": digest,
        "bytes": int(size),
        "storage_ref": rel,
        "revision": int(revision),
        "license_id": str(license_id),
        "parent_ids": [str(p) for p in (parent_ids or [])],
    }


def verify_artifact_receipt(receipt: dict[str, Any], *, app_root: Path) -> tuple[bool, str]:
    """Verify an Artifact Exchange v1 receipt against disk bytes & SHA-256."""
    if not isinstance(receipt, dict):
        return False, "Receipt must be a JSON object"
    if receipt.get("schema_version") != ARTIFACT_SCHEMA_VERSION:
        return False, "Unsupported artifact schema_version"
    digest = receipt.get("sha256")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        return False, "Invalid sha256 digest format"
    rel = receipt.get("storage_ref")
    if not isinstance(rel, str) or not rel or rel.startswith("/") or ".." in rel.split("/"):
        return False, "Invalid storage_ref"
    try:
        safe_root = safe_fs.validate_safe_path(app_root)
        target = safe_fs.assert_within_root(safe_root / rel, safe_root)
        actual_bytes, actual_sha = stream_sha256(target)
    except Exception as exc:
        return False, f"Artifact unreadable: {exc}"
    if actual_bytes != receipt.get("bytes"):
        return False, f"Byte size mismatch (expected {receipt.get('bytes')}, got {actual_bytes})"
    if actual_sha != digest:
        return False, "SHA-256 integrity mismatch"
    return True, "ok"
