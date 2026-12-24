"""Provider result -> VizArtifactV1 (viz-service-owned fields) and artifact files.

Nothing here calls a provider or starts a render.  Module-level functions are pure
(``project``, ``scrub``, text parsers).  All file IO lives in ``ArtifactMaterializer``:
``materialize`` copies the produced files from the job directory into an empty
artifact directory, ``finalize`` does that and then projects, turning a
materialization failure into a ``render_failed`` record.

Scrubbing rule (``scrub``): ``file://`` URLs are replaced up to the next whitespace,
quote or bracket; an absolute path is replaced up to the end of its last segment;
a space is part of the path only inside a non-final segment (a space followed later
by ``/`` in the same run), so ``/tmp/a b/c.txt and more`` becomes ``<path> and more``.
Job directory names are replaced too.

Reference scan limits (documented, not handled): unquoted attributes, ``srcset`` and
CSS ``url()`` are not scanned; only the exact attributes ``src`` / ``href`` inside
quotes, outside HTML comments and inline ``<script>`` bodies.

Source of every field:

* ``aspect_ratio``: the artifact itself (svg ``viewBox`` or ``width``/``height``;
  Plotly figure ``layout.width``/``height``), else ``metadata`` keys, else 16/9.
* ``facts_used`` is always ``""`` and ``poster_url`` null until a provider supplies
  them (no provider does).
* ``capability`` / ``media_type`` / ``renderer``: the ``CategorySpec`` (single
  source of truth, no mapping table here).
* ``public_files_version``: ``metadata``; null until a provider supplies it.
* ``gate.problems``: ``RenderResult.findings``; when empty,
  the plain ``RenderResult.problems`` strings as ``{code: "legacy", message}``.
* ``render_failed`` vs ``gate_failed``: structured gate information on the failed
  result (findings, or problems, or ``error == "audit_failed"``, the static
  provider's audit failure) means ``gate_failed``; everything else (no files, run
  failure) is ``render_failed``.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import unquote

from viz_core.catalog import CategorySpec
from viz_core.render import RenderResult

ENTRY_FILE = "index.html"
DEFAULT_MAX_BYTES = 64 * 1024 * 1024
# Fallback aspect ratio (width / height) when neither the artifact nor the result
# carries one: 16/9.
_DEFAULT_ASPECT = round(16 / 9, 4)
_POSTER_NAMES = ("poster.png", "poster.jpg", "poster.jpeg", "poster.webp")
_GATE_ERRORS = ("audit_failed",)
_JOB_NAME_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
_FILE_URL_RE = re.compile(r"file://[^\s\"'<>()\[\]]*", re.IGNORECASE)
_ABS_PATH_RE = re.compile(r"(?<![\w:/.])/(?:[\w.\-+@~ ]+/)+[\w.\-+@~]*")
_REF_RE = re.compile(r"""(?<![\w-])(?:src|href)\s*=\s*["']([^"'#?]+)""", re.IGNORECASE)
_ATTR_RE = r"""(?<![\w-])%s\s*=\s*["']([^"']*)["']"""
_NUM_RE = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*(?:px)?\s*$")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
_MESSAGE_LIMIT = 2000
# Bounds for the figure scan: attempts and the JSON window per attempt.
_LAYOUT_ATTEMPTS = 32
_LAYOUT_WINDOW = 1 << 20
_SVG_HEAD = 4096


class MaterializeError(Exception):
    """The artifact files could not be produced; the message is client-safe."""


def scrub(text: str) -> str:
    """Remove file URLs, absolute paths and job directory names from client text."""
    text = _FILE_URL_RE.sub("<path>", str(text)[:_MESSAGE_LIMIT])
    text = _ABS_PATH_RE.sub("<path>", text)
    return _JOB_NAME_RE.sub("<job>", text)


def _ascii_lower(text: str) -> str:
    """ASCII-only lowering: keeps string indices equal to the original text."""
    return text.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                                        "abcdefghijklmnopqrstuvwxyz"))


