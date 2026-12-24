# 架构与模块

## 目标与非目标

本系统是“融媒体内容资产与审核协同平台”，不是测试平台/通用 CMS。范围为 P0（认证、活动任务、素材、文稿、审核、备份、页面、审计）与 P1（真实集成测试、并发/幂等、SSE、可观测性、CI 工作流、备份对账、生产 compose）。不做视频转码、图片内容识别、公众号真实发布、在线支付/IM，也不拆微服务。

## 运行时拓扑

| 组件 | 本机实现 | 说明 |
| --- | --- | --- |
| Web 入口 | Caddy 2（`:8080`，仅绑定 127.0.0.1） | 静态资源、反向代理；SSE 禁缓冲 `flush_interval -1` |
| 应用 | Gunicorn（2 workers × 4 gthread，`wsgi:app`，`:8000`） | Flask app factory；同容器 2 个 worker 共用 Redis 事件总线 |
| 业务数据库 | MySQL 8.0 | 业务事实来源；14 张表；迁移由 Flask-Migrate/Alembic 管理 |
| 缓存/事件总线 | Redis 7 | 只做缓存、SSE Pub/Sub、登录限流；可降级到 DB |
| 主对象存储 | S3 兼容 `media-primary`（本机为 RustFS 容器，服务名仍为 `minio`） | 素材原文件、新版本；不写库内 BLOB |
| 备份存储 | 第二 S3 bucket `media-backup` | worker 异步复制、校验、重试、对账 |
| 后台 worker | `python -m app.worker` | 轮询备份任务、对账、可复位卡死任务 |
| 观测 | `/healthz` `/readyz` `/metrics` + 结构化日志 | `/metrics` 为 Prometheus 文本格式 |

选择 **RustFS** 而非 MinIO 的原因：本机 Docker Hub 镜像不可达、可用镜像源无当前 MinIO 标签；RustFS 提供 S3 API 且已有健康端点与商用/演示可用镜像。应用只使用 S3 API（boto3 compatible），改 `MINIO_ENDPOINT` 等变量即可换回 MinIO。这是一项实现取舍，记录于 `docs/agent/decisions.md`。

## 后端模块

- `app/__init__.py`
  - app factory `create_app(config_object=None)`：加载 `.env`、配置校验、扩展初始化（db/migrate/storage/redis）、蓝图注册、统一错误。
  - 请求生命周期：`X-Request-ID` 生成/透传 → 加载会话用户 → 写请求 CSRF verify → 路由 → 统一 JSON error envelope → 指标/日志。
  - `/healthz`（进程）、`/readyz`（MySQL/Redis/S3 连通，避免泄露 DSN）、`/metrics`（可选 Bearer token）。
- `app/models.py`：14 张表。关键关系：
  - `Asset`（活动、任务、上传人、状态、当前版本号、备份状态）`1—N` `AssetVersion`（不可变内容、sha256、存储 key）；
  - `Document`（活动、doc_type=NEWS/PUSH、owner、状态、submitted/approved version、last_returned）`1—N` `DocumentVersion`；`DocumentCollaborator`、`DocumentReview`、`ChangeRequest` 附属；
  - `ReviewRecord`（旧素材审核记录/兼容）、`BackupJob`、`AuditLog`、`IdempotencyKey`、`Task`、`Activity`、`User`。
