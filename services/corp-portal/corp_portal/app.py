"""FastAPI application factory for standalone corp-portal container."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from .config import PortalSettings, build_fernet
from .octop_client import OctopClient
from .oidc_bridge import OidcKeyPair, build_oidc_router
from .router import build_router
from .store import TemplateStore


def create_app(
    *,
    settings: PortalSettings | None = None,
    store: TemplateStore | None = None,
    octop: OctopClient | None = None,
    oidc_keypair: OidcKeyPair | None = None,
    dingtalk_exchanger: Any = None,
    mcp_exchanger: Any = None,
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

    app = FastAPI(title="Octop Corp Portal", version="0.2.0")

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(build_router(store=resolved_store, octop=resolved_octop))
    app.include_router(
        build_oidc_router(
            settings=cfg,
            store=resolved_store,
            keypair=oidc_keypair,
            dingtalk_exchanger=dingtalk_exchanger,
            mcp_exchanger=mcp_exchanger,
        )
    )
    return app


app = create_app()