def _positive_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)  # huge ints raise OverflowError
    except (OverflowError, ValueError, TypeError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _ratio(width: Any, height: Any) -> float | None:
    w, h = _positive_number(width), _positive_number(height)
    if w is None or h is None:
        return None
    ratio = w / h
    return round(ratio, 4) if math.isfinite(ratio) and ratio > 0 else None


def _aspect_from_metadata(meta: Mapping[str, Any]) -> float | None:
    direct = _positive_number(meta.get("aspect_ratio"))
    if direct is not None:
        return round(direct, 4)
    return _ratio(meta.get("width"), meta.get("height"))


# -- text parsers (pure, linear-time, bounded) --------------------------------


def _svg_head(text: str) -> str:
    start = _ascii_lower(text).find("<svg")
    if start < 0:
        return ""
    head = text[start:start + _SVG_HEAD]
    end = head.find(">")
    return head[:end + 1] if end >= 0 else ""


def _viewbox_ratio(head: str) -> float | None:
    box = re.search(_ATTR_RE % "viewBox", head)
    parts = re.split(r"[\s,]+", box.group(1).strip()) if box else []
    if len(parts) != 4:
        return None
    try:
        return _ratio(float(parts[2]), float(parts[3]))
    except ValueError:
        return None


def svg_aspect(text: str) -> float | None:
    """Aspect ratio of an svg: ``viewBox`` first, else numeric ``width``/``height``."""
    head = _svg_head(text)
    if not head:
        return None
    ratio = _viewbox_ratio(head)
    if ratio is not None:
        return ratio
    dims = []
    for name in ("width", "height"):
        found = re.search(_ATTR_RE % name, head)
        match = _NUM_RE.match(found.group(1)) if found else None
        dims.append(float(match.group(1)) if match else None)
    return _ratio(dims[0], dims[1])


def _decode_at(text: str, start: int) -> Any:
    """JSON value starting at ``start`` (window-bounded), or None on any parse error."""
    window = text[start:start + _LAYOUT_WINDOW]
    try:
        return json.JSONDecoder().raw_decode(window)
    except (ValueError, RecursionError):
        return None


def _skip_space(text: str, pos: int) -> int:
    while pos < len(text) and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _layout_object_starts(text: str) -> list[int]:
    """Offsets of ``{`` following ``"layout" :`` (bounded count, linear scan)."""
    starts: list[int] = []
    pos = text.find('"layout"')
    while pos >= 0 and len(starts) < _LAYOUT_ATTEMPTS:
        at = _skip_space(text, pos + len('"layout"'))
        if at < len(text) and text[at] == ":":
            at = _skip_space(text, at + 1)
            if at < len(text) and text[at] == "{":
                starts.append(at)
        pos = text.find('"layout"', pos + 1)
    return starts


def _newplot_layout_starts(text: str) -> list[int]:
    """Offsets of the third ``newPlot`` argument (id, data, layout), bounded."""
    starts: list[int] = []
    attempts = 0
    pos = text.find("newPlot(")
    while pos >= 0 and attempts < _LAYOUT_ATTEMPTS:
        attempts += 1  # failed attempts count too: the scan stays linear
        comma = text.find(",", pos)
        if comma >= 0:
            data_at = _skip_space(text, comma + 1)
            decoded = _decode_at(text, data_at) if text[data_at:data_at + 1] == "[" else None
            if decoded is not None:
                after = _skip_space(text, data_at + decoded[1])
                if text[after:after + 1] == ",":
                    starts.append(_skip_space(text, after + 1))
        pos = text.find("newPlot(", pos + 1)
    return starts


def html_aspect(text: str) -> float | None:
    """Aspect ratio from a Plotly figure's ``layout.width``/``height`` when both are set."""
    for start in _layout_object_starts(text) + _newplot_layout_starts(text):
        decoded = _decode_at(text, start) if text[start:start + 1] == "{" else None
        if decoded is not None and isinstance(decoded[0], dict):
            ratio = _ratio(decoded[0].get("width"), decoded[0].get("height"))
            if ratio is not None:
                return ratio
    return None


def _cut_between(text: str, lower: str, span: tuple[str, str], keep_tag: bool) -> str:
    """Remove ``opener..closer`` spans in one forward pass (str.find only: linear).

    ``keep_tag``: keep the opening tag (through its ``>``) and the closer, drop the
    body (used for ``<script>``).  An unclosed span is dropped to the end.
    """
    opener, closer = span
    out: list[str] = []
    pos = 0
    while True:
        start = lower.find(opener, pos)
        if start < 0:
            out.append(text[pos:])
            break
        if keep_tag:
            tag_end = lower.find(">", start)
            if tag_end < 0:
                out.append(text[pos:start])
                break
            out.append(text[pos:tag_end + 1])
            body = tag_end + 1
        else:
            out.append(text[pos:start])
            body = start + len(opener)
        stop = lower.find(closer, body)
        if stop < 0:
            break
        pos = stop if keep_tag else stop + len(closer)
    return "".join(out)


def strip_comments_and_scripts(text: str) -> str:
    """Drop HTML comments, then the bodies of inline ``<script>`` elements."""
    text = _cut_between(text, text, ("<!--", "-->"), keep_tag=False)
    return _cut_between(text, _ascii_lower(text), ("<script", "</script"), keep_tag=True)


def local_refs(text: str) -> list[str]:
    """Relative ``src``/``href`` values: not absolute, not a URL with a scheme."""
    refs: list[str] = []
    for ref in _REF_RE.findall(strip_comments_and_scripts(text)):
        ref = ref.strip()
        if ref and not ref.startswith(("/", "\\")) and not _SCHEME_RE.match(ref):
            refs.append(ref)
    return refs


# -- projection ---------------------------------------------------------------


def _gate_problems(result: RenderResult) -> list[dict[str, str]]:
    if result.findings:
        return [{"code": f.code, "message": scrub(f.message)} for f in result.findings]
    return [{"code": "legacy", "message": scrub(str(p))} for p in result.problems if str(p)]


def _optional_text(meta: Mapping[str, Any], key: str) -> str | None:
    value = meta.get(key)
    return scrub(value)[:200] if isinstance(value, str) and value.strip() else None


def _error_for(result: RenderResult, problems: Sequence[Mapping[str, str]]) -> dict[str, str]:
    code = "gate_failed" if problems or result.error in _GATE_ERRORS else "render_failed"
    message = result.message or result.error or "render failed"
    if result.error and result.message and result.error != result.message:
        message = "%s: %s" % (result.error, result.message)
    return {"code": code, "message": scrub(message)[:500]}


@dataclass(frozen=True)
class ProjectionOptions:
    """Per-artifact inputs of ``project`` besides the result and category."""

    artifact_id: str
    alt_text: str = ""
    # Relative paths returned by ``materialize``; selects the poster and requires
    # ``index.html`` for a ready record when non-empty.
    files: tuple[str, ...] = ()
    # From ``ArtifactMaterializer.artifact_aspect``; wins over result metadata.
    aspect_ratio: float | None = None


@dataclass(frozen=True)
class _Projector:
    result: RenderResult
    spec: CategorySpec
    options: ProjectionOptions

    def _failure(self, code: str, message: str) -> dict[str, Any]:
        record = self._record("failed", [])
        record["error"] = {"code": code, "message": scrub(message)[:500]}
        record["gate"]["ok"] = False
        return record

    def _record(self, status: str, problems: list[dict[str, str]]) -> dict[str, Any]:
        meta = self.result.metadata or {}
        opts = self.options
        aspect = opts.aspect_ratio or _aspect_from_metadata(meta) or _DEFAULT_ASPECT
        record: dict[str, Any] = {
            "artifact_id": opts.artifact_id, "source": "viz", "status": status,
            "error": None, "capability": self.spec.capability,
            "media_type": self.spec.media_type, "renderer": self.spec.renderer,
            "entry_url": ENTRY_FILE, "poster_url": self._poster(),
            "aspect_ratio": aspect, "alt_text": str(opts.alt_text or ""),
            "facts_used": scrub(str(meta.get("facts_used") or "")),
            "gate": {"ok": bool(self.result.ok), "problems": problems},
            "public_files_version": _optional_text(meta, "public_files_version"),
        }
        return record

    def _poster(self) -> str | None:
        return next((n for n in _POSTER_NAMES if n in self.options.files), None)

    def build(self) -> dict[str, Any]:
        result = self.result
        problems = _gate_problems(result)
        if not result.ok:
            record = self._record("failed", problems)
            record["error"] = _error_for(result, problems)
            return record
        files = self.options.files
        if files and ENTRY_FILE not in files:
            return self._failure("render_failed", "artifact has no index.html entry")
        return self._record("ready", problems)


def project(result: RenderResult, spec: CategorySpec,
            options: ProjectionOptions) -> dict[str, Any]:
    """The VizArtifactV1 fields owned by viz-service."""
    return _Projector(result, spec, options).build()


# -- file materialization (all file IO) ---------------------------------------


class _Copier:
    """Writes files into one destination, tracking size, written paths and created dirs."""

    def __init__(self, job_dir: Path, dest_dir: Path, max_bytes: int) -> None:
        self.job = Path(job_dir).resolve()
        self.dest = Path(dest_dir)
        self.max_bytes = int(max_bytes)
        self.total = 0
        self.files: list[Path] = []
        self.dirs: list[Path] = []
        self.written: list[str] = []

    def check_dest(self) -> None:
        dest = self.dest
        if dest.is_symlink():
            raise MaterializeError("destination is a symbolic link")
        if dest.exists():
            if not dest.is_dir():
                raise MaterializeError("destination is not a directory")
            if any(dest.iterdir()):
                raise MaterializeError("destination is not empty")

    def ensure_dir(self, path: Path) -> None:
        missing: list[Path] = []
        probe = path
        while not probe.exists() and not probe.is_symlink():
            missing.append(probe)
            probe = probe.parent
        for directory in reversed(missing):
            directory.mkdir()
            self.dirs.append(directory)

    def check_source(self, path: Path) -> Path:
        """A plain, non-symlink file inside the job directory (else MaterializeError)."""
        if path.is_symlink():
            raise MaterializeError("artifact contains a symbolic link")
        resolved = path.resolve()
        if self.job not in resolved.parents:
            raise MaterializeError("artifact file lies outside the job directory")
        if not resolved.is_file():
            raise MaterializeError("artifact file is not a regular file")
        return resolved

    def _account(self, size: int) -> None:
        self.total += size
        if self.total > self.max_bytes:
            raise MaterializeError("artifact exceeds the size limit (%d bytes)" % self.max_bytes)

    def _create(self, rel: str) -> int:
        target = self.dest / rel
        self.ensure_dir(target.parent)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o644)
        self.files.append(target)
        self.written.append(rel)
        return fd

    def copy(self, src: Path, rel: str) -> None:
        resolved = self.check_source(src)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        src_fd = os.open(resolved, flags)
        try:
            info = os.fstat(src_fd)
            if not stat.S_ISREG(info.st_mode):
                raise MaterializeError("artifact file is not a regular file")
            if info.st_nlink > 1:
                raise MaterializeError("artifact contains a hard-linked file")
            self._account(info.st_size)
            dst_fd = self._create(rel)
            with os.fdopen(src_fd, "rb", closefd=False) as reader, \
                    os.fdopen(dst_fd, "wb") as writer:
                shutil.copyfileobj(reader, writer)
        finally:
            os.close(src_fd)

    def write(self, rel: str, text: str) -> None:
        data = text.encode("utf-8")
        self._account(len(data))
        with os.fdopen(self._create(rel), "wb") as writer:
            writer.write(data)

    def rollback(self) -> None:
        for path in self.files:
            try:
                path.unlink()
            except OSError:
                pass
        for directory in reversed(self.dirs):
            try:
                directory.rmdir()
            except OSError:
                pass


