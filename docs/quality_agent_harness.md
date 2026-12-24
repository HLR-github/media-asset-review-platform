# Quality Agent 提示词模板与 DeepSeek Harness 适配

## 定位

默认、可离线复现的 Quality Agent 是 `rule_based` 规则基线（见
[agent_design.md](agent_design.md)）。本页的两个额外入口只是把同一套
**只读、必须先取证、建议交人工确认**的契约提供给 LLM 工作流：

- `app/quality_agent/prompts/system.md` 与 `user.md`：可审计的提示词模板；
- `scripts/run_quality_agent_harness.py`：可选的 DeepSeek Harness headless 包装命令。

它不改变默认 provider，不在 CI 中运行，不写回应用数据，也不包含 API Key；
模型凭证由 DSH 自己的 profile 配置提供。不能用本适配器冒充规则基线的
13 条离线评测结果（那是 `scripts/evaluate_quality_agent.py` 测出来的）。

## 模板与渲染

模板文件：

- `app/quality_agent/prompts/system.md`：角色、工具白名单、禁止行为、失败类型、
  取证与二次校验要求、JSON 字段约定；
- `app/quality_agent/prompts/user.md`：每次任务的仓库/日志路径、case_id、
  `max_evidence` 与可选输入说明，留作 `$` 占位符；
- `app/quality_agent/prompt_templates.py`：只读加载与渲染函数
  `render_system_prompt()`、`render_user_prompt(...)`、`render_dsh_task(...)`；
- `app/quality_agent/schema.json`：被模板指向的权威 JSON Schema 文件。

本地渲染不会调用模型，输入路径会先经过 `WorkspaceTools` 的同仓库/后缀/
敏感路径检查：

```bash
# 只看用户提示词
.venv/bin/python -m app.quality_agent prompt \
  --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log \
  --role user

# system + user，保存后供人工审查
.venv/bin/python -m app.quality_agent prompt \
  --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log \
  --git-diff reports/agent_cases/diffs/sample_cache_stale.diff \
  --case-id prompt-demo --max-evidence 4 --role both \
  --output /tmp/quality-agent-prompt.md
```

`prompt` 的路径检查只负责“能读取哪些输入”；它不执行模型、不生成评测数字。
模板中的约束是给外部模型的指令（prompt policy），不是像 `WorkspaceTools`
那样的强制沙箱。需要严格保证不写文件/不跑 shell 时，请使用默认
`rule_based` provider；使用 DSH 适配器时请给 headless profile 配只读权限。

## DeepSeek Harness headless 包装命令

本机安装的 `@deepseek-ai/dsh` 为 `0.3.0-rc.4`。2026-12-24 实测其
`dsh --profile headless --help` 可用，帮助写明任务可以从 stdin 读入：

```text
Usage: dsh --profile headless [options] [task...]
  task    the task text; multiple words are joined by spaces, and `-` reads stdin
```

因此包装器把渲染后的 `system + user` 文本写入 stdin，调用：

```text
<DSH_COMMAND> --profile headless -
```

安装有 `dsh` 启动器时：

```bash
DSH_COMMAND=dsh .venv/bin/python scripts/run_quality_agent_harness.py \
  --repo . \
  --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log \
  --git-diff reports/agent_cases/diffs/sample_cache_stale.diff \
  --case-id harness-cache-stale \
  --json-out reports/quality_agent/dsh_cache_stale.json
```

本 Electron Desktop 安装的 `dsh` 不在 PATH 中，可用安装内的 Node 入口
（按当前机器路径；其他机器先设置自己的 `DSH_COMMAND`）：

```bash
export ELECTRON_RUN_AS_NODE=1
DSH_COMMAND="'/Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness' '/Applications/DeepSeek Harness.app/Contents/Resources/app.asar/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js'" \
  .venv/bin/python scripts/run_quality_agent_harness.py \
  --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log \
  --json-out reports/quality_agent/dsh_cache_stale.json
```

不要将任何 `DEEPSEEK_API_KEY`、DSH token、Cookie 写进仓库、命令示例或报告。
`--dsh-command` 只是可执行文件的 argv 字符串（用 shell-like 引号），不是 shell
脚本；包装器不会把 `shell=True` 交给子进程。

### 试运行与校验

不访问模型也可以检查将发送什么：

```bash
.venv/bin/python scripts/run_quality_agent_harness.py --dry-run \
  --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log
```

`--dry-run` 打印 JSON：`command`、`cwd`、`case_id`、`task_chars` 和完整
`prompt`。真实运行返回后：

1. 从 stdout 提取 JSON 对象（允许模型包在 Markdown 围栏或简短前言中）；
2. 补齐/固定确定性字段：`schema_version="1.0"`、`case_id`、
   `provider="deepseek_harness"`、`needs_human_review=true`、`actions_taken=[]`；
3. 用 `schema.validate_report_shape` 校验，再由
   `schema.finalize_report(..., WorkspaceTools(repo))` 独立重读引用文件行；
   伪造/失效引用会被移除并在没有可复核证据时降级 `unknown`；
4. 校验通过才写 `--json-out`（默认写 stdout）；无效返回码 3，
   DSH 非零退出返回其码，输入/路径错误返回 2。

### 本轮实际验证与未验证

- 已实测：模板渲染、`prompt --role both`、`--dry-run` 命令/提示词、
  fake-DSH 子进程返回 JSON 的规范化与证据复核、越界路径拒绝（见
  `tests/unit/test_quality_agent_prompt_templates.py`）。
- 已实测：安装内 DSH CLI 的 `--help` 与 `--profile headless --help`
  （后者用工作区临时 `DSH_HOME` 验证；未改 Desktop profile）。
- **未做真实在线模型调用**：没有可用 headless profile/模型凭证；不宣称
  DSH headless 的真实解题准确率、延迟或可用性。规则基线的 13/13、33/33、
  1.81 ms 不能归给这条可选路径。
- **工具约束的差异**：`WorkspaceTools` 是对规则基线和本地渲染的强制路径限制；
  DSH 自己的工具集合/权限由它的 profile 决定。模板明确要求只读白名单，
  但若给 DSH profile 开了写权限/任意 shell，本仓库不构成外部沙箱。
