# 融媒工坊 · 融媒体内容资产与审核协同平台

[![CI](https://github.com/HLR-github/media-asset-review-platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HLR-github/media-asset-review-platform/actions/workflows/ci.yml)

面向校园/学院融媒体中心（按 **35 人团队场景**设计：1 名主任、6 名编辑、12 名摄影、10 名记者/通讯员、6 名审阅）的内容资产与审核协同平台。它把“活动 → 任务 → 素材 → 新闻稿/推送稿 → 审核/发布 → 自动备份”收拢到一条可追溯的流程里，重点解决素材散落、照片忘备份、新闻稿版本不一致、跨部门推送稿改不同步四类问题。

> 本仓库交付范围为 **P0 + P1 + P2（Quality Agent CLI，只读规则基线）**。P3（百度网盘真实适配、diff-aware 测试选择等）**未实现**，详见 [已知限制](#已知限制与未完成项)。
> 页面中的数据、图片、账号均为**合成演示数据**；没有真实学生数据。
> 仓库已公开：<https://github.com/HLR-github/media-asset-review-platform>。`.github/workflows/ci.yml` 已在 GitHub Actions 实际运行并通过（run [51525047622](https://github.com/HLR-github/media-asset-review-platform/actions/runs/51525047622)）；CI 用过的 `minio/minio` 镜像已不可用，工作流和本地 compose 一样使用 S3 兼容的 RustFS。

![登录页](reports/screenshots/01-login.png)

## 功能速览

| 模块 | 能力 |
| --- | --- |
| 认证与 RBAC | 会话登录、CSRF、登录限流、五类角色（director/editor/photographer/contributor/viewer）、停用账号、改密 |
| 活动/任务 | 创建/编辑活动、任务指派、状态流转、活动概览与任务完成率 |
| 素材 | 上传（校验类型/魔数/大小）、同活动 SHA-256 去重、不可变版本、下载、提交、主任通过/退回、发布、归档（需备份成功或有理由的覆盖） |
| 新闻稿/推送稿 | 每次保存产生不可变版本、乐观锁 `base_version_no`（409 返回当前版本）、提交/审核/退回、发布、归档、版本 diff、新闻稿转推送稿、协作编辑、变更请求（accept/reject/withdraw）、贡献者仅见被指派推送稿 |
| 自动备份 | 上传/新版本自动入队 → worker 复制到第二 bucket → 大小/哈希校验、失败指数退避重试、对账、孤儿清理、恢复演练辅助脚本 |
| 实时 | Redis Pub/Sub + SSE（多 Gunicorn worker 广播）、Last-Event-ID 重放、心跳、5s 轮询兜底 |
| 可观测性 | 结构化日志、request_id、`/healthz`、`/readyz`、`/metrics`（Prometheus 文本）、指标与告警规则 |
| 审计/质量页 | 审核、权限、发布、归档、备份等重要动作入审计；页面展示测试/备份/故障注入摘要 |
| 故障注入 | 8 个可切换故障模式，用于演练并已有实际检出证据 |
| Quality Agent（P2） | 离线只读 CLI：失败日志 → 根因候选 → 可复核证据 → 修复/验证建议；schema、needs_human_review、不改仓库/不执行任意 shell；主任质量页可查看最近报告 |

## 架构

```mermaid
flowchart LR
    B[浏览器 / 多设备] -->|HTTPS / HTTP 8080| C[Caddy 反向代理]
    C -->|Gunicorn 2×4 gthread :8000| A[Flask 应用 API + 服务端渲染页面]
    A --> M[(MySQL 8 · 业务真相)]
    A --> R[(Redis 7 · 缓存 / PubSub / 登录限流)]
    A --> S[(S3 兼容主存储 · bucket media-primary)]
    W[Backup Worker] --> M
    W --> R
    W --> S
    W --> B2[(第二 bucket media-backup)]
    A -->|发布事件| R
    R -->|订阅| A
    A -->|SSE /api/events/stream| B
```

代码结构：

- `app/__init__.py` — app factory、错误处理、request_id、CSRF、health/metrics。
- `app/api/` — 业务蓝图：`auth`, `activities`, `tasks`, `assets`, `documents`, `users`, `misc`, `audit_logs`, `backup`（审核/收件箱接口分布在 assets/documents/misc）。
- `app/storage.py`、`app/cache.py`、`app/events_bus.py`、`app/idempotency.py`、`app/serializers.py`、`app/audit.py`、`app/security.py`、`app/logging_setup.py` — 存储、缓存、事件、幂等、序列化、审计、安全与 JSON 日志等基础模块。
- `app/permissions.py` — 唯一的权限判定入口（前端隐藏按钮不是权限控制）。
- `app/models.py` — 14 张表（users、activities、tasks、assets、asset_versions、documents、document_versions、document_reviews、document_collaborators、change_requests、review_records、backup_jobs、audit_logs、idempotency_keys）。
- `app/worker.py` — 备份任务领取（`FOR UPDATE SKIP LOCKED`）、复制、校验、重试、对账、告警事件。
- `app/quality_agent/` — P2 离线 Quality Agent：`analyzer`、`cli`、`schema`、只读 `tools`、`providers/rule_based`、`providers/base`。
- `templates/` + `static/app.js` + `static/css/app.css` — Jinja2/Bootstrap 5 页面与无构建步骤的前端。
- `scripts/` — 种子、健康验证、备份对账/演练、SQL 孤儿清理、截屏、SSE 双会话走查、故障基准、性能 smoke。
- 详细模块/数据流见 [docs/architecture.md](docs/architecture.md)。

## 角色与权限矩阵（摘要）

| 能力 | director 主任 | editor 编辑 | photographer 摄影 | contributor 记者/通讯员 | viewer 审阅 |
| --- | :-: | :-: | :-: | :-: | :-: |
| 查看全部活动/素材/文稿 | ✅ | ✅ | 仅相关 | 仅被指派推送稿相关 | 仅已发布/归档 |
| 创建/编辑活动、指派任务 | ✅ | — | — | — | — |
| 更新任务状态 | 任意 | 负责人 | 负责人 | — | — |
| 上传素材（活动 OPEN） | ✅ | ✅ | ✅（指派任务需匹配） | — | — |
| 提交素材/编辑素材元数据 | 任意 | 非终态 | 仅本人上传且非终态 | — | — |
| 审核素材/文稿 | ✅ | — | — | — | — |
| 发布素材 | ✅ | ✅ | 仅本人上传且已通过 | — | — |
| 归档资产 | ✅（需已备份成功） | — | — | — | — |
| 创建文稿（新闻稿/推送稿） | ✅ | ✅ | — | — | — |
| 编辑文稿 | DRAFT/RETURNED 任意 | 自己负责的 | — | 仅被指派 PUSH（EDITOR/CONTRIBUTOR）且 DRAFT | — |
| 提交文稿 / 管理协作与 CR | 主任或 owner | owner | — | 仅提案/撤回自身 OPEN CR | — |
| 用户管理/全局审计 | ✅ | — | — | — | — |

完整规则以 `app/permissions.py` 与各 API 内状态校验为准；所有写操作服务端强制校验，越权返回 403。

## 状态机

**素材**：`DRAFT → SUBMITTED → APPROVED → PUBLISHED → ARCHIVED`；`SUBMITTED → REJECTED → DRAFT`（退回/重提）；`APPROVED → SUBMITTED` 只允许以新版本重走流程；归档要求当前版本 `backup_status == SUCCESS`，显式提供 `override_reason` 才放行并写审计。

**文稿**：`DRAFT → SUBMITTED → APPROVED → PUBLISHED → ARCHIVED`；审核**退回**时回到 `DRAFT`（记录 `last_returned_version_no`，模型中的 `RETURNED` 只是历史兼容值）。只有当前提交版本进入审核收件箱；同一版本重复审核返回 409 ALREADY_REVIEWED；提交后编辑必须基于 `base_version_no` 生成新版本，旧版本不可变。

**备份任务**：`QUEUED → RUNNING → SUCCESS`，失败 `QUEUED`（退避重试）或最终 `FAILED`；`backup_status` 只有目标成功且 sha/大小校验通过才置 SUCCESS。

## 一键启动

前置：Docker（含 compose 插件）；本机验证环境是 macOS + OrbStack。仓库没有、也不应提交 `.env`。

```bash
cp .env.example .env          # 本地演示值；生产必须替换
docker compose up -d --build  # MySQL 8 / Redis 7 / RustFS(S3) / api / worker / Caddy web
docker compose ps             # 等 api health = healthy；web 默认绑定 127.0.0.1:8080
docker compose run --rm api python scripts/seed_demo.py   # 或 make seed
open http://127.0.0.1:8080
```

`api` 启动命令会先执行 `flask --app wsgi db upgrade`，所以空库也能一次启动。实际验证记录见 `docs/agent/progress.md`。

### 局域网内其他设备访问

默认 `WEB_BIND_ADDRESS=127.0.0.1`，只允许本机。让同一校园网/Wi‑Fi 的手机或其他电脑访问：

```bash
# .env 设置（PUBLIC_BASE_URL 换成下面的局域网 IP）
WEB_BIND_ADDRESS=0.0.0.0
PUBLIC_BASE_URL=http://<本机局域网 IP>:8080

docker compose up -d web        # 重建 Caddy 端口绑定
make lan-url                    # 或 .venv/bin/python scripts/lan_url.py，打印访问地址
```

另一台设备在浏览器打开 `http://<本机局域网 IP>:8080`。本机当前地址用 `ipconfig getifaddr en1`（或 en0，取决于网卡）查看；如果另一台设备超时，通常是校园网的 AP 隔离/跨 VLAN 或 macOS 防火墙所致。该入口是 HTTP，仅建议在可信局域网内演示；数据库、Redis、对象存储仍只绑定本机回环地址。

只跑本机开发进程（不推荐用于交付）时，可用虚拟环境：

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
# 自备 MySQL/Redis/S3，按 .env 填写连接后：
.venv/bin/flask --app wsgi db upgrade
.venv/bin/python scripts/seed_demo.py
.venv/bin/python -m flask --app wsgi run --port 8000
.venv/bin/python -m app.worker
```

### 演示账号（全部为合成数据）

统一密码：`Demo@12345`（种子脚本会按 `DEMO_PASSWORD` 初始化，仅用于本地）。

| 角色 | 邮箱 |
| --- | --- |
| 主任 director | `director@demo.local` |
| 编辑 editor | `editor@demo.local` |
| 摄影 photographer | `photographer@demo.local` |
| 记者/通讯员 contributor | `contributor@demo.local` |
| 审阅 viewer | `viewer@demo.local` |

## 测试、覆盖率与验证

所有集成测试连接**真实** MySQL 8 / Redis / S3 兼容服务（RustFS），没有用 mock 替代这三者。测试使用独立数据库、Redis DB、bucket 与自动清理 fixture。

```bash
.venv/bin/python -m pytest -q --cov=app --cov-report=term-missing --cov-report=xml:reports/coverage.xml --cov-fail-under=80
.venv/bin/python -m ruff check app scripts tests
.venv/bin/python scripts/verify.py             # 运行中的服务（默认 http://127.0.0.1:8000；可传 --base-url）
```

**本地实测（2026-12-24）**：`100 passed`，总覆盖率 **88.03%**，ruff 无报错；证据 `reports/pytest.txt`、`reports/coverage.xml`、`reports/coverage-html/`。日志与覆盖率为实际运行产物。测试策略见 [docs/test_strategy.md](docs/test_strategy.md)。

CI 工作流：`.github/workflows/ci.yml` 使用 MySQL 8 / Redis 7 / RustFS（S3 兼容）服务容器，执行迁移、pytest + coverage、ruff，并上传日志/覆盖率 artifact。**GitHub Actions 已真实通过：run 51525047622（commit e92c5b1），100 passed in 95.19s，coverage 87.99%。**

### 故障注入结果摘要（实测）

`scripts/fault_benchmark.py` 对 8 个模式逐一用真实 pytest 子进程验证“开故障会失败、关故障会通过”；`detected` 以 pytest exit code=1 判定。结果在 `reports/fault_injection.csv`：

| 模式 | 是否检出 |
| --- | --- |
| cache_stale | YES |
| duplicate_review | YES |
| permission_bypass | YES |
| duplicate_upload | YES |
| illegal_state_transition | YES |
| version_mismatch | YES |
| orphan_file | YES |
| audit_missing | YES |

故障模式通过 `FAULT_INJECTION_MODE` / `FAULT_BENCHMARK_MODE` 只在演练/测试使用；应用在 `APP_ENV=production` 且开启故障注入时拒绝启动。详见 [docs/evaluation.md](docs/evaluation.md)。

## 更多截图

| 活动详情 | 素材/版本 |
| --- | --- |
| ![活动详情](reports/screenshots/03-activity-detail.png) | ![素材详情](reports/screenshots/04-asset-detail.png) |

| 审核收件箱 | 质量页 |
| --- | --- |
| ![审核收件箱](reports/screenshots/06-review-inbox.png) | ![质量页](reports/screenshots/07-quality.png) |

另有 9 张真实 Playwright 截图在 `reports/screenshots/`（登录、工作台、活动详情、素材详情、文稿详情、待审核、质量看板、备份中心、文稿列表）。

## 实时同步与 SSE

- `GET /api/events/stream`：会话鉴权，按资产/文稿权限过滤；事件带 `event_id`、`type`、`entity_id`、`occurred_at`（不包含 token/密码/未授权内容）。
- 写事务提交后通过 Redis `PUBLISH` 发布；各 Gunicorn worker 订阅后向自己的 SSE 客户端分发，因此跨 worker/多浏览器可同步。`Last-Event-ID` 支持短暂重放。
- 前端收到事件后局部刷新；SSE 断开用 `EventSource` 自动重连，另有 5s 轮询兜底；Caddy 设置 `flush_interval -1`，应用响应带 `X-Accel-Buffering: no`，15s 心跳。
- 本地真实双浏览器走查：`scripts/e2e_live_update.py`，在 Caddy/Compose 8080 入口实测 **0.751s** 内编辑端保存对另一会话页面生效，并成功恢复原标题；证据 `reports/live_update.json`（直连 Gunicorn 8000 的一次记录为 0.739s，`reports/live_update_direct8000.json`）。

## 备份与恢复

上传/新版本自动创建 `backup_jobs`；worker 从主 bucket 读取、计算/校验 sha256 与字节数后复制到 `media-backup`，再校验备份对象；失败按指数退避重试（默认最多 4 次），之后 `FAILED` 并写审计/告警事件。`scripts/backup_reconcile.py` 扫描并重排缺失备份；`scripts/cleanup_orphans.py` 清理失败的孤儿对象（默认 dry-run，`--apply` 才删除）。`scripts/backup_drill.py` 已真实运行并生成 `reports/backup_drill.json` / `reports/backup_reconciliation.csv`：核验 1 个当前版本对象，主/备 sha256 一致。

**未完成/需说明**：没有做 MySQL 的完整“删库→从每日逻辑备份恢复”演练（`reports/restore_drill.md` 未生成）；`docs/deployment.md` 给出了备份命令与恢复步骤。不要把 backup_drill 说成数据库恢复演练。

## 存储 / 缓存 / 边界

- 主热存储为 S3 兼容服务（Docker 里是 **RustFS**，bucket `media-primary`；因本机 Docker Hub 拉取 MinIO 镜像受阻改用 RustFS，API 兼容 S3）。原需求中的 MinIO 可通过环境变量端点直接替换，无需改代码。`media-backup` 是第二 bucket（可指向独立端点）。
- 对象 key 按版本不可变：`primary/assets/{asset_id}/v{version_no}/{sha256[:12]}-{safe_name}`；备份 `backup/assets/...`。
- Redis 只做缓存（短 TTL + 写后失效）、Pub/Sub、登录限流；不是业务真相。缓存不可用时会降级到数据库而不是报错。
- 文件上传默认上限 100MB（可配）；视频只做上传/版本/审阅，不做转码。大视频建议分片/对象存储方案，见部署文档。
- 百度网盘只是 P3 可选归档；**未接入/未联调**，不可声称已备份到百度网盘。

## 可观测性

- 每个请求接受或生成 `X-Request-ID`，响应头回传；JSON 日志至少含 time、level、request_id、user_id、method、path、status、latency_ms（先经 logging filter 生成文件日志）。
- `/healthz`：进程存活；`/readyz`：MySQL、Redis、S3 可用性；`/metrics`：Prometheus 文本（HTTP 请求数/耗时、上传失败、审核操作、备份队列/失败、SSE 连接、事件发布失败、Agent 分析计数等）。
- 告警规则示例在 `deploy/observability/prometheus_rules.yml` 与 [docs/observability.md](docs/observability.md)。`/metrics` 若设置 `METRICS_TOKEN` 需 Bearer token；生产环境不要裸露到公网。

## Quality Agent（P2）

P2 已实现为**离线、只读、规则基线**，不是在线 LLM。入口：

```bash
.venv/bin/python -m app.quality_agent analyze \
  --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log \
  --format markdown --output reports/quality_agent/my_report
.venv/bin/python -m app.quality_agent validate reports/quality_agent/my_report.json
.venv/bin/python scripts/evaluate_quality_agent.py
```

- 输出 schema 固定为 `schema_version=1.0`，含 `failure_type`、`confidence`、`root_cause`、`summary`、`diagnosis`（根因候选）、`evidence`（文件/行/原句）、`suggested_fix`、`suggested_checks`、`needs_human_review`、`actions_taken: []`、`validation`、`trace`。
- 只允许白名单只读工具（仓库内路径、拒绝 `.env`/密钥/越界路径/符号链接/写文件/任意 shell）；提交后独立重读引用行复核证据，查无实据会降级为 `unknown` 并要求人工复核。
- 评测结果（`reports/quality_agent/evaluation_summary.json`）：13 条样本（8 条真实故障注入日志 + 5 条手写 holdout，**非盲测**）Top-1 / Top-3 **13/13**，证据有效率 **33/33**，平均分析 **1.81 ms**；`needs_human_review` 标记率 1.0，`actions_taken` 0。人工采纳/修正率**未测**（`not_measured`），不能当作生产准确率。
- 主任专属 `GET /api/quality/agent-report` 与质量页“质量巡检 Agent · 最近报告”只回显保存的报告与评测摘要；没有后台自动修复、没有把 `agent_analysis_total` 说成真实 LLM 调用。
- 提示词模板位于 `app/quality_agent/prompts/system.md` 与 `user.md`；可只读渲染，不调用模型：
  `.venv/bin/python -m app.quality_agent prompt --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log --role both`。
- 可选 DeepSeek Harness 适配器 `scripts/run_quality_agent_harness.py` 用 headless profile 包装提示词并验证返回 JSON（不硬编码 API Key，不依赖在线运行；默认仍用规则基线）。用法、真实 CLI 帮助和未验证范围见 [docs/quality_agent_harness.md](docs/quality_agent_harness.md)。
- 设计与边界见 [docs/agent_design.md](docs/agent_design.md)，完整指标口径见 [docs/evaluation.md](docs/evaluation.md)。

## 文档索引

- [docs/architecture.md](docs/architecture.md) — 模块、数据流、存储、缓存、边界
- [docs/test_strategy.md](docs/test_strategy.md) — 测试分层、fixture、隔离、场景清单
- [docs/observability.md](docs/observability.md) — 日志字段、指标含义、查询与告警
- [docs/realtime.md](docs/realtime.md) — SSE/Redis Pub/Sub、事件清单、多 worker 与降级
- [docs/storage.md](docs/storage.md) — 热存储、不可变版本路径、S3/MinIO 兼容、可选归档边界
- [docs/deployment.md](docs/deployment.md) — 本机/单机 VPS/Mac mini + Cloudflare Tunnel、HTTPS、备份/恢复、回滚
- [docs/agent_design.md](docs/agent_design.md) — P2 Quality Agent 的已实现边界、schema、工具白名单与验证方式
- [docs/quality_agent_harness.md](docs/quality_agent_harness.md) — 提示词模板、只读渲染与可选 DeepSeek Harness headless 适配器
- [docs/evaluation.md](docs/evaluation.md) — 故障注入、性能、备份、SSE、Agent 评估口径
- [docs/agent/plan.md](docs/agent/plan.md)、[docs/agent/progress.md](docs/agent/progress.md)、[docs/agent/decisions.md](docs/agent/decisions.md) — 实施计划、真实验证记录、工程决策
- `reports/fault_injection.csv`、`reports/agent_evaluation.csv`、`reports/performance.json`、`reports/backup_drill.json`、`reports/live_update.json`

## 已知限制与未完成项

- GitHub Actions 已实际运行并通过（见上方 CI 徽章与 run 51525047622）；本地测试数字与 CI 的差异仅来自运行环境与覆盖率统计。
- **P2 Quality Agent 是规则基线**：仅 8 条真实故障注入日志 + 5 条同作者手写 holdout（非盲测）上 Top-1 13/13；没有真实人工采纳/修正率，也没有在线 LLM 推理。只输出只读建议，不改代码、不自动提交、不执行任意 shell；不能当作生产准确率或全自动修复承诺。
- **P3 未实现**：百度网盘真实适配、diff-aware 测试选择、flaky 检测、质量看板增强。
- 未做完整的数据库时间点/每日逻辑恢复演练；未接入真实 Cloudflare Tunnel（模板/步骤已给，需用户域名与凭证）。
- 未做公网压测；性能数字只代表单台 Mac mini 上本地环回、20 次采样的 smoke（`reports/performance.json`）。
- 上传大视频未做分片/断点续传；100MB 为应用可配默认上限，请求体整体经过 Gunicorn/Flask，不是为超大视频设计。
- 生产部署为单机单点（Mac mini 或一台 VPS），无高可用/多区域；公网体验受上行带宽与 Cloudflare 限制。
- 本仓库当前不是 Git 仓库的远端镜像；“commit”只能本地确认，不能声称已推送。
