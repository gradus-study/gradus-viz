"""Persistent artifact store (temp dirs, fake clock)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from viz_service.artifact_store import (ArtifactExists, ArtifactStore, BatchConflict,
                                        ERROR_CODES)
from viz_service.deps import Deps, build_deps
from viz_service.providers import ProviderBundle
from viz_service.settings import ServiceSettings
from viz_service.wiring import build_app

A, B, C = "a" * 32, "b" * 32, "c" * 32


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def store(tmp_path, clock):
    return ArtifactStore(tmp_path / "art", pending_timeout_s=100, clock=clock)


@pytest.mark.parametrize("bad", ["A" * 32, "a" * 31, "a" * 33, "../" + "a" * 29,
                                 "a" * 16 + "/" + "a" * 15, "..", "", "g" * 32])
def test_id_validation(store, bad):
    with pytest.raises(ValueError):
        store.register_batch("k", "h", [bad])
    for call in (store.get, store.files_dir, store.delete):
        with pytest.raises(ValueError):
            call(bad)


def test_register_first_creates_pending(store):
    reg = store.register_batch("k", "h", [A, B])
    assert reg.created and reg.artifact_ids == (A, B)
    for i in (A, B):
        assert store.get(i).status == "pending"


def test_replay_same_hash_returns_same_ids_no_new_rows(store):
    store.register_batch("k", "h", [A, B])
    store.mark_ready(A, {"x": 1})
    again = store.register_batch("k", "h", [C])
    assert not again.created and again.artifact_ids == (A, B)
    assert store.get(C) is None
    assert store.get(A).status == "ready"


def test_same_key_different_hash_conflicts(store):
    store.register_batch("k", "h", [A])
    with pytest.raises(BatchConflict):
        store.register_batch("k", "other", [A])


def test_existing_id_rolls_back_whole_batch(store):
    store.register_batch("k1", "h", [B])
    with pytest.raises(ArtifactExists):
        store.register_batch("k2", "h", [A, B, C])
    assert store.get(A) is None and store.get(C) is None
    again = store.register_batch("k2", "h", [A, C])  # key was not recorded
    assert again.created


def test_transitions_and_terminal_states(store):
    store.register_batch("k", "h", [A, B])
    assert store.mark_ready(A, {"title": "t", "n": [1]})
    s = store.get(A)
    assert s.status == "ready" and s.record == {"title": "t", "n": [1]}
    assert not store.mark_failed(A, "render_failed", "x")
    assert not store.mark_ready(A, {"y": 2})
    assert store.get(A).record == {"title": "t", "n": [1]}
    assert store.mark_failed(B, "gate_failed", "bad")
    f = store.get(B)
    assert (f.status, f.error_code, f.error_message) == ("failed", "gate_failed", "bad")
    assert not store.mark_ready(B, {})
    assert store.get(B).status == "failed"


def test_invalid_error_code_rejected(store):
    store.register_batch("k", "h", [A])
    with pytest.raises(ValueError):
        store.mark_failed(A, "boom", "x")
    assert store.get(A).status == "pending"
    assert set(ERROR_CODES) == {"timeout", "restarted", "queue_full", "render_failed",
                                "gate_failed", "batch_failed", "cancelled",
                                "invalid_category", "empty_facts"}


def test_timeout_via_get_and_expire(store, clock):
    store.register_batch("k", "h", [A, B])
    clock.advance(100)  # equal to the limit: not yet expired
    assert store.get(A).status == "pending"
    assert store.expire_pending(clock()) == 0
    clock.advance(1)
    s = store.get(A)
    assert (s.status, s.error_code) == ("failed", "timeout")
    assert store.expire_pending(clock()) == 1  # only B remains pending
    assert store.get(B).error_code == "timeout"
    assert store.expire_pending(clock()) == 0


def test_expired_pending_cannot_be_marked_ready(store, clock):
    store.register_batch("k", "h", [A])
    clock.advance(500)
    assert not store.mark_ready(A, {})
    assert store.get(A).error_code == "timeout"


def test_restart_marks_pending_as_restarted(tmp_path, clock):
    root = tmp_path / "art"
    first = ArtifactStore(root, clock=clock)
    first.register_batch("k", "h", [A, B])
    first.mark_ready(B, {"ok": True})
    second = ArtifactStore(root, clock=clock)
    assert second.recover_on_start() == 1
    s = second.get(A)
    assert (s.status, s.error_code) == ("failed", "restarted")
    assert second.get(B).status == "ready"
    assert second.register_batch("k", "h", [C]).artifact_ids == (A, B)


def test_restart_via_app_lifespan_and_status(tmp_path):
    root = tmp_path / "art"
    ArtifactStore(root).register_batch("k", "h", [A])
    deps = Deps(providers=ProviderBundle(),
                settings=ServiceSettings(auth_mode="off", artifact_root=str(root)),
                artifacts=ArtifactStore(root))
    with TestClient(build_app(deps)) as client:
        body = client.get("/").json()
    assert body["artifacts"] == {"available": True, "root": str(root), "recovered": 1}
    assert "files" not in body["artifacts"] and A not in str(body["artifacts"])
    assert deps.artifacts.get(A).error_code == "restarted"


def test_build_deps_constructs_store(tmp_path):
    deps = build_deps(env={"VIZ_SERVICE_AUTH": "off", "VIZ_WORKDIR": str(tmp_path / "jobs"),
                           "VIZ_ARTIFACT_ROOT": str(tmp_path / "art")})
    assert isinstance(deps.artifacts, ArtifactStore)
    assert not [e for e in deps.core_errors if e.startswith("artifacts:")]
    assert (tmp_path / "art" / "files").is_dir()


def test_build_deps_records_store_failure(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    deps = build_deps(env={"VIZ_SERVICE_AUTH": "off", "VIZ_WORKDIR": str(tmp_path / "jobs"),
                           "VIZ_ARTIFACT_ROOT": str(blocker / "sub")})
    assert deps.artifacts is None
    assert any(e.startswith("artifacts:") for e in deps.core_errors)


def test_status_without_store():
    deps = Deps(providers=ProviderBundle(), settings=ServiceSettings(auth_mode="off"))
    body = TestClient(build_app(deps)).get("/").json()
    assert body["artifacts"]["available"] is False


def test_delete_removes_row_and_files(store, tmp_path):
    store.register_batch("k", "h", [A])
    d = store.files_dir(A)
    (d / "sub").mkdir()
    (d / "sub" / "f.txt").write_text("x")
    assert store.delete(A)
    assert store.get(A) is None and not d.exists()
    assert not store.delete(A)


def test_delete_never_touches_outside_files(store, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    store.register_batch("k", "h", [A])
    store.files_dir(A).rmdir()
    (store.root / "files" / A).symlink_to(outside, target_is_directory=True)
    assert store.delete(A)
    assert (outside / "keep.txt").read_text() == "keep"
    assert not (store.root / "files" / A).exists()


# --- revision 1 ---------------------------------------------------------
def test_recover_failure_does_not_crash_startup(tmp_path):
    class Broken(ArtifactStore):
        def recover_on_start(self):
            raise RuntimeError("disk gone")

    root = tmp_path / "art"
    deps = Deps(providers=ProviderBundle(),
                settings=ServiceSettings(auth_mode="off", artifact_root=str(root)),
                artifacts=Broken(root))
    with TestClient(build_app(deps)) as client:
        body = client.get("/").json()
    assert body["artifacts"]["available"] is True
    assert "disk gone" in body["artifacts"]["error"]
    assert any("disk gone" in e for e in body["core_errors"])


def test_delete_keeps_batch_row(store):
    store.register_batch("k", "h", [A])
    assert store.delete(A)
    again = store.register_batch("k", "h", [B])
    assert not again.created and again.artifact_ids == (A,)
    assert store.get(A) is None


def test_naive_clock_rejected(tmp_path):
    naive = ArtifactStore(tmp_path / "art", clock=lambda: datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="UTC-aware"):
        naive.register_batch("k", "h", [A])


def test_files_dir_rejects_symlink_outside(store, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (store.root / "files" / A).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        store.files_dir(A)
    assert store.files_dir(B).parent == store.root / "files"


def test_rollback_failure_reraises_original(store, monkeypatch):
    import sqlite3

    class Conn:
        def execute(self, sql, *a):
            if sql == "ROLLBACK":
                raise sqlite3.OperationalError("rollback boom")
            return None

        def close(self):
            pass

    monkeypatch.setattr(store, "_connect", lambda: Conn())
    with pytest.raises(KeyError) as err:
        with store._tx():
            raise KeyError("original")
    assert isinstance(err.value.__cause__, sqlite3.OperationalError)


def test_empty_key_and_empty_ids_rejected(store):
    with pytest.raises(ValueError):
        store.register_batch("", "h", [A])
    with pytest.raises(ValueError):
        store.register_batch("k", "h", [])
    assert store.get(A) is None
