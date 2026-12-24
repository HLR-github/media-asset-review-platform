# 进度与实测记录

记录原则：只写真实运行过的命令与结果。所有时间 2026-12-24（Asia/Shanghai）。

## 环境

- macOS（arm64），16GB 内存；OrbStack Docker 可运行（Docker Engine 29.x）。
- Python 3.12 虚拟环境 `.venv`（Flask 3.1 / SQLAlchemy 2 / PyMySQL / Flask-Migrate / pytest 等依赖安装自 `requirements-dev.txt`）。
- 本机临时服务：MySQL 8、Redis 7、RustFS（S3 兼容）；用 OrbStack 启动容器。数据卷仅含合成演示数据。
- 本机环境 Docker Hub 直接拉取受限 → 使用了可用镜像源与 RustFS；原文档的 MinIO 由 S3 兼容实现替代，compose 服务名仍叫 `minio`。

## 各阶段证据摘要

1. **骨架/模型**：创建 14 张表；Alembic `flask db upgrade` 成功；`create_app()` 路由 89 条；`/healthz` 200，`/readyz` mysql/redis/storage ok。
2. **种子数据**：`python scripts/seed_demo.py` 成功，五角色账号 `@demo.local`，密码 `Demo@12345`，演示活动/素材/文稿/任务均为合成。
3. **API 与页面**：Gunicorn 2 workers × 4 threads（`gunicorn.conf.py`），开发时直连 `127.0.0.1:8000`；最终 Compose 入口是 Caddy `:8080`（实测见文末）。
4. **测试**：
   - 初次整套：`74 passed in 72.60s`，coverage **91.43%**（threshold 80）。
   - 重要回归：并发草稿双提交 → 一成功一 409，版本 2 个；并发素材审核/发布各只生效一次；文档退回/重复审核/CR/协作用例通过。
   - 本轮又补充 activity/task 事件（SSE）测试 + JSON 日志格式化 + 测试路径修正，**重跑结果见本文件末尾“最终回归”**。
5. **故障注入**：`python scripts/fault_benchmark.py` → 8 modes 全部 `detected=YES`（退出码 1 作为检出定义），`reports/fault_injection.csv`。
6. **SSE 实测**：`scripts/e2e_live_update.py`（Playwright 两个浏览器 context）→ 浏览器 A 无刷新看到文稿标题在 0.751s 内变化，passed；`reports/live_update.json`。
7. **性能 smoke**：`scripts/perf_smoke.py` → 每路径 20 样本；p95 见 `reports/performance.json`（healthz 5.26ms / dashboard 10.74ms / assets 6.98ms / activities 5.41ms / documents 8.06ms）。
8. **备份**：`scripts/backup_drill.py` → `reports/backup_drill.json`：`checked=1, requeued=0, ok=1, verified=1, processed_jobs=0, assets=1`；`reports/backup_reconciliation.csv` 1 行 ok。
9. **截图**：`scripts/capture_screenshots.py`（Playwright + 已安装 Chromium）→ 9 张真实运行截图 `reports/screenshots/01-login.png` … `09-documents-list.png`；控制台错误过滤 favicon 404 后，无其他错误。
10. **ruff**：`python -m ruff check app scripts tests` → 无错误（在迁移 import 排序修复后）。

## 关键命令

```bash
cd /Volumes/ssd/项目/全媒体系统/media-asset-review-platform
export PATH="$HOME/.orbstack/bin:$PATH"
.venv/bin/python -m pytest -q --cov=app --cov-report=term-missing --cov-report=xml:reports/coverage.xml --cov-fail-under=80
.venv/bin/python scripts/fault_benchmark.py
.venv/bin/python scripts/perf_smoke.py
.venv/bin/python scripts/e2e_live_update.py
.venv/bin/python scripts/backup_drill.py
.venv/bin/python scripts/capture_screenshots.py
```

注意：`.venv/bin/pytest` 直接执行可能因 sys.path 未含项目根而 `ModuleNotFoundError: app`；统一用 `.venv/bin/python -m pytest`。Makefile 的 `PYTEST` 与本文件命令已统一为 `$(PY) -m pytest`。

## 已知问题/收尾项

- **CI 已运行并通过**：公开仓库 `HLR-github/media-asset-review-platform`，GitHub Actions run `51525047622`（commit `e92c5b1`）通过，100 passed / coverage 87.99%；README 已加 CI 徽章。
- 未做完整 MySQL 恢复演练；`reports/restore_drill.md` 不存在。
- P2 Quality Agent 已实现为离线规则基线；`reports/agent_evaluation.csv` 引用 P2 指标，详细见 `reports/quality_agent/evaluation_summary.json`。

