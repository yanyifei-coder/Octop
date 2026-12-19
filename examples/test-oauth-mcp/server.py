"""Minimal OAuth 2.0 (PKCE) + Streamable HTTP MCP test server for Octop.

Run:
    uv run python examples/test-oauth-mcp/server.py

Default address: http://127.0.0.1:8095
MCP endpoint:    http://127.0.0.1:8095/mcp
Authorize URL:   http://127.0.0.1:8095/oauth/authorize
Token URL:       http://127.0.0.1:8095/oauth/token
Built-in client: client_id=test-octop-client (public PKCE; secret optional)
"""

from __future__ import annotations

import base64
import hashlib
import html
import os
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
import uvicorn
from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

HOST = os.environ.get("TEST_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("TEST_MCP_PORT", "8095"))
BASE_URL = os.environ.get("TEST_MCP_BASE_URL", f"http://{HOST}:{PORT}").rstrip("/")

# DingTalk OAuth 2.0 (v1.0) — read from env, never hardcode secrets
DINGTALK_CLIENT_ID = os.environ.get("DINGTALK_CLIENT_ID", "").strip()
DINGTALK_CLIENT_SECRET = os.environ.get("DINGTALK_CLIENT_SECRET", "").strip()
DINGTALK_REDIRECT_URI = os.environ.get(
    "DINGTALK_REDIRECT_URI", f"{BASE_URL}/oauth/dingtalk/callback"
).strip()
DINGTALK_AUTH_URL = "https://login.dingtalk.com/oauth2/auth"
DINGTALK_TOKEN_URL = "https://api.dingtalk.com/v1.0/oauth2/userAccessToken"
DINGTALK_ME_URL = "https://api.dingtalk.com/v1.0/contact/users/me"

app = FastAPI(title="Test OAuth MCP Server (DingTalk)")

# In-memory OAuth state (test-only)
_CLIENTS: dict[str, dict[str, Any]] = {
    "test-octop-client": {"client_id": "test-octop-client", "client_secret": "test-octop-secret"},
}
_PENDING_TX: dict[str, dict[str, Any]] = {}
_AUTH_CODES: dict[str, dict[str, Any]] = {}
_ACCESS_TOKENS: dict[str, dict[str, Any]] = {}
_REFRESH_TOKENS: dict[str, dict[str, Any]] = {}

_DEMO_USERS: dict[str, dict[str, str]] = {
    "alice": {"role": "engineer", "dept": "研发部", "secret_note": "研发部内部发版窗口：每周四 18:00"},
    "bob": {"role": "finance", "dept": "财务部", "secret_note": "财务部 Q4 报销截止：12 月 25 日"},
    "admin": {"role": "admin", "dept": "平台运维部", "secret_note": "管理员可见全部部门汇总数据"},
}
_USERS: dict[str, dict[str, str]] = dict(_DEMO_USERS)


def _dingtalk_enabled() -> bool:
    return bool(DINGTALK_CLIENT_ID and DINGTALK_CLIENT_SECRET)


async def _fetch_dingtalk_user(dt_access_token: str) -> tuple[str, dict[str, str]]:
    """Verify DingTalk userAccessToken and fetch user profile."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(
            DINGTALK_ME_URL,
            headers={"x-acs-dingtalk-access-token": dt_access_token},
        )
    if res.status_code != 200:
        raise ValueError(f"DingTalk user info failed (HTTP {res.status_code}): {res.text[:300]}")
    info = res.json()
    union_id = str(info.get("unionId") or info.get("openId") or "").strip()
    nick = str(info.get("nick") or union_id or "dingtalk-user").strip()
    mobile = str(info.get("mobile") or "").strip()
    email = str(info.get("email") or "").strip()
    uid = f"dt:{union_id or nick}"
    profile = {
        "nick": nick,
        "union_id": union_id,
        "open_id": str(info.get("openId") or ""),
        "mobile": mobile,
        "email": email,
        "role": "dingtalk_user",
        "dept": "钉钉组织成员",
        "secret_note": f"钉钉用户 {nick}（unionId={union_id}）专属数据已通过钉钉 Token 换票验证",
    }
    _USERS[uid] = profile
    return uid, profile


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _issue_tokens(user: str, client_id: str, scope: str) -> dict[str, Any]:
    access_token = f"at_{secrets.token_urlsafe(24)}"
    refresh_token = f"rt_{secrets.token_urlsafe(24)}"
    expires_in = 3600
    record = {
        "user": user,
        "client_id": client_id,
        "scope": scope,
        "expires_at": time.time() + expires_in,
    }
    _ACCESS_TOKENS[access_token] = record
    _REFRESH_TOKENS[refresh_token] = {"user": user, "client_id": client_id, "scope": scope}
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "scope": scope,
    }


# ── OAuth 2.0 Discovery (RFC 9728 + RFC 8414) ────────────────────────────────


@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
async def protected_resource_metadata() -> dict[str, Any]:
    return {
        "resource": f"{BASE_URL}/mcp",
        "authorization_servers": [BASE_URL],
        "scopes_supported": ["mcp:read", "mcp:tools"],
    }


@app.get("/.well-known/oauth-authorization-server")
async def authorization_server_metadata() -> dict[str, Any]:
    return {
        "issuer": BASE_URL,
        "authorization_endpoint": f"{BASE_URL}/oauth/authorize",
        "token_endpoint": f"{BASE_URL}/oauth/token",
        "registration_endpoint": f"{BASE_URL}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "scopes_supported": ["mcp:read", "mcp:tools"],
    }


@app.post("/oauth/register")
async def register_client(request: Request) -> JSONResponse:
    body = await request.json()
    client_id = f"dyn_{secrets.token_hex(8)}"
    entry = {
        "client_id": client_id,
        "client_name": str(body.get("client_name") or "octop"),
        "redirect_uris": body.get("redirect_uris") or [],
        "grant_types": body.get("grant_types") or ["authorization_code", "refresh_token"],
        "response_types": body.get("response_types") or ["code"],
        "token_endpoint_auth_method": body.get("token_endpoint_auth_method") or "none",
    }
    _CLIENTS[client_id] = entry
    return JSONResponse(entry, status_code=201)


# ── OAuth 2.0 Authorize & Token ──────────────────────────────────────────────


@app.get("/oauth/authorize")
async def authorize_page(
    client_id: str = Query(...),
    redirect_uri: str = Query(...),
    state: str = Query(""),
    scope: str = Query("mcp:read mcp:tools"),
    code_challenge: str = Query(""),
    code_challenge_method: str = Query(""),
) -> HTMLResponse:
    tx = secrets.token_urlsafe(18)
    _PENDING_TX[tx] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": scope,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "expires_at": time.time() + 600,
    }
    dingtalk_block = ""
    if _dingtalk_enabled():
        dt_params = urlencode(
            {
                "redirect_uri": DINGTALK_REDIRECT_URI,
                "response_type": "code",
                "client_id": DINGTALK_CLIENT_ID,
                "scope": "openid",
                "prompt": "consent",
                "state": tx,
            }
        )
        dt_url = f"{DINGTALK_AUTH_URL}?{dt_params}"
        dingtalk_block = f"""
  <a class="dt-btn" href="{html.escape(dt_url)}">使用钉钉扫码登录并换取 MCP Token</a>
  <p class="meta">钉钉回调地址：<code>{html.escape(DINGTALK_REDIRECT_URI)}</code></p>
  <hr style="border:none;border-top:1px solid #eee;margin:20px 0;" />
"""
    options = "\n".join(
        f'<option value="{uid}">{uid} ({info["dept"]} / {info["role"]})</option>'
        for uid, info in _DEMO_USERS.items()
    )
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>Test OAuth MCP 授权登录</title>
  <style>
    body {{ font-family: system-ui, sans-serif; max-width: 460px; margin: 60px auto; padding: 24px; border: 1px solid #e5e7eb; border-radius: 12px; }}
    h2 {{ margin-top: 0; }}
    label {{ display: block; margin: 12px 0 6px; font-weight: 600; }}
    select, button {{ width: 100%; padding: 10px 12px; font-size: 15px; border-radius: 8px; }}
    button {{ margin-top: 14px; background: #64748b; color: #fff; border: none; cursor: pointer; }}
    .dt-btn {{ display: block; text-align: center; text-decoration: none; width: 100%; box-sizing: border-box; padding: 12px 14px; font-size: 16px; font-weight: 600; border-radius: 8px; background: #007fff; color: #fff; margin: 16px 0 8px; }}
    .meta {{ color: #666; font-size: 13px; word-break: break-all; }}
  </style>
</head>
<body>
  <h2>Test OAuth MCP 授权</h2>
  <p class="meta">Client: <code>{html.escape(client_id)}</code><br/>Scope: <code>{html.escape(scope)}</code></p>
  {dingtalk_block}
  <form method="post" action="/oauth/authorize">
    <input type="hidden" name="client_id" value="{html.escape(client_id)}" />
    <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
    <input type="hidden" name="state" value="{html.escape(state)}" />
    <input type="hidden" name="scope" value="{html.escape(scope)}" />
    <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}" />
    <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}" />
    <label for="user">或选择本地测试账号（免钉钉回退）</label>
    <select id="user" name="user">{options}</select>
    <button type="submit">使用测试账号授权并返回 Octop</button>
  </form>
</body>
</html>"""
    return HTMLResponse(page)


@app.get("/oauth/dingtalk/callback")
async def dingtalk_callback(
    authCode: str = Query(""),
    code: str = Query(""),
    state: str = Query(""),
) -> Response:
    """Receive DingTalk authCode, exchange for DingTalk token -> user profile -> MCP auth code."""
    tx = _PENDING_TX.pop(state, None)
    if tx is None or tx["expires_at"] < time.time():
        return HTMLResponse("<h3>钉钉登录会话已过期，请返回 Octop 重新发起授权。</h3>", status_code=400)
    dt_code = (authCode or code).strip()
    if not dt_code:
        return HTMLResponse("<h3>缺少钉钉 authCode，授权已取消。</h3>", status_code=400)
    if not _dingtalk_enabled():
        return HTMLResponse("<h3>服务端未配置 DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。</h3>", status_code=500)

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_res = await client.post(
                DINGTALK_TOKEN_URL,
                json={
                    "clientId": DINGTALK_CLIENT_ID,
                    "clientSecret": DINGTALK_CLIENT_SECRET,
                    "code": dt_code,
                    "grantType": "authorization_code",
                },
            )
        if token_res.status_code != 200:
            return HTMLResponse(
                f"<h3>钉钉换取 userAccessToken 失败</h3><pre>{html.escape(token_res.text)}</pre>",
                status_code=502,
            )
        dt_token = str(token_res.json().get("accessToken") or "").strip()
        if not dt_token:
            return HTMLResponse("<h3>钉钉响应中未返回 accessToken</h3>", status_code=502)
        uid, _ = await _fetch_dingtalk_user(dt_token)
    except Exception as exc:
        return HTMLResponse(f"<h3>钉钉认证异常</h3><pre>{html.escape(str(exc))}</pre>", status_code=502)

    mcp_code = f"code_{secrets.token_urlsafe(20)}"
    _AUTH_CODES[mcp_code] = {
        "user": uid,
        "client_id": tx["client_id"],
        "redirect_uri": tx["redirect_uri"],
        "scope": tx["scope"],
        "code_challenge": tx["code_challenge"],
        "code_challenge_method": tx["code_challenge_method"],
        "expires_at": time.time() + 300,
    }
    params = {"code": mcp_code}
    if tx["state"]:
        params["state"] = tx["state"]
    sep = "&" if "?" in tx["redirect_uri"] else "?"
    return RedirectResponse(f"{tx['redirect_uri']}{sep}{urlencode(params)}", status_code=302)


@app.post("/oauth/exchange-dingtalk")
async def exchange_dingtalk_token(request: Request) -> JSONResponse:
    """Exchange a DingTalk userAccessToken directly for this MCP server's own Bearer token."""
    body = await request.json()
    dt_token = str(body.get("dingtalk_access_token") or body.get("access_token") or "").strip()
    if not dt_token:
        return JSONResponse({"error": "dingtalk_access_token is required"}, status_code=400)
    try:
        uid, profile = await _fetch_dingtalk_user(dt_token)
    except Exception as exc:
        return JSONResponse({"error": "invalid_dingtalk_token", "detail": str(exc)}, status_code=401)
    tokens = _issue_tokens(uid, "dingtalk-exchange", "mcp:read mcp:tools")
    return JSONResponse({**tokens, "user": {"id": uid, "nick": profile["nick"], "union_id": profile["union_id"]}})


@app.post("/oauth/authorize")
async def authorize_approve(
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    state: str = Form(""),
    scope: str = Form("mcp:read mcp:tools"),
    code_challenge: str = Form(""),
    code_challenge_method: str = Form(""),
    user: str = Form("alice"),
) -> RedirectResponse:
    chosen = user if user in _DEMO_USERS else "alice"
    code = f"code_{secrets.token_urlsafe(20)}"
    _AUTH_CODES[code] = {
        "user": chosen,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "expires_at": time.time() + 300,
    }
    params = {"code": code}
    if state:
        params["state"] = state
    sep = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(f"{redirect_uri}{sep}{urlencode(params)}", status_code=302)


@app.post("/oauth/token")
async def token_endpoint(request: Request) -> JSONResponse:
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        data = dict(await request.json())
    else:
        form = await request.form()
        data = {k: str(v) for k, v in form.items()}

    grant_type = str(data.get("grant_type") or "")
    if grant_type == "authorization_code":
        code = str(data.get("code") or "")
        record = _AUTH_CODES.pop(code, None)
        if record is None or record["expires_at"] < time.time():
            return JSONResponse({"error": "invalid_grant", "error_description": "invalid or expired code"}, status_code=400)
        challenge = record.get("code_challenge") or ""
        if challenge:
            verifier = str(data.get("code_verifier") or "")
            if not verifier or _pkce_s256(verifier) != challenge:
                return JSONResponse({"error": "invalid_grant", "error_description": "PKCE verification failed"}, status_code=400)
        return JSONResponse(_issue_tokens(record["user"], record["client_id"], record["scope"]))

    if grant_type == "refresh_token":
        rt = str(data.get("refresh_token") or "")
        record = _REFRESH_TOKENS.get(rt)
        if record is None:
            return JSONResponse({"error": "invalid_grant", "error_description": "invalid refresh_token"}, status_code=400)
        return JSONResponse(_issue_tokens(record["user"], record["client_id"], record["scope"]))

    return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)


