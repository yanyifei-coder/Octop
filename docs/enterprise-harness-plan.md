# 企业轻量级 Agent Harness 平台改造与落地规划（基于 Octop）

> **定位**：基于官方 `TencentCloud/Octop`（`1.0.3b12+`）构建企业内部轻量级 AI Agent 平台。  
> **核心原则**：**零 Fork 魔改核心源码**、**浏览器即开即用**、**员工零配置（无感知 MCP / Skill / 沙箱 / 记忆）**、**代码全在隔离沙箱运行**、**按员工实例化专家天然隔离记忆与工作区**。

---

## 1. 产品目标与设计原则

### 1.1 两类用户的极简分工

| 视角 | 看到的内容与操作 | 屏蔽的复杂度 |
| --- | --- | --- |
| **普通员工（Web 浏览器）** | 登录后直接进入对话工作台：选择岗位专家、发消息/传文件、查看沙箱运行产物、检索授权知识库 | 完全看不到 MCP、Skill、模型密钥、Prompt、存储后端、终端、远程桌面、记忆配置 |
| **企业管理员（统一后台）** | 集中维护模型供应商、MCP/连接器（含内网 OAuth MCP）、Skill 技能包、沙箱后端、企业知识库、岗位专家模板、角色与用户组授权 | 一次配置，按组/全员生效；支持热更新与版本升级 |

### 1.2 四条架构红线

1. **不动 `src/octop/` 核心代码**：所有企业定制能力收敛在官方扩展点（`octop.extensions`、`Plugin`、`Themes`），上游发新版时直接换基础镜像。
2. **数据面统一进 PostgreSQL**：控制面、知识库（含 pgvector 向量与图谱）、技能包源、对话历史与原生专家记忆统一由同一台 PostgreSQL 承载；不再引入额外的外部记忆服务。
3. **员工记忆与工作区天然隔离**：采用 **「管理员发布专家模板 → 每位员工拥有独立专家实例」** 模式，每个员工的专家拥有独立 `agent_id`，记忆、对话与沙箱工作区天然互不串味。
4. **代码执行严禁落宿主**：禁用默认 `local_shell`，所有专家工作区统一绑定命名沙箱后端（`corp-sandbox`），验证期用本机 `docker` 沙箱，生产期无缝切换为 `e2b_compat` / `CubeSandbox`。

---

## 2. 整体系统架构

```text
                                 ┌───────────────────────────────────────────────────┐
                                 │  Octop Enterprise Thin Layer (基于 octop:*-lite)   │
  员工浏览器 ──── HTTPS ────────► │  • Web 对话台 + LDAP/OIDC + RBAC 最小权限         │
  管理员后台 ──── HTTPS ────────► │  • 专家模板与编排 + MCP/Skill 后台集中装配         │
                                 │  • [薄层 1] plugins/corp-pii-guard  (kind: hook)  │
                                 │  • [薄层 2] corp-octop-ext (octop.extensions)     │
                                 │  • [可选]   极简员工端前端 (Theme 或 /work 挂载)    │
                                 └──────────────┬─────────────────────────┬──────────┘
                                                │                         │
                               控制面/知识库/记忆/历史                 隔离代码执行
                                                ▼                         ▼
                                     ┌────────────────────┐      ┌────────────────┐
                                     │  PostgreSQL 16     │      │  命名沙箱后端   │
                                     │   (+ pgvector)     │      │  corp-sandbox  │
                                     │  • 用户/角色/专家   │      │  • 验证:docker │
                                     │  • 知识库/向量/图谱 │      │  • 生产:e2b /  │
                                     │  • 技能包源/租约    │      │    CubeSandbox │
                                     │  • 专家记忆/历史    │      └────────────────┘
                                     └────────────────────┘
```

### 2.1 四层存储分工（为何几乎零 SQLite）

设置 `OCTOP_DATABASE_DRIVER=postgresql` 后：

| 存储层 | 归属存储 | 说明 |
| --- | --- | --- |
| **1. 控制面**（用户、角色、专家、模型、通道、Cron、密钥、租约） | **PostgreSQL** | 不再生成 `octop.db` |
| **2. 技能包源 & 知识库**（原文、向量索引、实体图谱） | **PostgreSQL (+ pgvector)** | 需在 PG 首次初始化时执行 `CREATE EXTENSION IF NOT EXISTS vector;` |
| **3. 专家记忆 & 对话历史**（`octop-memory` + Checkpoints） | **PostgreSQL** | 默认自动复用控制面 PG，按员工独立专家实例隔离；无需额外记忆服务 |
| **4. 专家工作区文件**（`SOUL.md`、技能、上传附件、代码产物） | **命名沙箱 / 共享存储** | 见第 4 节选型指南 |
| **本机 `/data/.octop`** | 容器本地独立卷 | 仅放 `.initialized`、`octop-login.txt` 及本机运行缓存（若启用飞书通道会生成 `feishu-dedup.sqlite`，仅做单机去重） |

---

## 3. 核心改造模块设计

### 3.1 零代码配置层（直接利用 Octop 原生能力）

1. **企业登录**：接入公司 **LDAP / OIDC / OAuth**（支持 MFA）。
2. **最小权限员工角色（RBAC）**：
   - 新建或修改默认 `user` 角色，**取消勾选**：`skills`、`skill_builtin`、`skill_market`、`connectors`、`experts`、`storage_backends`、`terminal`、`desktop`、`browser`、`tasks` 等所有管理与开发类权限。
   - **效果**：对话功能（Chat）不受管理权限门控，员工端只看到干净的对话台与已分配专家。
