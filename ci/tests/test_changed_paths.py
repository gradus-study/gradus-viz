"""The path filter that decides whether a pull request runs the code checks.

Runs the real script with the rule written in the workflow, on a throwaway repository.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "changed-paths.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _rules() -> list[str]:
    line = re.search(r"run: bash \.github/scripts/changed-paths\.sh (.+)",
                     WORKFLOW.read_text(encoding="utf-8"))
    assert line
    return shlex.split(line.group(1))


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _filter(tmp_path: Path, changed: list[str]) -> str:
    base = tmp_path / "base"
    base.mkdir()
    _git(base, "init", "-q")
    _git(base, "commit", "-q", "--allow-empty", "-m", "base")
    sha = _git(base, "rev-parse", "HEAD")
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", str(base), str(work))
    for name in changed:
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "change")
    out = tmp_path / "out"
    subprocess.run(["bash", str(SCRIPT), *_rules()], cwd=work, check=True, capture_output=True,
                   env={**os.environ, "GITHUB_EVENT_NAME": "pull_request",
                        "BASE_SHA": sha, "GITHUB_OUTPUT": str(out)})
    return out.read_text(encoding="utf-8").strip()


@pytest.mark.parametrize(("changed", "expected"), [
    (["packages/viz-static/src/viz_static/prompts/roles/autofit/sp.md"], "code=true"),
    (["packages/viz-router/src/viz_router/router.py"], "code=true"),
    (["README.md", "packages/viz-static/src/viz_static/prompts/roles/autocode/sp.md"], "code=true"),
    (["README.md", "docs/CONTEXT.md", "packages/viz-static/README.md"], "code=false"),
    (["docs/architecture/page.html"], "code=false"),
])
def test_prompt_markdown_counts_as_code(tmp_path: Path, changed: list[str], expected: str) -> None:
    assert _filter(tmp_path, changed) == expected
