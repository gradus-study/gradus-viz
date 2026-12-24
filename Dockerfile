# gradus-viz service image: protocol shell plus the provider packages.
#
# One process, two surfaces: FastAPI (OpenAPI) + FastMCP (streamable-http) on
# port 8000. Packages live under packages/*/src and are
# added to PYTHONPATH.
FROM python:3.13-slim-bookworm

# Another package index, for example a nearby mirror: --build-arg PIP_INDEX_URL=...
ARG PIP_INDEX_URL=https://pypi.org/simple/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIZ_PORT=8000 \
    VIZ_WORKDIR=/var/lib/viz/jobs \
    XDG_CACHE_HOME=/var/lib/viz/cache \
    VIZ_FILE_SOURCE=db \
    OWUI_DB_PATH=/owui-db/webui.db \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    VIZ_PROMPTS_DIR=/app/config/prompts \
    PYTHONPATH=/app/services/viz-service/src:/app/packages/viz-core/src:/app/packages/viz-router/src:/app/packages/viz-static/src

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends graphviz librsvg2-bin \
    && rm -rf /var/lib/apt/lists/* \
    && dot -V \
    && rsvg-convert --version

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
    && python -c "import fastapi, uvicorn, mcp, plotly, schemdraw; print('deps ok')"

# Chromium for the static audit probes. Keep it in its own layer so source
# changes do not reinstall the browser.
RUN python -m playwright install --with-deps chromium \
    && python -c "from playwright.sync_api import sync_playwright as sp; \
p = sp().start(); b = p.chromium.launch(args=['--no-sandbox'], channel='chromium'); \
print('chromium ok:', b.version); b.close(); p.stop()"

# Packages, service source and root configuration.
COPY packages /app/packages
COPY services/viz-service/src /app/services/viz-service/src
COPY config /app/config

RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /var/lib/viz/jobs /var/lib/viz/cache \
    && chown -R appuser:appuser /app /var/lib/viz
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4).status==200 else 1)"

CMD ["python", "-m", "uvicorn", "viz_service.main:api", "--host", "0.0.0.0", "--port", "8000"]
