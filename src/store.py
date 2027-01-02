"""SQLite helpers (tri_ tables). Preserves host app_state.state_json, custom columns, and journal_mode."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from rocko_core import host_state, safe_fs

ID_RE = re.compile(r"[0-9a-f]{32}")
SCHEMA = """CREATE TABLE IF NOT EXISTS tri_assets(id TEXT PRIMARY KEY,name TEXT NOT NULL,
image_ref TEXT NOT NULL,seed INTEGER NOT NULL,steps INTEGER NOT NULL,texture_size INTEGER NOT NULL,
target_faces INTEGER NOT NULL,status TEXT NOT NULL,revision INTEGER NOT NULL,
output_sha TEXT NOT NULL DEFAULT '',updated_ns INTEGER NOT NULL)"""

REVISIONS_SCHEMA = """CREATE TABLE IF NOT EXISTS tri_mesh_revisions(
revision_id TEXT PRIMARY KEY,
asset_id TEXT NOT NULL DEFAULT '',
op TEXT NOT NULL,
source_path TEXT NOT NULL,
output_path TEXT NOT NULL,
sha256 TEXT NOT NULL,
vertex_count INTEGER NOT NULL,
triangle_count INTEGER NOT NULL,
meta_json TEXT NOT NULL DEFAULT '{}',
created_ns INTEGER NOT NULL)"""

GEN = ("image_ref", "seed", "steps", "texture_size", "target_faces")
APP_STATE_SCHEMA = host_state.APP_STATE_SCHEMA


class Fail(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code, self.message, self.extra = code, message, extra


def connect(db_path, read_only):
    try:
        return host_state.connect_db(
            db_path,
            read_only=bool(read_only),
            private_schema_sql=(SCHEMA, REVISIONS_SCHEMA),
        )
    except safe_fs.UnsafePathError as exc:
        raise Fail("tri.unsafe_path", str(exc)) from exc
    except ValueError as exc:
        raise Fail("tri.invalid", str(exc)) from exc


def get(conn, aid):
    try:
        return conn.execute("SELECT * FROM tri_assets WHERE id=?", (aid,)).fetchone()
    except sqlite3.OperationalError:
        return None


def all_assets(conn):
    try:
        return conn.execute("SELECT * FROM tri_assets ORDER BY updated_ns DESC LIMIT 100").fetchall()
    except sqlite3.OperationalError:
        return []


def count_assets(conn):
    try:
        row = conn.execute("SELECT COUNT(*) FROM tri_assets").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.OperationalError:
        return 0


def _mark(conn, kind, aid):
    """Advance host state_revision & timestamp without rewriting host state_json or custom columns."""
    host_state.bump_host_revision_in_tx(conn, kind, str(aid or ""))


def write(conn, kind, fn):
    """fn(conn) -> (asset_id, result); runs with the watermark in one transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        aid, out = fn(conn)
        _mark(conn, kind, aid)
        conn.execute("COMMIT")
        return out
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def save_asset(conn, aid, v, expected):
    now = time.time_ns()
    if aid is None:
        aid, rev = uuid.uuid4().hex, 1
        conn.execute(
            "INSERT INTO tri_assets VALUES(?,?,?,?,?,?,?,?,?,'',?)",
            (
                aid,
                v["name"],
                v["image_ref"],
                v["seed"],
                v["steps"],
                v["texture_size"],
                v["target_faces"],
                "draft",
                rev,
                now,
            ),
        )
    else:
        row = get(conn, aid)
        if row is None:
            raise Fail("tri.not_found", "Asset not found")
        if expected is not None and row["revision"] != expected:
            raise Fail(
                "tri.revision_conflict",
                "Asset changed since it was loaded",
                current_revision=row["revision"],
            )
        rev = row["revision"] + 1
        status = "draft" if any(row[k] != v[k] for k in GEN) else row["status"]
        conn.execute(
            "UPDATE tri_assets SET name=?,image_ref=?,seed=?,steps=?,texture_size=?,target_faces=?,"
            "status=?,revision=?,updated_ns=? WHERE id=?",
            (
                v["name"],
                v["image_ref"],
                v["seed"],
                v["steps"],
                v["texture_size"],
                v["target_faces"],
                status,
                rev,
                now,
                aid,
            ),
        )
    return aid, {"asset_id": aid, "revision": rev}


def set_status(conn, aid, status, sha=None, *, bump_revision: bool = False):
    if bump_revision:
        conn.execute(
            "UPDATE tri_assets SET status=?,output_sha=COALESCE(?,output_sha),revision=revision+1,updated_ns=? WHERE id=?",
            (status, sha, time.time_ns(), aid),
        )
    else:
        conn.execute(
            "UPDATE tri_assets SET status=?,output_sha=COALESCE(?,output_sha),updated_ns=? WHERE id=?",
            (status, sha, time.time_ns(), aid),
        )
    return aid, None


def record_revision(
    conn,
    *,
    revision_id: str,
    asset_id: str,
    op: str,
    source_path: str,
    output_path: str,
    sha256: str,
    vertex_count: int,
    triangle_count: int,
    meta: dict,
) -> None:
    conn.execute(REVISIONS_SCHEMA)
    conn.execute(
        "INSERT INTO tri_mesh_revisions(revision_id,asset_id,op,source_path,output_path,sha256,"
        "vertex_count,triangle_count,meta_json,created_ns) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            revision_id,
            asset_id,
            op,
            source_path,
            output_path,
            sha256,
            int(vertex_count),
            int(triangle_count),
            json.dumps(meta, separators=(",", ":")),
            time.time_ns(),
        ),
    )


def list_revisions(conn, asset_id: str | None = None, limit: int = 50):
    try:
        if asset_id:
            return conn.execute(
                "SELECT * FROM tri_mesh_revisions WHERE asset_id=? ORDER BY created_ns DESC LIMIT ?",
                (asset_id, int(limit)),
            ).fetchall()
        return conn.execute(
            "SELECT * FROM tri_mesh_revisions ORDER BY created_ns DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    except sqlite3.OperationalError:
        return []


def bump_state(db_path, kind, ref=""):
    """Atomically advance app_state.state_revision so the Agent Rocko host dispatches host.state.changed."""
    if not db_path:
        return
    p = Path(db_path)
    if not p.parent.is_dir():
        return
    try:
        with closing(connect(db_path, False)) as conn:
            write(conn, kind, lambda _c: (str(ref or ""), None))
    except (sqlite3.OperationalError, OSError, Fail):
        pass
