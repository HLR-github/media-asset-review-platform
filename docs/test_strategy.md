# 测试策略与证据

## 原则

- 使用**真实** MySQL 8、Redis 7、S3 兼容服务（RustFS）做集成测试，不用 mock 冒充外部依赖。
- 每条用例独立数据库/Redis DB/bucket 或自动清理 fixture；不依赖手工步骤。
- 覆盖角色/权限、状态机合法与非法转移、乐观锁/幂等、并发、备份 worker、SSE/页面的核心路径。
- 失败注入基准与正常测试分开：`FAULT_BENCHMARK_MODE` 只在每个子进程里生效。

## 分层与 fixture

当前测试位于 `tests/integration/` 与 `tests/unit/`，共 100 个 pytest 用例（含参数化收集项）：

| 文件 | 数量 | 关注点 |
| --- | ---: | --- |
| `test_auth_users_flow.py` | 3 | 登录/登出/CSRF、账号状态、角色与用户管理、无效输入 |
| `test_activities_tasks_flow.py` | 4 | 活动 CRUD/分析、任务指派与仅负责人可更新状态、activity/task 事件 SSE 定向投递 |
| `test_assets_lifecycle_flow.py` | 3 | 上传校验/去重/版本下载、审核退回重提、发布权限/归档门槛 |
| `test_documents_versions_flow.py` | 3 | 文稿建版/409 冲突/diff、提交冻结、退回重提、重复审核、发布/归档、新闻稿→推送 |
| `test_documents_collaboration_flow.py` | 1 | 协作者生命周期、贡献者视图边界、文稿与素材可见性 |
| `test_documents_change_request_flow.py` | 1 | CR 提出/改/撤回/接受/拒绝、基线/状态校验 |
| `test_concurrency_flow.py` | 2 | 双会话并发保存仅一个成功；并发审核/发布仅一次生效 |
| `test_worker_backup_flow.py` | 18 | worker 成功/失败/重试退避/卡死恢复/对账/孤儿清理/下载与备份状态等 |
| `test_core_utility_flow.py` | 24 | 登录限流、session、错误格式、缓存命中失效、权限行、指标、校验器、SSE/幂等等工具/权限边界 |
| `test_misc_pages_flow.py` | 15 | 页面/GH 路由、仪表盘、审核收件箱、质量/备份/审计 API 与角色可见性 |
| `test_audit_fault_flow.py` | 1 | `audit_missing` 故障只抑制审计行 |
| `test_quality_agent_api.py` | 2 | P2 报告 API 的 director 门禁、评测摘要、页面块是否按角色渲染 |
| `tests/unit/test_quality_agent.py` | 19 | P2 工具白名单/越界/证据重读、13 条评测参数化、unknown 降级、CLI 往返、评测摘要真实性 |
| `tests/unit/test_quality_agent_prompt_templates.py` | 4 | P2 提示词模板渲染/占位符、CLI prompt 路径校验、DSH 适配器 dry-run/fake-DSH JSON 复核 |

`tests/conftest.py` 要点：

- 读取 `TEST_DATABASE_URL`（需 MySQL 中已存在 `media_review_test`）、`TEST_REDIS_URL`（默认 DB 15）、`TEST_PRIMARY_BUCKET` / `TEST_BACKUP_BUCKET`；不写生产库。
- 每个测试重建表结构（drop/create）或使用隔离的 fixture；创建 bucket；清空 Redis；`reset_metrics_for_tests()`；`app_context`。
- 提供 `client`、`login()` 助手、`director/editor/photographer/contributor/viewer` 种子用户、合成上传文件等。
- 用 Flask test client 配合真实数据库测试业务事务；并发测试用 `threading.Barrier` 与两套独立 session，不用 sleep 竞态假设。

## 关键场景对照

1. 登录 → 角色页面可见性 → CSRF 缺失 403 → 停用/无效密码拒绝。
2. 活动创建、任务指派、非负责人不能改任务状态。
3. 上传：空文件 400/类型不匹配 400、过大 413、重复 sha 200 duplicate、新版本不可变、下载原文件。
4. 素材：仅 ASSIGNED 摄影师可提交，主任审核/驳回/退回，重复审核 409，发布/归档权限与“未备份不得归档”。
5. 文稿：编辑保存与 409 冲突 details、旧版本仍存在、版本 diff、提交冻结、提交后部分字段不可改。
6. 文稿审核：只有主任，仅当前提交版本；退回→DRAFT→新版本→旧版本重复审核 409。
7. contrib：只可见被指派 PUSH 草稿；不能查看新闻稿/无关活动；409 后编辑产生新版本；CR 接受仅 DRAFT。
8. 多 worker SSE：真实 Gunicorn（2 workers）下编辑端保存，另一浏览器 0.751s 内标题更新（`scripts/e2e_live_update.py`，证据 `reports/live_update.json`）。
9. 备份：自动 Job、成功/失败重试/backoff、reconcile、孤儿清理 dry-run/apply、恢复/校验。
10. 权限边界：摄影只能看自己上传或任务分配相关；viewer 只看已发布/归档；audit/用户管理仅主任。

## 测试隔离与清理

- 数据库用独立测试库；Redis 用 DB 15；bucket 名带 test 后缀，`Storage.ensure_buckets` 自动建桶。
- 每个测试的 fixture 清理表数据/bucket/Redis；文件对象与数据库事务写入失败会回滚并做 best-effort 孤儿清理。
- 后台 worker 用测试内直接调用函数/手动循环代替常驻进程，避免跨测试污染；每个 worker 测试固定设置尝试次数、退避 base。

## 命令与实测结果

```bash
cd media-asset-review-platform
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q --cov=app --cov-report=term-missing --cov-report=xml:reports/coverage.xml --cov-fail-under=80
.venv/bin/python -m ruff check app scripts tests
```

**2026-12-24 本地实测**：`100 passed in 95.84s`；总覆盖率 **88.03%**（阈值 80，已通过）；ruff clean。证据：`reports/pytest.txt`、`reports/coverage.xml`、`reports/coverage-html/`。

## 其他验证脚本

- `scripts/verify.py`：对运行中服务做 health/ready、登录（5 角色）、API 读写与权限 smoke（23 项）。
- `scripts/fault_benchmark.py` → `reports/fault_injection.csv`；8/8 故障被对应测试检出。
- `scripts/perf_smoke.py` → `reports/performance.json`；20 samples/端点。
- `scripts/e2e_live_update.py` → `reports/live_update.json`。
- `scripts/backup_drill.py` → `reports/backup_drill.json`、`reports/backup_reconciliation.csv`。
- `scripts/capture_screenshots.py` → `reports/screenshots/*.png`（真实浏览器；有 demo 数据）。
- `scripts/evaluate_quality_agent.py` → `reports/quality_agent/evaluation_summary.json`、`eval_cases.csv`、`latest_report.json`（P2 13 条非盲测样本）。

## 未覆盖/风险

- GitHub Actions 已运行并通过（run 51525047622）：工作流使用 MySQL/Redis/RustFS 服务容器，lint、迁移冒烟、测试与 80% coverage gate 均通过（100 passed / 87.99% coverage）。
- 测试全部属于集成层，没有单独单元层目录；覆盖率 91% 以集成测试达成为准，不靠写 mock 凑数。
- 没有公网/长时压测；并发用例覆盖关键版本竞争、审核/发布竞争，未覆盖所有 API 的所有竞态组合。
- 没有针对真实 Cloudflare Tunnel 的端到端测试（无域名/凭证）。
