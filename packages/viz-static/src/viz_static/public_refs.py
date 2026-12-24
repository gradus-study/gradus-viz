"""Product rewriting for public files.

Plotly products are written with `to_html(include_plotlyjs='cdn')`. Plotly emits one exact tag
form for it (plotly 7.0.0, plotly.js 4.0.0, `plotly.io._html.to_html`):

    <script charset="utf-8" src="https://cdn.plot.ly/plotly-4.0.0.min.js"
            integrity="sha256-..." crossorigin="anonymous"></script>

(one line, attributes in this order). `PlotlyReferenceRewriter` replaces exactly that form with a
script tag that points at the public Plotly file. There is no loose fallback: a Plotly CDN tag of
another version or form, or any other Plotly CDN `<script src>` tag left after the rewrite, is an error
(text that only mentions the host is fine).
"""

from __future__ import annotations

import functools
import re

from .publish import PublicAssetError, PublicBundle
from .settings import Settings

# Any remaining Plotly CDN script tag (any form). Text that merely mentions the host is not a tag.
_ANY_CDN_TAG_RE = re.compile(r"<script\b[^>]*?\bsrc\s*=\s*[\"']?\s*(?:https?:)?//cdn\.plot\.ly/", re.IGNORECASE)
_CDN_TAG_RE = re.compile(
    r'<script charset="utf-8" src="https://cdn\.plot\.ly/plotly-(?P<ver>\d+\.\d+\.\d+)\.min\.js"'
    r' integrity="sha256-[A-Za-z0-9+/]+=*" crossorigin="anonymous"></script>')


class PlotlyReferenceRewriter:
    """Replaces Plotly CDN script tags in a product by the public Plotly file."""

    def __init__(self, settings: Settings | None = None, bundle: PublicBundle | None = None) -> None:
        self.settings = settings if settings is not None else Settings.from_env()
        self.bundle = bundle if bundle is not None else default_bundle()

    @property
    def url(self) -> str:
        """Public URL of the Plotly file of the current package version."""
        return self.settings.public_base(self.bundle.version) + self.bundle.plotly_name

    def tag(self) -> str:
        return f'<script charset="utf-8" src="{self.url}"></script>'

    def rewrite(self, html: str) -> str:
        expected = self.bundle.plotly_version
        for match in _CDN_TAG_RE.finditer(html):
            if match.group("ver") != expected:
                raise PublicAssetError(
                    f"产物引用 plotly.js {match.group('ver')}，公共文件是 {expected}：版本对不上")
        out = _CDN_TAG_RE.sub(lambda _m: self.tag(), html)
        if _ANY_CDN_TAG_RE.search(out):
            raise PublicAssetError("产物里有无法识别形式的 cdn.plot.ly 脚本标签（只接受 plotly 生成的标准标签）")
        return out


@functools.cache
def default_bundle() -> PublicBundle:
    """One shared bundle per process (hashing the 4 MB Plotly file once)."""
    return PublicBundle()
