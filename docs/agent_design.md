# Quality Agent（P2）设计与边界

## 实现范围

P2 已实现为**离线、只读的规则基线**，入口是 `app.quality_agent` 包。它读取失败日志（可选 git diff、应用日志、测试摘要），输出结构化根因候选、可复核证据、建议修复与验证步骤。它不是在线 LLM，不自动修复代码，不提交 PR，也不执行任何写操作。

`actions_taken` 恒为 `[]`，`needs_human_review` 恒为 `true`；把“已分析”当成“可自动上线”是不被允许的。

## 为什么是规则基线

- 8 个故障注入模式、权限函数和错误码在仓库中都有一等定义，可为每个失败类型建立可审计的特征与源码/测试锚点；在没有外部 LLM 凭证/网络的本地环境里，规则基线可复现且零网络依赖。
- 它仍是“Agent”工作流：构造有界上下文 → 选根因候选 → 用只读工具取证 → 独立复核 → 给修复/验证建议 → 需人工确认；只是推理器换成了可读的规则。
- 所有 13 条评测结果仅代表 `reports/agent_cases/cases.jsonl`（8 条本次真实故障注入日志 + 5 条手写 holdout）；非盲测，不代表生产泛化准确率。

## 模块

- `app/quality_agent/constants.py`：固定 `schema_version=1.0`、11 个 `failure_type`（8 类注入 + test pollution + environment error + unknown）、规则置信度阈值、工具白名单（`read_file`、`read_pytest_log`、`read_git_diff`、`search_repo`、`run_pytest_node`、`read_runtime_status`）。
- `app/quality_agent/tools.py`：`WorkspaceTools(repo_root)` 解析相对路径，拒绝绝对路径、`..` 越界、符号链接逃逸、`.env`/`.git`/`.github`/`.venv`/`.orbstack` 等敏感路径与私钥/证书文件；限制文件大小和行数，限制搜索/证据数量；不提供写文件、任意 shell 或网络工具。可选白名单工具 `run_pytest_node` 只接受单个 `tests/**/test_*.py::name` 节点（正则校验，无自由参数）；`read_runtime_status` 只做 MySQL/Redis 连通性只读 ping；当前规则基线不调用二者。
- `app/quality_agent/providers/rule_based.py`：10 个故障画像 + environment/test-pollution/unknown；在失败日志、测试名、源码锚点和可选 diff 中匹配特征，综合加权重排序；低于阈值则 `unknown`。源码锚点由 `WorkspaceTools.verify_evidence` 实时读取原文件行复核。
- `app/quality_agent/schema.py` + `schema.json`：固定 JSON Schema（含 evidence source/line/quote、confidence、diagnosis 候选、trace 等）；`validate_report_shape` 和 `finalize_report` 做证据复核/降级/上限截断。证据查无实据时降级为 `unknown`、confidence=0、`has_grounded_evidence=false`、加入 `validation.issues`。
- `app/quality_agent/analyzer.py`：`analyze_case(repo, pytest_log, git_diff=..., app_log=..., ...)` 编排只读工具 → 规则 provider → 独立证据验证 → 报告；`validate_report_file(path, repo)` 校验已保存 JSON；`render_markdown(report)` 渲染可读报告。
- `app/quality_agent/cli.py`：`python -m app.quality_agent analyze ...` / `validate ...`；`--format json|markdown|both`、`--output/--out`、`--max-evidence`；支持退出码 0/1/2。
- `app/quality_agent/prompts/system.md`、`user.md` 与 `app/quality_agent/prompt_templates.py`：同一只读/证据/schema 契约的提示词模板及本地渲染器（`prompt --role system|user|both`）；`scripts/run_quality_agent_harness.py` 是可选 DeepSeek Harness headless 包装器，详见 [quality_agent_harness.md](quality_agent_harness.md)。默认确定性基线不调用模型。

## 上下文与边界

- 输入只允许失败日志、git diff、应用日志、测试摘要（可选）和仓库只读文件；`read_text` 限制大文件（截断并报 `truncated`）；`--max-evidence`（默认 4）限制最终引证数，trace 记录 `context_caps`。分析过程不会自动修改仓库；`actions_taken` 为 `[]`。
- 不会把密码、token、环境变量或 `.env` 内容送入上下文；拒绝 `.env`、`.venv`、`.git`、私钥、证书路径（测试有覆盖）。
- 代码/测试引用一律是 `source:line` + 原句 `quote`；验证是提交前的最后一道门，不信任模型/规则自己声明的 `validation`。
- 第三方错误：未知错误不会猜测具体根因，会返回 `unknown` 并 `needs_human_review=true`。
- confidence 是**规则启发式排序分数**，不是概率校准；未测量人工确认后准确率。

## 输出 schema（要点）

必填：`schema_version`、`case_id`、`provider`、`generated_at`、`failure_type`、`summary`、`root_cause`、`evidence[]`（`source`, `line`, `quote`）、`suggested_fix`、`suggested_checks[]`、`confidence`、`needs_human_review`、`diagnosis[]`、`trace`。可选/默认：`validation`、`rejected_evidence`、`redactions`、`inputs`。完整定义在 `app/quality_agent/schema.json`。

`trace` 含 `rounds`（分析 > 复核两轮）、`tool_calls`、`context`（输入、`fault_mode_hint: null`、`context_caps`）、`provider`、`elapsed_ms_analysis`、`validation`。分析时不会把故障注入模式或标签泄露给 provider；benchmark 的 label 只在评测脚本外部比较。

## 评估与页面上限

- `scripts/evaluate_quality_agent.py` 生成 `reports/quality_agent/eval_cases.csv`、`evaluation_summary.json`、`sample_report.json/md`、`latest_report.json`。评测：13 条（dev 8 / holdout 5）Top-1 13/13、Top-3 13/13、证据有效率 33/33、平均耗时 1.81 ms；`human_confirmation_rate`/`human_correction_rate` 为 `not_measured`，`actions_taken=0`。并非 LLM 评测。
- `GET /api/quality/agent-report` 仅 director 可读，读的是仓库中保存的报告快照并附评测摘要；`/quality` 页面给 director 显示“质量巡检 Agent · 最近报告”卡片，不是自动执行入口。
- `agent_analysis_total` 指标仍仅预留，P2 CLI 离线运行不增加在线请求计数；不能把它说成真实 LLM 调用。

## 当前证据

- `reports/quality_agent/evaluation_summary.json`、`eval_cases.csv`、`latest_report.json`、`sample_report.md`。
- `tests/unit/test_quality_agent.py`、`tests/integration/test_quality_agent_api.py`：白名单/路径穿越/证据复核/未知样本/CLI 往返/角色门禁/页面块。
- `reports/pytest.txt`（100 passed）、`reports/coverage.xml`（88.03%）。
