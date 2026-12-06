# 企业 ERP 系统

面向中小企业的进销存一体化 ERP 系统，前后端分离，覆盖系统管理、基础资料、采购、销售、库存、财务与报表等模块。

当前已完成：**平台与认证**（统一响应、JWT 登录/刷新/登出/改密、动态路由与菜单、按钮级权限、本人/本部门/全部数据范围、操作与登录日志、Excel 导入导出与异步任务）、**系统管理**（用户 / 角色 / 权限 / 部门 / 字典 / 参数）、**基础资料**（商品 / 分类 / 单位 / 仓库 / 供应商 / 客户 / 员工 / 部门）、**采购全链路 P-01～P-04**（申请 → 订单 → 入库 → 退货，含审核状态机、单号运行时、库存流水与应付联动）、**销售全链路**（报价 / 订单 / 出库 / 退货）、**库存 I-01～I-05**（实时库存 / 出入库流水 / 调拨 / 盘点 / 预警）、**财务 F-01～F-06**（应收 / 应付 / 收款 / 付款 / 费用 / 对账单）、**报表中心 R-01～R-05**（经营看板 / 采购报表 / 销售报表 / 库存报表 / 财务报表）。

后端回归 `pytest -m "not postgres" -q` 当前 **388 passed, 4 skipped**（本地临时 SQLite；跳过的 4 项为 shell 语法检查等环境依赖项）；E2E-1～E2E-4 场景化验收（采购 / 销售 / 库存 / 权限四条业务闭环）已覆盖库存、流水、应收应付三账一致断言。

已完成 N-01 Docker Compose 一键部署（PostgreSQL / Redis / MinIO / 后端 / Celery worker / Celery beat / 前端 / Nginx，默认生成 HTTPS 自签名证书）、N-02 定时备份/恢复（pg_dump -Fc、Redis RDB、MinIO 镜像、校验和、日/月保留与恢复演练）、N-03 安全基线（bcrypt、JWT、CORS、Secure Cookie、CSRF 双提交、安全响应头、空闲超时）、N-04 性能与兼容（复合索引、缓存熔断/单飞、N+1 治理、慢查询日志与压测脚本，12/13 压测用例达标）、N-05 测试与契约（后端覆盖率 82%、OpenAPI schema 快照契约、前端 Vitest 16 项、CI 覆盖率门禁 ≥70%）与 N-06 监控与告警（/metrics 指标暴露、Prometheus / Grafana / Alertmanager 告警规则、Sentry 错误追踪）；E2E-1～E2E-4 场景化端到端验收已完成，**M5 上线保障批次全部闭环**。批次计划见 `需求条目拆分.md`。

---

## 技术栈

| 层 | 选型 |
|---|---|
| 前端 | Vue 3 + TypeScript + Vite + Vue Router + Pinia + Element Plus + Axios + ECharts |
| 后端 | Python 3.11+ + FastAPI + Pydantic v2 + SQLAlchemy 2.0（异步） + Alembic |
| 数据库 | PostgreSQL 16（开发期也可用 SQLite） |
| 缓存 | Redis 7（未配置时自动退化为进程内缓存） |
| 部署 | Docker + Docker Compose + Nginx |

---

## 目录结构

```text
erp系统/
├── backend/                 # FastAPI 后端
│   ├── app/
│   │   ├── api/v1/          # 路由层：router.py + endpoints/
│   │   ├── core/            # 配置、安全、依赖注入、异常
│   │   ├── db/              # 引擎、会话、建表与种子数据
│   │   ├── models/          # SQLAlchemy 模型
│   │   ├── schemas/         # Pydantic 模型（Create/Update/Out/Query）
│   │   ├── repositories/    # 数据访问层
│   │   ├── services/        # 业务逻辑层
│   │   └── utils/           # 分页、单号、Excel 等工具
│   ├── alembic/             # 数据库迁移脚本
│   ├── tests/               # pytest 测试
│   └── requirements.txt
├── frontend/                # Vue 3 前端
│   └── src/
│       ├── api/             # 接口封装
│       ├── types/           # TypeScript 类型
│       ├── stores/          # Pinia 状态
│       ├── views/           # 页面
│       ├── components/      # 公共组件（BaseCard、ExportButton 等）
│       ├── layouts/         # 布局
│       ├── directives/      # v-perm 按钮权限指令
│       └── styles/          # 全局样式
├── docker-compose.yml
└── *.md                     # 需求、表设计、接口清单等项目文档
```

