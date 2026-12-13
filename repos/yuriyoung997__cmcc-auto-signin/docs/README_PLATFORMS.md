# 多平台支持与部署总览

> 本文是 README 的平台章节片段，由主控合并进 README；日常以本文件为准更新。
> 结论只写已经做过的验证：**Windows 已在本机验证，其余平台均未真机验证**。
> CI 通过（单元测试、构建期 `lipo`/`codesign` 检查）不等于有人在真机上运行过。

## 1. 平台矩阵

| 平台 | 运行形态 | 打包 / 分发 | 状态 |
| --- | --- | --- | --- |
| Windows x64 | 桌面窗口（pywebview）+ 本机 Web 控制台 + 计划任务 | `签到领福利.exe` / 便携 zip | **已验证** |
| macOS arm64 | `.app` 桌面窗口 + 控制台 + launchd | `.app` / DMG（ad-hoc 签名） | 未真机验证 |
| macOS x86_64 | 同上 | 同上 | 未真机验证 |
| Linux x64 | 无头 Web 控制台（`headless.py`）+ systemd 用户定时器 | PyInstaller onedir `.tar.gz` | 未真机验证 |
| Linux arm64 | 同上 | 同上 | 未真机验证 |
| Docker（linux/amd64、linux/arm64） | 容器内无头控制台 + 内置调度循环 | 多架构镜像 / `docker-compose.yml` | 未真机验证 |
| Web 控制台（浏览器） | 访问 `dashboard.py` 提供的 HTTP 界面 | 随各平台产物 | 本机回环（Windows）已验证；远程 token 模式仅单测 |
| Android | 后续阶段，尚未开始 | — | 计划中 |
| iOS | 不支持，也没有计划 | — | — |

平台实现集中在 `cmcc_platform/` 适配层，业务脚本不直接出现 OS 专属调用；契约见
[CONTRIBUTING_PLATFORM.md](CONTRIBUTING_PLATFORM.md)。

## 2. 各平台验证状态

### Windows x64（已验证）

- 日常开发与运行环境；桌面窗口、控制台、注册/注销计划任务均按现有流程使用。
- 计划任务仍走 PowerShell `ScheduledTasks` + `pythonw` + `run_hidden.py`，行为与改造前一致。
- 数据目录保持「程序所在目录」不变，旧版 `gui_data/`、`configs/` 原地兼容。
- 单测与回归在 Windows 上通过（见 `python -m pytest -q`）。

### macOS（未真机验证）

- 代码、`.app`/DMG 打包脚本与 launchd 适配已完成，但开发者没有 Mac，没有双击运行过。
- 构建只在 GitHub Actions 的 `macos-15`（arm64）与 `macos-15-intel`（x86_64）runner 上做，
  通过的是 `lipo -archs`、`codesign --verify` 等构建期检查。
- 已知限制与逐项清单见 [platform/macos.md](platform/macos.md)：
  Gatekeeper 会拦截未公证的 app；打包版配置目录、定时任务真实触发、`osascript` 弹窗等
  均待实机确认。

### Linux（未真机验证）

- `headless.py` 无头入口、PyInstaller onedir 打包、systemd/desktop 示例已完成，
  只在 Windows 上跑过纯 Python 单测与静态检查。
- systemd 侧的真实注册、`loginctl enable-linger`、时区与休眠补跑均未验证；
  细节和遗留项见 [platform/linux.md](platform/linux.md)。

### Docker / NAS（未真机验证）

- 镜像与 compose 只做了配置与代码层检查；没有在真实 NAS、arm64 设备上构建和启动过。
- 未验证项（arm64 buildx、群晖/威联通界面、`/data` 在 btrfs/ZFS/SMB 上的并发写、
  反向代理注入 Bearer 后的完整交互等）列在 [platform/docker.md](platform/docker.md) 第 7 节。

## 3. 安装与运行

### Windows

```bat
python dashboard.py
```