3. **管理员集中装配**：
   - 统一维护模型 Provider、MCP/连接器、Skill 包、企业知识库；
   - **内网 OAuth MCP**：在 `.env` 配置 `OCTOP_SSRF_ALLOWLIST`（支持单 IP、CIDR 网段、域名后缀）与 `OCTOP_SSRF_ALLOW_HTTP=true`；若目标为局域网 IP，在「OAuth 应用凭证」中显式填写 `Client ID`、`授权端点`、`令牌端点` 保存并探测即可完成管理员统一授权并按组共享；
   - **专家模板与隔离**：管理员维护岗位专家模板并统一绑定 `named:corp-sandbox`，每位员工从模板实例化自己名下的专家副本，记忆与工作区天然隔离。

### 3.2 薄层 1：企业隐私脱敏插件（`plugins/corp-pii-guard`）

> 状态：**二期规划**（`kind: hook` 插件，`priority=10`）。

Octop 底座已内置通用 PII 脱敏（后台安全策略直接开启，覆盖邮箱、信用卡、IP、主流 API Key、中国大陆手机号及 18 位身份证号，见 `octop_harness.middleware.pii`）。本插件在此基础上补齐**企业专属合规能力**：

1. **企业自定义规则库（热加载）**：管理员通过挂载的 YAML/JSON 规则文件维护内部工号、客户/合同编号、项目代号、内网域名、数据库连接串、公司专属密钥前缀及敏感词典，员工无感知。
2. **双出口全链路拦截**：
   - **`awrap_model_call`**：发往外部 LLM 前对用户输入与上下文脱敏；
   - **`awrap_tool_call`**：拦截沙箱脚本、数据库或 MCP 返回结果中的批量敏感字段，防止工具输出把生产数据泄露给外部模型；
   - **高优先级（`priority=10`）**：确保敏感信息在进入模型和沉淀进长期记忆前已被处理。
3. **分级处置策略**：
   - **不可逆掩码（`mask`）**：私钥、密码、Token 等高危凭证直接打码；
   - **会话内可逆占位（`placeholder`）**：客户名、项目代号、工号等发往模型前替换为 `[CUST_1]` / `[EMP_1]`（映射表仅驻留当前回合内存不落盘），模型回复后按需还原给员工；
   - **高危阻断（`block`）**：命中绝密标记或私钥块直接拦截并记审计日志（仅记规则名、时间、员工 ID，不落原文）。

### 3.3 薄层 2：企业服务端扩展（`octop.extensions`）

> 状态：**二期规划**（独立 Python 包 `corp-octop-ext`，遵循 `docs/extensions.md`）。

通过 `[project.entry-points."octop.extensions"]` 挂载：
1. **新员工自动从模板实例化标配专家（`on_startup`）**：监听/巡检新入职或首次 SSO 登录的员工账号，按所属部门/用户组自动从管理员模板复制出该员工的独立专家实例并绑定 `named:corp-sandbox`——彻底消除“员工首次登录还要自己去市场点安装”的断点。
2. **企业定制路由（`configure_app` + `public_paths`）**：按需扩展审批回调、定制 SSO 钩子、部门 Token 用量报表导出等 `/api/corp/*` 接口。

### 3.4 可插拔前端演进（按需启用）

- **阶段 1（0 开发量）**：使用官方默认前端 + RBAC 隐藏普通员工所有配置入口。
- **阶段 2（企业品牌化 / 极简员工端）**：
  - **方案 A（整站 Theme）**：基于 `examples/theme-starter/` 构建极简 SPA，打包上传至 **应用设置 → 主题**，免重启生效。
  - **方案 B（前后台分流，推荐）**：通过 `octop.extensions` 的 `configure_app` 将极简员工前端静态挂载到 `/work`（调 `/api` 与 `/ws`），官方 `/` 后台仅保留给管理员使用，无需重写管理后台。
- **局部卡片**：插件携带 `ui/dist/index.js` 可在对话气泡里直接渲染审批单、报表等自定义组件。

---

## 4. 存储与沙箱后端选型指南

Octop 支持多种工作区后端，核心区别在于 **「能否执行 Shell/代码」**、**「文件是否持久」**、**「能否跨副本共享」**。所有专家建议统一引用命名后端 `named:corp-sandbox`，底层类型随时可热切换。

### 4.1 全部可选后端对比

| 后端类型 | 能否跑 Shell/代码 | 文件是否持久 | 能否跨多副本共享 | 特点与适用场景 |
| --- | --- | --- | --- | --- |
| **本地目录** (`local_shell` / `filesystem`) | ✅（宿主） | ✅（本机盘） | ❌ | **企业生产禁用**：直接跑在 Octop 宿主容器内，无隔离且多副本不共享 |
| **本机 Docker 沙箱** (`docker`) | ✅（容器隔离） | ✅（容器/卷） | ❌（仅单机） | **单机验证首选**：零额外服务，支持 `memory`/`cpus`/`pids_limit`/`allow_network` 与 `sandbox_scope: user/agent`；Octop 会自动剥离 `volumes` 防止挂载宿主机目录 |
| **E2B 兼容沙箱** (`e2b_compat`) | ✅（远程隔离） | 可选（`persistent` 持久 / `ephemeral` 按需） | ✅ | **企业生产推荐**：对接任意兼容 E2B SDK 的远程沙箱服务，支持休眠复用（`auto_pause`）及 `agent`/`user` 作用域，完美匹配多副本 Octop |
| **CubeSandbox** (`cubesandbox`) | ✅（远程隔离） | ✅ | ✅ | **K8s 集群推荐**：持久化工作区 + 分布式锁 + 工作区备份，官方 Helm Chart 已原生集成 |
| **OpenSandbox** (`opensandbox`) | ✅（远程隔离） | ❌（停止销毁） | ✅ | 仅适合无状态临时脚本执行，不保留工作区文件 |
| **PostgreSQL** (`postgres`) | ❌（纯文件） | ✅ | ✅ | 复用现有 PG，零新增组件；适合存 `SOUL.md`、文本、配置、中小文件；不适合存海量几百 MB 大文件 |
| **对象存储** (`s3`/`cos`/`oss`/`obs`/`tos`/`custom` 如 MinIO) | ❌（纯文件） | ✅ | ✅ | 容量无限、成本低，最适合存多用户上传的大文档/表格/媒体归档 |

