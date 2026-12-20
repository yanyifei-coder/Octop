"""FastAPI routes for standalone corp-portal (same contract as corp-mcp-oauth)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from .octop_client import OctopClient, OctopUser
from .store import OAuthMcpTemplate, TemplateStore


class TemplateUpsertBody(BaseModel):
    display_name: str = ""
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


class AuthorizeBody(BaseModel):
    redirect_after: str | None = "/api/corp/mcp-auth"


def _require_auth_header(request: Request) -> str:
    auth = request.headers.get("authorization", "").strip()
    if not auth:
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    return auth


def _require_admin(user: OctopUser) -> None:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin permission required")


def _extract_auth_status(spec: Any) -> tuple[bool, bool]:
    """Read (authorized, needs_reauth) from Octop's redacted custom-mcp API entry."""
    if not isinstance(spec, dict):
        return False, False
    oauth = spec.get("oauth")
    if isinstance(oauth, dict):
        authorized = bool(oauth.get("configured"))
        needs_reauth = bool(oauth.get("required")) and not authorized
        return authorized, needs_reauth
    headers = spec.get("headers")
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == "authorization" and str(v or "").strip():
                return True, False
    return False, bool(spec.get("oauth_required"))


async def _sync_pending_mcp_tokens(
    *,
    auth: str,
    user: OctopUser,
    store: TemplateStore,
    octop: OctopClient,
    existing_servers: dict[str, Any] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Apply any DingTalk-exchanged MCP Bearer tokens into this employee's private custom-mcp."""
    candidates: list[str] = []
    for sub in store.lookup_oidc_subjects_for_user(user.id):
        if sub and sub not in candidates:
            candidates.append(sub)
    if user.username and user.username not in candidates:
        candidates.append(user.username)

    pending_by_sub: list[tuple[str, dict[str, str]]] = []
    for sub in candidates:
        tokens = store.get_pending_mcp_tokens(sub)
        if tokens:
            pending_by_sub.append((sub, tokens))

    servers = (
        dict(existing_servers)
        if existing_servers is not None
        else await octop.get_custom_mcp_servers(auth)
    )
    if not pending_by_sub:
        return [], servers

    templates = {t.server_name: t for t in store.list_all() if t.enabled}
    synced: list[str] = []
    consumed: list[tuple[str, list[str]]] = []
    for sub, tokens in pending_by_sub:
        names: list[str] = []
        for server_name, bearer in tokens.items():
            tpl = templates.get(server_name)
            if tpl is None:
                continue
            servers[server_name] = tpl.to_user_bearer_mcp_spec(bearer)
            synced.append(server_name)
            names.append(server_name)
        if names:
            consumed.append((sub, names))

    if synced:
        servers = await octop.put_custom_mcp_servers(auth, servers)
        for sub, names in consumed:
            store.clear_pending_mcp_tokens(sub, names)
    return synced, servers


def _forwarded_headers(request: Request) -> dict[str, str]:
    out: dict[str, str] = {}
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    if proto:
        out["X-Forwarded-Proto"] = proto
    fwd_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    if fwd_host:
        out["X-Forwarded-Host"] = fwd_host
    return out


_PORTAL_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>企业服务授权中心 · Octop</title>
  <style>
    * { box-sizing: border-box; }
    body { font-family: system-ui, -apple-system, sans-serif; background: #f6f7f9; color: #1f2329; margin: 0; padding: 32px 16px; }
    .wrap { max-width: 780px; margin: 0 auto; }
    h1 { font-size: 22px; margin: 0 0 6px; }
    .sub { color: #646a73; font-size: 14px; margin: 0 0 24px; }
    .card { background: #fff; border: 1px solid #e5e6eb; border-radius: 12px; padding: 18px 20px; margin-bottom: 14px; }
    .row { display: flex; justify-content: space-between; align-items: center; gap: 16px; }
    .title { font-weight: 600; font-size: 16px; }
    .desc { color: #646a73; font-size: 13px; margin-top: 4px; }
    .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; margin-left: 8px; }
    .ok { background: #e8ffea; color: #00b42a; }
    .no { background: #f2f3f5; color: #4e5969; }
    .warn { background: #fff7e8; color: #ff7d00; }
    button { border: none; border-radius: 8px; padding: 8px 14px; font-size: 14px; cursor: pointer; }
    .btn-primary { background: #1677ff; color: #fff; }
    .btn-ghost { background: #f2f3f5; color: #1f2329; }
    .btn-danger { background: #fff0f0; color: #f53f3f; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 12px; }
    label { display: block; font-size: 13px; color: #4e5969; margin-bottom: 4px; }
    input { width: 100%; padding: 8px 10px; border: 1px solid #d9d9d9; border-radius: 8px; font-size: 14px; }
    .full { grid-column: 1 / -1; }
    .msg { padding: 10px 14px; border-radius: 8px; margin-bottom: 16px; font-size: 14px; display: none; }
    .msg.err { display: block; background: #fff0f0; color: #cb2634; }
    .msg.info { display: block; background: #e8f3ff; color: #165dff; }
  </style>
</head>
<body>
<div class="wrap">
  <h1>企业服务授权中心</h1>
  <p class="sub" id="subtitle">正在加载当前登录状态…</p>
  <div id="msg" class="msg"></div>

  <div id="services"></div>

  <div id="admin-box" class="card" style="display:none; margin-top:28px;">
    <div class="title">管理员：配置企业 OAuth MCP 模板</div>
    <p class="desc">管理员在此统一配置一次地址与 OAuth 凭证；所有员工只看到上方的「去授权」按钮，各自用本人账号完成授权。</p>
    <form id="tpl-form" class="grid">
      <div><label>服务标识 (server_name)</label><input name="server_name" placeholder="test-oauth-mcp" required /></div>
      <div><label>员工侧显示名</label><input name="display_name" placeholder="公司内部研发服务" required /></div>
      <div class="full"><label>MCP URL</label><input name="url" placeholder="http://192.168.5.105:8095/mcp" required /></div>
      <div class="full"><label>简介（员工可见）</label><input name="description" placeholder="连接公司内部系统，按员工本人账号权限访问" /></div>
      <div><label>Client ID</label><input name="client_id" placeholder="test-octop-client" /></div>
      <div><label>Client Secret（留空保留旧值）</label><input name="client_secret" type="password" placeholder="公开客户端可留空" /></div>
      <div class="full"><label>Scope（可选）</label><input name="scope" placeholder="mcp:read mcp:tools" /></div>
      <div><label>授权端点（内网 IP 必填）</label><input name="authorization_endpoint" placeholder="http://192.168.5.105:8095/oauth/authorize" /></div>
      <div><label>令牌端点（内网 IP 必填）</label><input name="token_endpoint" placeholder="http://192.168.5.105:8095/oauth/token" /></div>
      <div class="full"><label>钉钉 Token 换票接口（可选，填后员工钉钉登录 Octop 时自动免授权换取 MCP Token）</label><input name="dingtalk_exchange_url" placeholder="http://127.0.0.1:8095/oauth/exchange-dingtalk" /></div>
      <div class="full" style="display:flex; gap:10px; justify-content:flex-end;">
        <button type="submit" class="btn-primary">保存模板</button>
      </div>
    </form>
  </div>
</div>

<script>
const token = localStorage.getItem("auth_token") || sessionStorage.getItem("auth_token") || "";
const msgEl = document.getElementById("msg");
function showMsg(text, kind="info") { msgEl.textContent = text; msgEl.className = "msg " + kind; }

async function api(path, opts={}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", "Authorization": "Bearer " + token, ...(opts.headers || {}) },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || data.message || ("HTTP " + res.status));
  return data;
}

async function startAuth(name) {
  try {
    const { authorize_url } = await api(`/api/corp/mcp-templates/${encodeURIComponent(name)}/authorize`, {
      method: "POST",
      body: JSON.stringify({ redirect_after: "/api/corp/mcp-auth" }),
    });
    window.location.href = authorize_url;
  } catch (e) { showMsg("发起授权失败：" + e.message, "err"); }
}

async function revokeAuth(name) {
  try {
    await api(`/api/corp/mcp-templates/${encodeURIComponent(name)}/authorization`, { method: "DELETE" });
    showMsg("已取消授权", "info");
    await load();
  } catch (e) { showMsg("取消失败：" + e.message, "err"); }
}

async function deleteTpl(name) {
  if (!confirm(`确定删除模板 ${name}？`)) return;
  try {
    await api(`/api/corp/mcp-templates/${encodeURIComponent(name)}`, { method: "DELETE" });
    showMsg("模板已删除", "info");
    await load();
  } catch (e) { showMsg("删除失败：" + e.message, "err"); }
}

async function load() {
  if (!token) {
    document.getElementById("subtitle").textContent = "请先在同一浏览器登录 Octop 控制台，再刷新本页。";
    return;
  }
  try {
    const data = await api("/api/corp/mcp-templates/my");
    document.getElementById("subtitle").textContent =
      `当前登录：${data.user.username}${data.user.is_admin ? "（管理员）" : "（员工）"} · 只需点击「去授权」用本人账号登录即可使用，无需配置任何 MCP 参数`;
    const box = document.getElementById("services");
    if (!data.services.length) {
      box.innerHTML = '<div class="card"><div class="desc">管理员暂未配置企业服务模板。</div></div>';
    } else {
      box.innerHTML = data.services.map(s => {
        const badge = s.authorized
          ? (s.needs_reauth ? '<span class="badge warn">需重新授权</span>' : '<span class="badge ok">已授权</span>')
          : '<span class="badge no">未授权</span>';
        const delBtn = data.user.is_admin ? `<button class="btn-danger" onclick="deleteTpl('${s.server_name}')">删模板</button>` : "";
        const revokeBtn = s.authorized ? `<button class="btn-ghost" onclick="revokeAuth('${s.server_name}')">解除授权</button>` : "";
        return `<div class="card"><div class="row">
          <div><div class="title">${s.display_name}${badge}</div><div class="desc">${s.description || "由管理员统一配置，使用您本人的账号权限访问"}</div></div>
          <div style="display:flex;gap:8px;flex-shrink:0;">
            <button class="btn-primary" onclick="startAuth('${s.server_name}')">${s.authorized ? "重新授权" : "去授权"}</button>
            ${revokeBtn}${delBtn}
          </div>
        </div></div>`;
      }).join("");
    }
    if (data.user.is_admin) {
      document.getElementById("admin-box").style.display = "block";
    }
  } catch (e) {
    showMsg("加载失败：" + e.message, "err");
  }
}

document.getElementById("tpl-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const name = String(fd.get("server_name") || "").trim();
  const payload = Object.fromEntries(fd.entries());
  delete payload.server_name;
  try {
    await api(`/api/corp/mcp-templates/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    showMsg(`模板 ${name} 已保存`, "info");
    await load();
  } catch (err) { showMsg("保存失败：" + err.message, "err"); }
});

load();
</script>
</body>
</html>
"""


def build_router(*, store: TemplateStore, octop: OctopClient) -> APIRouter:
    router = APIRouter(prefix="/api/corp", tags=["corp-portal"])
    user_sync_locks: dict[int, asyncio.Lock] = {}

    def _user_lock(user_id: int) -> asyncio.Lock:
        lock = user_sync_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            user_sync_locks[user_id] = lock
        return lock

    @router.get("/mcp-templates", summary="List enterprise OAuth MCP templates (admin)")
    async def list_templates(request: Request) -> dict[str, Any]:
        auth = _require_auth_header(request)
        user = await octop.get_me(auth)
        _require_admin(user)
        return {"templates": [t.to_admin_dict() for t in store.list_all()]}

    @router.put("/mcp-templates/{server_name}", summary="Create or update OAuth MCP template (admin)")
    async def upsert_template(
        server_name: str,
        body: TemplateUpsertBody,
        request: Request,
    ) -> dict[str, Any]:
        auth = _require_auth_header(request)
        user = await octop.get_me(auth)
        _require_admin(user)
        try:
            tpl = OAuthMcpTemplate.from_dict({"server_name": server_name, **body.model_dump()})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        saved = store.upsert(tpl, keep_existing_secret=True)
        return {"template": saved.to_admin_dict()}

    @router.delete("/mcp-templates/{server_name}", summary="Delete OAuth MCP template (admin)")
    async def delete_template(server_name: str, request: Request) -> dict[str, Any]:
        auth = _require_auth_header(request)
        user = await octop.get_me(auth)
        _require_admin(user)
        if not store.delete(server_name):
            raise HTTPException(status_code=404, detail=f"template {server_name!r} not found")
        return {"ok": True, "server_name": server_name}

    @router.api_route(
        "/mcp-sync",
        methods=["GET", "POST"],
        summary="Sync DingTalk-exchanged MCP tokens into current employee",
    )
    async def sync_my_mcp_tokens(request: Request) -> dict[str, Any]:
        # Fast-path for Nginx mirror: avoid calling Octop when no login is pending sync.
        if not store.has_pending_mcp_tokens():
            return {"ok": True, "synced": [], "skipped": True}
        auth = request.headers.get("authorization", "").strip()
        if not auth:
            raise HTTPException(status_code=401, detail="Missing Authorization header")
        user = await octop.get_me(auth)
        async with _user_lock(user.id):
            synced, _ = await _sync_pending_mcp_tokens(
                auth=auth, user=user, store=store, octop=octop
            )
        return {"ok": True, "synced": synced}

    @router.get("/mcp-templates/my", summary="List enterprise services for employee OAuth")
    async def list_my_services(request: Request) -> dict[str, Any]:
        auth = _require_auth_header(request)
        user = await octop.get_me(auth)
        if store.has_pending_mcp_tokens():
            async with _user_lock(user.id):
                synced, user_servers = await _sync_pending_mcp_tokens(
                    auth=auth, user=user, store=store, octop=octop
                )
        else:
            synced = []
            user_servers = await octop.get_custom_mcp_servers(auth)
        items: list[dict[str, Any]] = []
        for tpl in store.list_all():
            if not tpl.enabled:
                continue
            authorized, needs_reauth = _extract_auth_status(user_servers.get(tpl.server_name))
            items.append(
                {
                    "server_name": tpl.server_name,
                    "display_name": tpl.display_name,
                    "description": tpl.description,
                    "authorized": authorized,
                    "needs_reauth": needs_reauth,
                    "auto_synced": tpl.server_name in synced,
                }
            )
        return {
            "user": {"id": user.id, "username": user.username, "is_admin": user.is_admin},
            "services": items,
            "synced": synced,
        }

    @router.post(
        "/mcp-templates/{server_name}/authorize",
        summary="Provision template into employee custom-mcp and start Octop OAuth",
    )
    async def authorize_for_current_user(
        server_name: str,
        request: Request,
        body: AuthorizeBody | None = None,
    ) -> dict[str, Any]:
        auth = _require_auth_header(request)
        await octop.get_me(auth)
        tpl = store.get(server_name)
        if tpl is None or not tpl.enabled:
            raise HTTPException(status_code=404, detail=f"MCP template {server_name!r} not found")

        existing = await octop.get_custom_mcp_servers(auth)
        existing[tpl.server_name] = tpl.to_user_custom_mcp_spec()
        await octop.put_custom_mcp_servers(auth, existing)

        redirect_after = (body.redirect_after if body else None) or "/api/corp/mcp-auth"
        return await octop.start_custom_mcp_oauth(
            auth,
            server_name=tpl.server_name,
            redirect_after=redirect_after,
            forwarded_headers=_forwarded_headers(request),
        )

    @router.delete(
        "/mcp-templates/{server_name}/authorization",
        summary="Disconnect employee OAuth authorization for a template",
    )
    async def revoke_for_current_user(server_name: str, request: Request) -> dict[str, Any]:
        auth = _require_auth_header(request)
        await octop.get_me(auth)
        existing = await octop.get_custom_mcp_servers(auth)
        if server_name not in existing:
            return {"ok": True, "disconnected": False}
        del existing[server_name]
        await octop.put_custom_mcp_servers(auth, existing)
        return {"ok": True, "disconnected": True}

    @router.get("/mcp-auth", include_in_schema=False)
    async def employee_auth_portal() -> HTMLResponse:
        return HTMLResponse(_PORTAL_HTML)

    return router
