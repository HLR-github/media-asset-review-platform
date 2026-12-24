# 实施计划与当前阶段

## 任务树

- [x] 0. Recon：系统/工具/网络/端口检查；初始确认范围 **P0+P1**；用户随后追加 P2（Quality Agent CLI）；读开发文档与 API/权限/状态机约束。
- [x] 1. 骨架：目录、依赖、Flask app factory、配置、SQLAlchemy 模型、Alembic 迁移、健康检查、S3/Redis 封装。
- [x] 2. 账号与 RBAC：登录/登出/CSRF、会话 cookie、角色权限函数、用户管理、种子账号。
- [x] 3. 活动与任务：活动 CRUD/分析、任务创建/指派/状态；活动/任务事件。
- [x] 4. 素材主流程：上传校验、sha256 去重、版本、提交、主任审核退回、发布、归档、审计、下载。
- [x] 5. 并发与一致性：`SELECT ... FOR UPDATE`、`base_version_no` 冲突、READ COMMITTED 修复、Idempotency-Key、失败对象清理。
- [x] 6. 文稿流程：NEWS/PUSH、版本快照、提交/审核、diff、复制新闻稿为推送稿、协作者、ChangeRequest。
- [x] 7. 自动备份：BackupJob、worker、第二 bucket 复制/校验、重试退避、对账、孤儿清理脚本。
- [x] 8. 实时与可观测：Redis Pub/Sub + SSE、Last-Event-ID 重放、心跳、轮询兜底；health/ready/metrics、JSON 日志。
- [x] 9. 页面：Jinja2 + CSS + app.js；登录、仪表盘、活动/任务、素材/文稿详情、审核收件箱、备份、质量、审计、用户页。
- [x] 10. 测试：真实 MySQL/Redis/S3 的 75 测试通过；覆盖率 91.62%；ruff。
- [x] 11. CI 远端：`.github/workflows/ci.yml` 已推送公开 GitHub；Actions run 51525047622 通过（100 passed / 87.99% coverage）；首次运行因已失效的 MinIO 镜像失败，已改用 RustFS 修复。
- [x] 12. 故障注入/性能/演练脚本：8/8 检出；performance.json；backup_drill.json；live_update.json；9 张 Playwright 截图。
- [x] 13. P2 Quality Agent CLI：离线只读规则基线（`app/quality_agent/`）、固定 schema、证据独立复核、13 条评测、director 只读报告 API/页面；100 passed / 88.03% coverage。
- [ ] 14. P3（百度网盘适配、diff-aware 測試选择、flaky 检测等）：**未实现**。
- [x] 15. 文档收尾：README/docs/agent 文档完成；空卷 Compose 一键启动已复验（见 progress.md 末节）。
- [x] 16. UI 改版（百度网盘式侧栏/最近文件/空间概览）、上传 bug 修复、局域网开关与临时入口排障、P2 追加（用户要求先暂停多设备/公网入口）。
- [ ] 17. 用户验收/演示：最终回复列出真实证据与未完成项（等待用户验收，不是代码阻塞）。

## 里程碑

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| M1 | 可用纵切：登录 → 活动/任务 → 上传 → 审核 → 发布/归档 | 完成 |
| M2 | 文稿与协作（版本/diff/CR/collab/PUSH） | 完成 |
| M3 | 备份 worker、SSE、观测 | 完成，已实测 |
| M4 | 测试/故障/性能/截图证据 | 本地完成；GitHub CI 已通过（run 51525047622） |
| M5 | 文档/生产 compose/交付 | 完成（已空卷实测） |

## 已知未完成/边界

- CI 已在 GitHub 运行并通过（run 51525047622）。
- P3 未实现（百度网盘适配、diff-aware 测试选择、flaky 检测、质量看板增强）。
- P2 已实现，但只是规则基线（13 条非盲测样本、无人工采纳率/在线 LLM），不得声称生产准确率。
- MySQL 完整恢复演练未做；Cloudflare Tunnel/公网验收未做（无域名凭证）。
- `reports/agent_evaluation.csv` 是交付指标总表（P0+P1 + P2 指标引用），Quality Agent 详细评测见 `reports/quality_agent/evaluation_summary.json`。
- 当前阶段：**P0+P1+P2 已本地实测，并已发布到公开 GitHub 且 CI 通过**；等待用户验收。P3、公网部署按约定未做；另有一处临时隧道/LAN 访问排障未完成。
