#!/usr/bin/env python3
"""本仓的检查：一条命令跑完合并前要过的全部项目。

入口是 ``ci/run.sh``；本文件只做检查编排。输出：``<root>/.ci/results/<UTC 时间戳>/summary.json`` 与每项日志。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

TARGET_ORDER = ("root", "viz-core", "viz-router", "viz-static")
FAIL_LINE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)")
KNOWN_FILE = Path(__file__).resolve().parent / "known_failures.txt"
MAX_LISTED_FAILURES = 200
CONTAINER_VENV = "/opt/viz-venv/bin/python"
CONTAINER_BROWSERS = "/opt/ms-playwright"
USAGE = "usage: ci/run.sh [--root PATH] [--only TARGET[,TARGET]] [--base REF]"


class UsageError(RuntimeError):
    """参数或环境错误：退出码 2。"""


def _normalize_id(failure: str) -> str:
    """``tests/a/test_x.py::test_y`` 与 ``tests.a.test_x::test_y`` 视为同一用例。"""
    head, sep, tail = failure.strip().partition("::")
    head = head.replace("/", ".")
    if head.endswith(".py"):
        head = head[:-3]
    return f"{head}{sep}{tail}"


class CiSettings:
    """CI 配置的唯一入口：``os.environ`` 只在这里读。"""

    _TIMEOUT_DEFAULT = 1200

    def __init__(self, environ: dict[str, str] | None = None) -> None:
        self._env = os.environ if environ is None else environ

    def value(self, key: str, default: str = "") -> str:
        """空值等同未设置。"""
        return self._env.get(key) or default

    def int_value(self, key: str, default: int) -> int:
        raw = self.value(key).strip()
        return int(raw) if raw.isdigit() else default

    def snapshot(self) -> dict[str, str]:
        """子进程继承的环境变量副本。"""
        return dict(self._env)

    @property
    def jobs(self) -> int:
        return max(1, self.int_value("VIZ_CI_JOBS", 2))

    @property
    def in_container(self) -> bool:
        """容器里（CI 镜像 / Actions job）为真；此时用镜像自带的 Python 与浏览器。"""
        return self.value("VIZ_CI_IN_CONTAINER").lower() in ("1", "true", "yes", "on")

    def venv_python(self, root: Path) -> Path:
        explicit = self.value("VIZ_CI_PYTHON")
        if explicit:
            return Path(explicit)
        return Path(CONTAINER_VENV) if self.in_container else root / ".venv" / "bin" / "python"

    @property
    def timeout(self) -> int:
        return self.int_value("VIZ_CI_TIMEOUT", self._TIMEOUT_DEFAULT)

    @property
    def pw_browsers(self) -> Path:
        default = CONTAINER_BROWSERS if self.in_container else "~/.cache/ms-playwright"
        return Path(self.value("VIZ_CI_PW_BROWSERS", default)).expanduser()

    def browser_env(self) -> dict[str, str]:
        """浏览器测试需要的变量。"""
        return {"PLAYWRIGHT_BROWSERS_PATH": str(self.pw_browsers)}


@dataclass(frozen=True)
class RepoTarget:
    """一个被检查的目标：仓库根，或 ``packages/`` 下的一个包。"""

    name: str
    path: Path
    layout: str

    @property
    def is_git(self) -> bool:
        return (self.path / ".git").exists()

    @property
    def pyproject(self) -> Path:
        return self.path / "pyproject.toml"

    def source_roots(self, root: Path) -> list[Path]:
        if self.layout == "root":
            return [root / "services"]
        return [self.path / "src"]

    def pythonpath(self, root: Path) -> str:
        """根目标含服务与全部包的 ``src``；包目标只含自己、viz-core 与 viz-static。"""
        packages = root / "packages"
        if self.layout == "package":
            parts = [self.path / "src", packages / "viz-core" / "src",
                     packages / "viz-static" / "src", self.path / "tests"]
        else:
            parts = [root / "services" / "viz-service" / "src",
                     *sorted(packages.glob("*/src"))]
        return ":".join(str(p) for p in parts if p.is_dir())


@dataclass
class CheckContext:
    """一次运行共享的路径与参数。"""

    root: Path
    results_dir: Path
    base: str
    python: Path
    settings: CiSettings


@dataclass
class CheckResult:
    repo: str
    check: str
    status: str
    rc: int | None = None
    seconds: float = 0.0
    log: str = ""
    reason: str = ""
    failures: list[str] = field(default_factory=list)
    known: list[dict] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    failure_count: int = 0
    unknown_failure_count: int = 0
    failures_truncated: bool = False

    def record(self) -> dict:
        return {"repo": self.repo, "check": self.check, "status": self.status,
                "rc": self.rc, "seconds": round(self.seconds, 1), "log": self.log,
                "reason": self.reason, "failures": self.failures,
                "failure_count": self.failure_count,
                "unknown_failure_count": self.unknown_failure_count,
                "failures_truncated": self.failures_truncated,
                "known_failures": self.known, "commands": self.commands}


class KnownFailures:
    """``ci/known_failures.txt``：已登记、暂不计入整体失败的用例。

    每行 ``<repo> <test id> # <原因>``；``#`` 之前是数据，之后是给人看的说明。
    规则见文件头。
    """

    def __init__(self, path: Path = KNOWN_FILE) -> None:
        self.path = path
        self.entries = self._load()

    def _load(self) -> dict[str, dict[str, str]]:
        table: dict[str, dict[str, str]] = {}
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return table
        for raw in text.splitlines():
            data, _, reason = raw.partition("#")
            parts = data.split(None, 1)
            if len(parts) != 2:
                continue
            table.setdefault(parts[0], {})[_normalize_id(parts[1])] = reason.strip()
        return table

    def split(self, repo: str, failures: list[str]) -> tuple[list[dict], list[str]]:
        """返回（命中的已知失败，其余失败）；同一用例按规范化 id 去重，只列一次。"""
        known_table = self.entries.get(repo, {})
        hits: list[dict] = []
        seen: set[str] = set()
        unknown: list[str] = []
        for failure in failures:
            key = _normalize_id(failure)
            reason = known_table.get(key)
            if reason is None:
                unknown.append(failure)
            elif key not in seen:
                seen.add(key)
                hits.append({"test": failure, "reason": reason})
        return hits, unknown


class Check:
    """一项检查：给出命令、跳过原因与失败用例提取规则。"""

    name = ""

    def applies(self, target: RepoTarget, ctx: CheckContext) -> bool:
        return True

    def skip(self, target: RepoTarget, ctx: CheckContext) -> str | None:
        return None

    def cwd(self, target: RepoTarget, ctx: CheckContext) -> Path:
        return target.path

    def commands(self, target: RepoTarget, ctx: CheckContext) -> list[list[str]]:
        raise NotImplementedError

    def env(self, target: RepoTarget, ctx: CheckContext) -> dict[str, str]:
        return {}

    def failures(self, text: str) -> list[str]:
        return [m.group(1) for line in text.splitlines() if (m := FAIL_LINE.match(line))]

    def cleanup(self, target: RepoTarget, ctx: CheckContext) -> str:
        """运行后清理本项自己的临时产物；返回说明（空串 = 没清理）。"""
        return ""


class DiffCheck(Check):
    """用临时索引与对象目录对 ``merge-base(base, HEAD)`` 到当前完整工作树做
    ``git diff --check``（同时覆盖已提交改动、未提交修改与未跟踪新文件）。

    真实 ``.git`` 在容器内只读挂载，临时索引与对象目录写在 ``results_dir`` 下，
    真实 common dir 的 ``objects`` 通过 ``GIT_ALTERNATE_OBJECT_DIRECTORIES``
    提供只读访问；检查结束后由 :meth:`cleanup` 清理。
    只在仓库根跑一次，已覆盖 ``packages/``。
    """

    name = "git-diff-check"

    def applies(self, target: RepoTarget, ctx: CheckContext) -> bool:
        return target.layout == "root"

    def skip(self, target: RepoTarget, ctx: CheckContext) -> str | None:
        if not target.is_git:
            return "no git worktree"
        if self._git(target, "rev-parse", "--git-dir").returncode != 0:
            # worktree 的 .git 文件指向容器里没挂进来的 gitdir。
            return "git metadata unreachable"
        if not self._ref(target, ctx):
            return f"no base ref {ctx.base}"
        return None

    @staticmethod
    def _git(target: RepoTarget, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(target.path), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def _ref(self, target: RepoTarget, ctx: CheckContext) -> str:
        """``--base`` 先按原名找，再试 ``origin/<base>``（Actions 的检出只有远端分支）。"""
        for candidate in (ctx.base, f"origin/{ctx.base}"):
            resolved = self._git(target, "rev-parse", "--verify", "--quiet",
                                 f"{candidate}^{{commit}}")
            if resolved.returncode == 0:
                return candidate
        return ""

    def _scratch_dir(self, target: RepoTarget, ctx: CheckContext) -> Path:
        return ctx.results_dir / f"diff-check-{target.name}"

    def _merge_base(self, target: RepoTarget, ref: str) -> str:
        resolved = self._git(target, "merge-base", ref, "HEAD")
        if resolved.returncode == 0 and resolved.stdout.strip():
            return resolved.stdout.strip()
        return ref

    def _common_objects_dir(self, target: RepoTarget) -> str:
        for flag in ("--git-common-dir", "--git-dir"):
            resolved = self._git(target, "rev-parse", "--path-format=absolute", flag)
            if resolved.returncode == 0 and resolved.stdout.strip():
                return str(Path(resolved.stdout.strip()) / "objects")
        return ""

    def env(self, target: RepoTarget, ctx: CheckContext) -> dict[str, str]:
        scratch = self._scratch_dir(target, ctx)
        objs = scratch / "objects"
        index = scratch / "index"
        objs.mkdir(parents=True, exist_ok=True)
        if index.exists():
            index.unlink()
        extra = {
            "GIT_INDEX_FILE": str(index),
            "GIT_OBJECT_DIRECTORY": str(objs),
            "GIT_OPTIONAL_LOCKS": "0",
        }
        common_objs = self._common_objects_dir(target)
        if common_objs:
            existing = ctx.settings.value("GIT_ALTERNATE_OBJECT_DIRECTORIES")
            extra["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = (
                os.pathsep.join([common_objs, existing]) if existing else common_objs
            )
        return extra

    def commands(self, target: RepoTarget, ctx: CheckContext) -> list[list[str]]:
        ref = self._ref(target, ctx) or ctx.base
        base = self._merge_base(target, ref)
        return [
            ["git", "-C", str(target.path), "read-tree", "HEAD"],
            ["git", "-C", str(target.path), "status", "--porcelain", "-uall"],
            ["git", "-C", str(target.path), "add", "-A", "-N", "--", "."],
            ["git", "-C", str(target.path), "diff", "--check", base, "--", "."],
        ]

    def failures(self, text: str) -> list[str]:
        """只报 ``diff --check`` 输出的空白错误；status 输出仅作记录。"""
        return [line for line in text.splitlines()
                if ": trailing whitespace" in line or ": space before tab" in line]

    def cleanup(self, target: RepoTarget, ctx: CheckContext) -> str:
        scratch = self._scratch_dir(target, ctx)
        if scratch.exists():
            shutil.rmtree(scratch, ignore_errors=True)
        return ""


class CompileCheck(Check):
    """``python -m compileall -q``，字节码写到结果目录。"""

    name = "compileall"

    def commands(self, target: RepoTarget, ctx: CheckContext) -> list[list[str]]:
        roots = [str(p) for p in target.source_roots(ctx.root) if p.is_dir()]
        return [[str(ctx.python), "-m", "compileall", "-q", *roots]] if roots else []

    def skip(self, target: RepoTarget, ctx: CheckContext) -> str | None:
        if not any(p.is_dir() for p in target.source_roots(ctx.root)):
            return "no source directory"
        return None


class RuffCheck(Check):
    """只在目标里配了 ``[tool.ruff]`` 且 venv 有 ruff 时跑。"""

    name = "ruff"

    def skip(self, target: RepoTarget, ctx: CheckContext) -> str | None:
        if not target.pyproject.is_file():
            return "no pyproject.toml"
        text = target.pyproject.read_text(encoding="utf-8", errors="replace")
        if "[tool.ruff" not in text:
            return "no ruff config"
        if not (ctx.python.parent / "ruff").is_file():
            return "no ruff in venv"
        return None

    def commands(self, target: RepoTarget, ctx: CheckContext) -> list[list[str]]:
        return [[str(ctx.python.parent / "ruff"), "check", "."]]


class PytestCheck(Check):
    """各目标自己的 pytest 测试树。"""

    name = "pytest"

    def test_dirs(self, target: RepoTarget, ctx: CheckContext) -> list[Path]:
        if target.layout == "root":
            candidates = [target.path / "tests",
                          target.path / "services" / "viz-service" / "tests",
                          target.path / "ci" / "tests"]
        else:
            candidates = [target.path / "tests"]
        return [p for p in candidates if p.is_dir()]

    def skip(self, target: RepoTarget, ctx: CheckContext) -> str | None:
        if not self.test_dirs(target, ctx):
            return "no tests directory"
        return None

    def commands(self, target: RepoTarget, ctx: CheckContext) -> list[list[str]]:
        dirs = [str(p) for p in self.test_dirs(target, ctx)]
        return [[str(ctx.python), "-m", "pytest", "-q", "-rfEs",
                 "-p", "no:cacheprovider", *dirs]]


class Runner:
    """并行跑所有 (目标, 检查) 任务，每项单独超时并写日志。"""

    def __init__(self, ctx: CheckContext, targets: list[RepoTarget],
                 checks: list[Check], known: KnownFailures | None = None) -> None:
        self.ctx = ctx
        self.targets = targets
        self.checks = checks
        self.known = known or KnownFailures()

    def tasks(self) -> list[tuple[RepoTarget, Check]]:
        return [(t, c) for t in self.targets for c in self.checks
                if c.applies(t, self.ctx)]

    def base_env(self, target: RepoTarget, extra: dict[str, str]) -> dict[str, str]:
        env = self.ctx.settings.snapshot()
        env.update(self.ctx.settings.browser_env())
        env["PYTHONPATH"] = target.pythonpath(self.ctx.root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONWARNINGS"] = "ignore"
        env["PYTHONPYCACHEPREFIX"] = str(self.ctx.results_dir / "pycache")
        env.update(extra)
        return env

    def run(self) -> "Report":
        pairs = self.tasks()
        with ThreadPoolExecutor(max_workers=self.ctx.settings.jobs) as pool:
            results = list(pool.map(lambda pair: self._one(*pair), pairs))
        return Report(self.ctx, results)

    def _one(self, target: RepoTarget, check: Check) -> CheckResult:
        reason = check.skip(target, self.ctx)
        if reason is not None:
            return CheckResult(target.name, check.name, "skipped", reason=reason)
        commands = check.commands(target, self.ctx)
        result = CheckResult(target.name, check.name, "pass",
                             commands=[" ".join(c) for c in commands])
        result.log = str(self.ctx.results_dir / f"{target.name}__{check.name}.log")
        env = self.base_env(target, check.env(target, self.ctx))
        started = time.monotonic()
        deadline = started + self.ctx.settings.timeout
        with open(result.log, "w", encoding="utf-8") as log:
            log.write(f"# PYTHONPATH={env.get('PYTHONPATH', '')}\n")
            for cmd in commands:
                rc = self._run(cmd, check.cwd(target, self.ctx), env, log, deadline)
                result.rc = rc
                if rc != 0:
                    break
        result.seconds = time.monotonic() - started
        text = Path(result.log).read_text(encoding="utf-8", errors="replace")
        if result.rc not in (0, None):
            # known 判定用完整失败列表；截断只影响终端/summary 的列表字段。
            found = list(dict.fromkeys(check.failures(text)))
            result.failure_count = len(found)
            result.known, unknown = self.known.split(target.name, found)
            result.unknown_failure_count = len(unknown)
            result.failures_truncated = len(unknown) > MAX_LISTED_FAILURES
            result.failures = unknown[:MAX_LISTED_FAILURES]
            result.status = "known" if result.known and not unknown else "fail"
        note = check.cleanup(target, self.ctx)
        if note:
            with open(result.log, "a", encoding="utf-8") as log:
                log.write(f"{note}\n")
        return result

    def _run(self, cmd: list[str], cwd: Path, env: dict[str, str], log,
             deadline: float) -> int:
        """跑一条命令；整项检查共用一个超时预算。"""
        log.write(f"$ (cd {cwd} && {' '.join(cmd)})\n")
        log.flush()
        left = deadline - time.monotonic()
        if left <= 0:
            log.write("TIMEOUT before this command could start\n")
            return 124
        try:
            proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True, text=True)
        except OSError as exc:
            log.write(f"cannot start: {exc}\n")
            return 127
        try:
            rc = proc.wait(timeout=left)
        except subprocess.TimeoutExpired:
            self._kill(proc)
            log.write(f"TIMEOUT after {self.ctx.settings.timeout}s\n")
            return 124
        log.write(f"rc={rc}\n\n")
        log.flush()
        return rc

    @staticmethod
    def _kill(proc: subprocess.Popen) -> None:
        import os
        import signal

        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.wait()


class Report:
    """summary.json 与终端表格。"""

    def __init__(self, ctx: CheckContext, results: list[CheckResult]) -> None:
        self.ctx = ctx
        self.results = list(results)

    def exit_code(self) -> int:
        return 1 if any(r.status == "fail" for r in self.results) else 0

    def table(self) -> str:
        rows = [("repo", "check", "status", "rc", "secs", "note")]
        for r in self.results:
            note = r.reason or self._note(r)
            rows.append((r.repo, r.check, r.status, "-" if r.rc is None else str(r.rc),
                         f"{r.seconds:.1f}", note))
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
        return "\n".join("  ".join(cell.ljust(widths[i])
                                   for i, cell in enumerate(row)).rstrip()
                         for row in rows)

    @staticmethod
    def _note(result: CheckResult) -> str:
        parts = []
        if result.unknown_failure_count:
            note = f"{result.unknown_failure_count} failure(s)"
            if result.failures_truncated:
                note += f" (first {MAX_LISTED_FAILURES} listed)"
            parts.append(note)
        if result.known:
            parts.append(f"{len(result.known)} known")
        return ", ".join(parts)

    def known_lines(self) -> list[str]:
        """终端里单独列出的已知失败：``repo check test — 原因``。"""
        lines = []
        for r in self.results:
            for hit in r.known:
                reason = hit.get("reason") or "no reason recorded"
                lines.append(f"{r.repo} {r.check} {hit['test']} — {reason}")
        return lines

    def write(self) -> dict:
        payload = {"root": str(self.ctx.root),
                   "base": self.ctx.base,
                   "generated": _utc_stamp(),
                   "in_container": self.ctx.settings.in_container,
                   "exit_code": self.exit_code(),
                   "results": [r.record() for r in self.results]}
        path = self.ctx.results_dir / "summary.json"
        path.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
                        encoding="utf-8")
        payload["summary_path"] = str(path)
        return payload


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Args:
    """命令行参数：``--root`` / ``--only`` / ``--base``。

    所有参数错误都在构造时抛 :class:`UsageError`（退出码 2），并且早于结果目录
    的创建，免得一次拼写错误在 ``.ci/results`` 里留下空目录。
    """

    FLAGS = ("--root", "--only", "--base")

    def __init__(self, argv: list[str]) -> None:
        self.argv = argv
        self._values: dict[str, str] = {}
        self._parse()

    def _parse(self) -> None:
        index = 0
        while index < len(self.argv):
            flag = self.argv[index]
            if flag not in self.FLAGS:
                raise UsageError(f"unknown argument {flag!r}")
            if index + 1 >= len(self.argv):
                raise UsageError(f"{flag} needs a value")
            value = self.argv[index + 1]
            index += 2
            self._values[flag] = value

    def _value(self, flag: str, default: str) -> str:
        return self._values.get(flag, default)

    def repo_root(self) -> Path:
        default = Path(__file__).resolve().parents[1]
        return Path(self._value("--root", str(default))).resolve()

    def only(self) -> list[str]:
        raw = self._value("--only", "")
        names = [part.strip() for part in raw.split(",") if part.strip()]
        unknown = [n for n in names if n not in TARGET_ORDER]
        if unknown:
            raise UsageError(f"unknown target(s) {unknown}; "
                             f"known: {', '.join(TARGET_ORDER)}")
        return names or list(TARGET_ORDER)

    def base(self) -> str:
        return self._value("--base", "")

    def stamp(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def default_branch(root: Path) -> str:
    """``origin`` 的默认分支；没有远端信息时用 ``main``。"""
    found = subprocess.run(["git", "-C", str(root), "symbolic-ref", "--quiet", "--short",
                            "refs/remotes/origin/HEAD"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
    return found.stdout.strip() or "main"


def build_targets(root: Path, names: list[str]) -> list[RepoTarget]:
    """按 ``--only`` 给出的名字生成目标；目录缺失或为空是环境错误。"""
    targets = []
    for name in names:
        path = root if name == "root" else root / "packages" / name
        if not path.is_dir():
            raise UsageError(f"target {name} not found: {path}")
        if name != "root" and not (path / "src").is_dir():
            raise UsageError(f"target {name} has no src/: {path}")
        targets.append(RepoTarget(name, path, "root" if name == "root" else "package"))
    return targets


class CiMain:
    """命令行入口。"""

    def __init__(self, argv: list[str]) -> None:
        self.args = Args(argv)

    def context(self) -> CheckContext:
        root = self.args.repo_root()
        settings = CiSettings()
        python = settings.venv_python(root)
        if not python.is_file():
            raise UsageError(f"no python: {python} (create .venv from "
                             "ci/requirements.lock, or set VIZ_CI_PYTHON)")
        results = root / ".ci" / "results" / self.args.stamp()
        base = (self.args.base() or settings.value("GITHUB_BASE_REF")
                or default_branch(root))
        return CheckContext(root, results, base, python, settings)

    def run(self) -> int:
        ctx = self.context()
        targets = build_targets(ctx.root, self.args.only())
        try:
            ctx.results_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise UsageError(
                f"cannot create results dir {ctx.results_dir}: {exc}") from exc
        checks = [DiffCheck(), CompileCheck(), RuffCheck(), PytestCheck()]
        print(USAGE.split(": ", 1)[1])
        print(f"root={ctx.root} base={ctx.base} results={ctx.results_dir}")
        report = Runner(ctx, targets, checks).run()
        print(report.table())
        known = report.known_lines()
        if known:
            print()
            print("known failures (listed, not counted):")
            for line in known:
                print(f"  {line}")
        summary = report.write()
        print()
        print(f"summary: {summary['summary_path']}")
        failed = [r for r in report.results if r.status == "fail"]
        print("result: PASS" if not failed else f"result: FAIL ({len(failed)} item(s))")
        return report.exit_code()


if __name__ == "__main__":
    if {"-h", "--help"} & set(sys.argv[1:]):
        print(USAGE)
        sys.exit(0)
    try:
        sys.exit(CiMain(sys.argv[1:]).run())
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        sys.exit(2)