- `app/permissions.py`：`can_view_asset`、`can_edit_asset_metadata`、`can_upload_new_version`、`can_submit_asset`、`can_view_document`、`can_edit_document`、`can_submit_document`、`can_manage_document`、`can_review`、subscribers 过滤等。所有 API 与页面查询使用同一判定；极少数“权限故障注入”仅演练模式。
- `app/api/assets.py`：素材列表/详情、multipart 上传（大小/扩展名/魔数/空文件）、去重、幂等、版本上传/下载、元数据编辑、提交、`review|approve|reject`、发布、归档、backup-status、版本列表。关键写路径先 `SELECT ... FOR UPDATE` 锁定 asset；冲突统一 409。
- `app/api/documents.py`：文稿列表/详情/创建、草稿保存（PATCH/PUT `/draft`，`base_version_no` 乐观锁）、提交、审核 `/review|/approve|/return`、发布/撤回发布/归档、版本列表/diff、复制新闻稿为推送稿、协作者、变更请求 CR 全流程。
- `app/api/activities.py`, `tasks.py`, `users.py`, `misc.py`, `audit_logs.py`, `backup.py`：活动/分析（含 activity.created/updated 事件）、任务指派与状态（task.assigned/updated）、用户管理/登录会话辅助、审核收件箱/质量/仪表盘、审计查询、备份中心/重试。
- `app/storage.py`、`app/cache.py`、`app/events_bus.py`、`app/idempotency.py`、`app/serializers.py`、`app/audit.py`、`app/security.py`、`app/logging_setup.py`：对象存储（S3 兼容）、缓存键/失效、Redis Pub/Sub 事件与 SSE、幂等键、序列化、审计记录、CSRF/密码安全、JSON 日志格式化。
- `app/errors.py`：`ApiError(status, code, message, details)` → `{"error": {"code","message","request_id","details"}}`，同时把 details 字段提到顶层兼容旧调用方；不暴露 traceback/SQL。
- `app/metrics.py`：Prometheus Counters/Histograms/Gauges 与 `refresh_backup_queue_metrics`。`app/logging_setup.py` 输出带 request_id、user_id、method、path、status、latency_ms、exception 的 JSON 行日志。
- `app/worker.py`：`claim_next_job`（`FOR UPDATE SKIP LOCKED`）、`process_job`、`_fail_job`（退避）、`recover_stale_running`、`reconcile_backups`、`run_loop`、`main`。负责主→备复制、sha256 与大小校验、审计/告警事件。
- `app/faults.py`：8 种故障模式（只由 env 开启，生产拒绝）。
- `app/config.py`：分组配置、环境变量读取、生产占位值拒绝；SQLAlchemy `READ COMMITTED`。

## 页面与前端

- 服务端渲染 Jinja2 + Bootstrap 5 风格（仓库内静态 CSS，不依赖外网 CDN）：登录、工作台、活动列表/详情、任务、素材库/详情、文稿列表/详情、待审核、备份中心、质量看板、审计日志、用户管理。
- 原生 JS（`static/app.js`，无打包器）：`api()` 包装对 `error.code`/`request_id` 统一处理、表单提交、并发冲突 banner、版本/diff、模态框、toast；按当前页 `body.dataset.page` 分发初始化。
- 列表/详情页面按后端权限和状态只展示允许的操作按钮（仅 UX，不是安全边界）。
- SSE 客户端：`EventSource` 接收 `event` 类型，针对当前详情页刷新受影响区域；无 SSE 时 5s 轮询；连接断开重连。

## 关键数据流

1. **上传素材**：POST multipart → CSRF → 登录/RBAC → 活动 OPEN + 权限校验 → 流式大小/类型/魔数校验 → sha256/去重 → 写主对象 → Asset + Version + BackupJob + Audit（同一 DB 事务）→ 提交后缓存失效与发布事件 → 201 `{duplicate:false, asset}`。失败时事务回滚并清理已写孤儿对象。
2. **备份**：worker 以 `SKIP LOCKED` 领取 QUEUED/RETRY → 主对象读 → 复制到 backup bucket → 校验 size/sha256 → `SUCCESS` 且若为当前版本更新 `asset.backup_status` → 发布 `asset.backup_succeeded`；失败重试/`FAILED`/`asset.backup_failed`。
3. **文稿编辑**：PATCH/PUT `/api/documents/<id>/draft`，`SELECT ... FOR UPDATE` 锁文档并验证状态/角色 → 要求 `base_version_no == current_version_no` → 不改内容不建版本；有改动创建新不可变版本并把状态复位 DRAFT → 记录审计 → 提交后失效缓存、发布 `document.version_created` 等。并发冲突 409 `VERSION_MISMATCH`，details + 顶层带 `current_version_no/latest`（不含正文）。
4. **审核**：主任锁定文档/素材 → 状态必须 SUBMITTED → 校验审核目标版本（如传 `version_no`）→ 写审核记录 → 状态机转移 → 审计/事件。重复审核 409 `ALREADY_REVIEWED`；退回文稿回到 DRAFT。
5. **SSE**：写操作提交后 `event_bus.publish(...)` → Redis channel `media_review:events` → 每个 Gunicorn worker 的订阅线程收到 → 按可见用户过滤后送到该进程的 SSE 连接（附带历史 ring buffer 供 Last-Event-ID 重放）。

