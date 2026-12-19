# corp-portal（Octop 企业扩展独立容器 BFF）

与进程内扩展 [`plugins/corp-mcp-oauth-ext`](../../plugins/corp-mcp-oauth-ext) 提供完全一致的 `/api/corp/*` 接口和授权页面，但以**独立 Docker 容器**运行，不侵入 Octop 镜像。

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `OCTOP_INTERNAL_URL` | `http://octop:8088` | 容器内访问 Octop 主服务的地址 |
| `DATABASE_URL` | `sqlite:///./corp_portal.db` | PostgreSQL 或 SQLite 连接串（独立表 `corp_mcp_templates`） |
| `CORP_SECRET_KEY` | （必填，生产务必替换） | 加密 `client_secret` 的密钥（Fernet 密钥或任意强口令） |
| `PORT` | `8090` | 监听端口 |

## 一键启动（独立容器编排）

```bash
docker compose -f deploy/corp/docker-compose.standalone.yml up -d --build
```

> 注意：独立容器模式通过 HTTP 调 Octop 的 `/api/connectors/custom-mcp`，员工角色需保留 `connector_custom` 权限（靠前端主题隐藏连接器菜单）。若需后端彻底禁用该权限，请继续使用进程内扩展（`deploy/corp/ext` 挂载或 CNB 企业镜像）。

## 钉钉免二次授权 MCP（OIDC 桥接）配置

在环境变量中额外配置以下参数后，`corp-portal` 会自动提供标准 OIDC 签发者（`/api/corp/oidc`），并在员工钉钉登录时静默调用模板的 `dingtalk_exchange_url` 换取 MCP Bearer Token、自动写入员工私有 `custom-mcp`：

| 变量 | 说明 |
|---|---|
| `CORP_PUBLIC_BASE_URL` | 对外访问根地址（如 `https://octop.corp.example.com` 或 `http://127.0.0.1:8080`） |
| `CORP_OIDC_CLIENT_ID` | Octop OIDC 客户端 ID（默认 `octop-oidc`） |
| `CORP_OIDC_CLIENT_SECRET` | Octop OIDC 客户端密钥（默认 `octop-oidc-secret`） |
| `DINGTALK_CLIENT_ID` | 钉钉应用 AppKey |
| `DINGTALK_CLIENT_SECRET` | 钉钉应用 AppSecret |

完整接入步骤与时序图见 [`docs/corp-ext-standalone-plan.md`](../../docs/corp-ext-standalone-plan.md#8-钉钉单点登录免二次授权-mcp-方案方案-1已落地验证)。
