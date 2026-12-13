# Docker / NAS 部署

目标：在没有桌面环境的 Linux 主机或 NAS 上运行 Web 控制台与定时任务。
镜像**不安装** pywebview 或任何 GUI 依赖，只跑 `dashboard.py` 的无头 HTTP 服务
和 `cmcc_platform/docker_runner.py` 的进程内定时循环。

## 1. 认证模型（先读这一节）

- 默认仍只监听 `127.0.0.1`，行为与桌面版完全一致。
- 当 `--host` / `CMCC_DASH_HOST` 不是回环地址时：
  - 必须提供 token（`CMCC_DASH_TOKEN` 或 `CMCC_DASH_TOKEN_FILE`），
    否则 `webauth.bind_policy` 抛错，进程**拒绝启动**；
  - 每个请求（包括 `GET /api/state`、静态页面）都必须带
    `Authorization: Bearer <token>`；
  - `Host` 与 `Origin` 必须命中显式白名单
    （`--trusted-authority` 或 `CMCC_DASH_TRUSTED_AUTHORITIES`，逗号分隔）。
    白名单绝不会从请求头推导。
- 白名单默认包含绑定地址和回环地址（含端口）。局域网通过 NAS 域名/IP 访问时，
  需要手动追加，例如 `CMCC_DASH_TRUSTED_AUTHORITIES=nas.example:8765,192.168.1.10:8765`。
- token 只从环境变量或文件读取，不写入镜像、不放进 URL、不打印到日志。

本机桌面用法不变：

```bash
python dashboard.py                 # 仍然只监听 127.0.0.1:8765
```

远程/容器示例：

```bash
export CMCC_DASH_TOKEN="$(python -c 'import secrets;print(secrets.token_urlsafe(32))')"
python dashboard.py --host 0.0.0.0 --port 8765 \
  --trusted-authority nas.example:8765 --trusted-authority 127.0.0.1:8765
```

## 2. 构建与运行

多架构镜像（x86_64 与 arm64 共用同一份 Dockerfile，`buildx` 负责平台选择）：

```bash
docker buildx build --platform linux/amd64,linux/arm64 \
  -t cmcc-auto-signin:local --load .
```

Compose（推荐）：

```bash
mkdir -p secrets
python -c "import secrets;print(secrets.token_urlsafe(32))" > secrets/cmcc_dash_token.txt
docker compose up -d --build
```

Compose 启动两个服务：

| 服务 | 作用 | 说明 |
| --- | --- | --- |
| `dashboard` | 无头 Web 控制台 | 自带 HEALTHCHECK，端口只发布到宿主机 `127.0.0.1` |
| `scheduler` | 容器内定时循环 | 与 dashboard 共享 `/data` 卷，关闭自身健康检查 |

`/data` 是持久化目录（`CMCC_DATA_DIR=/data`），保存账号配置、统计、日志和
导入的 HAR。容器重建不会丢数据：

```bash
docker compose down          # 保留卷
docker compose down -v       # 连同数据一起删除（谨慎）
```

## 3. NAS 部署要点

1. 把仓库放到 NAS 的共享目录，确保 Docker 对该目录有读写权限。
2. 首次启动前确认 `secrets/cmcc_dash_token.txt` 存在；该目录已在
   `.gitignore` 与 `.dockerignore` 中排除，不会进仓库或镜像。
3. 卷建议放在 NAS 的 SSD/缓存盘上，`gui_data` 与日志会持续写入。
4. 时区通过 `TZ=Asia/Shanghai` 注入；定时任务按容器本地时间计算。
5. 群晖/威联通自带的 Docker 管理界面可直接导入 `docker-compose.yml`，
   但需要先手工创建 secret 文件，或改用环境变量注入：

   ```yaml
   environment:
     CMCC_DASH_TOKEN: "${CMCC_DASH_TOKEN:?set a token}"
   ```

   （环境变量方式下不要同时设置 `CMCC_DASH_TOKEN_FILE`。）
6. 端口只发布到宿主回环，NAS 管理界面所在机器通过 SSH 隧道访问最稳妥：

   ```bash
   ssh -L 8765:127.0.0.1:8765 user@nas
   # 浏览器访问 http://127.0.0.1:8765，由反向代理或浏览器扩展注入 Bearer
   ```

## 4. TLS 反向代理建议

