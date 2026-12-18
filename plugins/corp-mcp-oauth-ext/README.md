# corp-mcp-oauth（Octop 服务端扩展）

通过 Octop 官方 `octop.extensions` 机制，实现 **「管理员配置一次 OAuth MCP 地址与凭证，员工只需点一下用本人账号授权」**，零改动 `src/octop/` 核心源码。

## 核心接口

- **管理员**（需 `is_admin`）：
  - `GET /api/corp/mcp-templates`：查看全部企业 OAuth MCP 模板
  - `PUT /api/corp/mcp-templates/{server_name}`：新增/更新模板（`client_secret` 加密存入 Octop `settings_repo`）
  - `DELETE /api/corp/mcp-templates/{server_name}`：删除模板
- **普通员工**（仅需已登录 Octop，不需要任何连接器管理权限）：
  - `GET /api/corp/mcp-templates/my`：查看可用企业服务及本人授权状态（**不暴露 URL / Client ID / Secret / 端点**）
  - `POST /api/corp/mcp-templates/{server_name}/authorize`：自动将模板下发到当前员工私有 `custom-mcp` 并直接启动 Octop 原生 OAuth 2.0 + PKCE 授权流
  - `DELETE /api/corp/mcp-templates/{server_name}/authorization`：解除当前员工本人的授权
- **内置可视化页面**：`/api/corp/mcp-auth`（员工看到极简一键授权卡片，管理员额外看到模板配置表单）

## 本地安装

```bash
uv pip install --no-deps -e plugins/corp-mcp-oauth-ext
```

重启 Octop 后访问 `http://localhost:5173/api/corp/mcp-auth`（或 `http://127.0.0.1:8088/api/corp/mcp-auth`）即可使用。
