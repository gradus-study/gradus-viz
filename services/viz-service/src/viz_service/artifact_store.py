"""Persistent artifact store: render state and files owned by viz-service.

SQLite (stdlib ``sqlite3``, WAL) at ``<artifact_root>/state.sqlite``; files under
``<artifact_root>/files/<artifact_id>/``.  Ownership data (owner, session,
message) belongs to the caller and is deliberately not stored here.

``delete`` removes the artifact row and its files but keeps the ``batches`` row:
an idempotent replay of the batch still returns the original ids, and a deleted
id then reads as unknown (``get`` returns None).

Deployment premise: the service runs as a single uvicorn worker.  The interface
is synchronous with short transactions; async callers use ``asyncio.to_thread``.
Time is injected (a callable returning an aware UTC ``datetime``) so tests do
not sleep.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import os
import threading
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

STATUS_PENDING = "pending"
STATUS_READY = "ready"
STATUS_FAILED = "failed"
ERROR_CODES = ("timeout", "restarted", "queue_full", "render_failed", "gate_failed",
               "batch_failed", "cancelled", "invalid_category", "empty_facts")
_ID_RE = re.compile(r"[0-9a-f]{32}")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('pending','ready','failed')),
    error_code TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    record_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batches (
    idempotency_key TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL,
    artifact_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

Clock = Callable[[], datetime]


class BatchConflict(Exception):
    """Same idempotency key with a different request hash (the batch route maps it to 409)."""


class ArtifactExists(Exception):
    """An artifact id of the batch already exists; nothing was written."""


@dataclass(frozen=True)
class ArtifactState:
    artifact_id: str
    status: str
    error_code: str
    error_message: str
    record: dict
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class BatchRegistration:
    artifact_ids: tuple[str, ...]
    created: bool


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def check_artifact_id(artifact_id: str) -> str:
    if not isinstance(artifact_id, str) or not _ID_RE.fullmatch(artifact_id):
        raise ValueError("artifact_id must be 32 lowercase hex characters")
    return artifact_id


def _check_code(code: str) -> str:
    if code not in ERROR_CODES:
        raise ValueError("unknown error code: %r" % (code,))
    return code


def _row_state(row: sqlite3.Row) -> ArtifactState:
    return ArtifactState(
        artifact_id=row["artifact_id"], status=row["status"],
        error_code=row["error_code"], error_message=row["error_message"],
        record=json.loads(row["record_json"] or "{}"),
        created_at=row["created_at"], updated_at=row["updated_at"])


class ArtifactStore:
    def __init__(self, root: str | Path, *, pending_timeout_s: float = 600.0,
                 clock: Clock = utc_now) -> None:
        self.root = Path(root)
        self.pending_timeout_s = float(pending_timeout_s)
        self._clock = clock
        self._lock = threading.RLock()
        self.recovered = 0
        self.recover_error = ""
        self._files_root = self.root / "files"
        self._files_root.mkdir(parents=True, exist_ok=True)
        self._staging_root = self.root / "staging"
        self._staging_root.mkdir(parents=True, exist_ok=True)
        self._trash_root = self.root / "trash"
        self._trash_root.mkdir(parents=True, exist_ok=True)
        self._db_path = self.root / "state.sqlite"
        with self._lock, closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)

    # -- infrastructure -------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException as original:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error as rollback_error:
                    raise original from rollback_error
                raise
            conn.execute("COMMIT")

    def _now(self) -> datetime:
        return self._now_checked()

    def _stamp(self) -> str:
        return self._now().astimezone(timezone.utc).isoformat()

    def _now_checked(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None:
            raise ValueError("clock must return a UTC-aware datetime (tzinfo is None)")
        return moment

    def _is_expired(self, created_at: str, now: datetime) -> bool:
        created = datetime.fromisoformat(created_at)
        return (now - created).total_seconds() > self.pending_timeout_s

    def _fail(self, conn: sqlite3.Connection, artifact_id: str, code: str,
              message: str) -> bool:
        cur = conn.execute(
            "UPDATE artifacts SET status='failed', error_code=?, error_message=?, "
            "updated_at=? WHERE artifact_id=? AND status='pending'",
            (code, message, self._stamp(), artifact_id))
        return cur.rowcount > 0

    def _expire_row(self, conn: sqlite3.Connection, artifact_id: str) -> None:
        row = conn.execute("SELECT status, created_at FROM artifacts WHERE artifact_id=?",
                           (artifact_id,)).fetchone()
        if row and row["status"] == STATUS_PENDING and self._is_expired(
                row["created_at"], self._now()):
            self._fail(conn, artifact_id, "timeout", "pending timeout exceeded")

    # -- batches --------------------------------------------------------
    def register_batch(self, key: str, request_hash: str,
                       artifact_ids: Sequence[str]) -> BatchRegistration:
        if not isinstance(key, str) or not key:
            raise ValueError("idempotency key must be a non-empty string")
        ids = tuple(check_artifact_id(i) for i in artifact_ids)
        if not ids:
            raise ValueError("artifact id list must not be empty")
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate artifact_id in batch")
        with self._tx() as conn:
            prior = conn.execute("SELECT request_hash, artifact_ids_json FROM batches "
                                 "WHERE idempotency_key=?", (key,)).fetchone()
            if prior is not None:
                if prior["request_hash"] != request_hash:
                    raise BatchConflict(key)
                return BatchRegistration(tuple(json.loads(prior["artifact_ids_json"])), False)
            stamp = self._stamp()
            try:
                for artifact_id in ids:
                    conn.execute(
                        "INSERT INTO artifacts (artifact_id, status, created_at, updated_at) "
                        "VALUES (?, 'pending', ?, ?)", (artifact_id, stamp, stamp))
            except sqlite3.IntegrityError as exc:
                raise ArtifactExists(str(exc)) from exc
            conn.execute("INSERT INTO batches VALUES (?, ?, ?, ?)",
                         (key, request_hash, json.dumps(list(ids)), stamp))
        return BatchRegistration(ids, True)

    def batch_for_artifacts(self, artifact_ids: Sequence[str]) -> tuple[str, str] | None:
        """``(idempotency_key, request_hash)`` of the batch whose id set equals the given set."""
        wanted = {check_artifact_id(i) for i in artifact_ids}
        with self._tx() as conn:
            rows = conn.execute("SELECT idempotency_key, request_hash, artifact_ids_json "
                                "FROM batches").fetchall()
        for row in rows:
            if set(json.loads(row["artifact_ids_json"])) == wanted:
                return row["idempotency_key"], row["request_hash"]
        return None

    # -- state transitions ----------------------------------------------
    def mark_ready(self, artifact_id: str, record: dict[str, Any]) -> bool:
        check_artifact_id(artifact_id)
        if not isinstance(record, dict):
            raise ValueError("record must be a JSON object")
        payload = json.dumps(record, ensure_ascii=False)
        with self._tx() as conn:
            self._expire_row(conn, artifact_id)
            cur = conn.execute(
                "UPDATE artifacts SET status='ready', record_json=?, updated_at=? "
                "WHERE artifact_id=? AND status='pending'",
                (payload, self._stamp(), artifact_id))
            return cur.rowcount > 0

    def mark_failed(self, artifact_id: str, code: str, message: str = "") -> bool:
        check_artifact_id(artifact_id)
        _check_code(code)
        with self._tx() as conn:
            self._expire_row(conn, artifact_id)
            return self._fail(conn, artifact_id, code, str(message)[:500])

    def get(self, artifact_id: str) -> ArtifactState | None:
        check_artifact_id(artifact_id)
        with self._tx() as conn:
            self._expire_row(conn, artifact_id)
            row = conn.execute("SELECT * FROM artifacts WHERE artifact_id=?",
                               (artifact_id,)).fetchone()
        return _row_state(row) if row is not None else None

    # -- files ----------------------------------------------------------
    def files_dir(self, artifact_id: str) -> Path:
        check_artifact_id(artifact_id)
        path = self._files_root / artifact_id
        path.mkdir(parents=True, exist_ok=True)
        if path.resolve().parent != self._files_root.resolve():
            raise ValueError("artifact directory resolves outside the files root")
        return path

    def new_staging(self, artifact_id: str) -> Path:
        """A fresh, empty ``staging/<id>-<uuid>`` directory for building an artifact."""
        check_artifact_id(artifact_id)
        path = self._staging_root / ("%s-%s" % (artifact_id, uuid.uuid4().hex))
        path.mkdir(parents=True)
        return path

    def publish_ready(self, artifact_id: str, staging_dir: str | Path,
                      record: dict[str, Any]) -> bool:
        """Move a finished staging directory to ``files/<id>`` and mark the row ready.

        One transaction under the store lock: the row must still be pending (after
        the timeout check).  Otherwise nothing changes and False is returned; the
        caller then deletes the staging directory itself.
        """
        check_artifact_id(artifact_id)
        staging = Path(staging_dir)
        payload = json.dumps(record, ensure_ascii=False)
        target = self._files_root / artifact_id
        if staging.resolve().parent != self._staging_root.resolve():
            raise ValueError("staging directory is outside the staging root")
        with self._tx() as conn:
            self._expire_row(conn, artifact_id)
            cur = conn.execute(
                "UPDATE artifacts SET status='ready', record_json=?, updated_at=? "
                "WHERE artifact_id=? AND status='pending'",
                (payload, self._stamp(), artifact_id))
            if cur.rowcount == 0:
                return False
            if target.is_symlink():
                target.unlink()
            elif target.exists():
                shutil.rmtree(target)
            os.rename(staging, target)  # a failure here rolls the UPDATE back
        return True

    def files_path(self, artifact_id: str) -> Path:
        """``files/<id>`` as a path only: read-only, never creates anything."""
        return self._files_root / check_artifact_id(artifact_id)

    def list_states(self, status: str | None = None, limit: int = 100) -> list[ArtifactState]:
        """Newest first; pending rows past the timeout are turned ``failed`` first."""
        self.expire_pending()
        query, args = "SELECT * FROM artifacts", []
        if status is not None:
            query += " WHERE status=?"
            args.append(status)
        query += " ORDER BY created_at DESC, artifact_id DESC LIMIT ?"
        args.append(int(limit))
        with self._tx() as conn:
            rows = conn.execute(query, args).fetchall()
        return [_row_state(row) for row in rows]

    def delete(self, artifact_id: str) -> bool:
        """Delete the row and move ``files/<id>`` to a unique trash path in one transaction.

        The move happens under the store lock, so a later publish of the same id
        cannot be hit by the removal; the trash directory is removed outside the lock.
        """
        check_artifact_id(artifact_id)
        target = self._files_root / artifact_id
        trash = self._trash_root / ("%s-%s" % (artifact_id, uuid.uuid4().hex))
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM artifacts WHERE artifact_id=?", (artifact_id,))
            removed = cur.rowcount > 0
            if target.is_symlink():
                target.unlink()
            elif target.exists():
                os.rename(target, trash)
        shutil.rmtree(trash, ignore_errors=True)
        return removed

    # -- lifecycle ------------------------------------------------------
    def recover_on_start(self) -> int:
        for root in (self._staging_root, self._trash_root):
            shutil.rmtree(root, ignore_errors=True)
            root.mkdir(parents=True, exist_ok=True)
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE artifacts SET status='failed', error_code='restarted', "
                "error_message='service restarted while pending', updated_at=? "
                "WHERE status='pending'", (self._stamp(),))
            self.recovered = cur.rowcount
            ready = {r["artifact_id"] for r in conn.execute(
                "SELECT artifact_id FROM artifacts WHERE status='ready'")}
        self._sweep_files(ready)
        return self.recovered

    def _sweep_files(self, keep: set[str]) -> None:
        """Remove ``files/*`` entries that do not belong to a ready row.

        Covers a crash between the rename in ``publish_ready`` and its commit
        (directory present, row not ready) and directories without any row.
        """
        for entry in list(self._files_root.iterdir()):
            if entry.name in keep and entry.is_dir() and not entry.is_symlink():
                continue
            if entry.is_symlink() or not entry.is_dir():
                entry.unlink(missing_ok=True)
            else:
                shutil.rmtree(entry, ignore_errors=True)

    def expire_pending(self, now: datetime | None = None) -> int:
        moment = now if now is not None else self._now()
        count = 0
        with self._tx() as conn:
            rows = conn.execute("SELECT artifact_id, created_at FROM artifacts "
                                "WHERE status='pending'").fetchall()
            for row in rows:
                if self._is_expired(row["created_at"], moment):
                    count += int(self._fail(conn, row["artifact_id"], "timeout",
                                            "pending timeout exceeded"))
        return count


__all__ = ["ArtifactExists", "ArtifactState", "ArtifactStore", "BatchConflict",
           "BatchRegistration", "ERROR_CODES", "check_artifact_id", "utc_now"]