后端分层依赖单向：`api → services → repositories → models`，业务逻辑只写在 Service 层。

---

## 快速开始

### 1. 后端

```powershell
cd backend

# 创建并激活虚拟环境（Windows PowerShell）
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 安装依赖
pip install -r requirements.txt

# 配置环境变量：复制模板后修改
Copy-Item .env.example .env
```

`.env` 关键项：

| 变量 | 说明 |
|---|---|
| `ENVIRONMENT` | `development` / `test` / `production`；生产环境会启用强制安全校验 |
| `DATABASE_URL` | 默认 PostgreSQL；仅开发/测试可改为 `sqlite+aiosqlite:///./erp.db`，生产禁止 SQLite 与占位连接串 |
| `REDIS_URL` | 可留空；启动日志会标记 `not configured` 并使用进程内缓存 |
| `SECRET_KEY` | JWT 签名密钥；生产必须是至少 32 字符的强随机值，禁止占位/常见开发值 |
| `INITIAL_ADMIN_PASSWORD` | 首次空库管理员密码；生产必填，至少 8 位且同时含字母、数字 |
| `BACKEND_CORS_ORIGINS` | 允许的前端来源（JSON 数组） |

启动：

```powershell
uvicorn app.main:app --reload --port 8000
```

首次启动会自动建表并写入种子数据（幂等）：

- 默认管理员用户名：`admin`；开发环境未显式配置时保留兼容口令 `admin123`，生产环境必须通过 `INITIAL_ADMIN_PASSWORD` 提供强口令
- 内置角色：`admin`（超级管理员）、`viewer`（只读）
- 基础菜单与按钮权限、示例商品分类与单位

接口文档：<http://localhost:8000/docs>

### 2. 前端

```powershell
cd frontend

pnpm install
pnpm dev
```

访问 <http://localhost:5173>。开发环境 Vite 已把 `/api` 代理到 `http://localhost:8000`，后端 CORS 也放行了所有 localhost 端口。

---

## 数据库迁移

开发期首次启动会自动 `create_all` 建表；结构变更与生产环境请使用 Alembic：

```powershell
cd backend
alembic upgrade head                                  # 应用迁移
alembic revision --autogenerate -m "描述本次变更"      # 生成新迁移
```

---

## 测试与代码检查

```powershell
# 后端
cd backend
pytest                                                # 单元/接口测试（tests/）
ruff check app tests                                  # 代码检查（行宽 100）

# 前端
cd frontend
npm run type-check                                    # vue-tsc 类型检查
npm run lint                                          # ESLint
```

测试使用独立的 SQLite，`TESTING=true` 时会禁用连接池，避免跨事件循环复用连接。

---

## Docker 部署

> 完整的服务器部署步骤、CI/CD 流水线配置与故障排查清单见 [`docs/部署与流水线说明.md`](docs/部署与流水线说明.md)。


仓库提供 `docker-compose.yml`（PostgreSQL / Redis / MinIO / 后端 / Celery worker / Celery beat / 前端 / Nginx）与一键部署脚本（`scripts/`）。后端容器启动先执行 `alembic upgrade head`，应用再补齐种子；`cert-init` 在缺证书时生成自签名证书，Nginx 默认启用 HTTPS（80 自动跳转 443）。

> 说明：项目后端当前使用本地 `exports/` 目录存储导出文件，未实际接入 MinIO，compose 中的 minio 服务仅作后续扩展保留。

### 一键部署（推荐）

在服务器项目根目录执行：

```bash
bash scripts/deploy.sh
```

`deploy.sh` 会自动：缺 `.env` 时从 `.env.example` 复制 → 写入 `ENVIRONMENT=production` → 调用 `gen-env-secrets.sh` 为占位的 `DB_PASSWORD` / `SECRET_KEY` / `MINIO_PASSWORD` / `INITIAL_ADMIN_PASSWORD` 生成至少 256 bit 随机值 → 在启动前执行 `check-env.sh` 静态安全自检（失败即停止）→ `docker compose up -d --build` → 轮询后端健康检查。生产配置会拒绝弱密钥、SQLite、占位数据库连接串和缺失/弱初始管理员密码。

### 手动部署

