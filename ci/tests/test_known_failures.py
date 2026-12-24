"""ci/runner.py 的 known 判定与截断。

不启动容器、不读仓内文件：临时目录里写一份 known_failures.txt，直接调用
``KnownFailures.split``；最后一个用例用 ``Runner`` 跑一条打印 251 行 FAILED 的
假命令，检查截断只影响列表、不影响判定，并核对 summary 里的总数。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

CI_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CI_DIR))

import runner  # noqa: E402


@pytest.fixture()
def known(tmp_path: Path) -> runner.KnownFailures:
    path = tmp_path / "known_failures.txt"
    path.write_text(
        "# test fixture\n"
        "viz-core tests.test_a::t # registered for the unit test\n",
        encoding="utf-8",
    )
    return runner.KnownFailures(path)


def test_registered_case_is_known_in_either_spelling(known: runner.KnownFailures) -> None:
    hits, unknown = known.split(
        "viz-core", ["tests/test_a.py::t", "tests.test_a::t", "tests/test_a.py::other"])
    assert [hit["test"] for hit in hits] == ["tests/test_a.py::t"]
    assert unknown == ["tests/test_a.py::other"]


def test_registration_is_per_target(known: runner.KnownFailures) -> None:
    hits, unknown = known.split("viz-router", ["tests/test_a.py::t"])
    assert hits == []
    assert unknown == ["tests/test_a.py::t"]


class _ManyFailures(runner.Check):
    """打印 250 条未登记 + 1 条已登记（已登记的在最后）后退出 1。"""

    name = "pytest"

    def commands(self, target: runner.RepoTarget,
                 ctx: runner.CheckContext) -> list[list[str]]:
        lines = [f"FAILED tests/test_a.py::test_unknown_{i:03d}"
                 for i in range(250)]
        lines.append("FAILED tests/test_a.py::t")
        script = ("import sys\n"
                  f"for line in {lines!r}:\n"
                  "    print(line)\n"
                  "sys.exit(1)\n")
        return [[sys.executable, "-c", script]]


def test_truncation_happens_after_known_split(
        tmp_path: Path, known: runner.KnownFailures) -> None:
    results = tmp_path / "results"
    results.mkdir()
    ctx = runner.CheckContext(
        root=tmp_path / "root", results_dir=results,
        base="dev", python=Path(sys.executable), settings=runner.CiSettings({}))
    target = runner.RepoTarget("viz-core", tmp_path / "pkg", "package")
    target.path.mkdir()
    report = runner.Runner(ctx, [target], [_ManyFailures()], known=known).run()

    assert report.exit_code() == 1
    payload = report.write()
    record = payload["results"][0]
    assert record["status"] == "fail"
    assert record["failure_count"] == 251
    assert record["unknown_failure_count"] == 250
    assert record["failures_truncated"] is True
    assert len(record["failures"]) == runner.MAX_LISTED_FAILURES
    assert [hit["test"] for hit in record["known_failures"]] == [
        "tests/test_a.py::t"]