def _svg_wrapper(title: str) -> str:
    safe = html.escape(title or "figure", quote=True)
    return ("<!doctype html>\n<html lang=\"zh\"><head><meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\n"
            "<title>%s</title>\n"
            "<style>html,body{margin:0}img{display:block;width:100%%;height:auto}</style>\n"
            "</head><body><img src=\"payload.svg\" alt=\"%s\"></body></html>\n" % (safe, safe))


def _media_of(result: RenderResult) -> str:
    media = str(result.media or "")
    if media in ("svg", "html"):
        return media
    artifact = (result.metadata or {}).get("artifact")
    filename = str(getattr(artifact, "filename", "") or "")
    return {"payload.svg": "svg", "payload.html": "html"}.get(filename, "")


@dataclass(frozen=True)
class FinalizeRequest:
    """Inputs of ``ArtifactMaterializer.finalize`` (parameter object)."""

    artifact_id: str
    alt_text: str
    job_dir: Path
    dest_dir: Path


class ArtifactMaterializer:
    """Copies render output into artifact directories; the only module code doing file IO."""

    def __init__(self, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.max_bytes = int(max_bytes)

    # -- reading back --------------------------------------------------------
    @staticmethod
    def artifact_aspect(dest_dir: str | Path) -> float | None:
        """Aspect ratio read from the materialized files; None when absent or unparsable."""
        dest = Path(dest_dir)
        try:
            svg = dest / "payload.svg"
            if svg.is_file():
                return svg_aspect(svg.read_text(encoding="utf-8", errors="replace"))
            entry = dest / ENTRY_FILE
            if entry.is_file():
                return html_aspect(entry.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ArithmeticError, ValueError, RecursionError):
            return None
        return None

    # -- payload copy ----------------------------------------------------
    def _copy_html_deps(self, copier: _Copier, source: Path, text: str) -> None:
        """Copy the same-job files the page references by relative path; a missing one fails."""
        seen: set[str] = set()
        for ref in local_refs(text):
            decoded = unquote(ref)
            if "\x00" in decoded:
                raise MaterializeError("artifact references an invalid path")
            rel = os.path.normpath(decoded).replace(os.sep, "/")
            if rel.startswith("../") or rel == ".." or Path(rel).is_absolute():
                raise MaterializeError("artifact references a file outside its directory")
            if rel in seen or rel in (ENTRY_FILE, "."):
                continue
            seen.add(rel)
            target = source.parent / rel
            if not (target.exists() or target.is_symlink()):
                raise MaterializeError("artifact references a missing file: %s"
                                       % scrub(ref)[:80])
            copier.copy(target, rel)

    def _copy_payload(self, copier: _Copier, job_dir: Path, result: RenderResult) -> None:
        media = _media_of(result)
        source = Path(job_dir) / ("payload." + media) if media else None
        if source is None or not (source.is_file() or source.is_symlink()):
            raise MaterializeError("render produced no artifact file")
        if media == "svg":
            # Reference (not inline) so the svg stays an inert image inside the page.
            copier.copy(source, "payload.svg")
            copier.write(ENTRY_FILE, _svg_wrapper(result.title))
            return
        copier.copy(source, ENTRY_FILE)
        text = (copier.dest / ENTRY_FILE).read_text(encoding="utf-8", errors="replace")
        self._copy_html_deps(copier, source, text)

    # -- public ----------------------------------------------------------------
    def materialize(self, result: RenderResult, dest_dir: str | Path, *,
                    job_dir: str | Path) -> list[str]:
        """Copy the render's files from ``job_dir`` into ``dest_dir``; return what was written.

        ``dest_dir`` must not exist or be an empty directory.  Raises
        ``MaterializeError`` for a missing/empty artifact, a symbolic link, a hard
        link, a path outside ``job_dir``, a non-empty destination or a total size
        above ``max_bytes``; files and directories created so far are removed.
        """
        copier = _Copier(Path(job_dir), Path(dest_dir), self.max_bytes)
        copier.check_dest()
        try:
            copier.ensure_dir(copier.dest)
            self._copy_payload(copier, Path(job_dir), result)
            entry = copier.dest / ENTRY_FILE
            if ENTRY_FILE not in copier.written or entry.stat().st_size == 0:
                raise MaterializeError("artifact has no index.html entry")
            return sorted(copier.written)
        except MaterializeError:
            copier.rollback()
            raise
        except OSError as exc:
            copier.rollback()
            raise MaterializeError("artifact files could not be copied (%s)"
                                   % type(exc).__name__) from exc

    def finalize(self, result: RenderResult, spec: CategorySpec,
                 request: FinalizeRequest) -> dict[str, Any]:
        """Materialize the files of a successful render, then project the record.

        A failed render is projected without touching files.  A materialization
        failure turns an ok result into a ``render_failed`` record.
        """
        base = ProjectionOptions(request.artifact_id, request.alt_text)
        if not result.ok:
            return project(result, spec, base)
        try:
            files = self.materialize(result, request.dest_dir, job_dir=request.job_dir)
        except MaterializeError as exc:
            record = project(result, spec, base)
            record.update(status="failed", poster_url=None,
                          error={"code": "render_failed", "message": scrub(str(exc))[:500]})
            record["gate"] = {**record["gate"], "ok": False}
            return record
        aspect = self.artifact_aspect(request.dest_dir)
        return project(result, spec, ProjectionOptions(
            request.artifact_id, request.alt_text, tuple(files), aspect))


__all__ = ["ArtifactMaterializer", "DEFAULT_MAX_BYTES", "ENTRY_FILE", "FinalizeRequest",
           "MaterializeError", "ProjectionOptions", "project", "scrub"]
