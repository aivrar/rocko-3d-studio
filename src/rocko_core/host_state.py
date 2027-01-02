"""Host SQLite database preservation: preserves host state_json, custom columns, and journal_mode."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
from typing import Any

from . import safe_fs

APP_STATE_SCHEMA = """CREATE TABLE IF NOT EXISTS app_state(
id INTEGER PRIMARY KEY,
state_json TEXT NOT NULL DEFAULT '{}',
state_revision INTEGER NOT NULL DEFAULT 0,
updated_at_ns INTEGER NOT NULL DEFAULT 0)"""

APP_META_SCHEMA = """CREATE TABLE IF NOT EXISTS tri_app_meta(
key TEXT PRIMARY KEY,
value_json TEXT NOT NULL,
updated_ns INTEGER NOT NULL)"""


def _is_existing_db(path: Path) -> bool:
    """Any existing file (even 0-byte pre-created host DB) is treated as pre-existing."""
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def connect_db(
    db_path: str | Path,
    *,
    read_only: bool = False,
    private_schema_sql: tuple[str, ...] = (),
) -> sqlite3.Connection:
    """Connect to host or private SQLite DB without overwriting existing journal_mode.

    - Checks DB file and SQLite sidecars (-wal/-shm/-journal) with lstat.
    - Preserves existing DB journal_mode (DELETE/WAL/etc.); only sets WAL on brand-new private DBs.
    - Runs DDL inside an explicit transaction and closes connection cleanly on error.
    """
    safe_db = safe_fs.validate_sqlite_path_and_sidecars(db_path, allow_c_drive=False)
    if read_only:
        conn = sqlite3.connect(safe_db.as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.row_factory = sqlite3.Row
            return conn
        except BaseException:
            conn.close()
            raise

    existed = _is_existing_db(safe_db)
    safe_db.parent.mkdir(parents=True, exist_ok=True)
    # Re-validate after parent mkdir
    safe_db = safe_fs.validate_sqlite_path_and_sidecars(safe_db, allow_c_drive=False)
    conn = sqlite3.connect(str(safe_db), timeout=30, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        if not existed:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(APP_STATE_SCHEMA)
            conn.execute(APP_META_SCHEMA)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(app_state)").fetchall()}
            if "state_revision" not in cols:
                conn.execute("ALTER TABLE app_state ADD COLUMN state_revision INTEGER NOT NULL DEFAULT 0")
            for sql in private_schema_sql:
                conn.execute(sql)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.row_factory = sqlite3.Row
        return conn
    except BaseException:
        conn.close()
        raise


def bump_host_revision_in_tx(conn: sqlite3.Connection, kind: str, ref: str = "") -> int:
    """Increment app_state.state_revision and updated_at_ns WITHOUT touching host state_json or custom columns.

    Stores app-specific metadata in application-owned table `tri_app_meta`.
    Must be called inside an active transaction.
    """
    now = time.time_ns()
    conn.execute(APP_META_SCHEMA)
    meta_payload = json.dumps({"last": str(kind), "ref": str(ref or ""), "at_ns": now}, separators=(",", ":"))
    conn.execute(
        "INSERT INTO tri_app_meta(key,value_json,updated_ns) VALUES('last_event',?,?) "
        "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_ns=excluded.updated_ns",
        (meta_payload, now),
    )

    table_info = conn.execute("PRAGMA table_info(app_state)").fetchall()
    col_map = {row[1]: row for row in table_info}
    row = conn.execute("SELECT state_revision FROM app_state WHERE id=1").fetchone()
    if row is None:
        insert_cols = ["id"]
        insert_vals: list[Any] = [1]
        # Respect host-defined defaults on state_json unless NOT NULL without default
        if "state_json" in col_map and col_map["state_json"][3] and col_map["state_json"][4] is None:
            insert_cols.append("state_json")
            insert_vals.append("{}")
        if "state_revision" in col_map:
            insert_cols.append("state_revision")
            insert_vals.append(1)
        if "updated_at_ns" in col_map:
            insert_cols.append("updated_at_ns")
            insert_vals.append(now)
        placeholders = ",".join("?" for _ in insert_cols)
        conn.execute(
            f"INSERT INTO app_state({','.join(insert_cols)}) VALUES({placeholders})",
            tuple(insert_vals),
        )
        return 1

    set_parts = ["state_revision = COALESCE(state_revision, 0) + 1"]
    params: list[Any] = []
    if "updated_at_ns" in col_map:
        set_parts.append("updated_at_ns = ?")
        params.append(now)
    params.append(1)
    conn.execute(f"UPDATE app_state SET {', '.join(set_parts)} WHERE id = ?", tuple(params))
    updated = conn.execute("SELECT state_revision FROM app_state WHERE id=1").fetchone()
    return int(updated[0]) if updated else 1


def read_app_meta(db_path: str | Path, key: str = "last_event") -> dict[str, Any] | None:
    try:
        with closing(connect_db(db_path, read_only=True)) as conn:
            row = conn.execute("SELECT value_json FROM tri_app_meta WHERE key=?", (key,)).fetchone()
            if row is None:
                return None
            return json.loads(row[0])
    except (sqlite3.OperationalError, OSError, ValueError):
        return None
