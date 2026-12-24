"""Serve the viz-static public files to the audit browser.

Products reference the public files by a path under `VIZ_STATIC_PUBLIC_BASE`
(`/viz-public/vizstatic/<version>/`). The audit loads a product with `page.set_content`, a page
without an origin, so that path cannot be resolved. `PublicFileRoutes` rewrites the public base in
the audit document to a fixed audit origin and answers requests to that origin from the local
public files, so a Plotly or mindmap product renders in the audit as it does behind viz-service.
"""

from __future__ import annotations

import mimetypes
from typing import Any

from viz_static.public_refs import default_bundle
from viz_static.publish import PublicAssetError
from viz_static.settings import Settings

AUDIT_ORIGIN = "http://viz-static.audit.invalid/"


class PublicFileRoutes:
    """Rewrites public URLs in an audit document and serves them from the local files."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings if settings is not None else Settings.from_env()

    def localize(self, html: str) -> str:
        """Replace the public base URL by the audit origin (no-op if the files are unavailable)."""
        try:
            base = self.settings.public_base(default_bundle().version)
        except PublicAssetError:
            return html
        return html.replace(base, AUDIT_ORIGIN) if base in html else html

    async def install(self, page: Any) -> None:
        await page.route(AUDIT_ORIGIN + "**", self._serve)

    async def _serve(self, route: Any) -> None:
        rel = route.request.url[len(AUDIT_ORIGIN):].split("?", 1)[0]
        path = default_bundle().sources.get(rel)
        if path is None:
            await route.fulfill(status=404, body="not found")
            return
        ctype = mimetypes.guess_type(rel)[0] or "text/plain"
        await route.fulfill(status=200, body=path.read_bytes(), content_type=ctype,
                            headers={"Access-Control-Allow-Origin": "*"})
