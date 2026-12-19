"""Unit tests for DingTalk -> OIDC bridge and silent MCP token exchange."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
from corp_portal.app import create_app
from corp_portal.config import PortalSettings, build_fernet
from corp_portal.octop_client import OctopUser
from corp_portal.store import TemplateStore
from fastapi.testclient import TestClient


class FakeOctopClient:
    def __init__(self) -> None:
        self.users = {
            "Bearer admin-jwt": OctopUser(id=1, username="admin", is_admin=True),
            "Bearer dt-alice-jwt": OctopUser(id=10, username="union-alice-001", is_admin=False),
        }
        self.servers_by_user: dict[int, dict[str, Any]] = {}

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
        return {"authorize_url": f"https://unused/{server_name}"}


def test_dingtalk_oidc_bridge_and_silent_mcp_sync(tmp_path: Path) -> None:
    settings = PortalSettings(
        octop_internal_url="http://octop:8088",
        database_url=f"sqlite:///{tmp_path / 'oidc.db'}",
        secret_key="test-oidc-secret",
        public_base_url="http://127.0.0.1:8080",
        oidc_client_id="octop-oidc",
        oidc_client_secret="octop-oidc-secret",
        dingtalk_client_id="dt-app-key",
        dingtalk_client_secret="dt-app-secret",
    )
    store = TemplateStore(
        database_url=settings.database_url,
        fernet=build_fernet(settings.secret_key),
    )
    fake_octop = FakeOctopClient()
    exchanged_calls: list[dict[str, str]] = []

    async def fake_dt_exchange(*, client_id: str, client_secret: str, code: str):
        assert client_id == "dt-app-key"
        assert code == "dt-auth-code-999"
        return "dt-user-access-token-xyz", {
            "unionId": "union-alice-001",
            "nick": "爱丽丝",
            "email": "alice@corp.local",
        }

    async def fake_mcp_exchange(*, exchange_url: str, dingtalk_access_token: str):
        exchanged_calls.append({"url": exchange_url, "dt_token": dingtalk_access_token})
        return "mcp-bearer-token-alice", 7200.0

    app = create_app(
        settings=settings,
        store=store,
        octop=fake_octop,  # type: ignore[arg-type]
        dingtalk_exchanger=fake_dt_exchange,
        mcp_exchanger=fake_mcp_exchange,
    )
    client = TestClient(app)

    # 1. Admin configures an enterprise MCP template with dingtalk_exchange_url
    res = client.put(
        "/api/corp/mcp-templates/corp-rd",
        headers={"Authorization": "Bearer admin-jwt"},
        json={
            "display_name": "公司研发服务",
            "url": "http://127.0.0.1:8095/mcp",
            "dingtalk_exchange_url": "http://127.0.0.1:8095/oauth/exchange-dingtalk",
        },
    )
    assert res.status_code == 200

    # 2. OIDC discovery & JWKS
    disc = client.get("/api/corp/oidc/.well-known/openid-configuration").json()
    assert disc["issuer"] == "http://127.0.0.1:8080/api/corp/oidc"
    jwks = client.get("/api/corp/oidc/.well-known/jwks.json").json()
    assert len(jwks["keys"]) == 1
    assert jwks["keys"][0]["alg"] == "RS256"

    # 3. Octop initiates OIDC /authorize with PKCE + nonce
    verifier = "verifier-secret-string-for-pkce-1234567890"
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    auth_res = client.get(
        "/api/corp/oidc/authorize",
        params={
            "client_id": "octop-oidc",
            "redirect_uri": "http://127.0.0.1:8080/api/auth/oidc/callback",
            "state": "octop-state-1",
            "nonce": "octop-nonce-1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    assert auth_res.status_code == 302
    dt_loc = urlparse(auth_res.headers["location"])
    assert dt_loc.netloc == "login.dingtalk.com"
    dt_qs = parse_qs(dt_loc.query)
    tx_state = dt_qs["state"][0]

    # 4. DingTalk redirects back to /api/corp/oidc/dingtalk/callback
    cb_res = client.get(
        "/api/corp/oidc/dingtalk/callback",
        params={"authCode": "dt-auth-code-999", "state": tx_state},
        follow_redirects=False,
    )
    assert cb_res.status_code == 302
    octop_loc = urlparse(cb_res.headers["location"])
    assert octop_loc.path == "/api/auth/oidc/callback"
    octop_qs = parse_qs(octop_loc.query)
    assert octop_qs["state"][0] == "octop-state-1"
    oidc_code = octop_qs["code"][0]

    # Verify silent MCP token exchange happened during DingTalk login
    assert len(exchanged_calls) == 1
    assert exchanged_calls[0]["dt_token"] == "dt-user-access-token-xyz"

    # 5. Octop exchanges OIDC code at /api/corp/oidc/token and verifies RS256 id_token
    tok_res = client.post(
        "/api/corp/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": oidc_code,
            "client_id": "octop-oidc",
            "client_secret": "octop-oidc-secret",
            "code_verifier": verifier,
        },
    )
    assert tok_res.status_code == 200
    id_token = tok_res.json()["id_token"]
    pub_key = jwt.PyJWK.from_dict(jwks["keys"][0]).key
    claims = jwt.decode(
        id_token,
        pub_key,
        algorithms=["RS256"],
        audience="octop-oidc",
        issuer="http://127.0.0.1:8080/api/corp/oidc",
    )
    assert claims["sub"] == "union-alice-001"
    assert claims["name"] == "爱丽丝"
    assert claims["nonce"] == "octop-nonce-1"

    # 6. Once logged in, GET /api/corp/mcp-templates/my auto-syncs MCP Bearer token with zero clicks
    my_res = client.get(
        "/api/corp/mcp-templates/my",
        headers={"Authorization": "Bearer dt-alice-jwt"},
    )
    assert my_res.status_code == 200
    body = my_res.json()
    assert body["synced"] == ["corp-rd"]
    assert body["services"][0]["authorized"] is True
    saved_spec = fake_octop.servers_by_user[10]["corp-rd"]
    assert saved_spec["headers"]["Authorization"] == "Bearer mcp-bearer-token-alice"
    assert saved_spec["shared"] is False
    assert saved_spec["visibility"] == "owner"
