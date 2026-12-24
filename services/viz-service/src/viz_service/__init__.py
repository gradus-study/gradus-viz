"""viz-service —— thin protocol shell for the viz_render stack.

The service owns platform wiring only: FastAPI/MCP surfaces, request schema,
provider injection and diagnostics.  Rendering policy lives in the router and
provider packages under ``packages/``.
"""

__version__ = "0.2.0"
