# Octop 企业扩展独立容器部署方案（`corp-portal` BFF）

> **前提**：本方案与现有方案**完全并存**，不改动已交付的进程内扩展 [`plugins/corp-mcp-oauth-ext`](../plugins/corp-mcp-oauth-ext)、只读挂载目录 `deploy/corp/ext`、CNB 源码构建镜像以及主题包 [`examples/corp-official-theme.zip`](../examples/corp-official-theme.zip)。

---

## 1. 为什么增加独立容器形态

目前已有三种交付方式，各自适用不同阶段：

| 部署形态 | 实现方式 | 适用场景 | 优缺点 |
|---|---|---|---|
| **方案 A：CNB 源码构建镜像**（已有） | `.cnb.yml` 源码构建 + 叠加 `deploy/corp/Dockerfile` | 希望一个镜像包含全部改动（含 `themes.ts` 修复） | 运维最简单；每次同步上游需重新跑一次 CI |
| **方案 B：Compose 只读挂载**（已有） | 官方原版镜像 + 挂载 `deploy/corp/ext` + `PYTHONPATH` | 不改官方镜像、仅需 `corp-mcp-oauth` 扩展 | 最轻量、支持后端彻底关闭员工连接器权限；仍与 Octop 同进程 |
| **方案 C：独立容器 BFF**（本方案） | 独立 `corp-portal` 容器 + Nginx 路径分流 | 未来要承载更多企业自有业务（SSO/OA 同步、审批流、审计看板、门户聚合），希望与 Octop 完全解耦、独立发版 | 进程/依赖/发版完全隔离；多维护一个轻量容器与反代路由 |

---

## 2. 整体架构

浏览器只访问统一域名（HTTPS），反向代理按路径分流，保证前端与 OAuth 回调同源：

```mermaid
flowchart LR
    U["员工 / 管理员浏览器"] -->|HTTPS 统一域名| GW["Nginx / Caddy 反向代理"]
    GW -->|"/api/corp/*"| CP["corp-portal 独立容器<br/>(FastAPI :8090)"]
    GW -->|"其他所有路径<br/>(含 /api/connectors/oauth/callback)"| OC["Octop 官方原版容器<br/>(:8088)"]
    CP -->|"HTTP 内部调用<br/>透传用户 JWT"| OC
    CP -->|"独立表 corp_mcp_templates"| PG[("PostgreSQL")]
    OC -->|"Octop 核心表"| PG
```

关键设计原则：
1. **零侵入 Octop**：直接跑官方原版 Octop 镜像，不挂载代码、不修改 `src/octop/`。
2. **统一登录态**：不自建账号体系，直接复用浏览器的 Octop JWT（`Authorization: Bearer <token>`）。
3. **OAuth 回调仍归 Octop 原生处理**：`GET /api/connectors/oauth/callback` 由 Nginx 直接路由给 Octop，Token 加密存储、刷新和 MCP 注入完全复用 Octop 原生能力。

---

## 3. 核心流程与 Octop HTTP 接口契约

### 3.1 身份与管理员校验
`corp-portal` 收到请求后，提取 `Authorization` 头，调用 Octop 内部地址校验身份（可做短 TTL 内存缓存，例如 30 秒）：
- `GET http://octop:8088/api/auth/me`
- 返回 `200`：取得 `user_id`、`username`、`is_admin`；
- 返回 `401`：直接透传 `401` 给前端。

### 3.2 企业 OAuth MCP 模板存储
- 在共享 PostgreSQL 中建立独立表（或独立 schema `corp_ext`），不碰 Octop 自身表结构：
  - `corp_mcp_templates(server_name PK, display_name, url, client_id, client_secret_enc, scope, authorization_endpoint, token_endpoint, default_open, enabled, description, updated_at)`
- `client_secret_enc` 使用独立环境变量 `CORP_SECRET_KEY`（Fernet）加密，与 Octop 密钥隔离。

### 3.3 员工一键授权流程
1. 员工访问 `/api/corp/mcp-auth`（由 `corp-portal` 返回页面，与现有界面完全一致）。
2. 页面调用 `GET /api/corp/mcp-templates/my`：
   - `corp-portal` 读取已启用的模板列表；
   - 携带员工 JWT 调用 `GET http://octop:8088/api/connectors/custom-mcp`，计算每个模板的 `authorized` / `needs_reauth` 状态；
   - 返回给前端（**不返回 URL、Client ID、Secret、端点**）。
3. 员工点击「去授权」→ `POST /api/corp/mcp-templates/{server_name}/authorize`：
   - `corp-portal` 用员工 JWT 调 `GET http://octop:8088/api/connectors/custom-mcp` 获取现有私有服务器列表；
   - 合并写入该模板（`shared=False`、`visibility="owner"`），调 `PUT http://octop:8088/api/connectors/custom-mcp` 保存；
   - 调 `POST http://octop:8088/api/connectors/oauth/start`（传 `kind="custom-mcp"`、`server_name`、`redirect_after="/api/corp/mcp-auth"`，并透传 `X-Forwarded-Proto` / `X-Forwarded-Host` 确保回调地址为外部 HTTPS 域名）；
   - 将返回的 `authorize_url` 返回前端，浏览器跳转完成 OAuth 授权。
4. OAuth 服务端回调 `https://<企业域名>/api/connectors/oauth/callback` → Nginx 交给 Octop 换取并保存 Token → 自动跳回 `/api/corp/mcp-auth`，页面显示「已授权」。

