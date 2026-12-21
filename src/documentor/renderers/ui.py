"""Offline Swagger UI: pinned assets next to the specification. No service route is added."""
from __future__ import annotations

import html
from pathlib import Path

from ..config import ROOT, ConfigError

ASSETS = ROOT / "assets" / "swagger-ui"


def render(spec: dict, folder: str, title: str) -> dict[str, bytes]:
    files = {n: ASSETS / n for n in ("swagger-ui.css", "swagger-ui-bundle.js", "LICENSE", "VERSION")}
    if not all(p.exists() for p in files.values()):
        raise ConfigError("assets/swagger-ui is incomplete; restore it or set DOC_SWAGGER_UI=false")
    name = "swagger.json" if spec.get("swagger") else "openapi.json"
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{html.escape(title)} API</title>
<link rel="stylesheet" href="assets/swagger-ui.css"></head>
<body><noscript>This page needs JavaScript.</noscript><div id="ui"></div>
<script src="assets/swagger-ui-bundle.js"></script>
<script>
if (location.protocol === "file:") document.getElementById("ui").textContent = "Open this page with: documentor preview --repo <this repository>";
else SwaggerUIBundle({{ url: "{name}", dom_id: "#ui", validatorUrl: null, deepLinking: true, tryItOutEnabled: true }});
</script></body></html>
"""
    return {f"{folder}/index.html": page.encode()} | {f"{folder}/assets/{n}": p.read_bytes() for n, p in files.items()}
