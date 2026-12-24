# 部署、备份与恢复

## 形态

本机/单机 Docker Compose 部署：`db`(MySQL 8)、`redis`(Redis 7)、`minio`(实际 RustFS S3 兼容)、`minio-init`、`api`(Gunicorn 2×4 gthread)、`worker`、`web`(Caddy)。`web` 的宿主监听地址由 `WEB_BIND_ADDRESS` 控制：默认 `127.0.0.1`（仅本机），设为 `0.0.0.0` 后同一局域网的其他设备可访问。直连 `api:8000` 仍仅 Compose 网络内可达。公网入口需要额外 Cloudflare Tunnel（模板见 `deploy/cloudflared/config.yml.example`）。

## 本地一键启动

```bash
cp .env.example .env                    # 演示配置；.env 已在 .gitignore
docker compose up -d --build            # api 启动时先执行 flask --app wsgi db upgrade
docker compose run --rm api python scripts/seed_demo.py
# 打开 http://127.0.0.1:8080
```

验证：

```bash
curl -i http://127.0.0.1:8080/healthz
curl -i http://127.0.0.1:8080/readyz
curl -s http://127.0.0.1:8080/metrics | head
docker compose ps
```

`make up`/`make down`/`make seed`/`make test` 是同义封装；`make test` 走 `.venv/bin/python -m pytest`（本机虚拟环境，不是容器内 pytest）。空卷首次初始化时 `deploy/mysql/init/01-test-db.sql` 会创建 `media_review_test` 并授权给 `media` 用户；测试仍使用独立 Redis DB 15 与 `*_test` bucket（fixture 自动建桶）。`docker compose run --rm api python -m pytest` 需另备容器内测试 env。

### 同一局域网内的其他设备

默认仅本机可访问。若手机/另一台电脑与这台 Mac 在同一校园网或 Wi‑Fi，且网络允许设备互访：

1. 在 `.env` 中设置 `WEB_BIND_ADDRESS=0.0.0.0`，并将 `PUBLIC_BASE_URL` 改为实际局域网地址（例如 `http://192.0.2.10:8080`）。
2. 重建 Caddy 的端口绑定：`docker compose up -d web`。用 `docker compose port web 8080` 检查应显示 `0.0.0.0:8080`。
3. 查看本机局域网 IP：`.venv/bin/python scripts/lan_url.py`（或 `make lan-url`），也可用 `ipconfig getifaddr en1`/`en0`。
4. 另一台设备浏览器打开 `http://<本机局域网 IP>:8080`，用演示账号登录。

如果打不开：确认两台设备在同一网段、校园网没有开启 AP/客户端隔离、macOS 防火墙未拦截传入的 8080（必要时在 系统设置 → 网络 → 防火墙 中放行）。只开放 8080；3306/6379/9000/8000 仍在本机回环地址。局域网 HTTP 不会加密密码，只应在可信网络短期演示；要跨公网使用请走 Cloudflare Tunnel + HTTPS。`deploy/.env.production.example` 中 `WEB_BIND_ADDRESS=127.0.0.1`，不会因为本机演示配置而自动暴露到公网。

## VPS / 校内服务器 / Mac mini

1. 安装 Docker + Compose；如用 Mac mini，装 OrbStack/Docker Desktop 并设开机启动。
2. `git clone` 仓库，`cp deploy/.env.production.example deploy/.env.production`，逐项替换 `CHANGE_ME`；**不要提交**本文件。
3. 生成密钥：`python -c "import secrets; print(secrets.token_hex(48))"` 填 `SECRET_KEY`；设置强 DB/对象存储密码/token；`PUBLIC_BASE_URL` 填真实 https 域名。
4. 启动生产 overlay：
   ```bash
   docker compose --env-file deploy/.env.production \
     -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build
   ```
   overlay 将 db/redis/minio 的 host 端口重置为空；仅 Caddy 绑定本机 8080。
5. 端口/防火墙：外部只开 80/443（若直连域名）或 Tunnel 出站；不要暴露 3306/6379/9000/8000/8080 到公网。直连域名时可在 Caddy 外再套 HTTPS 或改为 Caddy 自动 HTTPS 站点（本仓库当前 Caddy 配置是 8080 HTTP 反向代理，HTTPS/Tunnel 在 Cloudflare 终止；若直接对公网提供 HTTPS，请按域名改 Caddy 站点并开启自动 HTTPS）。
6. 健康检查 `curl https://<domain>/readyz`；设置 `METRICS_TOKEN` 且不暴露 `/metrics` 给公网。

### Cloudflare Tunnel 示例（需用户提供域名/凭证，未实际开通）

```bash
cloudflared tunnel login
cloudflared tunnel create media-review
cloudflared tunnel route dns media-review media.example.com
# 将 tunnel id 与 credentials 文件路径填入 deploy/cloudflared/config.yml（以 config.yml.example 为模板）
cloudflared tunnel run --config <config> media-review
```