### 4.2 主流沙箱方案优劣势与部署门槛对比

| 沙箱方案 | 底层隔离 | 部署与硬件门槛 | 核心优势 | 主要劣势 / 限制 |
| --- | --- | --- | --- | --- |
| **本机 Docker** (`docker`) | Linux 容器（共享宿主内核） | **最低**：任意支持 Docker 的机器即可，**无需 KVM、无需 K8s** | • 零额外服务，5 分钟跑通验证<br>• 支持 `memory`/`cpus`/`pids_limit` 与 `user`/`agent` 作用域<br>• Octop 自动禁宿主机 `volumes` 挂载 | • **无闲置自动回收**，人数多时常驻容器易吃光内存（需薄层补定时 `docker stop`）<br>• 绑定单机 Docker，无法跨节点共享<br>• 隔离强度弱于 microVM |
| **E2B 兼容 / E2B Embed** (`e2b_compat`) | **Firecracker microVM**（独立内核） | **中等**：需要 **Linux + `/dev/kvm`**（物理机或开启嵌套虚拟化的云虚机），**无需 K8s**（E2B Embed 支持 Docker Compose 一键部署） | • 硬件级强隔离，冷启动快<br>• **原生支持 `auto_pause: true` 闲置休眠与自动唤醒**，极大节省闲置算力<br>• Octop 后台直接填 `api_url`/`api_key`，可配多实例、天然支持 Octop 多副本 | • 无 KVM 的普通虚拟机跑不起来<br>• E2B Embed 依赖预分配大页内存（建议 16 GB+ RAM）<br>• 相比本机 Docker 多维护一套沙箱服务 |
| **CubeSandbox** (`cubesandbox`) | **RustVMM + KVM microVM**（独立内核，<60ms 冷启动） | **较高**：需要 **Linux + `/dev/kvm`**，且控制面为 **K8s + Helm**（无大 K8s 时可用单机 K3s 替代） | • 同样兼容 E2B 协议，内置 `cube-lifecycle-manager` 自动休眠唤醒<br>• **与 Octop 深度集成**：官方镜像已预装 SDK，内置分布式锁与每轮对话工作区备份，Helm Chart 原生对接 | • 部署组件较多，无 K8s 团队运维门槛偏高<br>• 连接参数走 Octop 容器环境变量（全局配置），不如 `e2b_compat` 在后台灵活多实例配置 |
| **OpenSandbox** (`opensandbox`) | 远程沙箱容器/环境 | **中等**：需独立部署 OpenSandbox 服务端 | • 按需创建、停止即销毁，不留脏状态<br>• 跨副本无状态扩展简单 | • **不保留工作区文件**（每次启动重新 seed），不适合持续协作的办公/研发工作区 |

**按公司机房条件一句话选型**：
- **无 KVM（普通虚拟机）**：选 **本机 Docker（`sandbox_scope: user`）+ 薄层定时 `docker stop` 回收**（或采购云厂商 E2B 兼容沙箱服务）。
- **有 Linux + KVM，但不想维护 K8s**：优先 **自建 E2B Embed（Docker Compose）+ Octop `e2b_compat`（`persistent` + `auto_pause: true`）**。
- **有 Linux + KVM，且已有 K8s / 愿意上单机 K3s**：可选 **CubeSandbox + Octop `cubesandbox`**，享受最深的 Octop 集群集成与工作区备份。

### 4.3 组合模式（`composite`）使用规则

需要同时兼顾 **「隔离执行代码」+「大文件/资料持久化共享」** 时，可用组合模式按路径前缀拼接：

```json
{
  "type": "composite",
  "default": { "type": "named", "name": "corp-sandbox" },
  "routes": {
    "/shared": { "type": "named", "name": "corp-minio-or-pg" }
  }
}
```

**两条硬性注意**：
1. **沙箱必须放 `default`**（`CompositeBackend.execute` 只把 Shell 命令发给 `default`，放 `routes` 无法跑代码）。
2. **`routes` 是 Agent 文件工具层面的虚拟路由，不是容器内 FUSE 挂载**：专家调用文件工具读写 `/shared/...` 正常生效，但直接在沙箱里跑 `python script.py /shared/a.csv` 时，沙箱 Linux 目录里看不到 `/shared`，需要通过文件工具中转或依赖沙箱自身持久化。

### 4.4 推荐演进路径（零改专家配置）

1. **验证期（单机最快）**：后台创建命名后端 `corp-sandbox`，类型选 **`docker`**（配 `image: python:3.12-slim`、`sandbox_scope: user`、`memory: 512m`、`cpus: 1`、`pids_limit: 128`、`command_timeout: 120`）。
2. **生产期（多副本/正式上线）**：后台直接把 `corp-sandbox` 的类型切换为 **`e2b_compat`（`lifecycle: persistent` + `auto_pause: true`）** 或 **`cubesandbox`**，填好 `api_url` / `api_key` / `template`；**所有专家配置和薄层代码一行不用改**。
3. **大多数企业场景不需要混合后端**：持久化沙箱本身就能保存工作区文件，不必画蛇添足套 `composite`；仅在纯文档问答专家（不需要跑代码）时直接绑 `postgres` 或对象存储，或需要额外挂载超大共享只读资料库时再考虑 `composite`。

### 4.5 沙箱生命周期控制与资源防爆策略

Octop 把沙箱生命周期绑定在 Agent 的启动 / 停止 / 删除事件上，**Octop 自身目前没有内置“闲置自动停止沙箱”的调度器**，不同沙箱表现如下：

