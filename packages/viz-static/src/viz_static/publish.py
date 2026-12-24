"""Public files of viz-static: the version hash and the `python -m viz_static.publish <dir>` exporter.

Public files are shared by every job and are never copied into job directories. They are:

- `plotly-<plotly.js version>.min.js`, taken from the installed Python `plotly` package
  (`plotly/package_data/plotly.min.js`), not downloaded;
- `LICENSE-plotly.js.txt`: the plotly.js licence text (plotly.js npm tarball), next to the bundle;
- `markmap/*`: the vendored browser bundles of d3, markmap-view and markmap-lib with their
  licence files and `THIRD_PARTY_LICENSES.txt` (licences of every inlined library) (`viz_static/vendor/markmap`, provenance in `vendor/markmap/PROVENANCE.md`).

The export goes to `<dir>/<version>/` with a `manifest.json`. The version is the first 12 hex
digits of a sha256 over every sorted (relative path, content sha256) pair, so a deployed
directory is immutable per content and the URL can carry a long cache lifetime.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from functools import cached_property
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parent / "vendor"
MARKMAP_FILES = (
    "d3.min.js", "markmap-view.js", "markmap-lib.js",
    "LICENSE-d3", "LICENSE-markmap-view", "LICENSE-markmap-lib", "THIRD_PARTY_LICENSES.txt",
)
PLOTLY_LICENSE = "LICENSE-plotly.js.txt"      # plotly.js MIT text from the plotly.js 4.0.0 npm tarball
_BANNER_RE = re.compile(rb"plotly\.js v(\d+\.\d+\.\d+)")


class PublicAssetError(RuntimeError):
    """The public files cannot be built or a product does not match them."""


class PublicBundle:
    """The list, version and export of the public files."""

    def __init__(self, plotly_js: Path | None = None, vendor_dir: Path | None = None) -> None:
        self._plotly_js = plotly_js
        self.vendor_dir = vendor_dir if vendor_dir is not None else VENDOR_DIR

    @cached_property
    def plotly_path(self) -> Path:
        if self._plotly_js is not None:
            return self._plotly_js
        try:
            import plotly  # noqa: PLC0415  (render extra; imported on use)
        except ImportError as exc:
            raise PublicAssetError("plotly is not installed: cannot locate plotly.min.js") from exc
        return Path(plotly.__file__).resolve().parent / "package_data" / "plotly.min.js"

    @cached_property
    def plotly_version(self) -> str:
        """The plotly.js version read from the bundle banner."""
        with self.plotly_path.open("rb") as fh:
            head = fh.read(2048)
        match = _BANNER_RE.search(head)
        if match is None:
            raise PublicAssetError(f"no 'plotly.js vX.Y.Z' banner in {self.plotly_path}")
        return match.group(1).decode()

    @property
    def plotly_name(self) -> str:
        return f"plotly-{self.plotly_version}.min.js"

    @cached_property
    def sources(self) -> dict[str, Path]:
        """Published relative path -> source file, sorted by path."""
        found = {self.plotly_name: self.plotly_path}
        found[PLOTLY_LICENSE] = self.vendor_dir / PLOTLY_LICENSE
        for name in MARKMAP_FILES:
            found[f"markmap/{name}"] = self.vendor_dir / "markmap" / name
        for rel, path in found.items():
            if not path.is_file():
                raise PublicAssetError(f"missing public file {rel}: {path}")
        return dict(sorted(found.items()))

    @cached_property
    def hashes(self) -> dict[str, str]:
        return {rel: hashlib.sha256(path.read_bytes()).hexdigest()
                for rel, path in self.sources.items()}

    @cached_property
    def version(self) -> str:
        """First 12 hex digits of a hash over every (path, content hash) pair."""
        digest = hashlib.sha256()
        for rel, content in self.hashes.items():
            digest.update(f"{rel}\0{content}\n".encode())
        return digest.hexdigest()[:12]

    def manifest(self) -> dict[str, object]:
        return {
            "version": self.version,
            "plotly_js": self.plotly_version,
            "files": [{"path": rel, "sha256": sha} for rel, sha in self.hashes.items()],
        }

    def export(self, target: Path) -> Path:
        """Write the files and `manifest.json` to `<target>/<version>/`; returns that path."""
        out = Path(target) / self.version
        for rel, path in self.sources.items():
            dest = out / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes())
        (out / "manifest.json").write_text(
            json.dumps(self.manifest(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return out


class PublishCli:
    def run(self, argv: list[str]) -> int:
        if len(argv) != 1:
            print("usage: python -m viz_static.publish <target-dir>", file=sys.stderr)
            return 2
        bundle = PublicBundle()
        out = bundle.export(Path(argv[0]))
        print(f"{bundle.version} {out}")
        return 0


if __name__ == "__main__":
    raise SystemExit(PublishCli().run(sys.argv[1:]))
