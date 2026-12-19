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