| 沙箱后端 | 启动 / 复用 | 专家停止 / Octop 重启 (`close()`) | 闲置回收策略 |
| --- | --- | --- | --- |
| **本机 Docker** (`docker`) | 按 `sandbox_scope`（`user`/`agent`/`fixed`）复用或新建容器 | **默认容器保持运行**（仅 `auto_remove=True` 时停止并删除） | ❌ 无自动回收；短期多用户使用时应设 `sandbox_scope: user` 控容器数，并可在 `corp-octop-ext` 加定时任务对闲置容器执行 `docker stop`（只停不删，下次自动拉起） |
| **OpenSandbox** (`opensandbox`) | 每次启动新建，并重新 seed 模板 | **立刻 `destroy()` / `kill()` 销毁** | 由 OpenSandbox 服务端 `timeout` 控制 |
| **CubeSandbox** (`cubesandbox`) | 按 `user`/`agent` 重连或新建，每轮后台异步归档 | 仅释放本地句柄，远端保持存活 | 由 CubeSandbox 服务端管理 |
| **E2B 兼容** (`e2b_compat`) | `persistent` 按 metadata 重连复用；`ephemeral` 每次新建 | `persistent` 释放句柄保留远端（删专家时 `destroy()`）；`ephemeral` 立刻 `kill()` | ✅ **原生支持服务端自动休眠**：开启 `auto_pause: true` + `timeout` 后透传 `on_timeout: pause` 与 `auto_resume: true`，闲置释放算力、唤醒保留文件 |

### 4.6 沙箱模式下记忆、模板与 Skill 的加载机制（含避坑点）

使用沙箱后端时，四类数据走的是不同通道：

| 组件 | 加载与存储路径 | 关键注意事项 |
| --- | --- | --- |
| **长期记忆 & 对话历史** | **不进沙箱**：由 Octop 进程直接读写 **PostgreSQL**，模型调用时注入上下文 | 沙箱销毁、重建或迁移均不影响记忆与历史 |
| **`SOUL.md` / 专家模板 / 工作区 `skills/`** | Octop 初始化专家时通过 `BackendWorkspace`（底层 `aupload_files`）**直接上传写入沙箱内部工作区**（如 `/workspace/SOUL.md`、`/workspace/skills/...`） | 持久化沙箱写一次长期复用；临时沙箱（`opensandbox` / `e2b ephemeral`）每次启动自动重新上传 |
| **插件技能（`kind: skill`）** | 专家启动时由 Octop 自动复制到沙箱工作区 `skills/<name>/` | 原生支持沙箱，沙箱内 Python/Shell 可直接执行技能脚本 |
| **⚠️ 全局「技能包（Skill Packages）」直接挂载** | **当前不支持沙箱后端**：源码强制限制只允许 `local_shell` / `filesystem` 本地后端，沙箱绑定会报 `SKILL_PACKAGE_BACKEND_UNSUPPORTED` | **避坑做法**：给沙箱专家装配企业 Skill 时，不要直接挂载全局技能包 ID，而是将 Skill **内置进专家模板** 或打包为 **`kind: skill` 插件**（或在专家工作区直接安装到 `skills/`） |

---

## 5. 部署与扩容方案

### 5.1 镜像交付方式（极简两行 Dockerfile）

```dockerfile
FROM ghcr.nju.edu.cn/tencentcloud/octop:1.0.3b12-lite
COPY corp-octop-ext /tmp/corp-octop-ext
RUN uv pip install --python /app/.venv/bin/python /tmp/corp-octop-ext && rm -rf /tmp/corp-octop-ext
```

### 5.2 验证期 Docker Compose 参考（单机最简闭环）

`.env`（精简无冗余）：

```env
OCTOP_PORT=8090
OCTOP_PG_USER=octop
OCTOP_PG_PASSWORD=请替换为强密码
OCTOP_PG_DB=octop
OCTOP_PG_PORT=5433
# 如需接入内网 OAuth MCP（支持单 IP、CIDR 网段、域名，逗号分隔）
OCTOP_SSRF_ALLOWLIST=192.168.180.140
OCTOP_SSRF_ALLOW_HTTP=true
```

`docker-compose.yml`：

```yaml
services:
  octop:
    image: ghcr.nju.edu.cn/tencentcloud/octop:1.0.3b12-lite
    container_name: octop
    restart: unless-stopped
    depends_on:
      postgres:
        condition: service_healthy
    ulimits:
      nofile:
        soft: 65535
        hard: 65535
    ports:
      - "${OCTOP_PORT:-8090}:${OCTOP_PORT:-8090}"
    volumes:
      - ${OCTOP_DATA:-${HOME:-/root}/.octop}:/data/.octop
      # 验证期启用本机 Docker 沙箱需要；生产切 E2B 远程沙箱后移除此行
      - /var/run/docker.sock:/var/run/docker.sock
    environment:
      - HOME=/data
      - OCTOP_BIND_HOST=0.0.0.0
      - OCTOP_PORT=${OCTOP_PORT:-8090}
      - OCTOP_LOG_LEVEL=info
      - OCTOP_ADMIN_USERNAME=${OCTOP_ADMIN_USERNAME:-admin}
      - OCTOP_DEFAULT_PASSWORD=${OCTOP_DEFAULT_PASSWORD:-}
      - OCTOP_DATABASE_DRIVER=postgresql
      - OCTOP_DATABASE_HOST=postgres
      - OCTOP_DATABASE_PORT=5432
      - OCTOP_DATABASE_NAME=${OCTOP_PG_DB:-octop}
      - OCTOP_DATABASE_USER=${OCTOP_PG_USER:-octop}
      - OCTOP_DATABASE_PASSWORD=${OCTOP_PG_PASSWORD:-octop}
      - OCTOP_SSRF_ALLOWLIST=${OCTOP_SSRF_ALLOWLIST:-}
      - OCTOP_SSRF_ALLOW_HTTP=${OCTOP_SSRF_ALLOW_HTTP:-}

  postgres:
    image: pgvector/pgvector:pg16
    container_name: octop-postgres
    restart: unless-stopped
    ports:
      - "127.0.0.1:${OCTOP_PG_PORT:-5433}:5432"
    environment:
      POSTGRES_USER: ${OCTOP_PG_USER:-octop}
      POSTGRES_PASSWORD: ${OCTOP_PG_PASSWORD:-octop}
      POSTGRES_DB: ${OCTOP_PG_DB:-octop}
    volumes:
      - octop_pgdata:/var/lib/postgresql/data
      - ./postgres/init-vector.sql:/docker-entrypoint-initdb.d/01-vector.sql:ro
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $${POSTGRES_USER} -d $${POSTGRES_DB}"]
      interval: 5s
      timeout: 5s
      retries: 10

volumes:
  octop_pgdata:
```