或用发布包里的 `签到领福利.exe`。计划任务在控制台「设置」中注册；也可以直接运行
`run_morning.bat` / `run_daily_reward.bat` / `run_mail_watch.bat` / `run_app_keepalive.bat`。

### macOS（未真机验证）

```bash
./packaging/macos/build_macos.sh arm64     # Apple Silicon
./packaging/macos/build_macos.sh x86_64    # Intel
open "dist/macos/签到领福利.app"
```

未公证的 app 首次打开会被 Gatekeeper 拦截，需要在「系统设置 → 隐私与安全性」里允许，
或右键「打开」。源码运行：

```bash
pip install -r requirements.txt
python dashboard.py
```

### Linux（未真机验证）

```bash
python headless.py --port 8765
# 或安装打包产物
tar xzf cmcc-console-linux-x64.tar.gz
~/.local/opt/cmcc-console/cmcc-console --port 8765
```

浏览器访问 `http://127.0.0.1:8765`。常驻用 `packaging/linux/cmcc-console.service`
（用户级 systemd），步骤见 [platform/linux.md](platform/linux.md) 与
[../packaging/linux/README.md](../packaging/linux/README.md)。

### Docker / NAS（未真机验证）

```bash
mkdir -p secrets
python -c "import secrets;print(secrets.token_urlsafe(32))" > secrets/cmcc_dash_token.txt
docker compose up -d --build
docker compose ps          # dashboard 应为 healthy
```

`docker-compose.yml` 启动两个服务：`dashboard`（无头控制台，端口只发布到宿主机
`127.0.0.1`）与 `scheduler`（容器内定时循环），共享 `/data` 卷。多架构手动构建：

```bash
docker buildx build --platform linux/amd64,linux/arm64 -t cmcc-auto-signin:local .
```

完整说明见 [platform/docker.md](platform/docker.md)。

> 计划任务里的「会话续期」使用 `15m` 触发（每 15 分钟）。Windows 已验证；
> **macOS launchd / Linux systemd / Docker 内置循环的 `15m` 触发未真机验证**。

## 4. 远程控制台安全

默认行为不变：**只监听 `127.0.0.1`，不需要 token**。

绑定非回环地址时（`--host` / `CMCC_DASH_HOST`），以下规则强制生效：

1. **必须提供 token**：`CMCC_DASH_TOKEN` 或 `CMCC_DASH_TOKEN_FILE`，否则
   `webauth.bind_policy` 抛错，进程拒绝启动。不提供命令行 token 参数，避免进入
   `ps` 与 shell 历史。
2. **每个请求都要带** `Authorization: Bearer <token>`，包括静态页面和
   `GET /api/state` 之类的只读接口。
3. **Host / Origin 必须命中显式白名单**：`--trusted-authority` 或
   `CMCC_DASH_TRUSTED_AUTHORITIES`（逗号分隔，含端口）。白名单不会从请求头推导。
4. **反向代理必须自行做访问认证**：仅 HTTPS 不构成访问控制。生产部署应在
   nginx/Caddy/Traefik 上加 Basic Auth、mTLS、VPN 或来源 IP 限制，由代理注入
   Bearer，后端端口不对公网暴露。示例见 [platform/docker.md](platform/docker.md) 第 4 节。
5. token 只从环境变量或文件读取；不写进镜像、URL、日志。文件权限建议 0600；
   **Windows 上 0600 不产生私有 ACL**，需要使用 `icacls` 等工具收紧。
6. 最稳妥的远程方式仍是 SSH 端口转发，不需要对外监听：

   ```bash
   ssh -L 8765:127.0.0.1:8765 用户@服务器
   ```

控制台启动参数与环境变量：

| 参数 | 环境变量 | 默认 | 说明 |
| --- | --- | --- | --- |
| `--host` | `CMCC_DASH_HOST` | `127.0.0.1` | 非回环必须配 token |
| `--port` | `CMCC_DASH_PORT` | `8765` | `headless.py` 不做端口顺延 |
| `--trusted-authority` | `CMCC_DASH_TRUSTED_AUTHORITIES` | 绑定地址与回环 | 可重复，Host/Origin 白名单 |
| — | `CMCC_DASH_TOKEN` / `CMCC_DASH_TOKEN_FILE` | 空 | 远程模式的 Bearer token |
| — | `CMCC_DASHBOARD_DATA` | 数据目录下 `gui_data` | 控制台状态与日志 |

