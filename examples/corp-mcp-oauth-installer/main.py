"""Installer-only plugin: ``requires`` in plugin.yaml pulls in the corp-mcp-oauth
server extension. It registers no tools; restart Octop after install."""

from __future__ import annotations

from octop_harness.plugins import PluginContext


def setup(ctx: PluginContext) -> None:
    return None