在 Cloudflare Zero Trust → Access → Applications 为域名添加 Access 策略（限制到学校邮箱/指定用户组），并确认 Tunnel ingress 指向 `http://127.0.0.1:8080`。Tunnel 凭证 JSON 不入库不入 git。`TRUSTED_PROXY_COUNT=2` 与 `ProxyFix` 用于 Cloudflare → Caddy → Gunicorn 的信任链；若直连则设 1。`PUBLIC_BASE_URL` 需设为最终 https 地址。

- Cloudflare 免费/代理请求体默认上限与超时可能限制 100MB 上传；应用默认 `MAX_UPLOAD_MB=100`，Caddy `max_size 110MB`。大视频需分片或对象存储直传方案（当前未实现）。
- 正式对外前需自行确认 ICP 备案/学校审批/数据合规；Tunnel 不等于已完成合规。
- 公网访问验收未做（无域名/Access/凭证）；当前只验证本地 8080/8000。

## 生产环境变量要点

- `APP_ENV=production`：应用拒绝默认占位 SECRET_KEY、拒绝启用故障注入。
- `SESSION_COOKIE_SECURE=true`（HTTPS 后必须），HttpOnly、SameSite=Lax。
- `DATABASE_URL`/`MINIO_ENDPOINT` 应用容器内默认走 service 名：`db`/`minio`（见 docker-compose.yml `app-environment`）；host 端执行脚本用 `127.0.0.1`（见 .env 注释）。
- `BACKUP_TARGET_CONFIGURED=true` 且 `MINIO_BUCKET_BACKUP` 存在；若部署未准备备份目标，应显式置 false，API/UI 展示未配置，不得假成功。
- `METRICS_TOKEN` 设非空；`BACKUP_*`、`SSE_HEARTBEAT_SECONDS`、`LOG_LEVEL` 按需。
- Docker 镜像使用 `requirements-dev.txt`（含 pytest，便于验证）；不需要在镜像里放 `.env`。

## 日志与运维

- `docker compose logs -f --tail=200 api worker web`；日志为应用 JSON 行（gunicorn error 日志为自身格式）。
- 指标 `GET http://127.0.0.1:8080/metrics`（带 `X-Metrics-Token`）；告警规则 `deploy/observability/prometheus_rules.yml`。
- 备份 worker 常驻于 `worker` 服务；如故障可 `docker compose restart worker`。worker 启动/每轮会重置过期的 RUNNING 任务（`recover_stale_running`，900s）。
- 备份对账：`docker compose exec api python scripts/backup_reconcile.py`（缺备份重新入队；也可 `--csv reports/backup_reconciliation.csv`）；孤儿清理先 dry-run：`scripts/cleanup_orphans.py`，确认后 `--apply`。

## 备份与恢复（MySQL + 对象）

数据库逻辑备份示例（放进 cron，每天一次；目录需持久化/异地保存）：

```bash
mkdir -p backups
docker compose exec -T db mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" \
  --single-transaction --routines --triggers --all-databases | gzip > backups/mysql-$(date +%F).sql.gz
# 或使用容器内变量：docker compose exec -T db sh -c 'mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --single-transaction --all-databases' | gzip ...
gzip -t backups/mysql-$(date +%F).sql.gz
```

对象层已有主→第二 bucket 的自动备份（见 storage.md）；也可对 bucket 做周期副本。备份文件须限制权限并复制到独立介质。

恢复步骤（**本次未做完整删除→恢复演练**，执行前先在隔离环境验证）：

1. 停写或进入维护：`docker compose stop api worker`。
2. 恢复 DB：`gunzip < backups/mysql-YYYY-MM-DD.sql.gz | docker compose exec -T db mysql -uroot -p"$MYSQL_ROOT_PASSWORD"`。
3. 确认 bucket `media-primary`/`media-backup` 对象完整（`scripts/backup_reconcile.py`、`scripts/backup_drill.py`）；若仅恢复 DB，可用 bucket 中对象核 sha。
4. 启动服务，`curl /readyz`；登录验证活动/素材/文稿读取；对账。
5. 记录所用备份文件、耗时、校验结果、恢复后样本查询到 `reports/restore_drill.md`（当前为 **未做/待完成**）。

## 回滚

- 代码：`git checkout <上一版本>`（本地仓库无远端时可保存源码压缩包）；`docker compose up -d --build`；不删除数据卷。
- 数据库 schema 回滚优先用备份恢复（Alembic downgrade 可能丢数据，需评估）；升级前先 mysqldump。
- 应用 env 改变后 `docker compose up -d` 重建 api/worker；不要 `docker compose down -v`（会删卷）。

## 限制与未验证

- 当前是本机实测；未做真实 VPS/公网/Cloudflare 流量/长时间稳定性/高可用。单机无高可用，Mac mini 是单点。
- 没有集中式日志/Prometheus 服务，只有指标端点与规则文件；没有 Alertmanager 通知。
- MySQL 每日备份脚本未真正挂到 cron；未做 DB 恢复演练（见上）。
- 100MB 上传限制下，超大视频并非本方案目标；如需请用对象存储分片直传。
