"""Unit tests for the corp-mcp-oauth Octop server extension."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

EXT_ROOT = Path(__file__).resolve().parents[1]
if str(EXT_ROOT) not in sys.path:
    sys.path.insert(0, str(EXT_ROOT))

from corp_mcp_oauth.extension import extension  # noqa: E402
from corp_mcp_oauth.router import provision_template_for_user  # noqa: E402
from corp_mcp_oauth.store import OAuthMcpTemplate, TemplateStore  # noqa: E402


class _FakeKV:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def get_or_create(self, key: str, factory: Any) -> bytes:
        raw = self._data.get(key)
        if raw is None:
            created = factory()
            raw = created.decode("ascii") if isinstance(created, bytes) else str(created)
            self._data[key] = raw
        return raw.encode("ascii")


class _FakeConnectorService:
    def __init__(self) -> None:
        self.per_user: dict[int, dict[str, Any]] = {}

    def get_custom_servers(self, user_id: int) -> dict[str, Any]:
        return dict(self.per_user.get(user_id, {}))

    def put_custom_servers(self, user_id: int, servers: dict[str, Any]) -> dict[str, Any]:
        existing = self.per_user.get(user_id, {})
        merged: dict[str, Any] = {}
        for name, spec in servers.items():
            copy = dict(spec)
            # Mirror ConnectorService.put_custom_servers preserving existing user oauth tokens.
            if name in existing and "oauth" in existing[name] and "oauth" not in copy:
                copy["oauth"] = existing[name]["oauth"]
            merged[name] = copy
        self.per_user[user_id] = merged
        return merged


def test_template_store_encrypts_secret_and_preserves_on_blank_update() -> None:
    settings = _FakeKV()
    secrets = _FakeKV()
    store = TemplateStore(settings_repo=settings, secret_repo=secrets)

    tpl = OAuthMcpTemplate.from_dict(
        {
            "server_name": "test-oauth-mcp",
            "display_name": "内部研发 MCP",
            "url": "http://192.168.5.105:8095/mcp",
            "client_id": "test-octop-client",
            "client_secret": "super-secret",
            "authorization_endpoint": "http://192.168.5.105:8095/oauth/authorize",
            "token_endpoint": "http://192.168.5.105:8095/oauth/token",
        }
    )
    saved = store.upsert(tpl)
    assert saved.to_admin_dict()["client_secret_set"] is True
    assert "super-secret" not in (settings.get("corp.mcp_oauth.templates.v1") or "")

    # Update display_name without re-sending client_secret -> existing secret is kept.
    updated_input = OAuthMcpTemplate.from_dict(
        {
            "server_name": "test-oauth-mcp",
            "display_name": "内部研发服务 V2",
            "url": "http://192.168.5.105:8095/mcp",
            "client_id": "test-octop-client",
            "client_secret": "",
            "authorization_endpoint": "http://192.168.5.105:8095/oauth/authorize",
            "token_endpoint": "http://192.168.5.105:8095/oauth/token",
        }
    )
    updated = store.upsert(updated_input, keep_existing_secret=True)
    assert updated.display_name == "内部研发服务 V2"
    assert updated.client_secret == "super-secret"


def test_provision_template_isolates_per_user_and_preserves_tokens() -> None:
    svc = _FakeConnectorService()
    tpl = OAuthMcpTemplate.from_dict(
        {
            "server_name": "test-oauth-mcp",
            "display_name": "内部研发 MCP",
            "url": "http://192.168.5.105:8095/mcp",
            "client_id": "test-octop-client",
            "client_secret": "test-octop-secret",
            "authorization_endpoint": "http://192.168.5.105:8095/oauth/authorize",
            "token_endpoint": "http://192.168.5.105:8095/oauth/token",
        }
    )

    # Alice gets her own private copy (shared=False, visibility=owner)
    alice_servers = provision_template_for_user(svc, 10, tpl)
    assert alice_servers["test-oauth-mcp"]["shared"] is False
    assert alice_servers["test-oauth-mcp"]["visibility"] == "owner"
    assert alice_servers["test-oauth-mcp"]["oauth_client"]["client_id"] == "test-octop-client"

    # Simulate Alice completing OAuth
    svc.per_user[10]["test-oauth-mcp"]["oauth"] = {"access_token": "alice-token"}

    # Bob provisions independently and does NOT see Alice's token
    bob_servers = provision_template_for_user(svc, 20, tpl)
    assert "oauth" not in bob_servers["test-oauth-mcp"]

    # Re-provisioning Alice preserves Alice's existing OAuth token
    alice_again = provision_template_for_user(svc, 10, tpl)
    assert alice_again["test-oauth-mcp"]["oauth"]["access_token"] == "alice-token"


def test_validation_rejects_partial_endpoints_or_missing_client_id() -> None:
    with pytest.raises(ValueError, match="client_id is required"):
        OAuthMcpTemplate.from_dict(
            {
                "server_name": "bad",
                "url": "http://192.168.5.105:8095/mcp",
                "authorization_endpoint": "http://192.168.5.105:8095/oauth/authorize",
                "token_endpoint": "http://192.168.5.105:8095/oauth/token",
            }
        )

    with pytest.raises(ValueError, match="both be set"):
        OAuthMcpTemplate.from_dict(
            {
                "server_name": "bad2",
                "url": "http://192.168.5.105:8095/mcp",
                "client_id": "cid",
                "authorization_endpoint": "http://192.168.5.105:8095/oauth/authorize",
            }
        )


def test_extension_declares_public_portal_path() -> None:
    paths = extension.public_paths()
    assert "/api/corp/mcp-auth" in paths.exact