```bash
cp .env.example .env
# 必须设置 ENVIRONMENT=production，并配置非占位 DATABASE_URL、强 SECRET_KEY 与 INITIAL_ADMIN_PASSWORD
bash scripts/gen-env-secrets.sh .env
SKIP_RUNTIME_CHECKS=1 bash scripts/check-env.sh   # 启动前静态校验；非 0 时禁止继续
docker compose up -d --build
```

启动后访问 `https://<服务器IP>/`（自签名证书会提示不受信任，生产请用 `scripts/setup-https.sh <域名>` 替换为 Let's Encrypt 证书）。首次登录使用部署时写入的 `INITIAL_ADMIN_PASSWORD`，登录后应立即轮换；禁止在生产保留默认口令。

### 部署辅助脚本

| 脚本 | 作用 |
|------|------|
| `scripts/deploy.sh` | 一键：准备 `.env` + 强密钥 + 构建启动 + 健康检查 |
| `scripts/gen-env-secrets.sh [env路径]` | 为 `.env` 中的占位项生成至少 256 bit 随机 `DB_PASSWORD`/`SECRET_KEY`/`MINIO_PASSWORD`/`INITIAL_ADMIN_PASSWORD`，任一生成失败即退出 |
| `scripts/setup-https.sh <域名>` | certbot 申请 Let's Encrypt 证书并启用 HTTPS（需域名 A 记录指向本机、80 端口放通） |
| `scripts/backup.sh [--down]` | 立即备份 PostgreSQL/Redis/MinIO，生成 SHA256SUMS 并按日/月策略清理；`--down` 备份后停机 |
| `scripts/restore.sh <备份目录> [--yes]` | 校验备份、停写服务、pg_restore、回填 MinIO、升级迁移并校验关键表行数 |
| `scripts/check-acr.sh <registry> <用户名> <密码>` | ACR 自检：登录 → 校验命名空间 → 检查 `erpa-backend`/`erpa-frontend` 仓库是否存在 |
| `scripts/check-env.sh` | 部署环境自检：`.env`/`.acr.env` 关键配置、ACR 登录与镜像可读性、容器状态、密钥文件权限 |

### 启用 HTTPS

```bash
bash scripts/setup-https.sh your.domain.com
```

脚本会申请证书、写入 HTTPS 版 `nginx/nginx.conf`（80→443 跳转）并热重载；证书 90 天有效，续期后需重新复制到 `nginx/certs` 并 `nginx -s reload`（脚本末尾给出 `--deploy-hook` 写法）。

### 数据持久化与备份

- 数据均在命名卷：`pgdata`（PostgreSQL）、`redisdata`（Redis）、`miniodata`（MinIO），不随容器删除丢失。
- 自动备份：Compose 的 `backup` 服务启动即备份一次，之后按 `BACKUP_INTERVAL_SECONDS`（默认 86400 秒）循环；备份目录为 `backups/YYYYMMDD-HHMMSS/`，含 `erp.dump`（pg_dump -Fc）、`redis_dump.rdb`、`minio/` 与 `SHA256SUMS`。
- 保留策略：日备 30 天（`BACKUP_KEEP_DAILY`），更早的每月留 1 份最多 12 份（`BACKUP_KEEP_MONTHLY`）；失败时向 `ALERT_WEBHOOK_URL` 推送告警。
- 手工备份：`bash scripts/backup.sh`；恢复演练：`bash scripts/restore.sh backups/20261129-120000 --yes`。
- 恢复流程：校验 SHA256 → 停止后端/Celery/Nginx → `pg_restore` → 回填 MinIO → `alembic upgrade head` → 校验 `sys_user`/`bd_goods`/`pur_order`/`sal_order`/`fin_receivable`/`inv_stock_flow` 行数 → 重启服务。

---

## 云端自动部署（GitHub Actions + 阿里云 ACR）

`.github/workflows/deploy.yml` 在 `main` 分支推送后自动执行：构建 backend / frontend 镜像 → 推送到阿里云 ACR → SSH 到服务器运行 `scripts/update.sh` 拉取镜像并重启。

### 一、前置条件（阿里云控制台，一次性）