### 5.3 单机到多副本 / K8s 的平滑扩容条件

当并发提升或需要不停机升级时，**无需迁移数据库**，只需补齐 4 点即可横向扩容（对齐官方 `deploy/docker/docker-compose.cluster.yml` 与 `deploy/helm/octop`）：
1. 增加 `octop` 副本，**每个副本挂载各自独立的 `/data/.octop` 卷**（严禁多容器共享同一 NFS 目录）；
2. 前置反向代理（HAProxy / NGINX Ingress / Traefik）开启 **Cookie 粘性会话**（`OCTOP_AFFINITY`）、关闭响应缓冲（`proxy-buffering: off`）、长超时（`3600s`）；
3. `corp-sandbox` 从本机 `docker` 切换为远程持久化沙箱（`e2b_compat` 或 `cubesandbox`），移除 `docker.sock` 挂载；
4. IM 通道、Cron 定时任务和 OAuth 刷新由 Octop 内置 PostgreSQL 租约自动保证单活，故障约 90 秒内自动切换。

---

## 6. 分阶段实施路线与验收标准

### Phase 1：最小闭环验证（1–2 天，0 代码开发）
- [ ] 启动 `Octop (-lite)` + `PostgreSQL (pgvector)`（挂载 `docker.sock`）
- [ ] 后台配置命名后端 `corp-sandbox`（本机 `docker` 沙箱 + 内存/CPU/PIDs 限制）
- [ ] 配置「普通员工」最小权限角色 + 开启内置 PII 脱敏 + 装配 1~2 个带 MCP/Skill 的专家模板
- [ ] 验证内网 OAuth MCP 管理员统一授权并按组共享
- **验收标准**：普通员工浏览器登录 → 看不到任何 MCP/Skill/后台设置 → 使用个人实例化专家在隔离沙箱执行 Python 脚本并返回产物 → 不同员工的记忆与工作区完全隔离

### Phase 2：企业自动化与合规薄层（3–5 天）
- [ ] 开发 `plugins/corp-pii-guard`（`kind: hook`，`priority=10`）：企业自定义脱敏规则、工具返回脱敏、可逆占位/高危阻断与命中审计
- [ ] 开发 `corp-octop-ext`（`octop.extensions`）：新员工首次登录/建号自动从模板实例化部门标配专家
- [ ] 接入企业 **LDAP / OIDC** 单点登录
- **验收标准**：新员工用公司 SSO 首次打开浏览器，零手工配置即可直接对话；含公司敏感词/工号/密钥的输入与工具返回均被准确脱敏或拦截

### Phase 3：生产高可用与品牌定制（按需）
- [ ] 将 `corp-sandbox` 切换为远程持久化 **E2B 兼容沙箱** 或 **CubeSandbox**，移除 `docker.sock` 挂载
- [ ] 扩展为 2+ 副本 Octop（Docker Compose 或 K8s Helm）+ Cookie 粘性代理 + 托管高可用 PG
- [ ] （可选）通过 `Themes` 或 `octop.extensions` 挂载 `/work` 极简企业品牌员工端前端
- **验收标准**：单副本滚动升级期间业务不中断，全量核心数据（控制面、知识库、记忆、历史）可通过 PG `pg_dump` 完整备份恢复

---

## 7. 架构选型备忘：为何选“官方 Octop + 薄层”而非 Fork

| 维度 | 官方 Octop + 薄层扩展（本方案） | 社区重型 Fork（如 Octop-Enterprise） |
| --- | --- | --- |
| **内核与生态** | 紧跟官方最新 `octop-harness 1.0.15+`，原生支持 E2B / CubeSandbox / pgvector / OIDC / MFA | 停留在旧版 `octop-harness 1.0.3`，已与上游分叉 |
| **部署体量** | 极轻（单 `-lite` 镜像 + PG + 沙箱），纯浏览器访问，零额外外部服务 | 较重（需源码构建 3 镜像 + 自建 Go IM 服务 + 分发桌面客户端） |
| **升级维护成本** | 极低（换基础镜像即可升级底座，企业代码全在薄层包内） | 长期背负整仓合并与自定义协议升级负担 |
| **隔离方式** | 员工独立专家实例 + PG 原生记忆 + 命名沙箱，零额外同步复杂度 | 需维护独立分片、停止证明与多库同步 |

---

## 8. 独立容器 BFF 方案（`corp-portal`）与钉钉一次登录免授权 MCP

> 本章整合自已落地的独立容器部署方案与钉钉 OIDC 桥接验证结果。该方案与进程内扩展（`plugins/corp-mcp-oauth-ext`）、只读挂载目录（`deploy/corp/ext`）、CNB 源码构建镜像以及主题包（`examples/corp-official-theme.zip`）**完全并存**。

### 8.1 三种交付形态对比