远程模式要求 Bearer token，浏览器直接打开页面无法自动带 header。生产环境应由
反向代理完成 TLS 终止并注入认证头，后端端口不对公网暴露。

nginx 示例（仅示意，按实际域名/证书调整）：

```nginx
server {
    listen 443 ssl;
    server_name signin.example.com;
    ssl_certificate     /etc/letsencrypt/live/signin.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/signin.example.com/privkey.pem;

    location / {
        # 必须先在代理侧做访问认证（Basic Auth / mTLS / VPN / IP 白名单），
        # 否则下面注入的 Bearer 会让任何能访问代理的人直接获得控制权。
        auth_basic "cmcc";
        auth_basic_user_file /etc/nginx/cmcc.htpasswd;
        # 代理自己持有 token，浏览器永远看不到它
        proxy_set_header Authorization "Bearer ${CMCC_DASH_TOKEN}";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_pass http://127.0.0.1:8765;
    }
}
```

注意：

- 后端白名单要包含代理透传的原始 Host。nginx 的 `Host $host` 在默认 443
  端口下**不带端口**，所以应配置 `CMCC_DASH_TRUSTED_AUTHORITIES=signin.example.com`；
  若代理显式带上端口，则按实际值写成 `signin.example.com:端口`。
- 不要让公网直接访问 `8765`；Compose 已把端口限制在 `127.0.0.1`。
- **前置条件**：公开部署必须在代理侧配置访问认证（Basic Auth / mTLS / VPN / 来源 IP 限制）；仅 HTTPS 不能解决访问控制，示例中的 Bearer 由代理注入，不能替代它。
- 必须使用 HTTPS：Bearer token 走明文 HTTP 等于泄露凭证。

## 5. 定时任务

`scheduler` 服务运行 `python -m cmcc_platform.docker_runner`，任务种类与触发器
来自 `dashboard.SCHED_DEF`（`morning` daily、`daily` hourly、`mail` 10m、
`keepalive` 15m），默认时刻与 `dashboard.SCHED_PLAN` 一致：

| 任务 | 默认时刻 | 触发器 |
| --- | --- | --- |
| `morning` | 11:40 | 每天一次 |
| `daily` | 06:00 | 每小时 |
| `mail` | 00:00 | 每 10 分钟 |
| `keepalive` | 00:00 | 每 15 分钟（未真机验证） |

覆盖时刻：

```bash
python -m cmcc_platform.docker_runner --plan morning=11:35 --plan daily=07:00
```

调试：

```bash
python -m cmcc_platform.docker_runner --dry-run   # 只打印下一次执行时间
python -m cmcc_platform.docker_runner --once      # 只跑一轮到期检查
```

`SIGTERM`（`docker stop` / tini 转发）会设置停止标志，当前子任务被终止后退出，
不会留下孤儿进程。

## 6. 健康检查与优雅退出

- 镜像 `HEALTHCHECK` 请求 `http://127.0.0.1:${CMCC_DASH_PORT}/api/state`，
  自动从环境变量或 secret 文件读取 token。
- 入口是 `tini`，负责回收子进程并转发 `SIGTERM`；`dashboard.py` 收到信号后
  从独立线程调用 `shutdown()`，避免阻塞 `serve_forever()`。
- `docker compose ps` 中 `dashboard` 应为 `healthy`。

## 7. 未实机验证项

以下内容只做了代码与配置层面的检查，**没有在真实 NAS / arm64 设备上跑过**：

- [ ] `docker buildx` 在 arm64（群晖、树莓派、Apple Silicon NAS）上的实际构建与启动
- [ ] 群晖 DSM / 威联通 QuTS 的 Docker 界面对 secret、卷和 healthcheck 的兼容性
- [ ] NAS 文件系统（btrfs / ZFS / SMB 挂载）下 `/data` 的并发写与权限
- [ ] 反向代理注入 `Authorization` 后，前端页面与轮询接口的完整交互
- [ ] 容器内 `run_all.py` 各平台任务在 Linux 下的真实网络请求结果
- [ ] 定时循环跨时区、跨 DST 的边界行为
- [ ] 长时间运行（>7 天）的内存与子进程回收

上线前请在目标设备上逐项验证，并把结果补充到本文档。

> 平台矩阵、验证状态与安装指引见 [README_PLATFORMS.md](../README_PLATFORMS.md)。
