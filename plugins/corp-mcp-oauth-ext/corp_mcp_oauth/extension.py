"""Octop ``octop.extensions`` entry point for corp-mcp-oauth."""

from __future__ import annotations

from typing import Any

from octop.infra.extensions import PublicPaths

from .router import router


class CorpMcpOAuthExtension:
    """Mount admin-managed OAuth MCP template routes without patching Octop."""

    def configure_app(self, app: Any, server: Any) -> None:
        del server
        app.include_router(router)

    def public_paths(self) -> PublicPaths:
        # The HTML shell loads without JWT; all XHR calls send Bearer token.
        return PublicPaths(exact=("/api/corp/mcp-auth",))


extension = CorpMcpOAuthExtension()
