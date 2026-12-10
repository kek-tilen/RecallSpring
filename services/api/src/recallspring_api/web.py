"""Serves the built web app (``apps/web/dist``) from the API origin, so cookies and CSRF stay same-origin.

Only first-party files from the build directory are served. Unknown non-API paths fall back to ``index.html``
so client-side routes survive a reload. Every web response carries a strict Content-Security-Policy.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from .config import get_settings
from .errors import ApiError

# blob: images are the learner's own Focus background, read from this browser's storage (never uploaded).
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; font-src 'self'; "
    "connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
BASE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        for name, value in BASE_HEADERS.items():
            response.headers.setdefault(name, value)
        if not request.url.path.startswith("/api/"):
            response.headers.setdefault("Content-Security-Policy", CSP)
            response.headers.setdefault("X-Frame-Options", "DENY")
        return response


def manifest(icon: str, name: str | None) -> dict[str, object]:
    """The installed app's manifest for this server's icon style ("teal" or "light") and name."""
    suffix = "" if icon == "teal" else "-light"
    name = name or "RecallSpring"
    icons = [
        {"src": f"/pwa{suffix}{kind}-{s}x{s}.png", "sizes": f"{s}x{s}", "type": "image/png", "purpose": purpose}
        for kind, purpose in (("", "any"), ("-maskable", "maskable"))
        for s in (192, 512)
    ]
    return {
        "name": name,
        "short_name": name,
        "description": "Your self-hosted study companion.",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#000000",
        "icons": icons,
    }


def install(app: FastAPI, dist: Path, api_prefix: str) -> bool:
    """Mount the SPA when it has been built. Returns False (API only) when there is no build."""
    app.add_middleware(SecurityHeaders)
    index = dist / "index.html"
    if not index.is_file():
        return False
    root = dist.resolve()

    # The icon and name belong to the server (RS_APP_ICON, RS_APP_NAME): read when the app is installed.
    @app.get("/manifest.webmanifest", include_in_schema=False)
    def web_manifest() -> Response:
        s = get_settings()
        return JSONResponse(
            manifest(s.app_icon_style, s.app_name),
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/apple-touch-icon.png", include_in_schema=False)
    def apple_touch_icon() -> Response:
        name = "apple-touch-icon.png" if get_settings().app_icon_style == "teal" else "apple-touch-icon-light.png"
        path = root / name
        if not path.is_file():
            raise ApiError(404, "not_found", "No such file.")
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> Response:
        if path.startswith(api_prefix.strip("/") + "/") or path == api_prefix.strip("/"):
            raise ApiError(404, "not_found", "No such API route.")
        candidate = (root / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return FileResponse(candidate, headers={"Cache-Control": cache})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return True
