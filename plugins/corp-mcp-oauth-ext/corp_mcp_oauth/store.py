"""Encrypted storage for admin-managed OAuth MCP templates.

Templates live inside Octop's existing ``settings_repo`` (PostgreSQL or SQLite),
with ``client_secret`` sealed via ``octop.infra.crypto.fernet`` — zero schema
migrations and zero edits to Octop core code.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from octop.infra.crypto.fernet import open_text, seal_text

_SETTINGS_KEY = "corp.mcp_oauth.templates.v1"
_SECRET_PURPOSE = "corp_mcp_oauth_templates"
_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class OAuthMcpTemplate:
    """Admin-defined OAuth MCP template (no user tokens)."""

    server_name: str
    display_name: str
    url: str
    client_id: str = ""
    client_secret: str = ""
    scope: str = ""
    authorization_endpoint: str = ""
    token_endpoint: str = ""
    default_open: bool = True
    enabled: bool = True
    description: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "server_name": self.server_name,
            "display_name": self.display_name,
            "url": self.url,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": self.scope,
            "authorization_endpoint": self.authorization_endpoint,
            "token_endpoint": self.token_endpoint,
            "default_open": self.default_open,
            "enabled": self.enabled,
            "description": self.description,
        }

    def to_admin_dict(self) -> dict[str, Any]:
        """Serialized view for admins (masks client_secret)."""
        return {
            "server_name": self.server_name,
            "display_name": self.display_name,
            "url": self.url,
            "client_id": self.client_id,
            "client_secret_set": bool(self.client_secret),
            "scope": self.scope,
            "authorization_endpoint": self.authorization_endpoint,
            "token_endpoint": self.token_endpoint,
            "default_open": self.default_open,
            "enabled": self.enabled,
            "description": self.description,
        }

    def to_user_custom_mcp_spec(self) -> dict[str, Any]:
        """Build a per-user custom-mcp server spec (strictly private, no tokens)."""
        spec: dict[str, Any] = {
            "transport": "streamable_http",
            "url": self.url,
            "display_name": self.display_name or self.server_name,
            "enabled": self.enabled,
            "default_open": self.default_open,
            "shared": False,
            "visibility": "owner",
        }
        if self.client_id:
            oauth_client: dict[str, str] = {"client_id": self.client_id}
            if self.client_secret:
                oauth_client["client_secret"] = self.client_secret
            if self.scope:
                oauth_client["scope"] = self.scope
            if self.authorization_endpoint:
                oauth_client["authorization_endpoint"] = self.authorization_endpoint
            if self.token_endpoint:
                oauth_client["token_endpoint"] = self.token_endpoint
            spec["oauth_client"] = oauth_client
        return spec

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> OAuthMcpTemplate:
        name = str(raw.get("server_name") or "").strip()
        if not _SERVER_NAME_RE.match(name):
            raise ValueError("server_name must be 1-64 characters of letters, digits, '_' or '-'")
        url = str(raw.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        auth_ep = str(raw.get("authorization_endpoint") or "").strip()
        token_ep = str(raw.get("token_endpoint") or "").strip()
        if bool(auth_ep) != bool(token_ep):
            raise ValueError(
                "authorization_endpoint and token_endpoint must both be set or both empty"
            )
        client_id = str(raw.get("client_id") or "").strip()
        if (auth_ep or token_ep) and not client_id:
            raise ValueError("client_id is required when custom OAuth endpoints are specified")

        return cls(
            server_name=name,
            display_name=str(raw.get("display_name") or name).strip() or name,
            url=url,
            client_id=client_id,
            client_secret=str(raw.get("client_secret") or "").strip(),
            scope=str(raw.get("scope") or "").strip(),
            authorization_endpoint=auth_ep,
            token_endpoint=token_ep,
            default_open=bool(raw.get("default_open", True)),
            enabled=bool(raw.get("enabled", True)),
            description=str(raw.get("description") or "").strip(),
        )


class TemplateStore:
    """Persist encrypted OAuth MCP templates inside Octop's control-plane DB."""

    def __init__(self, *, settings_repo: Any, secret_repo: Any) -> None:
        self._settings = settings_repo
        self._secrets = secret_repo

    def _load_raw(self) -> dict[str, dict[str, Any]]:
        sealed = self._settings.get(_SETTINGS_KEY)
        if not sealed:
            return {}
        try:
            text = open_text(self._secrets, _SECRET_PURPOSE, sealed)
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def _save_raw(self, data: dict[str, dict[str, Any]]) -> None:
        payload = json.dumps(data, ensure_ascii=False)
        sealed = seal_text(self._secrets, _SECRET_PURPOSE, payload)
        self._settings.set(_SETTINGS_KEY, sealed)

    def list_all(self) -> list[OAuthMcpTemplate]:
        raw = self._load_raw()
        out: list[OAuthMcpTemplate] = []
        for item in raw.values():
            if isinstance(item, dict):
                try:
                    out.append(OAuthMcpTemplate.from_dict(item))
                except ValueError:
                    continue
        out.sort(key=lambda t: t.server_name)
        return out

    def get(self, server_name: str) -> OAuthMcpTemplate | None:
        raw = self._load_raw().get(server_name)
        if not isinstance(raw, dict):
            return None
        return OAuthMcpTemplate.from_dict(raw)

    def upsert(
        self, template: OAuthMcpTemplate, *, keep_existing_secret: bool = True
    ) -> OAuthMcpTemplate:
        data = self._load_raw()
        existing = data.get(template.server_name)
        if (
            keep_existing_secret
            and not template.client_secret
            and isinstance(existing, dict)
            and existing.get("client_secret")
        ):
            template = OAuthMcpTemplate(
                **{**template.to_storage_dict(), "client_secret": str(existing["client_secret"])}
            )
        data[template.server_name] = template.to_storage_dict()
        self._save_raw(data)
        return template

    def delete(self, server_name: str) -> bool:
        data = self._load_raw()
        if server_name not in data:
            return False
        del data[server_name]
        self._save_raw(data)
        return True
