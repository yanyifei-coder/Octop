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

import uvicorn
from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

HOST = os.environ.get("TEST_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("TEST_MCP_PORT", "8095"))
BASE_URL = os.environ.get("TEST_MCP_BASE_URL", f"http://{HOST}:{PORT}").rstrip("/")

app = FastAPI(title="Test OAuth MCP Server")

# In-memory OAuth state (test-only)
_CLIENTS: dict[str, dict[str, Any]] = {
    "test-octop-client": {"client_id": "test-octop-client", "client_secret": "test-octop-secret"},
}
_AUTH_CODES: dict[str, dict[str, Any]] = {}
_ACCESS_TOKENS: dict[str, dict[str, Any]] = {}
_REFRESH_TOKENS: dict[str, dict[str, Any]] = {}

_DEMO_USERS: dict[str, dict[str, str]] = {
    "alice": {"role": "engineer", "dept": "研发部", "secret_note": "研发部内部发版窗口：每周四 18:00"},
    "bob": {"role": "finance", "dept": "财务部", "secret_note": "财务部 Q4 报销截止：12 月 25 日"},
    "admin": {"role": "admin", "dept": "平台运维部", "secret_note": "管理员可见全部部门汇总数据"},
}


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
    body {{ font-family: system-ui, sans-serif; max-width: 440px; margin: 60px auto; padding: 24px; border: 1px solid #e5e7eb; border-radius: 12px; }}
    h2 {{ margin-top: 0; }}
    label {{ display: block; margin: 12px 0 6px; font-weight: 600; }}
    select, button {{ width: 100%; padding: 10px 12px; font-size: 15px; border-radius: 8px; }}
    button {{ margin-top: 18px; background: #1677ff; color: #fff; border: none; cursor: pointer; }}
    .meta {{ color: #666; font-size: 13px; word-break: break-all; }}
  </style>
</head>
<body>
  <h2>Test OAuth MCP 授权</h2>
  <p class="meta">Client: <code>{html.escape(client_id)}</code><br/>Scope: <code>{html.escape(scope)}</code></p>
  <form method="post" action="/oauth/authorize">
    <input type="hidden" name="client_id" value="{html.escape(client_id)}" />
    <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
    <input type="hidden" name="state" value="{html.escape(state)}" />
    <input type="hidden" name="scope" value="{html.escape(scope)}" />
    <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}" />
    <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}" />
    <label for="user">选择测试员工账号（用于验证按账号权限隔离）</label>
    <select id="user" name="user">{options}</select>
    <button type="submit">同意授权并返回 Octop</button>
  </form>
</body>
</html>"""
    return HTMLResponse(page)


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
        profile = _DEMO_USERS[uid]
        if tool_name == "whoami":
            text = f"当前授权员工：{uid}（部门：{profile['dept']}，角色：{profile['role']}）"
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