### 3.4 解除授权
- `DELETE /api/corp/mcp-templates/{server_name}/authorization`：
  - `corp-portal` 用员工 JWT 调 `GET /api/connectors/custom-mcp` → 移除对应 `server_name` → `PUT /api/connectors/custom-mcp`。

---

## 4. 关键限制与应对

| 项目 | 差异与限制 | 应对方案 |
|---|---|---|
| **员工角色权限** | 独立容器只能通过 HTTP 代员工调 `PUT /api/connectors/custom-mcp`，因此员工角色必须保留连接器写权限；若在后端角色禁用，该接口会返回 `403` | 后端角色保留连接器权限，通过热插拔主题包（`corp-official-theme.zip` 或精简主题）隐藏左侧「连接器」菜单；若必须后端强管控，改用方案 B（挂载模式） |
| **OAuth 回调域名** | Octop 对非 `localhost` 回调要求 HTTPS，且依赖请求头构造 `redirect_uri` | Nginx 必须配置 HTTPS 并透传 `Host`、`X-Forwarded-Proto`、`X-Forwarded-Host` |
| **与进程内扩展共存** | 若 Octop 容器同时装了 `corp-mcp-oauth` 扩展，两边都会提供 `/api/corp/*` | Nginx 按路径明确指向 `corp-portal` 即可覆盖；推荐独立容器模式直接使用官方原版镜像，不要同时挂载 `deploy/corp/ext` |

---

## 5. 建议目录结构与编排示例

新增独立目录（不影响现有 `plugins/corp-mcp-oauth-ext` 和 `deploy/corp/`）：

```text
services/
  corp-portal/
    Dockerfile                 # python:3.12-slim + fastapi + httpx + psycopg + cryptography
    pyproject.toml
    corp_portal/
      __init__.py
      app.py                   # FastAPI 入口 + /health
      octop_client.py          # 封装对 http://octop:8088/api/* 的 HTTP 调用
      store.py                 # PostgreSQL corp_mcp_templates CRUD + Fernet 加密
      router.py                # /api/corp/mcp-templates* + /api/corp/mcp-auth
    tests/
      test_router.py
deploy/
  corp/
    docker-compose.standalone.yml
    nginx.conf
```

### Nginx 路由片段（`deploy/corp/nginx.conf`）
```nginx
server {
    listen 443 ssl;
    server_name octop.corp.example.com;

    # 独立企业扩展容器
    location /api/corp/ {
        proxy_pass http://corp-portal:8090;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }

    # Octop 主服务（含 SSE 流式对话与 OAuth 回调）
    location / {
        proxy_pass http://octop:8088;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_buffering off;
    }
}
```

### Docker Compose 片段（`deploy/corp/docker-compose.standalone.yml`）
```yaml
services:
  nginx:
    image: nginx:1.27-alpine
    ports:
      - "443:443"
    volumes:
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
      - ./certs:/etc/nginx/certs:ro
    depends_on: [octop, corp-portal]

  corp-portal:
    build: ../../services/corp-portal
    environment:
      - OCTOP_INTERNAL_URL=http://octop:8088
      - DATABASE_URL=postgresql://octop:octop@postgres:5432/octop
      - CORP_SECRET_KEY=${CORP_SECRET_KEY}
    depends_on:
      postgres:
        condition: service_healthy
      octop:
        condition: service_started

  octop:
    image: ghcr.nju.edu.cn/tencentcloud/octop:latest   # 原版镜像，无需改动
    environment:
      - OCTOP_DATABASE_DRIVER=postgresql
      - OCTOP_DATABASE_HOST=postgres
      - OCTOP_SSRF_ALLOWLIST=${OCTOP_SSRF_ALLOWLIST:-}
      - OCTOP_SSRF_ALLOW_HTTP=${OCTOP_SSRF_ALLOW_HTTP:-}

  postgres:
    image: pgvector/pgvector:pg16
```

---

## 6. 后续可在独立容器内平滑扩展的能力

拆出 `corp-portal` 后，所有与 Agent 运行时无关的企业治理能力都可以直接落在这里，不再触碰 Octop：
1. **企业 SSO / OA 组织架构同步**：定时同步部门/员工 → 调 Octop Admin API 建账号、分配默认专家模板。
2. **统一审计与用量大盘**：只读查询 PostgreSQL `usage_log` / `audit_log`，对外提供部门维度费用与调用报表。
3. **审批流集成**：敏感 MCP/专家开通走企微/钉钉/飞书审批，审批通过后自动授权。
4. **企业统一门户**：把「企业服务授权」「个人额度」「帮助中心」聚合在一个独立前端/BFF 中。

---

## 7. 实施与验收步骤

1. **搭建 `services/corp-portal/` 骨架**（FastAPI + `httpx` + `psycopg` + `cryptography`）→ 验证：`pytest services/corp-portal/tests` 全绿。
2. **本地联调**：用 `corp-portal` 连本机 Octop（`http://127.0.0.1:8088`）和 Docker PG → 验证：管理员配模板、普通员工一键跳转 `test-oauth-mcp` 完成授权、对话调用 `whoami` 返回员工本人身份。
3. **补齐容器与 Nginx 编排**（`deploy/corp/docker-compose.standalone.yml` + `nginx.conf`）→ 验证：`docker compose config` 校验通过，容器健康检查全绿。
4. **接入 CNB CI**：在 `.cnb.yml` 新增 `corp-portal` 镜像构建（`docker.cnb.cool/yyf_test/octop/corp-portal:latest`），与 Octop 镜像独立发布。
