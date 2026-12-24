# 近实时协作（Redis Pub/Sub + SSE）

## 组件与流程

```
写 API（事务 commit 后） ──publish_event──▶ Redis:
                                             sse:user:<uid> channel
                                             每个 uid 的 sse:recent:<uid> 历史 list (LTRIM 到 200)
                                                │
Gunicorn worker（每个线程内 SSE generator） ◀──┘
  └─ pubsub.get_message(timeout≈1s) → 过滤 → yield "id: …\ndata: …\n\n"
```

- 实现在 `app/events_bus.py`：`publish_event(event_type, entity_id, recipient_ids, data)`。
- 只有**相关用户**的 channel/list 被写入，recipient 由资源级权限计算（如 `users_who_can_view_document`、`users_who_can_view_asset`），不广播全量业务数据。
- 写 API 都在 `db.session.commit()` 之后发布（失败只记日志 + `event_publish_failures_total` 指标，不回滚已提交的业务事务）。
- 多 Gunicorn worker 均订阅 Redis，因此任一 worker 处理写请求后，所有 worker 上的 SSE 连接都会收到；不使用仅进程内队列。
- `GET /api/events/stream` 走当前会话鉴权；只给当前用户 `sse:user:<uid>` 的事件。`Last-Event-ID` 头（或查询 `last_event_id`）从近期历史重放，`id:` 字段用于自动续传。事件带 `event_id`、`type`、`entity_id`、`occurred_at`、`data`。重连间隔 `retry: 2000`。
- 每 `SSE_HEARTBEAT_SECONDS`（默认 15s）发 `: heartbeat`，Caddy `flush_interval -1`，响应头 `X-Accel-Buffering: no`，防止代理缓冲导致延迟。
- 历史只保留 `EVENTS_HISTORY_SIZE`（默认 200 条/用户）；离线超过范围的客户端重新拉取列表。

## 事件清单（实际发布）

| 事件 type | 触发 | 接收者 |
| --- | --- | --- |
| `activity.created` / `activity.updated` | 创建/更新活动后 | 可访问该活动的活跃用户（contributor 需有该活动文稿协作） |
| `task.assigned` / `task.updated` | 创建/更新任务后 | 活动可见用户 + 任务负责人 |
| `asset.uploaded` | 新素材上传后 | 可查看该素材的用户 |
| `asset.version_created` | 新版本上传后 | 可查看该素材的用户 |
| `asset.submitted` | 素材提交后 | 可查看该素材的用户 |
| `asset.approved` / `asset.rejected` | 素材审核后 | 可查看该素材的用户 |
| `asset.published` / `asset.archived` | 发布/归档后 | 可查看该素材的用户 |
| `asset.backup_succeeded` / `asset.backup_failed` | worker 备份成功/最终失败 | 主任与可视图该素材的用户 |
| `document.version_created` | 建稿/保存新草稿版本/接受 CR 后 | 作者/协作者（草稿事件不提前泄露给其他主任） |
| `document.submitted` / `document.returned` / `document.approved` | 文稿提交/退回/通过后 | 文档订阅者（owner、协作者、主任） |
| `document.published` / `document.unpublished` / `document.archived` | 文稿发布状态变化后 | 文档订阅者 |
| `document.collaborator_added` / `document.collaborator_removed` | 协作者变化 | 订阅者 |
| `push.change_requested` / `push.change_request_resolved` | CR 创建 / 接受/拒绝/撤回 | 文档订阅者 |

所有事件载荷只含业务 id/标题/状态等必要字段，**不含密码、token、Cookie 或未授权的正文**。app.js 中另有对这些 type 的 toast/局部刷新处理。

## 前端消费与降级

- `static/app.js`：登录后（有 `#app-data`）创建 `EventSource('/api/events/stream')`；`onmessage` JSON.parse 后按当前 `body.dataset.page` 与 `entity_id` 更新局部区块（如文稿详情标题/版本、审核收件箱、通知角标、备份状态）。
- `onerror` 时 `EventSource` 自带重连（`retry:2000`）；页面仍启用 **5 秒**轮询定时器（页面 `data-page` 对应加载函数），因此 SSE 断开或代理不支持时仍能同步。
- 无 SSE/Redis 时：业务写操作不受影响；缓存失效仍可用 DB 回源；事件发布失败只是指标增加。

## 验证证据

- 本地实测 `scripts/e2e_live_update.py`（Gunicorn 2 workers × 4 threads，经 Caddy/Compose 8080）：浏览器 B 改文稿标题 → 浏览器 A 不做刷新，标题在 **0.751s** 内更新；随后恢复原标题。结果 `reports/live_update.json`（`passed: true`）；直连 8000 的一次记录为 0.739s（`reports/live_update_direct8000.json`）。
- 测试代码覆盖 SSE 生成器、事件权限/重连/历史补发（`test_core_utility_flow.py`）与活动/任务事件权限（`test_activities_tasks_flow.py`）。
- 5 秒轮询、多设备/移动端正常显示依赖前端 JS；无自动化视觉回归，只提供 Playwright 截屏与 e2e 脚本。

## 已知限制

- 事件历史与 pubsub 基于 Redis；Redis 整体故障时 SSE 降级为轮询，不保证断线期间事件补齐（历史也丢失）。
- SSE 每个连接占用一个 gthread 线程；Gunicorn 每 worker 4 线程，本机压测只覆盖小规模，不建议大规模公网场景直接裸用。
