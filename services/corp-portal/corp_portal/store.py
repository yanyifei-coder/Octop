"""Encrypted template and DingTalk-exchanged MCP token storage (PostgreSQL & SQLite)."""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_DDL_TEMPLATES_SQL = """
CREATE TABLE IF NOT EXISTS corp_mcp_templates (
    server_name TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    url TEXT NOT NULL,
    client_id TEXT NOT NULL DEFAULT '',
    client_secret_enc TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '',
    authorization_endpoint TEXT NOT NULL DEFAULT '',
    token_endpoint TEXT NOT NULL DEFAULT '',
    dingtalk_exchange_url TEXT NOT NULL DEFAULT '',
    default_open INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    description TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0
)
"""

_DDL_PENDING_TOKENS_SQL = """
CREATE TABLE IF NOT EXISTS corp_pending_mcp_tokens (
    dingtalk_sub TEXT NOT NULL,
    server_name TEXT NOT NULL,
    token_enc TEXT NOT NULL,
    expires_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (dingtalk_sub, server_name)
)
"""


@dataclass(frozen=True)
class OAuthMcpTemplate:
    """Admin-defined enterprise MCP template (OAuth or DingTalk token-exchange)."""

    server_name: str
    display_name: str
    url: str
    client_id: str = ""
    client_secret: str = ""
    scope: str = ""
    authorization_endpoint: str = ""
    token_endpoint: str = ""
    dingtalk_exchange_url: str = ""
    default_open: bool = True
    enabled: bool = True
    description: str = ""

    def to_admin_dict(self) -> dict[str, Any]:
        return {
            "server_name": self.server_name,
            "display_name": self.display_name,
            "url": self.url,
            "client_id": self.client_id,
            "client_secret_set": bool(self.client_secret),
            "scope": self.scope,
            "authorization_endpoint": self.authorization_endpoint,
            "token_endpoint": self.token_endpoint,
            "dingtalk_exchange_url": self.dingtalk_exchange_url,
            "default_open": self.default_open,
            "enabled": self.enabled,
            "description": self.description,
        }

    def to_user_custom_mcp_spec(self) -> dict[str, Any]:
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

    def to_user_bearer_mcp_spec(self, bearer_token: str) -> dict[str, Any]:
        """Build a per-user private custom-mcp spec authenticated by an exchanged Bearer token."""
        return {
            "transport": "streamable_http",
            "url": self.url,
            "display_name": self.display_name or self.server_name,
            "enabled": self.enabled,
            "default_open": self.default_open,
            "shared": False,
            "visibility": "owner",
            "headers": {"Authorization": f"Bearer {bearer_token}"},
        }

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
        dt_exchange = str(raw.get("dingtalk_exchange_url") or "").strip()
        if dt_exchange and not dt_exchange.startswith(("http://", "https://")):
            raise ValueError("dingtalk_exchange_url must start with http:// or https://")

        return cls(
            server_name=name,
            display_name=str(raw.get("display_name") or name).strip() or name,
            url=url,
            client_id=client_id,
            client_secret=str(raw.get("client_secret") or "").strip(),
            scope=str(raw.get("scope") or "").strip(),
            authorization_endpoint=auth_ep,
            token_endpoint=token_ep,
            dingtalk_exchange_url=dt_exchange,
            default_open=bool(raw.get("default_open", True)),
            enabled=bool(raw.get("enabled", True)),
            description=str(raw.get("description") or "").strip(),
        )


