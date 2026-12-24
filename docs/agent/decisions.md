# 工程决策记录（与 docs/decisions 合并）

| 决策 | 原因 | 影响/后续 |
| --- | --- | --- |
| 初始交付范围 P0+P1；用户随后追加 P2 | 用户明确先做 P1 可用的基础功能，后续要求做 P2 | P2 已实现为离线规则基线；P3 仍未实现 |
| 三个 bucket/服务用 S3 兼容实现，本机用 RustFS 而非官方 MinIO | 当前网络不能稳定拉取 Docker Hub 的 MinIO 镜像；RustFS 可用且 API 兼容 | compose 服务名仍为 `minio`；换回只需改镜像/端点 env |
| 主存/备份 bucket 同实例不同 bucket（本地） | 演示环境只运行一个对象存储容器；真实独立端点可用 `MINIO_BACKUP_*` | production 可配置不同 endpoint；不等同于跨机房容灾 |
| 文稿退回 DRAFT，不使用 RETURNED 状态 | 需求 §16 明确退回后为 DRAFT，旧 `RETURNED` 保留仅兼容 | `can_edit_document` 仍接受历史 RETURNED；模型常量保留 |
| `doc.current_version_no` 以显式列维护 + 不可变版本表 | 便于乐观锁比较/查询；避免 count 查询竞态 | 版本写入与 draft 保存在行锁事务内 |
| MySQL 连接 `READ COMMITTED` | 并发草稿测试暴露出 REPEATABLE READ 下 `FOR UPDATE` 之后普通 SELECT 旧快照，`_current_version` 返回 None | 在 `Config.SQLALCHEMY_ENGINE_OPTIONS.isolation_level` 统一设置；幂等/审核读最新 |
| 素材所有状态写路径锁 Asset 行；文稿锁 Doc/CR 行 | 保证并发审核/发布/保存只有一个成功 | 并发测试 2 个场景验证；并发性能未压测 |
| 冲突返回 409，除 `error.details` 还顶层镜像字段 | 前端/验收需要直接取 `current_version_no`, `latest` 等 | error envelope 兼容；error.code 稳定 |
| 审核拒绝必须填理由；通过可不填 | 业务要求；防止无理由退回 | API `comment/reason` 都接受；错误 422 |
| 素材归档必须备份 SUCCESS，可显式 override_reason | 防止未备份素材误归档 | 覆盖原因写审计；普通主任可传理由例外 |
| `Idempotency-Key` 支持素材上传/版本和新文档保存/提交等写接口 | 防重放和重复创建 | 请求指纹不一致 409 IDEMPOTENCY_KEY_REUSED；键过期/清理 |
| 登录/CSRF 自己实现而非 Flask-WTF | 最小依赖、JSON API + header CSRF 更简单 | `security.py`: CSRF session token、`X-CSRF-Token`；服务端统一 before_request |
| 统计/质量页展示真实报告值 | 避免造数；数字来自测试/脚本 | 质量页解析/回显 reports 摘要；P2 报告仅 director 可见、来自保存的 latest_report.json |
| 前端无构建步骤（原生 JS + 静态 CSS） | 降低交付复杂度 | app.js 约 1867 行；不引入 npm 构建 |
| 并发用数据库行锁 + (READ COMMITTED)，不引入消息队列 | 单机约束，避免过度设计 | 只有 Redis 做 pub/sub/cache；不保证分布式锁 |
| SSE 使用每用户 Redis channel + recent list，而非全局广播 | 符合角色/资源可见性要求 | recipient 由权限函数计算；历史 200 条 |
| 测试全部集成式连接真实 MySQL/Redis/S3 | 需求明确禁止 mock 凑覆盖率 | 需要本地服务；测试库 `media_review_test`、Redis DB 15、`*-test` bucket |
| 生产 `.env`、tunnel 凭证、Docker 不提交 | 安全规则 | `.gitignore` 忽略 `.env`、`deploy/.env.production`；示例占位 |
| 使用 Playwright/Chromium 生成真实截图 | 需求要求实际运行截图 | 依赖 `.venv` 的 playwright 及 Chromium；脚本重新可跑 |
| README 放 CI“通过”徽章 | 首次 GitHub Actions 运行真实通过 | 徽章链接到 run 51525047622；不把“工作流写好”说成“CI 通过” |
| SQLite 不使用 | 真实 MySQL 集成是 P1 验收关键 | 所有测试连 MySQL；SQLite 仅可能用于快速脚本但未用于验收 |
| 上传默认上限 100MB；大视频不在范围 | 产品边界明确 | Caddy max_size 110MB；README 说明分片/对象直传后续 |
| 数据为合成演示；不使用真实资料 | 合规与需求 | 种子/截图/测试都合成 |
| 故障注入只允许测试/演练；production 拒绝启动 | 防止误开影响线上 | `FAULT_INJECTION_MODE` 非空 + APP_ENV=production → RuntimeError |
| P2 用规则基线而非在线 LLM | 当前无 LLM 凭证/不依赖网络；8 个故障类型有仓库内锚点，结果可复现 | 13 条 8 真实故障日志+5 手写 holdout Top-1 13/13；非盲测、无人工采纳率；不夸大 |
| P2 证据必须重读文件行（verify_evidence）复核；查无实据降级 unknown | 防止模型/规则自证 | `has_grounded_evidence`、`validation.issues`、`needs_human_review=true`；单测伪造 quote |
| P2 CLI 与 Web 解耦 | 离线可跑、无后台自动修复 | CLI 写 reports/sample/ latest；Web 只读回显；`actions_taken=[]`；不增加 `agent_analysis_total` |
| 沙箱/工具白名单只读仓库，禁止任意 shell | P2 安全边界 | 允许的工具为 read_file/read_pytest_log/read_git_diff/search_repo/单节点 run_pytest_node/只读 runtime ping；规则基线只调用读取 |
| 校园网同网段 TCP 停在 SYN_RCVD → 临时 HTTPS 隧道，用户后转要求 P2 | 客户端隔离疑似阻断 | 临时链接不写入仓库配置；已过期；LAN/隧道问题未结案，先做 P2 |
| 上传 bug 是 `form.files[0]` 取不到 file input，不是存储/权限 | 浏览器 TypeError，请求未发出 | 改为 `form.elements.file.files[0]`（上传与上传新版本两处）；通过临时入口实测 518KB PNG 201 |
| P2 提示词模板与 DSH 适配器作为可选路径，默认仍 rule_based | FR-16 要求提示词模板与 DSH 包装命令；无 LLM 凭证时基线仍可离线复现 | `prompts/*.md` + `prompt_templates.py`；包装器只 dry-run + fake-DSH 测试，未验证真实在线模型结果；不得冒充规则基线评测 |
