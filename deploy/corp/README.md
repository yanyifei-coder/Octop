# Octop 企业版部署说明

> **部署提醒：请使用独立容器编排 [`docker-compose.standalone.yml`](./docker-compose.standalone.yml) 启动！**
> 该模式包含 `Nginx 网关 + corp-portal（钉钉 OIDC 桥接 / MCP 免二次授权）+ Octop + PostgreSQL`，
> **不要**再用下面的旧版 `docker-compose.yml`（仅叠加进程内插件，不支持钉钉静默换票免二次授权）。

## 一、标准启动方式（独立容器方案，推荐）

文件地址：`deploy/corp/docker-compose.standalone.yml`（或内网 GitLab：`http://192.168.180.62:8848/openclaw/octop/-/blob/main/deploy/corp/docker-compose.standalone.yml`）

在仓库根目录执行：

```bash
# 1. 复制环境变量模板并修改配置（.env 已被 gitignore 忽略，切勿提交到仓库）
cp deploy/corp/.env.example deploy/corp/.env

# 2. 编辑 deploy/corp/.env，确认以下关键配置：
#    - CORP_SECRET_KEY：改为强随机串（加密 MCP 凭证与换票 Token，设定后不要改）
#    - OCTOP_GATEWAY_PORT：对外网关端口（默认 8088；如设为 8090，下面 BASE_URL 端口也要一致）
#    - CORP_PUBLIC_BASE_URL：外部访问地址，例如 http://<服务器IP>:<网关端口>
#    - CORP_OIDC_CLIENT_ID / CORP_OIDC_CLIENT_SECRET：与 Octop 后台 OIDC 配置一致
#    - DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET：钉钉应用 AppKey / AppSecret
#    - OCTOP_SSRF_ALLOWLIST：放行 <服务器IP> 与 MCP 服务器内网 IP（英文逗号分隔）
#    - OCTOP_SSRF_ALLOW_HTTP=true：内网 HTTP 调用必须开启

# 3. 启动（--env-file 显式指定 .env，避免读取不到环境变量）
docker compose --env-file deploy/corp/.env -f deploy/corp/docker-compose.standalone.yml up -d

# 拉取镜像不构建本地镜像时（默认 image 走 CNB 制品库）：
docker compose --env-file deploy/corp/.env -f deploy/corp/docker-compose.standalone.yml pull
docker compose --env-file deploy/corp/.env -f deploy/corp/docker-compose.standalone.yml up -d
```

启动后还需完成两处后台配置（启用钉钉扫码一次登录、免二次授权调用企业 MCP）：

1. **钉钉开放平台后台**：回调域名添加 `<CORP_PUBLIC_BASE_URL>/api/corp/oidc/dingtalk/callback`。
2. **Octop 管理员后台**（用户管理 → 单点登录 → OpenID Connect）：
   - 签发者 URL：`<CORP_PUBLIC_BASE_URL>/api/corp/oidc`
   - 客户端 ID / 密钥：与 `.env` 中 `CORP_OIDC_CLIENT_ID` / `CORP_OIDC_CLIENT_SECRET` 一致
   - 保存 → 测试连接 → 启用（不要直接配原生钉钉 SSO）。

详细方案说明见 [`docs/corp-ext-standalone-plan.md`](../../docs/corp-ext-standalone-plan.md)。

---

## 二、旧模式：Octop 企业版镜像（官方镜像 + 进程内插件叠加，仅作存档参考）

不改官方源码，只在官方镜像上叠一层，把 [`plugins/corp-mcp-oauth-ext`](../../plugins/corp-mcp-oauth-ext) 装进 `/app/.venv`。
容器怎么重建、重启，扩展都在；升级 Octop 只要换基础镜像标签重新构建。

## 1. 构建

在仓库根目录：

```bash
docker build -f deploy/corp/Dockerfile -t octop-corp:latest .
# 国内拉不到 ghcr.io：
docker build -f deploy/corp/Dockerfile \
  --build-arg OCTOP_BASE_IMAGE=ghcr.nju.edu.cn/tencentcloud/octop:latest \
  -t octop-corp:latest .
```

构建最后一步会检查扩展能否被 Octop 加载，打印 `extensions: ['corp_mcp_oauth']` 即成功。

内网服务器不能构建时：在能联网的机器上构建后
`docker save octop-corp:latest | gzip > octop-corp.tar.gz`，拷到服务器 `docker load < octop-corp.tar.gz`。

## 2. 运行

`deploy/corp/.env` 示例：

```env
OCTOP_PORT=8088
OCTOP_DEFAULT_PASSWORD=ChangeMe123
OCTOP_DATABASE_DRIVER=postgresql
OCTOP_DATABASE_HOST=postgres.corp.local
OCTOP_DATABASE_PORT=5432
OCTOP_DATABASE_NAME=octop
OCTOP_DATABASE_USER=octop
OCTOP_DATABASE_PASSWORD=octop
# 内网 OAuth MCP
OCTOP_SSRF_ALLOWLIST=192.168.180.140
OCTOP_SSRF_ALLOW_HTTP=true
```

```bash
docker compose -f deploy/corp/docker-compose.yml up -d --build
```

已有官方 compose 的话，只需把 `image:` 换成 `octop-corp:latest` 并去掉 `build:`。

## 3. 验证

浏览器打开 `http://<服务器>:8088/api/corp/mcp-auth`，能看到「企业服务授权」页面即可。
侧边栏按钮需再上传主题 [`examples/corp-official-theme.zip`](../../examples/corp-official-theme.zip)（应用设置 → 主题）。

## 4. 升级 Octop

```bash
docker build -f deploy/corp/Dockerfile \
  --build-arg OCTOP_BASE_IMAGE=ghcr.io/tencentcloud/octop:<新版本> \
  -t octop-corp:latest .
docker compose -f deploy/corp/docker-compose.yml up -d
```

数据（数据库、`/data/.octop`）不受影响。