| 部署形态 | 实现方式 | 适用场景 | 优缺点 |
|---|---|---|---|
| **方案 A：CNB 源码构建镜像** | `.cnb.yml` 源码构建 + 叠加 `deploy/corp/Dockerfile` | 希望一个镜像包含全部改动（含 `themes.ts` 422 修复） | 运维最简单；每次同步上游需重新跑一次 CI |
| **方案 B：Compose 只读挂载** | 官方原版镜像 + 挂载 `deploy/corp/ext` + `PYTHONPATH` | 不改官方镜像、仅需 `corp-mcp-oauth` 扩展 | 最轻量、支持后端彻底关闭员工 `connector_custom` 权限；仍与 Octop 同进程 |
| **方案 C：独立容器 BFF（推荐生产）** | 独立 `corp-portal` 容器 + Nginx 路径分流 | 承载钉钉 OIDC 桥接、SSO/OA 同步、审批流、审计看板等企业治理能力，希望与 Octop 完全解耦、独立发版 | 进程/依赖/发版完全隔离，天然支持前后端横向扩容；多维护一个轻量容器与反代路由 |

### 8.2 独立容器整体架构

浏览器只访问统一入口，反向代理按路径分流，保证前端与 OAuth 回调同源：

```mermaid
flowchart LR
    U["员工 / 管理员浏览器"] -->|HTTPS 统一域名| GW["Nginx 反向代理<br/>(gateway :80 → 8088)"]
    GW -->|"/api/corp/*"| CP["corp-portal 独立容器<br/>(FastAPI :8090)"]
    GW -->|"其他所有路径<br/>(含 SSE / WS / oauth/callback)"| OC["Octop 容器<br/>(:8088)"]
    CP -->|"HTTP 内部调用<br/>透传用户 JWT"| OC
    CP -->|"corp_mcp_templates<br/>corp_pending_mcp_tokens<br/>只读 user_sso_identities"| PG[("PostgreSQL<br/>(pgvector)")]
    OC -->|"Octop 核心表"| PG
```

关键设计原则：
1. **零侵入 Octop 核心**：`src/octop/` 0 行改动；`corp-portal` 独立构建发布（约 64 MB）。
2. **统一登录态**：不自建账号体系，复用浏览器的 Octop JWT（`Authorization: Bearer <token>`）。
3. **OAuth 回调与 MCP 连接仍归 Octop 原生处理**：Token 存储、刷新和 MCP 调用完全复用 Octop 原生能力。

### 8.3 钉钉单点登录免二次授权 MCP 核心原理（已落地验证）

针对企业 MCP 采用 **「钉钉 Token 换取 MCP 自有 Token」** 的认证模式，`corp-portal` 内置了 **钉钉 → 标准 OIDC 桥接层（`services/corp-portal/corp_portal/oidc_bridge.py`）**，实现 **员工只扫一次钉钉码登录 Octop，无需二次点击授权即可直接以本人身份调用企业 MCP**，且对 Octop 核心与企业 MCP 网关均保持 **0 改动**。

#### 默认钉钉 SSO 的断层
使用 Octop 原生钉钉 SSO 登录时，上游钉钉的 `userAccessToken` 只用于一次性拉取用户资料，随后即被丢弃，不会持久化，也不会透传给 MCP：

```text
员工扫码 → Octop 拿到钉钉 access_token → 查用户信息 → 签发 Octop JWT → 丢弃钉钉 access_token
                                                                            ↓
                                                        后续调用 MCP 时无凭证 → 必须二次授权
```

#### 桥接方案的三个衔接阶段
1. **阶段一 · 借道原生 OIDC 截获钉钉 Token**
   - Octop 后台不直接配“钉钉 SSO”，而是配“标准 OIDC”，签发者（Issuer）指向 `corp-portal` 的 `/api/corp/oidc`。
   - 员工点击登录时，Octop 生成 `state`、`nonce` 和 PKCE `code_challenge` 后跳到 `GET /api/corp/oidc/authorize`。
   - `corp-portal` 暂存该 OIDC 会话后，把浏览器重定向到钉钉 OAuth 2.0 扫码页；因此**钉钉回调的第一站是 `corp-portal`**（`GET /api/corp/oidc/dingtalk/callback`），`corp-portal` 用 `authCode` 换取真实的 `dingtalk_access_token` 以及员工的 `unionId`（缺省回退 `openId`）和昵称。
2. **阶段二 · 登录瞬间静默换票并加密暂存**
   - 趁 `dingtalk_access_token` 还在本次回调请求的内存里，`corp-portal` 遍历 `corp_mcp_templates` 中所有 `enabled=true` 且配置了 `dingtalk_exchange_url` 的 MCP 模板。
   - 逐个向对应 MCP 网关发送 `POST <dingtalk_exchange_url>`（请求体 `{"dingtalk_access_token": "..."}`），换回**只属于该员工本人**的 `mcp_access_token`（兼容响应字段 `access_token` / `token` 及 `expires_in`）。
   - 因为此时 Octop 尚未完成登录、还没签发 Octop JWT，`corp-portal` 还不知道对应的 Octop `user_id`；所以先用 `CORP_SECRET_KEY`（Fernet）加密，以 `(dingtalk_sub, server_name)` 为复合主键暂存到 `corp_pending_mcp_tokens` 中（记录 `expires_at`）。
   - 单个 MCP 换票失败仅记警告日志，不阻断员工登录 Octop 主系统。