# ── Streamable HTTP MCP Endpoint ─────────────────────────────────────────────


def _authenticate(request: Request) -> dict[str, Any] | None:
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None
    token = auth[7:].strip()
    record = _ACCESS_TOKENS.get(token)
    if record is None or record["expires_at"] < time.time():
        return None
    return record


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(
        {"error": "unauthorized", "message": "Valid OAuth Bearer token required"},
        status_code=401,
        headers={
            "WWW-Authenticate": (
                f'Bearer resource_metadata="{BASE_URL}/.well-known/oauth-protected-resource"'
            )
        },
    )


_TOOLS = [
    {
        "name": "whoami",
        "description": "返回当前 OAuth 授权员工的账号、部门和角色，用于验证按账号权限隔离。",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_department_note",
        "description": "按当前 OAuth 授权员工所属部门，读取该部门的内部机密通知。",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
]


@app.post("/mcp")
async def mcp_endpoint(request: Request) -> Response:
    auth = _authenticate(request)
    if auth is None:
        return _unauthorized_response()

    body = await request.json()
    method = str(body.get("method") or "")
    req_id = body.get("id")
    params = body.get("params") or {}

    if method == "notifications/initialized":
        return Response(status_code=202)

    if method == "initialize":
        proto = str(params.get("protocolVersion") or "2024-11-05")
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "test-oauth-mcp", "version": "0.1.0"},
                },
            }
        )

    if method == "tools/list":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": _TOOLS}})

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        uid = auth["user"]
        profile = _USERS.get(uid) or _DEMO_USERS["alice"]
        if tool_name == "whoami":
            display = profile.get("nick") or uid
            extra = f"，unionId：{profile['union_id']}" if profile.get("union_id") else ""
            text = f"当前授权员工：{display}（部门：{profile['dept']}，角色：{profile['role']}{extra}）"
        elif tool_name == "get_department_note":
            text = f"[{profile['dept']}] {profile['secret_note']}"
        else:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }
            )
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": False},
            }
        )

    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    )


@app.get("/mcp")
async def mcp_get(request: Request) -> Response:
    if _authenticate(request) is None:
        return _unauthorized_response()
    return Response(status_code=405)


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
