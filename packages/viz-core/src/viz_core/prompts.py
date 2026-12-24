"""Deterministic prompt-asset loader shared by every package.

Precedence is explicit and deterministic:
  1. ``VIZ_PROMPTS_DIR`` entries (``os.pathsep`` separated), in listed order.
  2. The caller's package ``prompts/`` directory.

There is deliberately no cache of any kind (module-level or per instance):
every read opens the file, so callers can edit an asset (or a test can point
``VIZ_PROMPTS_DIR`` at a temp tree) and see the change on the next read.

Optional assets use ``read_text``/``read_json`` (a default when missing).
System prompts and Jev question sets use ``require_text``/``require_json`` or
``built``; a missing asset raises ``PromptMissing``.

Build-time assembled prompts live at ``prompts/build/<name>.md`` with
``prompts/build/VERSIONS.json`` next to them.  ``built`` reads only the
``builds.<name>.version`` field of that file::

    {"builds": {"<name>": {"version": "sb-4.0", ...}, ...}, ...}

Placeholders are ``{{name}}`` (an identifier: letters, digits, ``_``; no
spaces) and are replaced by ``PromptLoader.fill``.

Relative asset paths stay inside each search root: a path with a ``..``
segment, or one that would land outside the root, is never read (a miss for
``read_*``/``resolve``, ``PromptMissing`` for ``require_*``/``built``).  A
leading ``/`` is stripped as before, so ``/x`` means ``<root>/x``.  The check
is lexical, so a symlinked asset or directory inside a root still works.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence


def env_prompt_dirs(env: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    source = os.environ if env is None else env
    raw = str(source.get("VIZ_PROMPTS_DIR") or "").strip()
    if not raw:
        return ()
    return tuple(Path(part).expanduser() for part in raw.split(os.pathsep) if part.strip())


class PromptMissing(LookupError):
    """A required prompt asset (or its build version) was not found."""


@dataclass(frozen=True)
class PromptAsset:
    """One build-time assembled prompt as read at run time."""

    text: str
    version: str        # VERSIONS.json builds.<name>.version; "override" for an override dir
    sha256: str         # sha256 of the file bytes (``text`` is their UTF-8 decoding)
    source: str         # "override" | "package"


@dataclass(frozen=True)
class PromptLoader:
    """Resolve and read prompt assets; no cached state."""

    package_root: str | Path
    env: Mapping[str, str] | None = None

    BUILD_DIR = "build"
    VERSIONS_FILE = "VERSIONS.json"
    PLACEHOLDER = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")
    LOOSE_PLACEHOLDER = re.compile(r"\{\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\}")
    BUILD_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")

    def package_prompts(self) -> Path:
        return Path(self.package_root).expanduser() / "prompts"

    def search_paths(self) -> tuple[Path, ...]:
        return (*env_prompt_dirs(self.env), self.package_prompts())

    def locate(self, relative: str) -> tuple[Path, str] | None:
        """``(path, source)`` of the first match, source ``override``/``package``."""
        rel = str(relative or "").strip().lstrip("/")
        if not rel or ".." in Path(rel).parts:
            return None
        roots = self.search_paths()
        for index, root in enumerate(roots):
            candidate = root / rel
            inside = Path(os.path.normpath(candidate)).is_relative_to(os.path.normpath(root))
            if inside and candidate.is_file():
                return candidate, ("package" if index == len(roots) - 1 else "override")
        return None

    def resolve(self, relative: str) -> Path | None:
        found = self.locate(relative)
        return None if found is None else found[0]

    def read_text(self, relative: str, default: str = "") -> str:
        path = self.resolve(relative)
        if path is None:
            return default
        return path.read_text(encoding="utf-8")

    def read_json(self, relative: str, default: Any = None) -> Any:
        path = self.resolve(relative)
        if path is None:
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def require_text(self, relative: str) -> str:
        """Like ``read_text`` but a missing asset raises ``PromptMissing``."""
        return self._require(relative).read_text(encoding="utf-8")

    def require_json(self, relative: str) -> Any:
        """Like ``read_json`` but a missing asset raises ``PromptMissing``."""
        return json.loads(self._require(relative).read_text(encoding="utf-8"))

    def compose(self, parts: Sequence[str], *, sep: str = "\n\n") -> str:
        """Compose prompt fragments in the caller-specified deterministic order."""
        chunks = [self.read_text(part).strip() for part in parts]
        return sep.join(chunk for chunk in chunks if chunk)

    def built(self, name: str) -> PromptAsset:
        """Read ``prompts/build/<name>.md``.

        An override directory may replace the text; its version is then
        ``"override"``.  A package copy takes its version from the package's
        ``prompts/build/VERSIONS.json``; a missing file, entry or version
        raises ``PromptMissing`` (the build is incomplete).
        """
        if not isinstance(name, str) or not self.BUILD_NAME.fullmatch(name):
            raise ValueError(f"invalid build name: {name!r}")
        rel = f"{self.BUILD_DIR}/{name}.md"
        found = self.locate(rel)
        if found is None:
            raise PromptMissing(self._missing_message(rel))
        path, source = found
        raw = path.read_bytes()        # no newline translation: sha256 is of the file bytes
        version = "override" if source == "override" else self._package_version(name)
        return PromptAsset(text=raw.decode("utf-8"), version=version,
                           sha256=hashlib.sha256(raw).hexdigest(), source=source)

    @classmethod
    def fill(cls, text: str, variables: Mapping[str, Any]) -> str:
        """Replace every ``{{name}}`` with ``str(variables[name])`` in one pass.

        A placeholder whose name is not in ``variables`` raises ``ValueError``
        (all such names are listed).  Variables that the text does not use are
        ignored, so one variable set can serve several templates.  Substituted
        values are not scanned again.  An identifier with whitespace inside the
        braces (``{{ name }}``) is a malformed placeholder and raises
        ``ValueError``.  Brace runs that are not an identifier placeholder (for
        example ``{{0..9}}`` or JSON) are left as they are.
        """
        malformed = sorted({m.group(0) for m in cls.LOOSE_PLACEHOLDER.finditer(text)
                            if not cls.PLACEHOLDER.fullmatch(m.group(0))})
        if malformed:
            raise ValueError("malformed prompt placeholder(s): " + ", ".join(malformed))
        missing = sorted({m.group(1) for m in cls.PLACEHOLDER.finditer(text)
                          if m.group(1) not in variables})
        if missing:
            raise ValueError("unknown prompt placeholder(s): "
                             + ", ".join("{{%s}}" % name for name in missing))
        return cls.PLACEHOLDER.sub(lambda m: str(variables[m.group(1)]), text)

    def _require(self, relative: str) -> Path:
        path = self.resolve(relative)
        if path is None:
            raise PromptMissing(self._missing_message(relative))
        return path

    def _missing_message(self, relative: str) -> str:
        roots = ", ".join(str(root) for root in self.search_paths())
        return f"prompt asset missing: {relative} (searched: {roots})"

    def _package_version(self, name: str) -> str:
        path = self.package_prompts() / self.BUILD_DIR / self.VERSIONS_FILE
        if not path.is_file():
            raise PromptMissing(f"build versions missing: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise PromptMissing(f"build versions unreadable: {path}: {exc}") from exc
        builds = data.get("builds") if isinstance(data, Mapping) else None
        entry = builds.get(name) if isinstance(builds, Mapping) else None
        version = entry.get("version") if isinstance(entry, Mapping) else None
        if not isinstance(version, str) or not version:
            raise PromptMissing(f"no version for build {name!r} in {path}")
        return version


def load_text(package_root: str | Path, relative: str, *,
              env: Mapping[str, str] | None = None, default: str = "") -> str:
    return PromptLoader(package_root, env).read_text(relative, default)


def load_json(package_root: str | Path, relative: str, *,
              env: Mapping[str, str] | None = None, default: Any = None) -> Any:
    return PromptLoader(package_root, env).read_json(relative, default)