1. 开通**容器镜像服务 ACR**，记下**区域**（如 `cn-hangzhou`）与登录域名（`registry.cn-hangzhou.aliyuncs.com`）。
2. 新建**命名空间**（如 `erp-prod`）。命名空间与区域一一对应，不能跨区域推送。
3. 在命名空间下**手动创建两个镜像仓库**：`erpa-backend`、`erpa-frontend`。
   ACR 不会在 `docker push` 时自动建仓库，仓库不存在时推送直接返回
   `denied: requested access to the resource is denied`。
4. 在 ACR 实例的**访问凭证**里设置固定密码，记下用户名（通常是账号 ID）与密码；
   企业版实例还需在**授权管理**中给对应 RAM 账号授予该命名空间的 push/pull 权限。

### 二、GitHub 仓库 Secrets（Settings → Secrets and variables → Actions）

| Secret | 示例 | 说明 |
|--------|------|------|
| `ACR_REGISTRY` | `crpi-xxxx.cn-beijing.personal.cr.aliyuncs.com/erpa` | 镜像前缀（含命名空间）；个人版 ACR 形如 `crpi-xxx.cn-<区域>.personal.cr.aliyuncs.com/<命名空间>`；也可改用 `ACR_HOST` + `ACR_NAMESPACE` 拆分填写 |
| `ACR_USERNAME` | `1234567890123456` | ACR 实例「访问凭证」的用户名，不是 RAM 用户名 |
| `ACR_PASSWORD` | `********` | ACR 固定密码 / 临时令牌 |
| `DEPLOY_HOST` | `1.2.3.4` | 服务器 IP 或域名 |
| `DEPLOY_USER` | `root` | SSH 登录用户 |
| `DEPLOY_SSH_KEY` | `-----BEGIN OPENSSH PRIVATE KEY----- …` | **SSH 私钥全文**（不是 `.pub` 公钥），以「粘贴为纯文本」方式填入；流水线会自动清理 CRLF 换行，并兼容 base64 编码的私钥 |
| `DEPLOY_PASSWORD` | — | 可选，服务器登录密码；配置后改用密码登录，不再需要 `DEPLOY_SSH_KEY` |
| `DEPLOY_PORT` | `22` | 可选，SSH 端口，默认 22 |
| `DEPLOY_REPO_TOKEN` | `github_pat_xxx` | 可选，仓库访问令牌；**仅当服务器上还没有代码目录时**，用于自动 clone 到 `/root/erp`。推荐使用 **fine-grained token**（权限只需 `Contents: Read`），而非 classic `ghp_` 全权限令牌，降低泄露影响面；流水线不会把该 token 写进 clone 的 URL 或命令行参数（改用临时凭据文件，克隆后立即删除） |
| `DEPLOY_REPO` | `huqingyuan0707/ERP-System` | 可选，目标仓库 `owner/repo`；fork 或迁移仓库时改这里，无需改工作流 |

私钥的正确获取方式（在能登录服务器的机器上执行）：

```bash
# 1) 没有专用部署密钥时先生成一把（ED25519，无口令便于 CI 使用）
ssh-keygen -t ed25519 -f ~/.ssh/erp_deploy -N '' -C "erp-ci"

# 2) 把公钥装到服务器的 authorized_keys
cat ~/.ssh/erp_deploy.pub | ssh root@<服务器IP> "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"

# 3) 复制私钥全文填入 Secret（务必是私钥，不是 .pub）
cat ~/.ssh/erp_deploy

# 4) 若 Secret 不便保存多行文本，可改填 base64，流水线会自动解码
base64 -w0 ~/.ssh/erp_deploy
```

> ⚠️ **私钥安全提示**
> - `-N ''` 生成的是**无口令私钥**：谁拿到私钥文件就等同于拿到该账号的登录权限，因此私钥只能存放在 GitHub Secret（加密存储）与本机（`chmod 600`），不要提交到仓库、也不要发到聊天/工单里；
> - 建议为 CI 单独创建**专用部署用户**（如 `erpci`）并只授予必要的 sudo 命令权限，而不是直接用 `root`；
> - 私钥泄露后请立即在服务器 `authorized_keys` 中删除对应公钥并重新生成；
> - 流水线只在日志里输出「是否像私钥/像公钥/长度」等布尔结论，不会打印任何私钥片段。

> `DEPLOY_SSH_KEY` 填错时，流水线会在「校验部署密钥」步骤直接给出提示（含检测结论）；
> 若提示 `ssh: no key found`，说明该 Secret 为空或内容不是私钥（常见于误填 `.pub` 公钥）。