## 5. 数据目录与 `CMCC_DATA_DIR`

| 场景 | 默认数据目录 |
| --- | --- |
| Windows（源码/exe） | 程序所在目录（保持旧布局，`gui_data/`、`configs/` 原地沿用） |
| macOS 打包版 | `~/Library/Application Support/中国移动自动签到` |
| macOS 源码运行 | 程序目录（检测到旧数据时）或上述 Application Support |
| Linux | `${XDG_DATA_HOME:-~/.local/share}/中国移动自动签到` |
| Docker | `/data`（镜像内已设 `CMCC_DATA_DIR=/data`） |

`CMCC_DATA_DIR` 优先级最高，等价于 `headless.py --data-dir`，会同时把控制台的
`gui_data/` 指到该目录下。旧版本在程序目录留下的 `gui_data/`、`configs/` 等目录
仍会被识别并沿用，**不自动迁移**。安装目录（`/opt`、`/usr/local`）可以保持只读。

## 6. 开发中功能（`CMCC_ENABLE_WIP`）

`features.py` 维护「未跑通」功能清单。它们默认跳过，并在日志里说明原因；只有显式
设置 `CMCC_ENABLE_WIP` 才会执行：

```bash
CMCC_ENABLE_WIP=luck,cut python run_all.py      # 只开启指定功能
CMCC_ENABLE_WIP='*' python run_all.py           # 全部开启（仅开发者使用）
```

| id | 功能 |
| --- | --- |
| `luck` | 优惠专区抽奖 |
| `coclucky` | 幸运三日签 |
| `cut` | 福建砍价 |
| `fjclock` | 天天打卡 |
| `coc` | 周三充值日 7 日打卡 |
| `qqt` | 全球通 |
| `satisfaction` | 满意度 |

控制台里这些入口统一标「开发中」并锁定，避免误点；判定逻辑与 `run_all.py` 共用
`features.py`，不存在两套名单。

## 7. 已知限制

- **发布流水线（`release.yml`）已扩展至多平台**：产出 Windows x64、macOS arm64/x86_64、
  Linux x64/arm64 与统一 `SHA256SUMS.txt`，并做 Docker 多架构构建检查；默认不自动发布，
  正式发布需经 `release` environment 人工审批（见 [release/RELEASING.md](release/RELEASING.md)）。
  除 Windows 外均为 Beta（未真机验证）。
- **macOS**：打包版配置目录尚未完全移出 app 包，定时任务入口与 Gatekeeper 流程待实机确认。
- **Linux**：用户级 systemd 需要用户会话；不登录常驻要 `loginctl enable-linger`；
  服务器为 UTC 时需设 `Asia/Shanghai`，否则 11:40 会偏移。
- **Docker**：镜像不安装 pywebview，只有无头控制台；远程访问依赖反向代理做访问认证。
- 调度语义与 Windows 不完全一致：launchd/systemd 的下次运行时间、退出码字段可能为空，
  睡眠/关机后的补跑行为由各系统决定（见 [audit/core.md](audit/core.md)）。

## 8. 相关文档

- [platform/macos.md](platform/macos.md) — macOS 打包、launchd 审查与未验证清单
- [platform/linux.md](platform/linux.md) — 无头入口、systemd、打包与未验证清单
- [platform/docker.md](platform/docker.md) — 镜像、compose、NAS 与反向代理
- [audit/core.md](audit/core.md) — 平台耦合审计与验证边界
- [audit/security.md](audit/security.md) — 远程控制台安全要求
- [audit/ci-baseline.md](audit/ci-baseline.md) — CI/发布基线与缺口
- [CONTRIBUTING_PLATFORM.md](CONTRIBUTING_PLATFORM.md) — 适配层契约与新增平台步骤