3. **阶段三 · 以 `unionId` 为锚点认领并静默注入私有 MCP**
   - `corp-portal` 向 Octop 返回一次性 `code`；Octop 调用 `POST /api/corp/oidc/token`（使用标准库 `parse_qs` 解析表单，校验 `client_id` / `client_secret` 和 PKCE `code_verifier`）。
   - `corp-portal` 使用进程内生成的 **RS256 密钥对**（通过 `/.well-known/jwks.json` 暴露公钥）签发标准 `id_token`，关键字段 **`sub = unionId`**（`nonce` / `aud` / `iss` 严格匹配）。
   - Octop 验签通过后签发自身 JWT，并自动在共享 PostgreSQL 的 `user_sso_identities` 表中绑定 `(user_id, provider_id, subject=unionId)`。
   - 员工进入控制台后，侧边栏自动调用 `GET /api/corp/mcp-templates/my`（也可显式调用 `POST /api/corp/mcp-sync`）：
     1. 透传员工 JWT 调 Octop `GET /api/auth/me` 取得 `user_id`；
     2. 查询 PG `user_sso_identities` 找出该 `user_id` 对应的 `subject`（即 `unionId`），并兜底尝试 `username`；
     3. 从 `corp_pending_mcp_tokens` 取出所有未过期、待同步的 `mcp_access_token`；
     4. 调 Octop `GET /api/connectors/custom-mcp` 读取现有私有 MCP 列表，合并写入：
        ```json
        {
          "transport": "streamable_http",
          "url": "<模板 MCP URL>",
          "display_name": "<员工侧显示名>",
          "enabled": true,
          "default_open": true,
          "shared": false,
          "visibility": "owner",
          "headers": {
            "Authorization": "Bearer <mcp_access_token>"
          }
        }
        ```
     5. 调 Octop `PUT /api/connectors/custom-mcp` 保存（保留该员工其它自建 MCP），成功后删除已消费的暂存记录，返回 `authorized: true`。

#### 完整交互时序

```mermaid
sequenceDiagram
    participant U as 员工浏览器
    participant OC as Octop 原版
    participant CP as corp-portal (OIDC 桥接)
    participant DT as 钉钉 OAuth 2.0
    participant MCP as 企业 MCP 网关
    participant PG as PostgreSQL

    U->>OC: 点击「使用 钉钉 继续」（Octop 原生 OIDC）
    OC->>CP: GET /api/corp/oidc/authorize (PKCE + nonce + state)
    CP->>DT: 302 跳转 login.dingtalk.com/oauth2/auth
    DT-->>CP: GET /api/corp/oidc/dingtalk/callback?authCode=...
    CP->>DT: 换取 dingtalk_access_token + unionId / nick
    loop 每个配置了 dingtalk_exchange_url 的启用模板
        CP->>MCP: POST dingtalk_exchange_url (传 dingtalk_access_token)
        MCP-->>CP: 返回员工专属 mcp_access_token + expires_in
        CP->>PG: Fernet 加密写入 corp_pending_mcp_tokens(unionId, server_name)
    end
    CP-->>OC: 302 /api/auth/oidc/callback?code=...&state=...
    OC->>CP: POST /api/corp/oidc/token (校验 PKCE)
    CP-->>OC: 返回 RS256 id_token (sub = unionId)
    OC->>PG: 写入 user_sso_identities(user_id, subject = unionId)
    OC-->>U: 登录成功进入控制台（签发 Octop JWT）
    U->>CP: GET /api/corp/mcp-templates/my（侧边栏自动触发）
    CP->>OC: GET /api/auth/me（获取 user_id）
    CP->>PG: 查 user_sso_identities 映射 unionId → 取出 mcp_access_token
    CP->>OC: GET/PUT /api/connectors/custom-mcp（写入私有 Bearer Header）
    CP->>PG: 清除已消费的 corp_pending_mcp_tokens 记录
    CP-->>U: 返回 authorized=true, synced=[...]（0 次点击授权）
```

> 兼容说明：若某个企业 MCP 暂未提供 `dingtalk_exchange_url`，仍可按原 OAuth 模板配置走 `/api/corp/mcp-templates/{server_name}/authorize` → `/api/connectors/oauth/callback` 一键授权，两种模式可混用。

### 8.4 数据表、安全隔离与已知约束

| 数据表 | 所属 | 关键字段 | 作用与安全策略 |
|---|---|---|---|
| `corp_mcp_templates` | `corp-portal` | `server_name`、`url`、`client_id`、`client_secret_enc`、`dingtalk_exchange_url` 等 | 仅管理员可写；`client_secret` 用 `CORP_SECRET_KEY`（Fernet）加密；员工接口不返回 URL / 凭证 |
| `corp_pending_mcp_tokens` | `corp-portal` | `(dingtalk_sub, server_name)`、`token_enc`、`expires_at` | 登录到进主页期间的短时中转表；Token 全程 Fernet 加密，过期跳过，同步完成后立即删除 |
| `user_sso_identities` | Octop 原生（只读复用） | `(user_id, provider_id, subject)` | `corp-portal` 仅执行 `SELECT subject ... WHERE user_id = ?`，不修改 Octop 表结构 |

**安全与隔离保证**：
- **按人严格隔离**：`mcp_access_token` 均由员工本人钉钉扫码换取，并以 `shared=False`、`visibility="owner"` 写入本人私有 `custom-mcp` 配置，其他人不可见、不可复用。
- **零长期存储钉钉 Token**：`dingtalk_access_token` 仅在回调请求内存中用于一次换票，**不落库、不进日志**。
- **绕开内网 OAuth 限制**：写入 Octop 的是标准 `Authorization: Bearer <token>` Header，不依赖内网 MCP 的 OAuth 自动发现端点，也不受 Octop 对非 `localhost` OAuth 回调必须 HTTPS 的校验限制。
- **零改造 MCP 对接**：若公司真实 MCP 网关换票接口的入参/出参字段名不同，只需调整 `corp-portal` 中的 `_default_exchange_mcp_token()`，MCP 网关无需改动。