class TemplateStore:
    """Persist encrypted MCP templates and exchanged Bearer tokens in PostgreSQL or SQLite."""

    def __init__(self, *, database_url: str, fernet: Fernet) -> None:
        self._database_url = database_url
        self._fernet = fernet
        self._is_pg = database_url.startswith(("postgresql://", "postgres://"))
        self._sqlite_path = self._parse_sqlite_path(database_url) if not self._is_pg else ""
        self._init_schema()

    @staticmethod
    def _parse_sqlite_path(url: str) -> str:
        if url.startswith("sqlite:///"):
            return url[len("sqlite:///") :]
        if url.startswith("sqlite://"):
            return url[len("sqlite://") :]
        return url

    def _connect(self) -> Any:
        if self._is_pg:
            import psycopg

            return psycopg.connect(self._database_url)
        if self._sqlite_path != ":memory:":
            Path(self._sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self._sqlite_path)

    def _ph(self) -> str:
        return "%s" if self._is_pg else "?"

    def _init_schema(self) -> None:
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(_DDL_TEMPLATES_SQL)
            cur.execute(_DDL_PENDING_TOKENS_SQL)
            conn.commit()
        # Safe additive migration if corp_mcp_templates existed from v0.1.0
        try:
            with self._connect() as conn:
                cur = conn.cursor()
                cur.execute(
                    "ALTER TABLE corp_mcp_templates "
                    "ADD COLUMN dingtalk_exchange_url TEXT NOT NULL DEFAULT ''"
                )
                conn.commit()
        except Exception:
            pass

    def _seal(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def _open(self, token: str) -> str:
        if not token:
            return ""
        return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")

    def _row_to_template(self, row: tuple[Any, ...]) -> OAuthMcpTemplate:
        return OAuthMcpTemplate(
            server_name=str(row[0]),
            display_name=str(row[1]),
            url=str(row[2]),
            client_id=str(row[3] or ""),
            client_secret=self._open(str(row[4] or "")),
            scope=str(row[5] or ""),
            authorization_endpoint=str(row[6] or ""),
            token_endpoint=str(row[7] or ""),
            dingtalk_exchange_url=str(row[8] or ""),
            default_open=bool(row[9]),
            enabled=bool(row[10]),
            description=str(row[11] or ""),
        )

    def list_all(self) -> list[OAuthMcpTemplate]:
        sql = (
            "SELECT server_name, display_name, url, client_id, client_secret_enc, "
            "scope, authorization_endpoint, token_endpoint, dingtalk_exchange_url, "
            "default_open, enabled, description "
            "FROM corp_mcp_templates ORDER BY server_name ASC"
        )
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(sql)
            rows = cur.fetchall()
        return [self._row_to_template(r) for r in rows]

    def get(self, server_name: str) -> OAuthMcpTemplate | None:
        ph = self._ph()
        sql = (
            "SELECT server_name, display_name, url, client_id, client_secret_enc, "
            "scope, authorization_endpoint, token_endpoint, dingtalk_exchange_url, "
            "default_open, enabled, description "
            f"FROM corp_mcp_templates WHERE server_name = {ph}"
        )
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(sql, (server_name,))
            row = cur.fetchone()
        return self._row_to_template(row) if row else None

    def upsert(
        self, template: OAuthMcpTemplate, *, keep_existing_secret: bool = True
    ) -> OAuthMcpTemplate:
        if keep_existing_secret and not template.client_secret:
            existing = self.get(template.server_name)
            if existing and existing.client_secret:
                template = OAuthMcpTemplate(
                    server_name=template.server_name,
                    display_name=template.display_name,
                    url=template.url,
                    client_id=template.client_id,
                    client_secret=existing.client_secret,
                    scope=template.scope,
                    authorization_endpoint=template.authorization_endpoint,
                    token_endpoint=template.token_endpoint,
                    dingtalk_exchange_url=template.dingtalk_exchange_url,
                    default_open=template.default_open,
                    enabled=template.enabled,
                    description=template.description,
                )

        ph = self._ph()
        placeholders = ", ".join([ph] * 13)
        sql = (
            "INSERT INTO corp_mcp_templates ("
            "server_name, display_name, url, client_id, client_secret_enc, "
            "scope, authorization_endpoint, token_endpoint, dingtalk_exchange_url, "
            "default_open, enabled, description, updated_at"
            f") VALUES ({placeholders}) "
            "ON CONFLICT(server_name) DO UPDATE SET "
            "display_name = excluded.display_name, "
            "url = excluded.url, "
            "client_id = excluded.client_id, "
            "client_secret_enc = excluded.client_secret_enc, "
            "scope = excluded.scope, "
            "authorization_endpoint = excluded.authorization_endpoint, "
            "token_endpoint = excluded.token_endpoint, "
            "dingtalk_exchange_url = excluded.dingtalk_exchange_url, "
            "default_open = excluded.default_open, "
            "enabled = excluded.enabled, "
            "description = excluded.description, "
            "updated_at = excluded.updated_at"
        )
        params = (
            template.server_name,
            template.display_name,
            template.url,
            template.client_id,
            self._seal(template.client_secret),
            template.scope,
            template.authorization_endpoint,
            template.token_endpoint,
            template.dingtalk_exchange_url,
            1 if template.default_open else 0,
            1 if template.enabled else 0,
            template.description,
            time.time(),
        )
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(sql, params)
            conn.commit()
        return template

    def delete(self, server_name: str) -> bool:
        ph = self._ph()
        sql = f"DELETE FROM corp_mcp_templates WHERE server_name = {ph}"
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(sql, (server_name,))
            deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    # ── Pending DingTalk-exchanged MCP tokens ────────────────────────────────

    def save_pending_mcp_token(
        self,
        *,
        dingtalk_sub: str,
        server_name: str,
        access_token: str,
        expires_in: float = 3600.0,
    ) -> None:
        ph = self._ph()
        now = time.time()
        sql = (
            "INSERT INTO corp_pending_mcp_tokens "
            "(dingtalk_sub, server_name, token_enc, expires_at, updated_at) "
            f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph}) "
            "ON CONFLICT(dingtalk_sub, server_name) DO UPDATE SET "
            "token_enc = excluded.token_enc, "
            "expires_at = excluded.expires_at, "
            "updated_at = excluded.updated_at"
        )
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                sql,
                (dingtalk_sub, server_name, self._seal(access_token), now + expires_in, now),
            )
            conn.commit()

    def has_pending_mcp_tokens(self) -> bool:
        """Fast check whether any unexpired pending DingTalk-exchanged token exists."""
        ph = self._ph()
        now = time.time()
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT 1 FROM corp_pending_mcp_tokens WHERE expires_at > {ph} LIMIT 1",
                (now,),
            )
            return cur.fetchone() is not None

    def get_pending_mcp_tokens(self, dingtalk_sub: str) -> dict[str, str]:
        """Return unexpired ``{server_name: access_token}`` for one DingTalk subject."""
        ph = self._ph()
        sql = (
            "SELECT server_name, token_enc, expires_at "
            f"FROM corp_pending_mcp_tokens WHERE dingtalk_sub = {ph}"
        )
        now = time.time()
        out: dict[str, str] = {}
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(sql, (dingtalk_sub,))
            rows = cur.fetchall()
        for server_name, token_enc, expires_at in rows:
            if float(expires_at or 0) > now:
                try:
                    out[str(server_name)] = self._open(str(token_enc))
                except Exception:
                    continue
        return out

    def clear_pending_mcp_tokens(self, dingtalk_sub: str, server_names: list[str]) -> None:
        if not server_names:
            return
        ph = self._ph()
        with self._connect() as conn:
            cur = conn.cursor()
            for name in server_names:
                cur.execute(
                    f"DELETE FROM corp_pending_mcp_tokens "
                    f"WHERE dingtalk_sub = {ph} AND server_name = {ph}",
                    (dingtalk_sub, name),
                )
            conn.commit()

    def lookup_oidc_subjects_for_user(self, user_id: int) -> list[str]:
        """Best-effort read of Octop's shared ``user_sso_identities`` table for OIDC subjects."""
        ph = self._ph()
        try:
            with self._connect() as conn:
                cur = conn.cursor()
                cur.execute(
                    f"SELECT subject FROM user_sso_identities WHERE user_id = {ph}",
                    (user_id,),
                )
                return [str(r[0]) for r in cur.fetchall() if r and r[0]]
        except Exception:
            return []
