"""FastAPI application factory for standalone corp-portal container."""

from __future__ import annotations

from fastapi import FastAPI

from .config import PortalSettings, build_fernet
from .octop_client import OctopClient
from .router import build_router
from .store import TemplateStore


def create_app(
    *,
    settings: PortalSettings | None = None,
    store: TemplateStore | None = None,
    octop: OctopClient | None = None,
) -> FastAPI:
    cfg = settings or PortalSettings.from_env()
    resolved_store = store or TemplateStore(
        database_url=cfg.database_url,
        fernet=build_fernet(cfg.secret_key),
    )
    resolved_octop = octop or OctopClient(
        base_url=cfg.octop_internal_url,
        timeout=cfg.request_timeout_sec,
    )

    app = FastAPI(title="Octop Corp Portal", version="0.1.0")

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(build_router(store=resolved_store, octop=resolved_octop))
    return app


app = create_app()