**已知约束与应对**：
- **员工角色权限**：独立容器模式通过员工 JWT 调 `PUT /api/connectors/custom-mcp`，因此员工角色需保留 `connector_custom` 权限（靠热插拔主题隐藏连接器菜单）。若要求后端彻底关闭员工 `connector_custom` 权限，则改用方案 B（`deploy/corp/ext` 只读挂载或 CNB 企业镜像）。
- **Token 过期续期**：若企业 MCP 网关换票接口只返回短期 `access_token`，过期后员工重新点一次「使用 钉钉 继续」登录即可自动换新覆盖。
- **多副本 OIDC 密钥**：`corp-portal` 当前在进程启动时生成 RS256 密钥对（`OidcKeyPair`）；若部署多个 `corp-portal` 副本，需改为通过环境变量/挂载卷共享同一份 RSA 私钥。
- **无主题自动触发兜底**：未启用带自动轮询按钮的主题包时，直接访问 `/api/corp/mcp-auth` 或调用 `POST /api/corp/mcp-sync` 同样会触发认领与注入。

### 8.5 实际目录结构与 CNB 制品镜像

```text
services/corp-portal/
  Dockerfile                 # python:3.12-slim + PyJWT + fastapi + httpx + psycopg + cryptography
  pyproject.toml
  README.md
  corp_portal/
    __init__.py
    app.py                   # FastAPI 入口 + /health + 挂载业务与 OIDC 路由
    config.py                # PortalSettings + Fernet 密钥构建
    octop_client.py          # 透传用户 JWT 调用 Octop REST API
    oidc_bridge.py           # 钉钉 → 标准 OIDC 桥接 + 静默换票
    store.py                 # PostgreSQL / SQLite 模板与暂存 Token 加密存储
    router.py                # /api/corp/mcp-templates* + /api/corp/mcp-sync + /api/corp/mcp-auth
  tests/
    test_portal.py
    test_oidc_bridge.py
deploy/corp/
  docker-compose.standalone.yml   # 4 容器统一从 docker.cnb.cool 拉取
  nginx.conf                      # /api/corp/ → corp-portal，其余 → octop
  .env.example                    # 完整环境变量模板
```

CNB 制品库已就绪的全部 4 个镜像（`docker-compose.standalone.yml` 默认指向，服务器无需访问 Docker Hub / GHCR）：
- `docker.cnb.cool/yyf_test/octop/nginx:1.27-alpine`
- `docker.cnb.cool/yyf_test/octop:latest`
- `docker.cnb.cool/yyf_test/octop/corp-portal:latest`
- `docker.cnb.cool/yyf_test/octop/octop-postgres:latest`

### 8.6 服务器一键部署与初始化步骤

1. **拉起 4 个容器**
   ```bash
   git clone https://cnb.cool/yyf_test/Octop.git   # 已有仓库则 cd Octop && git pull
   cd Octop
   cp deploy/corp/.env.example deploy/corp/.env
   # 编辑 deploy/corp/.env：填写 CORP_PUBLIC_BASE_URL、CORP_SECRET_KEY、
   # CORP_OIDC_CLIENT_SECRET、DINGTALK_CLIENT_ID/SECRET、OCTOP_SSRF_ALLOWLIST、OCTOP_DEFAULT_PASSWORD
   docker login docker.cnb.cool                    # 用户名 cnb，密码填 CNB 访问令牌
   docker compose -f deploy/corp/docker-compose.standalone.yml pull
   docker compose -f deploy/corp/docker-compose.standalone.yml up -d
   ```
2. **钉钉开放平台**（应用能力 → 登录与分享 → 重定向 URL）：
   - 登记 `<CORP_PUBLIC_BASE_URL>/api/corp/oidc/dingtalk/callback`。
3. **Octop 管理员后台**（用户管理 → 单点登录 → OpenID Connect）：
   - 签发者 URL：`<CORP_PUBLIC_BASE_URL>/api/corp/oidc`
   - 客户端 ID / 密钥：与 `.env` 中 `CORP_OIDC_CLIENT_ID` / `CORP_OIDC_CLIENT_SECRET` 一致
   - 授权范围：`openid profile email` → **保存 → 测试连接 → 启用**。
4. **企业服务授权中心**（`<CORP_PUBLIC_BASE_URL>/api/corp/mcp-auth`）：
   - 管理员只需填 4 项：**服务标识 / 员工侧显示名 / MCP URL / 钉钉 Token 换票接口（`dingtalk_exchange_url`）**；其余 OAuth 字段全部留空。
5. **启用企业主题包**（应用设置 → 主题）：
   - 上传 `examples/corp-official-theme.zip`（CNB 镜像已含 422 修复，支持直接网页上传）。

### 8.7 钉钉免二次授权两套方案对比

| 对比维度 | 方案 1：钉钉 → OIDC 桥接（采用） | 方案 2：原生钉钉 SSO + `unionId` 内部换票 |
|---|---|---|
| **Octop 核心改动** | 0 改动 | 0 改动 |
| **企业 MCP 网关改动** | **0 改动**（复用现有钉钉 Token 换票接口） | 需新增内网高权限 `unionId` 换票接口 |
| **Token 过期续期** | 过期后员工重新点一次钉钉登录自动刷新 | 支持后台定时静默续期 |
| **多 MCP 接入成本** | 配 `dingtalk_exchange_url` 即生效 | 每个 MCP 均需单独改造支持 `unionId` 换票 |
| **安全边界** | 凭钉钉真实用户 Token 换票，最小权限 | 需严格管控内网代换任意用户 Token 的密钥 |

### 8.8 后续可在 `corp-portal` 内平滑扩展的能力

拆出 `corp-portal` 后，所有与 Agent 运行时无关的企业治理能力都可以直接落在这里，不再触碰 Octop：
1. **企业 SSO / OA 组织架构同步**：定时同步部门/员工 → 调 Octop Admin API 建账号、分配默认专家模板。
2. **统一审计与用量大盘**：只读查询 PostgreSQL `usage_log` / `audit_log`，对外提供部门维度费用与调用报表。
3. **审批流集成**：敏感 MCP/专家开通走企微/钉钉/飞书审批，审批通过后自动授权。
4. **企业统一门户**：把「企业服务授权」「个人额度」「帮助中心」聚合在一个独立前端/BFF 中。