## 最终回归

- 命令：`.venv/bin/python -m pytest -q --cov=app --cov-report=term-missing --cov-report=xml:reports/coverage.xml --cov-fail-under=80`
- 结果：**75 passed in 73.80s；Total coverage: 91.62%；ruff clean**（2026-12-24 12:08，`reports/pytest.txt` 已更新）

## Compose 一键启动（空卷实测）

- 实测链路（2026-12-24 12:08）：`docker compose down -v` 清空项目卷 → `docker compose up -d --build` → api 入口执行 `flask --app wsgi db upgrade` → api/db/redis/minio 均为 healthy，worker/web 为 Up → `docker compose run --rm api python scripts/seed_demo.py` → `scripts/verify.py http://127.0.0.1:8080` 23/23 → `BASE_URL=http://127.0.0.1:8080 scripts/e2e_live_update.py` passed（0.751s）→ 再跑 verify 23/23。
- 空卷时 `media_review_test` 由 `deploy/mysql/init/01-test-db.sql` 初始化并授权给 `media` 用户；随后直接在本机 venv 跑真实 MySQL 集成测试 75 passed（`reports/pytest.txt`）。此脚本只在新数据卷首次初始化时执行。
- 证据：`reports/compose_up.txt`、`reports/compose_ps.txt`、`reports/seed_compose.txt`、`reports/verify_compose.txt`、`reports/live_update.json`、`reports/live_update_compose.txt`、`reports/agent_evaluation.csv`。
- 端口绑定：仅 `web`/Caddy 发布到 `127.0.0.1:8080`（以及 compose 内 8000）；db/redis/minio 端口均只绑定 `127.0.0.1`。Caddy `flush_interval -1` 已设置。
- worker 的 Dockerfile 默认 HEALTHCHECK 指向 api:8000，compose 中已用 `healthcheck: {disable: true}` 关闭，`docker compose ps` 显示 Up（无 healthy 状态）。
- 生产 overlay 以 `.env.production.example` 做过 `docker compose ... config -q` 静态校验通过；未部署到真实 VPS/公网（无域名/凭证）。

## 局域网访问（2026-12-24）

- `docker-compose.yml` 的 web 映射改为 `${WEB_BIND_ADDRESS:-127.0.0.1}:8080:8080`；默认仍只监听本机，`.env` 当前设为 `WEB_BIND_ADDRESS=0.0.0.0`、`PUBLIC_BASE_URL=http://192.0.2.10:8080`。生产环境示例保持 `127.0.0.1`。
- 执行 `docker compose up -d api worker web` 后，`docker compose port web 8080` 为 `0.0.0.0:8080`；`lsof` 显示 OrbStack `TCP *:8080 (LISTEN)`，macOS 防火墙中 `OrbStack Helper` 已为 Allow incoming connections。
- 本机当前 LAN IP：`192.0.2.10`（Wi‑Fi / en1）；`scripts/lan_url.py` / `make lan-url` 可打印访问地址。`docs/deployment.md` 与 README 已补充局域网步骤和校园网 AP 隔离提示。
- 从本机用 LAN IP 请求 `/login` 返回 200；Playwright 用 `http://192.0.2.10:8080` 登录主任成功并看到 5 条最近文件；从桥接容器 `python:3.12-slim` 也能取得 `/login` 200。
- 回归：`.venv/bin/python scripts/verify.py http://192.0.2.10:8080` 23/23；`.venv/bin/python -m ruff check app scripts tests` clean；`.venv/bin/python -m pytest -q` 75 passed。
- 真实另一台物理设备/校园网 AP 隔离尚未在本机验证，需用户用同一局域网设备打开 `http://192.0.2.10:8080` 确认；LAN HTTP 仅限可信网络演示。

## 临时外网入口与上传问题（2026-12-24 13:10）

- 校园网内另一台设备直连 `192.0.2.10:8080` 时 TCP 握手停在 `SYN_RCVD`，Caddy 无请求日志，判断为校园网客户端隔离；改用临时 HTTPS 隧道给用户测试（隧道地址随进程结束失效，不写入仓库配置）。
- 上传失败有两个原因：① `static/app.js` 的上传与上传新版本处理代码错误读取 `form.files[0]` / `form.file.files[0]`，真实浏览器在提交时抛 `TypeError`，请求根本没有发出；② `localhost.run` 免费层对大请求会断连（实测 69 B 的 1×1 PNG 可上传，518 KB 图片 82.4 s 后 `RemoteDisconnected`）。已改为 `form.elements.file.files[0]`，并切换临时入口到 Serveo；在 Chrome 中经临时入口登录、选择 518 KB 图片、提交并跳转到素材详情页成功（201），测试素材已清理。同步记录：上传功能的小文件、CSRF、登录逻辑本身无问题。

