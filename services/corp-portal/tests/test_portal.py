"""Unit tests for standalone corp-portal BFF."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from corp_portal.app import create_app
from corp_portal.config import build_fernet
from corp_portal.octop_client import OctopUser
from corp_portal.store import TemplateStore
from fastapi.testclient import TestClient


class FakeOctopClient:
    def __init__(self) -> None:
        self.users = {
            "Bearer admin-jwt": OctopUser(id=1, username="admin", is_admin=True),
            "Bearer alice-jwt": OctopUser(id=2, username="alice", is_admin=False),
        }
        self.servers_by_user: dict[int, dict[str, Any]] = {
            2: {
                "personal-mcp": {"transport": "streamable_http", "url": "http://localhost:9000/mcp"},
            }
        }
        self.oauth_starts: list[dict[str, Any]] = []

    async def get_me(self, auth_header: str) -> OctopUser:
        from fastapi import HTTPException

        user = self.users.get(auth_header)
        if not user:
            raise HTTPException(status_code=401, detail="Unauthorized")
        return user

    async def get_custom_mcp_servers(self, auth_header: str) -> dict[str, Any]:
        user = await self.get_me(auth_header)
        return dict(self.servers_by_user.get(user.id, {}))

    async def put_custom_mcp_servers(
        self, auth_header: str, servers: dict[str, Any]
    ) -> dict[str, Any]:
        user = await self.get_me(auth_header)
        self.servers_by_user[user.id] = dict(servers)
        return dict(servers)

    async def start_custom_mcp_oauth(
        self,
        auth_header: str,
        *,
        server_name: str,
        redirect_after: str,
        forwarded_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        user = await self.get_me(auth_header)
        self.oauth_starts.append(
            {
                "user_id": user.id,
                "server_name": server_name,
                "redirect_after": redirect_after,
                "forwarded_headers": forwarded_headers or {},
            }
        )
        return {"authorize_url": f"https://idp.corp/authorize?server={server_name}"}


def _make_client(tmp_path: Path) -> tuple[TestClient, FakeOctopClient, TemplateStore]:
    store = TemplateStore(
        database_url=f"sqlite:///{tmp_path / 'portal.db'}",
        fernet=build_fernet("test-secret-passphrase"),
    )
    fake_octop = FakeOctopClient()
    app = create_app(store=store, octop=fake_octop)  # type: ignore[arg-type]
    return TestClient(app), fake_octop, store


def test_health_and_portal_html(tmp_path: Path) -> None:
    client, _, _ = _make_client(tmp_path)
    assert client.get("/health").json() == {"status": "ok"}
    html = client.get("/api/corp/mcp-auth")
    assert html.status_code == 200
    assert "企业服务授权中心" in html.text


def test_admin_crud_and_secret_preservation(tmp_path: Path) -> None:
    client, _, store = _make_client(tmp_path)

    # Employee cannot write templates
    r = client.put(
        "/api/corp/mcp-templates/corp-rd",
        headers={"Authorization": "Bearer alice-jwt"},
        json={"url": "http://192.168.5.105:8095/mcp", "display_name": "研发"},
    )
    assert r.status_code == 403

    # Admin creates template with client_secret
    r = client.put(
        "/api/corp/mcp-templates/corp-rd",
        headers={"Authorization": "Bearer admin-jwt"},
        json={
            "display_name": "公司研发服务",
            "url": "http://192.168.5.105:8095/mcp",
            "client_id": "cid-1",
            "client_secret": "super-secret",
            "authorization_endpoint": "http://192.168.5.105:8095/oauth/authorize",
            "token_endpoint": "http://192.168.5.105:8095/oauth/token",
        },
    )
    assert r.status_code == 200
    tpl_view = r.json()["template"]
    assert tpl_view["client_secret_set"] is True
    assert "client_secret" not in tpl_view

    # Updating with empty client_secret preserves stored secret
    r2 = client.put(
        "/api/corp/mcp-templates/corp-rd",
        headers={"Authorization": "Bearer admin-jwt"},
        json={
            "display_name": "公司研发服务 V2",
            "url": "http://192.168.5.105:8095/mcp",
            "client_id": "cid-1",
            "client_secret": "",
            "authorization_endpoint": "http://192.168.5.105:8095/oauth/authorize",
            "token_endpoint": "http://192.168.5.105:8095/oauth/token",
        },
    )
    assert r2.status_code == 200
    stored = store.get("corp-rd")
    assert stored is not None and stored.client_secret == "super-secret"


def test_employee_authorize_and_revoke_flow(tmp_path: Path) -> None:
    client, fake_octop, _ = _make_client(tmp_path)

    client.put(
        "/api/corp/mcp-templates/corp-rd",
        headers={"Authorization": "Bearer admin-jwt"},
        json={
            "display_name": "公司研发服务",
            "url": "http://192.168.5.105:8095/mcp",
            "client_id": "cid-1",
            "client_secret": "sec-1",
            "authorization_endpoint": "http://192.168.5.105:8095/oauth/authorize",
            "token_endpoint": "http://192.168.5.105:8095/oauth/token",
        },
    )

    # Employee /my hides URL and secrets
    my_res = client.get(
        "/api/corp/mcp-templates/my",
        headers={"Authorization": "Bearer alice-jwt"},
    )
    assert my_res.status_code == 200
    svc = my_res.json()["services"][0]
    assert svc["server_name"] == "corp-rd"
    assert svc["authorized"] is False
    assert "url" not in svc and "client_id" not in svc and "client_secret" not in svc

    # Employee clicks Authorize -> provisions private copy & preserves personal-mcp
    auth_res = client.post(
        "/api/corp/mcp-templates/corp-rd/authorize",
        headers={
            "Authorization": "Bearer alice-jwt",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "octop.corp.local",
        },
        json={"redirect_after": "/api/corp/mcp-auth"},
    )
    assert auth_res.status_code == 200
    assert auth_res.json()["authorize_url"] == "https://idp.corp/authorize?server=corp-rd"
    assert "personal-mcp" in fake_octop.servers_by_user[2]
    provisioned = fake_octop.servers_by_user[2]["corp-rd"]
    assert provisioned["shared"] is False
    assert provisioned["visibility"] == "owner"
    assert provisioned["oauth_client"]["client_secret"] == "sec-1"
    assert fake_octop.oauth_starts[0]["forwarded_headers"]["X-Forwarded-Proto"] == "https"
    assert fake_octop.oauth_starts[0]["forwarded_headers"]["X-Forwarded-Host"] == "octop.corp.local"

    # Simulate Octop OAuth callback marking oauth configured
    fake_octop.servers_by_user[2]["corp-rd"]["oauth"] = {"configured": True}
    my_after = client.get(
        "/api/corp/mcp-templates/my",
        headers={"Authorization": "Bearer alice-jwt"},
    )
    assert my_after.json()["services"][0]["authorized"] is True

    # Revoke removes only corp-rd
    rev = client.delete(
        "/api/corp/mcp-templates/corp-rd/authorization",
        headers={"Authorization": "Bearer alice-jwt"},
    )
    assert rev.status_code == 200
    assert rev.json()["disconnected"] is True
    assert "corp-rd" not in fake_octop.servers_by_user[2]
    assert "personal-mcp" in fake_octop.servers_by_user[2]
