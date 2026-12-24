"""ci/runner.py::DiffCheck 的真实 git 仓库单元测试。

全部用例在 ``tmp_path`` 内用真实 ``git`` 与 ``git worktree add`` 验证，不使用 mock：
- 首次运行未跟踪新文件含行尾空格必须报错；
- 分支旧提交含行尾空格、工作树已修复但未提交时必须通过（解除修复死锁）；
- 分支旧提交含行尾空格、工作树只改了其他干净文件时仍须报出该旧错误；
- 主仓 ``.git`` 只读（模拟容器 ``:ro`` 挂载）且 ``dev`` 向前演进时，通过临时索引/对象
  目录与 ``merge-base`` 正确通过/失败并在结束后清理临时目录；
- ``.gitignore`` 忽略的未跟踪文件含行尾空格不被误报。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CI_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CI_DIR))

import runner  # noqa: E402


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> None:
    base_env = {
        "PATH": os.environ.get("PATH", ""),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    if env:
        base_env.update(env)
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        env=base_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _init_repo(repo: Path, initial_files: dict[str, str]) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "dev")
    _git(repo, "config", "user.name", "CI Test")
    _git(repo, "config", "user.email", "ci-test@example.com")
    _git(repo, "config", "commit.gpgsign", "false")
    for rel, content in initial_files.items():
        file_path = repo / rel
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")


def _run_diff_check(
    repo: Path,
    results_dir: Path,
    *,
    extra_env: dict[str, str] | None = None,
) -> tuple[runner.Report, runner.CheckResult]:
    results_dir.mkdir(parents=True, exist_ok=True)
    home_dir = results_dir.parent / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    env_map = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home_dir),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    if extra_env:
        env_map.update(extra_env)
    ctx = runner.CheckContext(
        root=repo,
        results_dir=results_dir,
        base="dev",
        python=Path(sys.executable),
        settings=runner.CiSettings(env_map),
    )
    target = runner.RepoTarget("root", repo, "root")
    known = runner.KnownFailures(results_dir / "empty_known.txt")
    report = runner.Runner(ctx, [target], [runner.DiffCheck()], known=known).run()
    diff_results = [r for r in report.results if r.check == "git-diff-check"]
    assert len(diff_results) == 1
    return report, diff_results[0]


def _set_readonly_tree(root: Path) -> None:
    for dirpath, _, filenames in os.walk(root, topdown=False):
        for fname in filenames:
            os.chmod(Path(dirpath) / fname, 0o444)
        os.chmod(dirpath, 0o555)


def _restore_writable_tree(root: Path) -> None:
    for dirpath, _, filenames in os.walk(root, topdown=True):
        os.chmod(dirpath, 0o755)
        for fname in filenames:
            os.chmod(Path(dirpath) / fname, 0o644)


def test_untracked_file_with_trailing_whitespace_fails(tmp_path: Path) -> None:
    """首次运行（HEAD == dev）时，未跟踪新文件含行尾空格必须被检出。"""
    repo = tmp_path / "repo"
    _init_repo(repo, {"base.txt": "clean\n"})
    untracked = repo / "nested" / "shot_F3.js"
    untracked.parent.mkdir(parents=True)
    untracked.write_text("const x = 1;   \n", encoding="utf-8")

    results_dir = tmp_path / "results"
    report, result = _run_diff_check(repo, results_dir)

    assert report.exit_code() == 1
    assert result.status == "fail"
    assert any(
        "nested/shot_F3.js" in line and "trailing whitespace" in line
        for line in result.failures
    )
    log_text = Path(result.log).read_text(encoding="utf-8")
    assert "?? nested/shot_F3.js" in log_text
    assert not (results_dir / "diff-check-root").exists()


def test_worktree_fix_resolves_committed_trailing_whitespace_deadlock(
    tmp_path: Path,
) -> None:
    """旧提交引入行尾空格、工作树已修复但未提交时必须通过（解除修复死锁）。"""
    repo = tmp_path / "repo"
    _init_repo(repo, {"base.txt": "clean\n"})
    _git(repo, "checkout", "-b", "feat/deadlock")
    bad_file = repo / "module.py"
    bad_file.write_text("value = 42   \n", encoding="utf-8")
    _git(repo, "add", "module.py")
    _git(repo, "commit", "-m", "commit with trailing whitespace")

    # 仅在工作树修复，不提交
    bad_file.write_text("value = 42\n", encoding="utf-8")

    results_dir = tmp_path / "results"
    report, result = _run_diff_check(repo, results_dir)

    assert report.exit_code() == 0
    assert result.status == "pass"
    assert result.rc == 0
    assert result.failures == []
    log_text = Path(result.log).read_text(encoding="utf-8")
    assert " M module.py" in log_text
    assert not (results_dir / "diff-check-root").exists()


def test_committed_trailing_whitespace_still_fails_when_other_file_edited(
    tmp_path: Path,
) -> None:
    """旧提交含行尾空格、工作树只改了其他干净文件时，不得漏检该旧错误。"""
    repo = tmp_path / "repo"
    _init_repo(repo, {"base.txt": "clean\n"})
    _git(repo, "checkout", "-b", "feat/unfixed")
    (repo / "bad.txt").write_text("still dirty  \n", encoding="utf-8")
    _git(repo, "add", "bad.txt")
    _git(repo, "commit", "-m", "add dirty file")

    # 工作树只改/新增干净文件，未修 bad.txt
    (repo / "base.txt").write_text("clean updated\n", encoding="utf-8")
    (repo / "ok.txt").write_text("new clean file\n", encoding="utf-8")

    results_dir = tmp_path / "results"
    report, result = _run_diff_check(repo, results_dir)

    assert report.exit_code() == 1
    assert result.status == "fail"
    assert any(
        "bad.txt" in line and "trailing whitespace" in line
        for line in result.failures
    )
    assert not any("ok.txt" in line for line in result.failures)
    assert not (results_dir / "diff-check-root").exists()


def test_readonly_git_worktree_with_advanced_dev_and_cleanup(tmp_path: Path) -> None:
    """只读 .git（模拟容器 :ro 挂载）+ dev 向前演进，验证 merge-base 与 cleanup。"""
    main_repo = tmp_path / "main"
    # legacy.txt 在分叉前就带有行尾空格；后续 dev 修复它，若误用 dev 而非 merge-base 会反向误报
    _init_repo(main_repo, {"legacy.txt": "old trailing   \n", "base.txt": "v1\n"})

    wt_path = tmp_path / "wt-feat"
    _git(main_repo, "worktree", "add", "-b", "feat/ro-check", str(wt_path), "dev")

    # dev 在拉出功能分支后继续向前演进
    (main_repo / "legacy.txt").write_text("old trailing\n", encoding="utf-8")
    (main_repo / "dev_only.txt").write_text("advanced on dev\n", encoding="utf-8")
    _git(main_repo, "add", "legacy.txt", "dev_only.txt")
    _git(main_repo, "commit", "-m", "advance dev after branch point")

    # 功能分支提交一个干净文件
    (wt_path / "feat.txt").write_text("clean feature\n", encoding="utf-8")
    _git(wt_path, "add", "feat.txt")
    _git(wt_path, "commit", "-m", "add clean feature")

    git_dir = main_repo / ".git"
    _set_readonly_tree(git_dir)
    try:
        # 1) 干净工作树在只读 .git 下通过，且临时目录已清理
        results_clean = tmp_path / "results-clean"
        report_clean, result_clean = _run_diff_check(wt_path, results_clean)
        assert report_clean.exit_code() == 0
        assert result_clean.status == "pass"
        assert result_clean.rc == 0
        assert result_clean.failures == []
        assert not (results_clean / "diff-check-root").exists()

        # 2) 工作树加入未跟踪脏文件，只读 .git 下不会因写对象报 rc=128，而是准确报空白错
        (wt_path / "untracked_dirty.txt").write_text("bad tail   \n", encoding="utf-8")
        results_dirty = tmp_path / "results-dirty"
        report_dirty, result_dirty = _run_diff_check(wt_path, results_dirty)
        assert report_dirty.exit_code() == 1
        assert result_dirty.status == "fail"
        assert result_dirty.rc == 2
        assert any(
            "untracked_dirty.txt" in line and "trailing whitespace" in line
            for line in result_dirty.failures
        )
        log_text = Path(result_dirty.log).read_text(encoding="utf-8")
        assert "?? untracked_dirty.txt" in log_text
        assert not (results_dirty / "diff-check-root").exists()
    finally:
        _restore_writable_tree(git_dir)


def test_gitignored_untracked_file_with_trailing_whitespace_passes(
    tmp_path: Path,
) -> None:
    """被 .gitignore 忽略的未跟踪文件含行尾空格时不纳入检查。"""
    repo = tmp_path / "repo"
    _init_repo(repo, {".gitignore": "ignored.txt\nbuild/\n", "base.txt": "clean\n"})

    (repo / "ignored.txt").write_text("ignored trailing   \n", encoding="utf-8")
    build_dir = repo / "build"
    build_dir.mkdir()
    (build_dir / "artifact.log").write_text("also ignored   \n", encoding="utf-8")

    results_dir = tmp_path / "results"
    report, result = _run_diff_check(repo, results_dir)

    assert report.exit_code() == 0
    assert result.status == "pass"
    assert result.rc == 0
    assert result.failures == []
    assert not (results_dir / "diff-check-root").exists()


def test_env_preserves_existing_alternate_object_directories(tmp_path: Path) -> None:
    """已有 GIT_ALTERNATE_OBJECT_DIRECTORIES 时与真实 common objects 以 os.pathsep 拼接。"""
    repo = tmp_path / "repo"
    _init_repo(repo, {"base.txt": "clean\n"})
    extra_alt = str(tmp_path / "extra-objects")
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    ctx = runner.CheckContext(
        root=repo,
        results_dir=results_dir,
        base="dev",
        python=Path(sys.executable),
        settings=runner.CiSettings(
            {
                "PATH": os.environ.get("PATH", ""),
                "GIT_ALTERNATE_OBJECT_DIRECTORIES": extra_alt,
            }
        ),
    )
    target = runner.RepoTarget("root", repo, "root")
    check = runner.DiffCheck()
    env = check.env(target, ctx)
    expected_common = str((repo / ".git" / "objects").resolve())
    assert env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] == os.pathsep.join(
        [expected_common, extra_alt]
    )
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    assert Path(env["GIT_OBJECT_DIRECTORY"]).is_dir()
    check.cleanup(target, ctx)
    assert not (results_dir / "diff-check-root").exists()
