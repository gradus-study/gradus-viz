"""POST /render/batch (accept at once, render in the background).

Fake provider/runtime only; every artifact root and job base is a temp directory
and the bearer token is a fake value.
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from viz_core.catalog import CategorySpec
from viz_core.jobs import JobStore
from viz_core.render import RenderResult

from viz_service.artifact_store import ArtifactStore
from viz_service import batch as batch_mod
from viz_service.batch import BatchRequestIn, BatchService, remaining_s, request_hash
from viz_service.deps import Deps, JobContextSource
from viz_service.providers import register_providers
from viz_service.settings import ServiceSettings
from viz_service.wiring import build_app

TOKEN = "fake-test-token"
AUTH = {"Authorization": "Bearer " + TOKEN}
SVG = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 4 3'><rect width='4' height='3'/></svg>"


def aid(n: int) -> str:
    return ("%032x" % n)


def _spec(category, channel, capability, media_type, renderer, template="", status="available"):
    return CategorySpec(
        category=category, title=category, applies=("x",), not_applies=(),
        facts_needed=("f",), example="e", channel=channel, capability=capability,
        media_type=media_type, renderer=renderer, status=status, template=template)


SPECS = (
    _spec("diagram", "diagram", "static", "image/svg+xml", "svg"),
    _spec("diagram", "engine", "static", "text/html", "html", template="mindmap"),
    _spec("chart", "chart", "static", "text/html", "html"),
    _spec("geogebra", "engine", "engine", "text/html", "html", status="planned"),
)


class FakeProvider:
    name = "fake"
    channels = ("diagram", "engine", "chart")

    def capabilities(self):
        return SPECS

    def batch_options(self, spec, *, what, facts, steps):
        """Extra options for diagram items that carry steps."""
        if spec.category != "diagram" or not steps:
            return {}
        return {"outline": {"idea": what, "steps": list(steps), "facts": facts}}


class FakeRuntime:
    """Writes the files a provider would; ``HANG`` in facts never finishes."""

    def __init__(self) -> None:
        self.calls: list = []
        self.active = 0
        self.peak = 0

    async def render(self, request, snapshot=None):
        self.calls.append(request)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            if "HANG" in request.facts:
                await asyncio.Event().wait()
            if "SLOW" in request.facts:
                await asyncio.sleep(0.15)
            return self._result(request)
        finally:
            self.active -= 1

    def _result(self, request) -> RenderResult:
        job = Path(self.jobs.resolve(request.jobid))
        channel = request.options["force_channel"]
        if channel == "diagram" and "MINDMAP" in request.facts:
            (job / "payload.html").write_text("<html><body>mind</body></html>")
            return RenderResult(ok=True, jobid=request.jobid, channel=channel,
                                media="html", name="mindmap")
        if channel == "diagram":
            (job / "payload.svg").write_text(SVG)
            return RenderResult(ok=True, jobid=request.jobid, channel=channel,
                                media="svg", name="diagram")
        (job / "payload.html").write_text("<html><body>chart</body></html>")
        return RenderResult(ok=True, jobid=request.jobid, channel=channel, media="html",
                            name=request.options.get("template", "line"))


class Env:
    def __init__(self, tmp: Path, **overrides) -> None:
        self.tmp = tmp
        values = dict(auth_mode="required", auth_token=TOKEN, artifact_root=str(tmp / "art"),
                      batch_max_items=3, batch_queue_depth=6,
                      pending_timeout_s=30.0)
        values.update(overrides)
        self.settings = ServiceSettings(**values)
        self.runtime = FakeRuntime()
        self.jobs = JobStore(base=tmp / "jobs")
        self.runtime.jobs = self.jobs
        self.store = ArtifactStore(self.settings.artifact_root,
                                   pending_timeout_s=self.settings.pending_timeout_s)
        self.deps = Deps(runtime=self.runtime, jobs=self.jobs,
                         context=JobContextSource(self.jobs),
                         providers=register_providers(FakeProvider()),
                         settings=self.settings, artifacts=self.store)

    def client(self) -> TestClient:
        return TestClient(build_app(self.deps), headers=AUTH)

    def wait(self, ids, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            states = [self.store.get(i) for i in ids]
            if all(s is not None and s.status != "pending" for s in states):
                return states
            time.sleep(0.02)
        raise AssertionError("still pending: %r" % [s.status for s in states])


def wait_until(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def staging_names(env):
    return sorted(p.name for p in (env.store.root / "staging").iterdir())


def item(n: int, category="chart", facts="a=1", **extra):
    base = {"key": "F%d" % n, "artifact_id": aid(n), "category": category,
            "what": "draw %d" % n, "facts": facts, "audience": "x"}
    base.update(extra)
    return base


def batch(items, key="t1:1", **extra):
    return {"idempotency_key": key, "session_id": "s", "turn_id": "t1",
            "owner": "u", "series_id": "ignored", "items": items, **extra}


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def test_a3_returns_pending_immediately_while_provider_hangs(env):
    with env.client() as c:
        started = time.time()
        r = c.post("/render/batch", json=batch([item(1, facts="HANG")]))
        assert time.time() - started < 2
        assert r.status_code == 202
        assert r.json() == {"items": [{"key": "F1", "artifact_id": aid(1),
                                       "status": "pending", "error": None}]}
        assert env.store.get(aid(1)).status == "pending"


def test_a4_item_errors_are_isolated(env):
    items = [item(1, category="nope"), item(2, facts="   "), item(3, category="geogebra"),
             ]
    with env.client() as c:
        r = c.post("/render/batch", json=batch(items))
        body = r.json()["items"]
        assert [(i["status"], i["error"]["code"]) for i in body] == [
            ("failed", "invalid_category"), ("failed", "empty_facts"),
            ("failed", "invalid_category")]
        r2 = c.post("/render/batch", json=batch([item(4), item(5, category="nope")], key="k2"))
        assert [i["status"] for i in r2.json()["items"]] == ["pending", "failed"]
        env.wait([aid(4)])
    assert env.store.get(aid(1)).error_code == "invalid_category"
    assert env.store.get(aid(2)).error_code == "empty_facts"
    assert env.store.get(aid(4)).status == "ready"
    assert env.store.get(aid(5)).status == "failed"


def test_success_item_is_ready_with_projected_record_and_files(env):
    with env.client() as c:
        c.post("/render/batch", json=batch(
            [item(1, "diagram", alt_text="alt!"), item(2, "chart")]))
        states = env.wait([aid(1), aid(2)])
    assert [s.status for s in states] == ["ready"] * 2
    svg, chart = (s.record for s in states)
    assert svg["media_type"] == "image/svg+xml" and svg["renderer"] == "svg"
    assert svg["alt_text"] == "alt!" and svg["aspect_ratio"] == pytest.approx(4 / 3, abs=1e-3)
    assert chart["alt_text"] == "draw 2" and chart["capability"] == "static"
    for n in (1, 2):
        folder = env.store.files_dir(aid(n))
        assert (folder / "index.html").is_file()
    assert (env.store.files_dir(aid(1)) / "payload.svg").is_file()


def test_alt_text_defaults_to_first_80_chars_of_what(env):
    long_what = "w" * 200
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, what=long_what)]))
        (state,) = env.wait([aid(1)])
    assert state.record["alt_text"] == "w" * 80


def test_template_declaration_matched_by_result_name(env):
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "diagram")]))
        env.wait([aid(1)])
    first = env.runtime.calls[0].options
    assert first["force_channel"] == "diagram" and "template" not in first
    assert env.store.get(aid(1)).record["renderer"] == "svg"


def test_template_spec_chosen_by_template_the_result_used(env):
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "diagram", facts="MINDMAP")]))
        (state,) = env.wait([aid(1)])
    assert state.record["media_type"] == "text/html" and state.record["renderer"] == "html"


def test_a5_replay_does_not_render_twice_and_conflicts(env):
    body = batch([item(1), item(2)])
    with env.client() as c:
        first = c.post("/render/batch", json=body)
        env.wait([aid(1), aid(2)])
        again = c.post("/render/batch", json=body)
        assert first.status_code == 202 and again.status_code == 200
        assert [i["status"] for i in again.json()["items"]] == ["ready", "ready"]
        assert len(env.runtime.calls) == 2
        # owner / turn are not part of the content
        same = dict(body, owner="other", turn_id="zzz", series_id="q")
        assert c.post("/render/batch", json=same).status_code == 200
        different = batch([item(1), item(2, facts="a=2")])
        r = c.post("/render/batch", json=different)
        assert r.status_code == 409 and r.json()["error"]["code"] == "batch_conflict"
        assert "items" not in r.json()
        clash = c.post("/render/batch", json=batch([item(2), item(9)], key="other"))
        assert clash.status_code == 409 and clash.json()["error"]["code"] == "artifact_conflict"
        assert len(env.runtime.calls) == 2
        # same artifact set and content under a new key is a replay as well
        assert c.post("/render/batch", json=dict(body, idempotency_key="new")).status_code == 200
        assert len(env.runtime.calls) == 2


def test_request_hash_ignores_owner_session_turn_series_audience():
    a = BatchRequestIn.model_validate(batch([item(1)]))
    b = BatchRequestIn.model_validate(
        batch([item(1, audience="zz")], owner="o2", session_id="s2", turn_id="t2"))
    assert request_hash(a) == request_hash(b)
    c = BatchRequestIn.model_validate(batch([item(1, steps="a\nb")]))
    d = BatchRequestIn.model_validate(batch([item(1, steps=["a", "b"])]))
    assert request_hash(c) == request_hash(d) != request_hash(a)


def test_a6_in_flight_limit_gives_queue_full(tmp_path):
    env = Env(tmp_path, batch_static_concurrency=1, batch_queue_depth=1)
    with env.client() as c:
        r = c.post("/render/batch", json=batch(
            [item(1, facts="HANG"), item(2, facts="HANG"), item(3, facts="HANG")]))
        body = r.json()["items"]
        assert [i["status"] for i in body] == ["pending", "pending", "failed"]
        assert body[2]["error"]["code"] == "queue_full"
        time.sleep(0.2)
        assert env.runtime.peak == 1 and len(env.runtime.calls) == 1
    assert env.store.get(aid(3)).error_code == "queue_full"


def test_a7_timeout_marks_failed_and_frees_the_slot(tmp_path):
    env = Env(tmp_path, batch_static_concurrency=2, batch_queue_depth=1, pending_timeout_s=0.2)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, facts="HANG"), item(2, facts="HANG")]))
        (s1, s2) = env.wait([aid(1), aid(2)])
        assert (s1.status, s1.error_code) == ("failed", "timeout")
        assert (s2.status, s2.error_code) == ("failed", "timeout")
        wait_until(lambda: c.app.state.batch.inflight == 0)
        r = c.post("/render/batch", json=batch([item(3)], key="later"))
        assert r.json()["items"][0]["status"] == "pending"
        env.wait([aid(3)])
    assert env.store.get(aid(3)).status == "ready"


def test_late_result_after_timeout_is_discarded_with_its_files(tmp_path):
    env = Env(tmp_path, pending_timeout_s=0.1)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "diagram", facts="SLOW")]))
        (state,) = env.wait([aid(1)])
        time.sleep(0.3)
    assert (state.status, state.error_code) == ("failed", "timeout")
    assert env.store.get(aid(1)).status == "failed"
    assert not (env.store.files_dir(aid(1)) / "index.html").exists()


def test_a8_shutdown_keeps_pending_and_restart_marks_restarted(tmp_path):
    env = Env(tmp_path)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, facts="HANG")]))
        time.sleep(0.1)
    assert env.store.get(aid(1)).status == "pending"
    again = Env(tmp_path)
    with again.client():
        pass
    state = again.store.get(aid(1))
    assert (state.status, state.error_code) == ("failed", "restarted")


def test_whole_request_rejections(env):
    with env.client() as c:
        def post(payload):
            r = c.post("/render/batch", json=payload)
            return r.status_code, r.json()

        status, body = post(batch([]))
        assert status == 400 and body["error"]["code"] == "invalid_request"
        status, body = post(batch([item(i) for i in range(1, 5)]))
        assert status == 400 and body["error"]["code"] == "too_many_items"
        assert "items" not in body
        status, body = post(batch([item(1), item(1)]))
        assert status == 400 and body["error"]["code"] == "invalid_request"
        status, body = post(batch([item(1), dict(item(2), key="F1")]))
        assert status == 400 and body["error"]["code"] == "invalid_request"
        status, body = post(batch([dict(item(1), artifact_id="XYZ")]))
        assert status == 400 and body["error"]["code"] == "invalid_request"
        status, body = post(batch([item(1)], idempotency_key=""))
        assert status == 400
        status, body = post(batch([item(1)], idempotency_key="k" * 201))
        assert status == 400 and body["error"]["code"] == "invalid_request"
        raw = c.post("/render/batch", content=b"not json",
                     headers={"Content-Type": "application/json"})
        assert raw.status_code == 400 and raw.json()["error"]["code"] == "invalid_request"
        assert env.runtime.calls == []


def test_unauthenticated_request_is_401(env):
    with TestClient(build_app(env.deps)) as c:
        assert c.post("/render/batch", json=batch([item(1)])).status_code == 401
        bad = c.post("/render/batch", json=batch([item(1)]),
                     headers={"Authorization": "Bearer wrong"})
        assert bad.status_code == 401


def test_steps_reach_the_provider_options(env):
    with env.client() as c:
        c.post("/render/batch", json=batch([
            item(1, "diagram", facts="f1", steps=["s1", "s2"]),
            item(2, "diagram", facts="f2", steps="only one"),
            item(3, "chart", facts="f3", steps=["ignored"])]))
        env.wait([aid(1), aid(2), aid(3)])
    by_brief = {r.brief: r for r in env.runtime.calls}
    one = by_brief["draw 1"].options
    assert one["force_channel"] == "diagram"
    assert one["outline"] == {"idea": "draw 1", "steps": ["s1", "s2"], "facts": "f1"}
    assert by_brief["draw 2"].options["outline"]["steps"] == ["only one"]
    assert "outline" not in by_brief["draw 3"].options
    assert by_brief["draw 3"].facts == "f3"


def test_clip_category_without_a_provider_is_invalid(env):
    with env.client() as c:
        r = c.post("/render/batch", json=batch([item(1, "clip", steps=["s1"])]))
    assert r.status_code == 202
    assert r.json()["items"][0]["error"]["code"] == "invalid_category"


def test_runtime_exception_becomes_render_failed_with_scrubbed_message(env):
    async def boom(request, snapshot=None):
        raise RuntimeError("died at /srv/secret/dir/file.py")
    env.runtime.render = boom
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1)]))
        (state,) = env.wait([aid(1)])
    assert (state.status, state.error_code) == ("failed", "render_failed")
    assert "/srv" not in state.error_message


def test_concurrency_semaphore_limits_parallel_renders(tmp_path):
    env = Env(tmp_path, batch_static_concurrency=1, batch_queue_depth=5)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, facts="SLOW"), item(2, facts="SLOW"),
                                            item(3, facts="SLOW")]))
        env.wait([aid(1), aid(2), aid(3)])
    assert env.runtime.peak == 1 and len(env.runtime.calls) == 3


# -- revision 1: staging/publish, deadline, registration failures, accounting ----------


class Gate:
    """Blocks ``ArtifactMaterializer.finalize`` / ``publish_ready`` on events."""

    def __init__(self, monkeypatch, env) -> None:
        self.in_finalize = threading.Event()
        self.release = threading.Event()
        self.published = threading.Event()
        self.after_publish_hold = threading.Event()
        real_finalize = batch_mod.ArtifactMaterializer.finalize
        real_publish = env.store.publish_ready
        gate = self

        def finalize(inner, result, spec, request):
            gate.in_finalize.set()
            assert gate.release.wait(10)
            return real_finalize(inner, result, spec, request)

        def publish(artifact_id, staging, record):
            try:
                return real_publish(artifact_id, staging, record)
            finally:
                gate.published.set()

        monkeypatch.setattr(batch_mod.ArtifactMaterializer, "finalize", finalize)
        monkeypatch.setattr(env.store, "publish_ready", publish)


def test_h2_worker_finishing_after_timeout_leaves_no_files(tmp_path, monkeypatch):
    env = Env(tmp_path, pending_timeout_s=0.2)
    gate = Gate(monkeypatch, env)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "diagram")]))
        assert gate.in_finalize.wait(5)
        (state,) = env.wait([aid(1)])
        assert (state.status, state.error_code) == ("failed", "timeout")
        gate.release.set()
        assert gate.published.wait(5)
        wait_until(lambda: staging_names(env) == [])
    assert env.store.get(aid(1)).error_code == "timeout"
    assert not (tmp_path / "art" / "files" / aid(1)).exists()


def test_h1_timeout_after_publish_keeps_ready_row_and_files(tmp_path, monkeypatch):
    env = Env(tmp_path, pending_timeout_s=30.0)
    hold = threading.Event()
    real_publish = env.store.publish_ready

    def publish(artifact_id, staging, record):
        done = real_publish(artifact_id, staging, record)
        hold.wait(10)  # the row is committed ready; the event loop times out now
        return done

    monkeypatch.setattr(env.store, "publish_ready", publish)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "diagram")]))
        wait_until(lambda: env.store.get(aid(1)).status == "ready")
        service = c.app.state.batch
        # the event-loop timeout branch while the thread is still inside publish
        assert env.store.mark_failed(aid(1), "timeout", "late") is False
        hold.set()
        wait_until(lambda: service.inflight == 0)
    state = env.store.get(aid(1))
    assert state.status == "ready"
    assert (tmp_path / "art" / "files" / aid(1) / "payload.svg").is_file()
    assert staging_names(env) == []


def test_h1_real_timeout_branch_never_touches_published_files(tmp_path, monkeypatch):
    env = Env(tmp_path, pending_timeout_s=0.3)
    hold = threading.Event()
    real_publish = env.store.publish_ready

    def publish(artifact_id, staging, record):
        done = real_publish(artifact_id, staging, record)
        hold.wait(10)
        return done

    monkeypatch.setattr(env.store, "publish_ready", publish)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "diagram")]))
        wait_until(lambda: env.store.get(aid(1)).status == "ready")
        time.sleep(0.5)  # the deadline passes while the thread is held after commit
        hold.set()
        wait_until(lambda: c.app.state.batch.inflight == 0)
    assert env.store.get(aid(1)).status == "ready"
    assert (tmp_path / "art" / "files" / aid(1) / "index.html").is_file()


def test_h2_shutdown_during_finalize_leaves_consistent_state(tmp_path, monkeypatch):
    env = Env(tmp_path)
    gate = Gate(monkeypatch, env)
    real_shutdown = BatchService.shutdown

    async def shutdown(self):
        await real_shutdown(self)
        gate.release.set()
        await asyncio.to_thread(gate.published.wait, 5)

    monkeypatch.setattr(BatchService, "shutdown", shutdown)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "diagram")]))
        assert gate.in_finalize.wait(5)
    wait_until(lambda: staging_names(env) == [])
    again = Env(tmp_path)
    with again.client():
        pass
    state = again.store.get(aid(1))
    folder = tmp_path / "art" / "files" / aid(1)
    assert staging_names(again) == []
    assert (state.status == "ready") == (folder / "index.html").exists()
    assert state.status in ("ready", "failed")


def test_store_late_publish_is_refused_and_recover_clears_staging(tmp_path):
    store = ArtifactStore(tmp_path / "art")
    store.register_batch("k", "h", [aid(1)])
    staging = store.new_staging(aid(1))
    (staging / "index.html").write_text("x")
    store.recover_on_start()  # row -> restarted, staging wiped
    assert not staging.exists()
    staging = store.new_staging(aid(1))
    assert store.publish_ready(aid(1), staging, {"a": 1}) is False
    assert staging.exists()  # the caller deletes it
    assert not (tmp_path / "art" / "files" / aid(1)).exists()
    assert store.get(aid(1)).error_code == "restarted"


def test_remaining_s_is_shared_deadline_and_never_negative():
    assert remaining_s(10.0, 9.5) == pytest.approx(0.5)
    assert remaining_s(10.0, 11.0) == 0.0


def test_m1_queued_item_does_not_get_a_fresh_timeout(tmp_path):
    env = Env(tmp_path, batch_static_concurrency=1, batch_queue_depth=3, pending_timeout_s=0.3)
    with env.client() as c:
        started = time.time()
        c.post("/render/batch", json=batch([item(1, facts="HANG"), item(2, facts="SLOW")]))
        env.wait([aid(1), aid(2)])
        wait_until(lambda: c.app.state.batch.inflight == 0)
        # the queued item never reached the render, and failed with the shared deadline
        assert time.time() - started < 1.5
    assert env.store.get(aid(2)).error_code == "timeout"
    assert len(env.runtime.calls) == 1


def test_m2_duplicate_declaration_fails_before_registration(tmp_path):
    env = Env(tmp_path)
    env.deps = Deps(**{**env.deps.__dict__,
                       "providers": register_providers(FakeProvider(), FakeProvider())})
    with env.client() as c:
        r = c.post("/render/batch", json=batch([item(1)]))
        assert r.status_code == 503 and r.json()["error"]["code"] == "catalog_unavailable"
    assert env.store.get(aid(1)) is None
    fixed = Env(tmp_path)
    with fixed.client() as c:
        assert c.post("/render/batch", json=batch([item(1)])).status_code == 202
        fixed.wait([aid(1)])
    assert fixed.store.get(aid(1)).status == "ready"


def test_m2_failure_after_registration_never_leaves_pending(env, monkeypatch):
    real = BatchService._admit
    calls = []

    async def flaky(self, job, view):
        calls.append(job.item.key)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return await real(self, job, view)

    monkeypatch.setattr(BatchService, "_admit", flaky)
    with env.client() as c:
        r = c.post("/render/batch", json=batch([item(1), item(2), item(3)]))
        assert r.status_code == 202
        body = r.json()["items"]
        env.wait([aid(1), aid(2), aid(3)])
    states = {n: env.store.get(aid(n)) for n in (1, 2, 3)}
    assert states[1].status == "ready"
    assert (states[2].status, states[2].error_code) == ("failed", "render_failed")
    assert (states[3].status, states[3].error_code) == ("failed", "render_failed")
    assert body[1]["status"] == "failed" and body[2]["status"] == "failed"


def test_l1_task_cancelled_before_first_step_releases_its_slot(env):
    async def scenario():
        service = BatchService(env.deps)
        from viz_service.batch import _Job, BatchItemIn
        job = _Job(0, BatchItemIn(**item(1)), (SPECS[2],), asyncio.get_running_loop().time() + 5)
        await service._admit(job, {})
        assert service.inflight == 1
        for task in list(service._tasks):
            task.cancel()  # before the task ever ran
        await asyncio.gather(*list(service._tasks), return_exceptions=True)
        await asyncio.sleep(0)
        return service.inflight

    assert asyncio.run(scenario()) == 0


def test_concurrent_identical_requests_render_once(env):
    async def scenario():
        service = BatchService(env.deps)
        body = batch([item(1), item(2)])
        results = await asyncio.gather(service.accept(body), service.accept(body))
        await asyncio.gather(*list(service._tasks))
        return sorted(code for code, _ in results)

    assert asyncio.run(scenario()) == [200, 202]
    assert len(env.runtime.calls) == 2
    assert env.store.get(aid(1)).status == "ready"


def test_blank_what_is_rejected_for_the_whole_request(env):
    with env.client() as c:
        r = c.post("/render/batch", json=batch([item(1, what="   ")]))
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
        assert env.store.get(aid(1)) is None


def test_catalog_is_built_once(env, monkeypatch):
    calls = []
    real = batch_mod.merge_catalog
    monkeypatch.setattr(batch_mod, "merge_catalog",
                        lambda providers: calls.append(1) or real(providers))
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1)], key="a"))
        c.post("/render/batch", json=batch([item(2)], key="b"))
        env.wait([aid(1), aid(2)])
    assert len(calls) == 1
