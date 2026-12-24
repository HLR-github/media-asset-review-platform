# 存储、版本与备份

## 主存储（S3 API）

- 主存储由 `app/storage.py` 的 `ObjectStorage` 适配；配置 `MINIO_ENDPOINT`、`MINIO_ACCESS_KEY`、`MINIO_SECRET_KEY`、`MINIO_BUCKET_PRIMARY`（默认 `media-primary`）、`MINIO_SECURE`。
- 本机 Compose 的 `minio` 服务实际镜像为 **RustFS**（`rustfs/rustfs:latest`），兼容 S3 API；`minio-init` 用 `rclone` 创建 `media-primary` 与 `media-backup` 两个 bucket。因当前网络无法拉取 Docker Hub 的 MinIO，改用 RustFS；接口与 bucket 命名保持原需求。换回 MinIO 只需改镜像并保持 endpoint/凭据 env 一致。
- 原文件只在对象存储，不存 DB BLOB。数据库存 metadata、版本、sha256、object key、状态。

## 不可变版本与 key 规则

- 素材路径：`primary/assets/{asset_id}/v{version_no}/{sha256[:12]}-{safe_filename}`
- 备份路径：`backup/assets/{asset_id}/v{version_no}/{sha256[:12]}-{safe_filename}`
- 每次新版本生成新的 `asset_versions` 行和新的 key；旧版本文件/记录永不覆盖。文稿内容存 `document_versions.content`（不可变快照），并有 sha256。
- 文件名经 `safe_name` 清理路径分隔符/控制字符；下载只通过带鉴权的 API 流式返回，不公开 bucket。
- 上传失败/事务回滚：对象写入后若 DB 事务异常会 best-effort 删除刚写对象；`scripts/cleanup_orphans.py` 可扫描未引用的 `primary/` 对象。**默认 dry-run**，仅 `--apply` 才删除；先核对列表。

## 备份模型

- 上传/新版本成功创建 `backup_jobs`（`status=PENDING`，记录 asset/version、对象 key）；worker 领取（MySQL `FOR UPDATE SKIP LOCKED`）→ 读主对象 → 复制到第二 bucket → 校验字节数与 sha256 → `SUCCESS` 并更新当前版本素材的 `backup_status=SUCCESS`；否则按 `BACKUP_BACKOFF_BASE_SECONDS * 2^(attempts-1)` 退避重试，超过 `BACKUP_MAX_ATTEMPTS` 终态 `FAILED`，`asset.backup_status=FAILED`。
- 失败记录审计 `asset_backup_failed` 并发布 `asset.backup_failed`；成功同理。`BACKUP_TARGET_CONFIGURED=false` 时必须明确“未配置备份目标”，不能假成功（UI/API 暴露状态）。
- 对账：`scripts/backup_reconcile.py` 扫描当前素材版本，核对主/备存在性与 sha，缺失则重新入队；输出 CSV（`reports/backup_reconciliation.csv`）。`app.worker.reconcile_backups` 也会定期做同样的事并写 CSV（worker `--reconcile-only`）。
- 卡死恢复：`recover_stale_running` 把 RUNNING 超时（默认 900s）任务重置为 PENDING/重试（`--once`/`run_loop` 前会调用）。
- `scripts/backup_drill.py`：真实调用对账 + worker loop + 复核对象；本次证据 `reports/backup_drill.json`：`checked=1,requeued=0,ok=1,verified=1,processed_jobs=0`（对象已在之前的处理中成功，故无需重做）。

## 可选归档（百度网盘）边界

- 需求中的百度网盘只是 **P3 可选冷归档/备份目标**，不是主存储；当前**未实现适配器、未配置凭证、未联调**，不能声称已完成。
- 应用内 `archive_providers` 没有真实百盘 provider；`FakeArchiveProvider` 也只是计划/未纳入 P0+P1 验收的 P3 内容。若后续接入，需要 token 从环境变量/密钥管理读取，不入库、不入 git、日志脱敏。当前不提供“上传到百度网盘”的假按钮或假成功。
- 正确表述：当前自动备份目标是**第二 S3 bucket**（本机同一 RustFS 实例的 `media-backup`；生产可另配置 `MINIO_BACKUP_ENDPOINT` 真正独立端点）。

## MySQL 备份/恢复

- `docs/deployment.md` 给出 `mysqldump --single-transaction`、定时 cron、S3 备份下载/校验和恢复步骤。
- 本次未执行完整“删库→恢复”演练，`reports/restore_drill.md` 不存在；只能引用已真实完成的 `reports/backup_drill.json`（对象备份演练），不要混淆。
- 生产建议：至少每日 DB 逻辑备份到独立盘/对象存储，开启 binlog（PITR），定期在隔离环境验证恢复；凭据使用环境变量/密钥管理。
