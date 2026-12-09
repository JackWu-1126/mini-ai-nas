"""SQLite store (WAL): blobs / paths / meta, with corruption and version handling."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import numpy as np

log = logging.getLogger("nas.store")

SCHEMA_VERSION = 1
ORPHAN_GRACE_SECONDS = 120

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta  (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS blobs (
  sha256      TEXT PRIMARY KEY,
  embedding   BLOB NOT NULL,
  format      TEXT NOT NULL,
  width       INTEGER, height INTEGER,
  orphaned_at REAL
);
CREATE TABLE IF NOT EXISTS paths (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  relpath  TEXT NOT NULL UNIQUE,
  sha256   TEXT NOT NULL REFERENCES blobs(sha256),
  size INTEGER, mtime_ns INTEGER, ctime_ns INTEGER, ino INTEGER
);
"""


def _connect(path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _inspect(db_path: Path):
    """None if usable; ("corrupt", reason) or ("schema", old_version) otherwise."""
    # read-only: a normal open of a broken file deletes its -wal/-shm, which we want to keep
    conn = sqlite3.connect(f"file:{quote(str(db_path.absolute()))}?mode=ro", uri=True)
    try:
        result = conn.execute("PRAGMA quick_check").fetchone()[0]
        if result != "ok":
            return ("corrupt", str(result))
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return ("schema", "none")
            raise
        if row is None:
            return ("schema", "none")
        if row[0] != str(SCHEMA_VERSION):
            return ("schema", str(row[0]))
        return None
    except sqlite3.DatabaseError as exc:
        message = str(exc)
        if "not a database" in message or "malformed" in message or "disk image" in message:
            return ("corrupt", message)
        raise  # e.g. locked / cannot open: do not rename a file we cannot judge
    finally:
        conn.close()


def _move_aside(db_path: Path, label: str) -> None:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    suffix = f".{label}-{stamp}"
    n = 1
    while any(Path(str(db_path) + ext + suffix).exists() for ext in ("", "-wal", "-shm")):
        n += 1
        suffix = f".{label}-{stamp}-{n}"
    for ext in ("", "-wal", "-shm"):
        src = Path(str(db_path) + ext)
        if src.exists():
            src.rename(Path(str(db_path) + ext + suffix))


class Store:
    def __init__(self, db_path: Path, model_id: str):
        self.db_path = Path(db_path)
        self.model_id = model_id
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._all_lock = threading.Lock()

    @classmethod
    def open(cls, db_path, model_id: str) -> "Store":
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        if db_path.exists():
            problem = _inspect(db_path)
            if problem is not None and problem[0] == "corrupt":
                log.error("索引檔損壞（%s），已改名保留並重建", problem[1])
                _move_aside(db_path, "corrupt")
            elif problem is not None:
                log.warning("索引格式版本 %s 和程式 %s 不符，已改名保留並重建", problem[1], SCHEMA_VERSION)
                _move_aside(db_path, f"schema-v{problem[1]}")
        store = cls(db_path, model_id)
        conn = store.conn()
        conn.executescript(_SCHEMA)
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
        )
        old = store.get_meta("model_id")
        if old != model_id:
            with store.transaction():
                conn.execute("DELETE FROM paths")
                conn.execute("DELETE FROM blobs")
                conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('model_id', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (model_id,),
                )
            if old is not None:
                log.info("模型已變更，重建全部向量")
        return store

    # ---- connections -------------------------------------------------
    def conn(self) -> sqlite3.Connection:
        """Connection of the calling thread (opened on first use)."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = _connect(self.db_path)
            self._local.conn = conn
            with self._all_lock:
                self._all.append(conn)
        return conn

    def close(self) -> None:
        with self._all_lock:
            conns, self._all = self._all, []
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()

    @contextmanager
    def transaction(self):
        conn = self.conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    # ---- meta --------------------------------------------------------
    def get_meta(self, key: str):
        row = self.conn().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else row[0]

    # ---- blobs -------------------------------------------------------
    def has_blob(self, sha256: str) -> bool:
        return self.conn().execute("SELECT 1 FROM blobs WHERE sha256 = ?", (sha256,)).fetchone() is not None

    def get_blob(self, sha256: str):
        return self.conn().execute("SELECT * FROM blobs WHERE sha256 = ?", (sha256,)).fetchone()

    def insert_blob(self, sha256: str, embedding, fmt: str, width: int, height: int) -> bool:
        """True only if a new row was written."""
        data = np.asarray(embedding, dtype=np.float32).tobytes()
        cur = self.conn().execute(
            "INSERT OR IGNORE INTO blobs(sha256, embedding, format, width, height) VALUES (?, ?, ?, ?, ?)",
            (sha256, data, fmt, width, height),
        )
        return cur.rowcount == 1

    def _mark_orphan_if_unreferenced(self, sha256: str, now: float) -> None:
        self.conn().execute(
            "UPDATE blobs SET orphaned_at = ? WHERE sha256 = ? AND orphaned_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM paths WHERE paths.sha256 = ?)",
            (now, sha256, sha256),
        )

    def reap_orphans(self, now: float, grace: float = ORPHAN_GRACE_SECONDS) -> list[str]:
        """Delete unreferenced blobs orphaned for >= grace seconds; returns their sha256."""
        conn = self.conn()
        deleted = []
        with self.transaction():
            # wall clock moved backwards: restart the grace period instead of deleting
            conn.execute("UPDATE blobs SET orphaned_at = ? WHERE orphaned_at > ?", (now, now))
            rows = conn.execute(
                "SELECT sha256 FROM blobs WHERE orphaned_at IS NOT NULL AND orphaned_at <= ?", (now - grace,)
            ).fetchall()
            for row in rows:
                cur = conn.execute(
                    "DELETE FROM blobs WHERE sha256 = ? AND orphaned_at IS NOT NULL AND orphaned_at <= ? "
                    "AND NOT EXISTS (SELECT 1 FROM paths WHERE paths.sha256 = blobs.sha256)",
                    (row[0], now - grace),
                )
                if cur.rowcount == 1:
                    deleted.append(row[0])
        return deleted

    # ---- paths -------------------------------------------------------
    def known_paths(self) -> dict:
        """relpath -> (id, sha256, (size, mtime_ns, ctime_ns, ino))"""
        rows = self.conn().execute("SELECT id, relpath, sha256, size, mtime_ns, ctime_ns, ino FROM paths").fetchall()
        return {r["relpath"]: (r["id"], r["sha256"], (r["size"], r["mtime_ns"], r["ctime_ns"], r["ino"])) for r in rows}

    def upsert_path(self, relpath: str, sha256: str, key: tuple, now: float) -> int:
        """Point relpath at an existing blob (insert the blob first). Returns the photo id."""
        conn = self.conn()
        row = conn.execute("SELECT id, sha256 FROM paths WHERE relpath = ?", (relpath,)).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO paths(relpath, sha256, size, mtime_ns, ctime_ns, ino) VALUES (?, ?, ?, ?, ?, ?)",
                (relpath, sha256, *key),
            )
            photo_id = cur.lastrowid
            old_sha = None
        else:
            photo_id, old_sha = row["id"], row["sha256"]
            conn.execute(
                "UPDATE paths SET sha256 = ?, size = ?, mtime_ns = ?, ctime_ns = ?, ino = ? WHERE id = ?",
                (sha256, *key, photo_id),
            )
        conn.execute("UPDATE blobs SET orphaned_at = NULL WHERE sha256 = ?", (sha256,))
        if old_sha is not None and old_sha != sha256:
            self._mark_orphan_if_unreferenced(old_sha, now)
        return photo_id

    def delete_path(self, relpath: str, now: float) -> None:
        conn = self.conn()
        row = conn.execute("SELECT sha256 FROM paths WHERE relpath = ?", (relpath,)).fetchone()
        if row is None:
            return
        conn.execute("DELETE FROM paths WHERE relpath = ?", (relpath,))
        self._mark_orphan_if_unreferenced(row[0], now)

    # ---- reads -------------------------------------------------------
    def list_photos(self) -> list[dict]:
        rows = self.conn().execute("SELECT id, relpath, sha256 FROM paths ORDER BY relpath").fetchall()
        return [{"id": r["id"], "path": r["relpath"], "sha256": r["sha256"]} for r in rows]

    def get_photo(self, photo_id: int):
        row = self.conn().execute(
            "SELECT paths.id, paths.relpath, paths.sha256, blobs.format, blobs.width, blobs.height "
            "FROM paths JOIN blobs USING (sha256) WHERE paths.id = ?",
            (photo_id,),
        ).fetchone()
        if row is None:
            return None
        return {"id": row["id"], "path": row["relpath"], "sha256": row["sha256"],
                "format": row["format"], "width": row["width"], "height": row["height"]}

    def index_rows(self) -> list[tuple]:
        """(id, relpath, sha256, embedding bytes) for every indexed path."""
        rows = self.conn().execute(
            "SELECT paths.id, paths.relpath, paths.sha256, blobs.embedding "
            "FROM paths JOIN blobs USING (sha256) ORDER BY paths.relpath"
        ).fetchall()
        return [(r[0], r[1], r[2], r[3]) for r in rows]
