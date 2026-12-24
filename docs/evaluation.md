# 评估与实测结果

所有数字来自实际脚本/测试运行（2026-12-24，本机 macOS + OrbStack 的本地服务），不是估算或设计稿。

## 指标口径

| 指标 | 定义 | 证据 |
| --- | --- | --- |
| 测试通过数/总数 | pytest 收集到并在真实 MySQL/Redis/S3 上通过的 test function 数 | `reports/pytest.txt`、pytest 输出 |
| 行覆盖率 | coverage.py 对 `app` 的 branch/line 统计；`app/__init__.py` 按项目设置 omit | `reports/coverage.xml`、`reports/coverage-html/` |
| 故障检出 | `FAULT_BENCHMARK_MODE` 下对应测试 pytest exit code = 1（YES） | `reports/fault_injection.csv` |
| SSE 时延 | 浏览器 B 保存后到浏览器 A 无刷新看到标题变化的墙钟时间（Playwright） | `reports/live_update.json` |
| HTTP latency | 20 samples/路径，环回本机，Gunicorn 2 workers × 4 threads | `reports/performance.json` |
| 备份校验 | 对账后主/备对象 sha256 与大小一致的数量 | `reports/backup_drill.json`、`reports/backup_reconciliation.csv` |

## 实测结果摘要

| 项目 | 结果 |
| --- | --- |
| pytest | **100 passed**（2026-12-24 13:40 本地完整运行；`reports/pytest.txt`） |
| 覆盖率 | **88.03%**（阈值 80，pytest-cov 实际输出；`reports/coverage.xml` 有记录） |
| ruff | clean（见 `docs/agent/progress.md`） |
| 故障注入 | 8 / 8 YES（`reports/fault_injection.csv`） |
| SSE 多会话实时更新 | passed，经 Caddy/Compose 8080 为 **0.751 s**（`reports/live_update.json`）；直连 8000 为 0.739 s（`reports/live_update_direct8000.json`） |
| 空卷 Compose 一键启动 | `docker compose down -v` → `up -d --build` → 自动迁移/health/seed → verify 23/23 → e2e passed；命令与证据见 `docs/agent/progress.md` 末节 |
| 性能 smoke（每端点 20 次） | `/healthz` p95 5.26ms；`/api/dashboard/summary` p95 10.74ms；`/api/assets` p95 6.98ms；`/api/activities` p95 5.41ms；`/api/documents` p95 8.06ms（`reports/performance.json`） |
| 备份演练 | 对账 1 个当前版本，ok=1，verified=1；不需重新处理（`reports/backup_drill.json`） |
| 浏览器截图 | 9 张真实 Playwright 截图（`reports/screenshots/`） |

## 故障注入明细

模式/触发与检出测试见 `reports/fault_injection.csv`；机制在 `app/faults.py`。`detected` 的判定不依赖测试自己声明，benchmark 只看 pytest 退出码。各模式按需在以下位置产生可观察故障：缓存 stale、重复审核、权限旁路、上传重复、非法状态跳转、版本 stale、上传孤儿文件、审计行缺失。基准运行使用独立子进程与 `FAULT_BENCHMARK_MODE`，不改变长期服务 env。

## 性能口径与限制

- `scripts/perf_smoke.py` 使用会话 cookie 测 `/healthz` + 认证后的 API 路径，20 次顺序采样；这是 smoke，不是并发/容量压测。
- 数字仅代表单台 Mac mini 本机环回；公网上行、TLS、Cloudflare、磁盘、并发 SSE 连接都可能成为瓶颈。README 不夸大机器性能。

## Quality Agent（P2）结果

- **实现**：`app/quality_agent/`（analyze / validate CLI、固定 schema、白名单只读工具、rule-based provider）。`needs_human_review=true`、`actions_taken=[]`，不直接修改代码、不执行命令。
- **评测集**：`reports/agent_cases/cases.jsonl` 共 13 条，`split=dev` 8 条来自本次故障注入真实运行日志，`split=holdout` 5 条为同作者手写（permission/version/environment/test pollution/unknown）。不是独立盲测集。
- **实测**（`scripts/evaluate_quality_agent.py` 生成，`reports/quality_agent/evaluation_summary.json`）：Top-1 **13/13**、Top-3 **13/13**、证据有效率 **33/33**、平均分析耗时 **1.81 ms**；`needs_human_review` 标记率 **1.0**；未知样本 `holdout_unknown` 输出 `unknown`。
- **未测**：人工采纳率/人工修正率（`human_confirmation_rate: "not_measured"`）；未接在线 LLM；没有生产误报率/稳定性统计。不要把 13/13 当成跨项目泛化准确率。
- `reports/agent_evaluation.csv` 由 `scripts/evaluate_delivery.py` 汇总 P0+P1 指标并引用 P2 结果（`reports/quality_agent/evaluation_summary.json`）；两者不要混为一谈。
- 证据校验：每条引用由 `WorkspaceTools.verify_evidence` 重新读原文件行确认；伪造引用会降级为 `unknown` 并标记需人工复核（单测覆盖）。
