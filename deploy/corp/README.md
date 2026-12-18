# Octop 企业版镜像（官方镜像 + 企业扩展）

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