流水线会先解析并校验上述配置（缺失时直接给出明确报错），再登录 ACR、构建、推送；推送失败时按命名空间 → 区域 → 仓库是否存在 → 推送权限的顺序给出排查提示。

### 三、服务器端准备

- 项目根目录放好 `.env`（`cp .env.example .env`），设置 `ENVIRONMENT=production`，并执行 `bash scripts/gen-env-secrets.sh .env` 生成强随机密钥和首次管理员密码；随后用 `SKIP_RUNTIME_CHECKS=1 bash scripts/check-env.sh` 做启动前静态校验。
- ACR 登录凭证由 CI 以 base64 传输并写入项目根目录的 **`.acr.env`**（权限 600，不入库）；
  `scripts/update.sh` 会在 `docker compose pull` 前自动 `docker login`。手动部署时按同样格式自行创建 `.acr.env`。
- 首次部署前在服务器上手动执行一次 `bash scripts/deploy.sh`，完成镜像构建与数据卷初始化。

### 四、常见报错对照

本地可先跑一次自检脚本，避免反复消耗 CI 时间：

```bash
# 1) 全量环境自检（配置 / ACR 登录 / 镜像可读性 / 容器状态 / 文件权限）
bash scripts/check-env.sh

# 2) 只查 ACR（需手动给出凭证）
bash scripts/check-acr.sh crpi-xxxx.cn-beijing.personal.cr.aliyuncs.com/erpa 1234567890 'your-password'
```

| 报错 | 原因 | 处理 |
|------|------|------|
| `denied: requested access to the resource is denied`（push） | 命名空间或镜像仓库不存在、区域不匹配、凭证无 push 权限 | 按「前置条件」1~4 逐项核对，重点确认 `erpa-backend`/`erpa-frontend` 已创建 |
| `unauthorized: incorrect username or password` | 用户名/密码填错 | 使用 ACR「访问凭证」的用户名与固定密码 |
| `denied`（pull 阶段） | 服务器未登录 ACR | 确认 `.acr.env` 存在且 `scripts/update.sh` 已执行登录 |
| `manifest unknown` | 仓库里还没有该 tag | 先成功 push，再拉取；或手动触发一次流水线 |
| `net/http: TLS handshake timeout`（login/push 阶段） | runner 到 ACR 的网络不通或抖动，daemon 的 TLS 握手超时 | 流水线已内置重试；仍失败则换更近 ACR 区域的 runner（自托管/国内节点）或为 runner 配置 `HTTPS_PROXY`；同时确认 ACR 域名与凭证区域一致 |

### 五、手动触发与自定义 tag

在 Actions 页面选择 **Deploy ERP → Run workflow**，可填入 `tag`（默认 `latest`），用于灰度验证。

---

## 接口约定

- 统一前缀 `/api/v1`，成功响应 `{ "code": 0, "message": "success", "data": ... }`
- 分页参数 `page` / `page_size`，分页结果 `{ total, page, pageSize, items }`
- JSON 字段对外统一 camelCase，Python 与数据库统一 snake_case，由 Pydantic `alias_generator` 转换
- 认证：`Authorization: Bearer <access_token>`
- 权限：路由依赖 `require_perm("模块:资源:动作")`，前端按钮使用 `v-perm` 指令

---

## 项目文档

| 文档 | 内容 |
|---|---|
| [企业ERP系统简易需求说明书.md](./企业ERP系统简易需求说明书.md) | 功能范围与业务规则 |
| [需求条目拆分.md](./需求条目拆分.md) | 可验收的需求条目 |
| [数据库表设计.md](./数据库表设计.md) | 表结构与字段说明 |
| [API接口清单.md](./API接口清单.md) | 接口列表 |
| [Vue3页面清单.md](./Vue3页面清单.md) | 前端页面规划 |
| [开发任务拆解.md](./开发任务拆解.md) | 任务拆分与进度 |
| [FastAPI项目目录结构.md](./FastAPI项目目录结构.md) | 后端目录约定 |
| [DockerCompose配置.md](./DockerCompose配置.md) | 部署说明 |
| [14天学习计划.md](./14天学习计划.md) | 新人上手路径 |

代码风格约定见 [.trae/rules/code-style.md](./.trae/rules/code-style.md)。

> AI生成