## 数据一致性

- MySQL 为唯一业务真相；Redis 命中只做读优化，失效失败不会改变写结果。
- 素材所有状态写路径用行锁串行化；文稿草稿/审核/变更申请用 `_lock_doc` / `_lock_change_request` 行锁。
- **READ COMMITTED**：MySQL 默认 REPEATABLE READ 下，锁读能看到另一事务新提交的 `current_version_no`，但同事务内后续普通读仍可能看到旧快照；并发测试捕获后改为 READ COMMITTED（详见 docs/agent/decisions.md），确保锁后的版本查询可见。
- `base_version_no` 乐观锁 + 不可变版本：旧版本永久保留，绝不静默覆盖。
- `Idempotency-Key`：写请求同 key 重放（素材上传、文稿保存/提交、审核等）返回已存响应，防重复版本/重复审核；请求指纹不同返回 409 `IDEMPOTENCY_KEY_REUSED`。
- 上传去重：同活动已完成上传的内容 sha256 命中时返回 200 `{duplicate:true, asset: <已有>}`，不新建素材或版本。
- 审核幂等/唯一约束由代码锁与数据库记录共同保证。

## 缓存

- 资产详情、列表、仪表盘 summary、质量摘要等按查询参数/user 作用域缓存；写操作提交后按命名空间前缀删除相关 key（cache version/前缀按业务实体）。
- SSE 与任务轮询不靠进程内全局状态：多 worker 通过 Redis 同步；历史事件 ring buffer 放在 Redis list，限制 `EVENTS_HISTORY_SIZE`（默认 200）。
- 缓存/事件发布失败记录日志与 `event_publish_failures_total`，不影响事务提交。

## 边界/安全

- 认证：Flask session cookie（HttpOnly/SameSite Lax；生产 `Secure`）；密码 Werkzeug hash；登录限流（Redis）；写请求需 CSRF header；`ProxyFix` 仅在受信代理配置下使用。
- 上传：扩展名白名单 + 魔数嗅探 + 大小上限；文件名清洗后进入对象 key；下载由服务端鉴权流式返回；HTML 中用户内容 Jinja 自动转义，前端用 `textContent`/安全 DOM。
- 错误统一格式与 request_id；日志在 request 内过滤敏感头/token/cookie；不在日志中打印密码或对象凭据。
- Caddy 的宿主端口由 `WEB_BIND_ADDRESS` 控制（默认 `127.0.0.1`，当前演示 `.env` 为 `0.0.0.0` 以便局域网访问；仅在可信网络临时使用）；生产 overlay 去掉内部服务端口；公网暴露由 Cloudflare Tunnel/Access 承担（见部署文档）。
- P2 Quality Agent 在 `app/quality_agent/`：离线只读规则分析 + 证据复核，director 质量页和只读 API 回显保存的报告；不修改业务表。

## 明确未做

P3 百度网盘适配/差异化测试选择/flaky 检测/质量看板增强尚未实现；真实公网 Tunnel 尚未运行；GitHub Actions CI 已运行并通过（run 51525047622）。P2 已实现为离线规则基线（非在线 LLM，非自动修复）。其余细节见 README 的已知限制。
