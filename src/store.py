"""SQLite helpers (tri_ tables). Each write also bumps the host state watermark in the same transaction."""
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

ID_RE = re.compile(r"[0-9a-f]{32}")
SCHEMA = """CREATE TABLE IF NOT EXISTS tri_assets(id TEXT PRIMARY KEY,name TEXT NOT NULL,
image_ref TEXT NOT NULL,seed INTEGER NOT NULL,steps INTEGER NOT NULL,texture_size INTEGER NOT NULL,
target_faces INTEGER NOT NULL,status TEXT NOT NULL,revision INTEGER NOT NULL,
output_sha TEXT NOT NULL DEFAULT '',updated_ns INTEGER NOT NULL)"""
GEN = ("image_ref", "seed", "steps", "texture_size", "target_faces")


APP_STATE_SCHEMA = """CREATE TABLE IF NOT EXISTS app_state(
id INTEGER PRIMARY KEY,
state_json TEXT NOT NULL DEFAULT '{}',
state_revision INTEGER NOT NULL DEFAULT 0,
updated_at_ns INTEGER NOT NULL DEFAULT 0)"""


class Fail(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code, self.message, self.extra = code, message, extra


def _ensure_state_revision_column(conn):
    conn.execute(APP_STATE_SCHEMA)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(app_state)").fetchall()}
    if "state_revision" not in cols:
        conn.execute("ALTER TABLE app_state ADD COLUMN state_revision INTEGER NOT NULL DEFAULT 0")


def connect(db_path, read_only):
    if read_only:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        conn.execute("PRAGMA busy_timeout = 30000")
    else:
        conn = sqlite3.connect(db_path, timeout=30, isolation_level=None)
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute(SCHEMA)
        _ensure_state_revision_column(conn)
    conn.row_factory = sqlite3.Row
    return conn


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
    now = time.time_ns()
    row = conn.execute("SELECT state_json FROM app_state WHERE id=1").fetchone()
    if row is None:
        conn.execute("INSERT INTO app_state(id,state_json,state_revision,updated_at_ns) VALUES(1,'{}',0,?)", (now,))
        row = ("{}",)
    try:
        state = json.loads(row[0] or "{}")
    except ValueError:
        state = {}
    if not isinstance(state, dict):
        state = {}
    state["tri"] = {"last": kind, "asset_id": aid, "at_ns": now}
    conn.execute("UPDATE app_state SET state_json=?,state_revision=state_revision+1,updated_at_ns=? WHERE id=1",
                 (json.dumps(state, separators=(",", ":")), now))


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
        conn.execute("INSERT INTO tri_assets VALUES(?,?,?,?,?,?,?,?,?,'',?)",
                     (aid, v["name"], v["image_ref"], v["seed"], v["steps"], v["texture_size"],
                      v["target_faces"], "draft", rev, now))
    else:
        row = get(conn, aid)
        if row is None:
            raise Fail("tri.not_found", "Asset not found")
        if expected is not None and row["revision"] != expected:
            raise Fail("tri.revision_conflict", "Asset changed since it was loaded",
                       current_revision=row["revision"])
        rev = row["revision"] + 1
        status = "draft" if any(row[k] != v[k] for k in GEN) else row["status"]
        conn.execute("UPDATE tri_assets SET name=?,image_ref=?,seed=?,steps=?,texture_size=?,target_faces=?,"
                     "status=?,revision=?,updated_ns=? WHERE id=?",
                     (v["name"], v["image_ref"], v["seed"], v["steps"], v["texture_size"],
                      v["target_faces"], status, rev, now, aid))
    return aid, {"asset_id": aid, "revision": rev}


def set_status(conn, aid, status, sha=None):
    conn.execute("UPDATE tri_assets SET status=?,output_sha=COALESCE(?,output_sha),updated_ns=? WHERE id=?",
                 (status, sha, time.time_ns(), aid))
    return aid, None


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
    except (sqlite3.OperationalError, OSError):
        pass