## P2 Quality Agent（2026-12-24 13:20–13:33）

- 用户要求先做 P2（暂停多设备/临时入口排障）。已实现 `app/quality_agent/`：`constants.py`、`tools.py`、`schema.py` + `schema.json`、`providers/base.py`、`providers/rule_based.py`、`providers/__init__.py`、`analyzer.py`、`cli.py`、`__init__.py`、`__main__.py`。
- 只读证据 / 白名单工具 / schema 验证：`WorkspaceTools` 拒绝越界/符号链接逃逸/`.env`/`.venv`/`.git`/证书；`finalize_report` 独立重读原文件行校验 quote，伪造引用降级 `unknown`；`needs_human_review=true`、`actions_taken=[]`。可选的 `run_pytest_node` 仅接受单个 `tests/**/test_*.py::name` 节点，当前规则基线不调用。
- 数据集：`reports/agent_cases/cases.jsonl` 13 条（dev 8 条真实故障注入 pytest 日志 + holdout 5 条同作者手写：permission/version/environment/test pollution/unknown），证据在 `reports/agent_cases/inputs/` 与 `reports/agent_cases/diffs/`。
- 评测（`scripts/evaluate_quality_agent.py`）：Top-1 **13/13**、Top-3 **13/13**、证据有效 **33/33**、平均 **1.81 ms**；`needs_human_review_rate=1.0`；`human_confirmation_rate=not_measured`；`actions_taken=0`。**非盲测、非在线 LLM**，不能称生产准确率。
- API/UI：`GET /api/quality/agent-report` 仅 director，读 `reports/quality_agent/latest_report.json` 与评测摘要；`/quality` 页面为 director 显示“质量巡检 Agent · 最近报告”卡片（editor 不渲染）；`static/app.js` 新增 `loadAgent()`，`node --check` 通过。
- 测试：新增 `tests/unit/test_quality_agent.py`（19 passed，含 13 评测参数化/证据伪造/CLI 往返）与 `tests/integration/test_quality_agent_api.py`（2 passed，角色门禁+页面块）。
- 全量回归（2026-12-24 13:40，`.venv/bin/python -m pytest -q --cov=app ... --cov-fail-under=80`）：**100 passed in 95.84s；Total coverage: 88.03%；ruff clean**。`reports/pytest.txt`、`reports/coverage.xml` 已更新。
- 未做：P3；LLM 接入；人工采纳/修正率；在线自动修复；临时隧道/局域网跨设备问题仍未结案（用户要求先放）。CI 远端已验证（run 51525047622）。

## P2 提示词模板与 DeepSeek Harness 适配（2026-12-24 13:36–13:40）

- 补齐开发文档 FR-16：`app/quality_agent/prompts/system.md`、`app/quality_agent/prompts/user.md`、`app/quality_agent/prompt_templates.py`；CLI 新增 `prompt --role system|user|both`（不调用模型，先走 `WorkspaceTools` 路径校验）。
- 新增可选包装器 `scripts/run_quality_agent_harness.py`：`--dry-run` 打印 DSH 命令和完整提示词；真实运行走 `DSH_COMMAND` 的 `<command> --profile headless -`，stdin 传提示词，输出经 JSON 提取、schema 校验和 `finalize_report` 证据重读。不硬编码 API Key。
- 本机实测 `@deepseek-ai/dsh 0.3.0-rc.4` 的全局 `--help` 与 `--profile headless --help`（临时 `DSH_HOME`），确认 `-` 从 stdin 读任务；**未做真实在线模型调用**（无 headless profile/凭证），只测 dry-run + fake-DSH 子进程。
- 新增 `tests/unit/test_quality_agent_prompt_templates.py` 4 项；全量 **100 passed in 95.84s；coverage 88.03%；ruff clean**。适配说明：`docs/quality_agent_harness.md`。`reports/agent_evaluation.csv` 重生成（tests_passed=100、coverage_percent=88.03）。
- 说明：DSH 自带工具权限由它的 profile 决定；`WorkspaceTools` 的强制白名单/路径限制仍只覆盖规则基线与本地渲染/复核，不能把提示词指令当作外部沙箱。
