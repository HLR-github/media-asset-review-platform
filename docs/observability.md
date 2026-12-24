# 可观测性

## 日志

- 应用程序通过 `app/logging_setup.py` 的 `JsonFormatter` 向 stdout/stderr 输出**一行一个 JSON**（Gunicorn 错误日志由 Gunicorn 自身输出；应用请求日志为 JSON）。
- 日志字段：
  - `time`（UTC ISO8601）、`level`、`logger`、`message`
  - 请求日志额外带：`request_id`、`user_id`、`method`、`path`、`status`、`latency_ms`
  - 未捕获异常：`exception`（traceback 字符串）；不会写入 HTTP 响应体
- 每个请求接受请求头 `X-Request-Id` 或生成 16 位随机 id，并始终在响应头返回 `X-Request-Id`，`error.request_id` 同值，便于把页面错误定位到日志。
- 不要把密码、Cookie、Authorization 头、S3 secret、Tunnel token 写入日志或异常响应；`app/errors.py` 对外统一返回“服务器内部错误”。

查看容器日志：`docker compose logs -f --tail=200 api worker`；本机 Gunicorn 日志在启动终端（或 run_in_background 输出）。

## 健康检查

| 端点 | 含义 | 依赖失败时 |
| --- | --- | --- |
| `GET /healthz` | 进程存活 | 只反映进程；用于容器/负载均衡 liveness |
| `GET /readyz` | MySQL `SELECT 1`、Redis ping、S3 head bucket/list 检查 | 返回 503 + 各依赖 ok/error（不包含 DSN/凭据） |
| `GET /metrics` | Prometheus 文本格式 | 可选 `METRICS_TOKEN` Bearer/X-Metrics-Token 保护 |

## Prometheus 指标

指标在 `app/metrics.py` 中定义，`/metrics` 暴露：

| 名称 | 类型 | 标签 | 含义 |
| --- | --- | --- | --- |
| `http_requests_total` | Counter | method, path(路由规则), status | HTTP 请求总数，按状态码统计 |
| `http_request_duration_seconds` | Histogram | method, path | 请求耗时，桶 5ms–10s |
| `upload_failures_total` | Counter | — | 上传/新版本以错误状态结束的数量 |
| `review_actions_total` | Counter | decision(approve/reject) | 审核操作数 |
| `agent_analysis_total` | Counter | outcome | Quality Agent 在线分析计数（P2 预留；当前离线 CLI/Web 只读报告不使用） |
| `backup_failures_total` | Counter | reason | 备份任务失败数 |
| `backup_jobs_total` | Counter | outcome | 备份终态结果数 |
| `backup_queue_length` | Gauge | status(PENDING/RUNNING/SUCCESS/FAILED) | 备份队列当前长度（/metrics 请求前刷新） |
| `sse_connections` | Gauge | — | 当前进程打开的 SSE 连接数 |
| `event_publish_failures_total` | Counter | — | 事件发布失败数（业务事务已提交，不回滚） |

常用查询：

```promql
# 5xx 比例（按路由）
sum(rate(http_requests_total{status=~"5.."}[5m])) by (path)
  / sum(rate(http_requests_total[5m])) by (path)

# P95 延迟
histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket[5m])) by (le, path))

# 备份失败、积压
increase(backup_failures_total[15m])
sum(backup_queue_length{status=~"PENDING|RUNNING"})

# 上传失败
increase(upload_failures_total[15m])
```

`/metrics` 是内部端点。`METRICS_TOKEN` 为空时用于本机；生产请设置 token 并只允许内网/Caddy 内访问，不要直接公网暴露。

## 告警规则（示例，2 条）

文件：`deploy/observability/prometheus_rules.yml`（可用 `promtool check rules` 验证语法）。

1. **5xx 错误率持续 > 5%**：`sum(rate(http_requests_total{status=~"5.."}[5m])) / sum(rate(http_requests_total[5m])) > 0.05`，for 5m。
2. **备份积压或失败增长**：`sum(backup_queue_length{status="PENDING"}) > 20` 持续 10m，或 `increase(backup_failures_total[15m]) > 0`，for 5m。

（可选第 3 条：`increase(upload_failures_total[10m]) > 3`。）

## 告警联动/限制

- 本仓库没有接入 Alertmanager/邮件；规则只是示例，待接入实际 Prometheus 后验证。
- 日志为 stdout/stderr；单机 Compose 用 `docker compose logs` 查看，未提供集中式日志检索。
- 没有分布式追踪（trace）；跨进程传播只保证 request_id 到响应头与日志字段。
- P2 Quality Agent CLI 离线运行、Web 只回显保存报告，因此 `agent_analysis_total` 目前不会增加；质量页（仅 director）显示最近报告与评测摘要，不提供在线执行入口。
