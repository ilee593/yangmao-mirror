# Linux 平台说明

> 归属：D02（Linux 分支 `t3/linux-headless-packaging`）
> 基线：已合入 `integration/multiplatform`（`cmcc_platform/` 调度适配、XDG 路径、webauth 原语）
> 范围：无头入口、Linux 打包、`SystemdScheduler` 审查结论。**未修改** `dashboard.py` 与 `scheduler.py`。

## 1. 无头控制台

`headless.py` 复用 `dashboard.Handler`，只负责参数解析、绑定端口、常驻与优雅退出，
不 import pywebview，不打开浏览器，也不需要 `DISPLAY`。

```bash
python headless.py --port 8765
python headless.py --port 8765 --data-dir /srv/cmcc-data
python headless.py --port 8765 --open-browser   # 本机桌面环境顺手开浏览器
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--port` | `CMCC_DASH_PORT` 或 `8765` | `0` 表示随机端口，启动日志会打印实际端口 |
| `--host` | `CMCC_DASH_HOST` 或 `127.0.0.1` | 非回环地址必须提供 token，否则拒绝启动 |
| `--trusted-authority` | 空 | 远程模式的 Host/Origin 白名单，可重复；也可用 `CMCC_DASH_TRUSTED_AUTHORITIES` |
| `--data-dir` | 按 XDG 规则 | 等价于 `CMCC_DATA_DIR`，会同时把控制台状态指到其下 `gui_data/` |
| `--open-browser` | 关 | 仅桌面环境使用 |

端口被占用时直接报错退出（不静默顺延），便于 systemd / 容器端口映射保持确定。

### 数据目录

启动时（在 import `dashboard` 之前）做两件事：

1. `--data-dir` 写入 `CMCC_DATA_DIR`；
2. 未显式设置 `CMCC_DASHBOARD_DATA` 时，设成 `cmcc_platform.paths.data_dir()/gui_data`。

这样安装目录（如 `/opt`、`/usr/local`）可以只读，账号配置、统计、控制台日志都落在
`${XDG_DATA_HOME:-~/.local/share}/中国移动自动签到/`。旧版本在程序目录留下的
`gui_data/`、`configs/` 等目录仍会被 `paths.data_dir()` 识别并沿用，不自动迁移。

### 监听与认证

默认 `127.0.0.1`，无 token，与桌面版一致。D03 已把 `dashboard.py` 的绑定与鉴权做成
可配置项（`build_server_config` / `Handler._authorized`），无头版直接复用，
不再维护第二套判断：

```bash
export CMCC_DASH_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')"
python headless.py --host 0.0.0.0 --port 8765 \
  --trusted-authority nas.example:8765 --trusted-authority 127.0.0.1:8765
```

- 非回环绑定缺 token 时 `webauth.bind_policy` 抛错，进程拒绝启动；
- 每个请求（含静态页面与读接口）都要 `Authorization: Bearer <token>`；
- `Host`/`Origin` 必须命中显式白名单，白名单绝不从请求头推导；
- token 只从 `CMCC_DASH_TOKEN` / `CMCC_DASH_TOKEN_FILE` 读取，不提供命令行参数，
  避免出现在 `ps` 和 shell 历史里。

最稳妥的远程方式仍是 SSH 端口转发，不需要对外监听：

```bash
ssh -L 8765:127.0.0.1:8765 用户@服务器
```

容器/NAS 场景与 `docs/platform/docker.md` 共用同一套认证模型。

### 常驻

用户级 systemd 示例见 `packaging/linux/cmcc-console.service`，要点：

```bash
mkdir -p ~/.config/systemd/user
cp packaging/linux/cmcc-console.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cmcc-console.service
loginctl enable-linger "$USER"     # 希望不登录也常驻时才需要
```

`Restart=on-failure` + `RestartSec=5` 覆盖崩溃重启；`StartLimitIntervalSec=0` 避免
端口被短暂占用时被 systemd 判为启动失败过多而放弃。

### 验证

```bash
python headless.py --port 8765
curl -sI http://127.0.0.1:8765/          # 200 + text/html
python -m pytest -q tests/test_platform_headless.py
```

`tests/test_platform_headless.py` 覆盖：远程绑定无 token 拒绝、白名单解析、
端口环境变量、数据目录覆盖、控制台首页 200、`serve()` 停止后线程退出。

## 2. 打包

构建与安装步骤见 [`packaging/linux/README.md`](../../packaging/linux/README.md)。

- PyInstaller **onedir**（不是 onefile）：避免每次启动解压到 `/tmp`，也便于只读安装；
- 产物 `cmcc-console-linux-{x64,arm64}.tar.gz`；
- 包内带全部顶层 `.py`：`disk_imports` 的磁盘优先加载与 `--run-script` 都依赖它们；
- 构建脚本会拒绝跨架构构建（PyInstaller 不是交叉编译器），并在最后跑 `--help` 冒烟。

## 3. SystemdScheduler 审查

审查对象：`cmcc_platform/scheduler.py` 的 `systemd_units()`（`:172`）与
`SystemdScheduler`（`:246`）。**只出结论，未改代码。**

生成样例（`morning`，11:40）：

```ini
# cmcc.morning.service
[Unit]
Description=CMCC scheduled task
[Service]
Type=oneshot
WorkingDirectory="/opt/cmcc"
ExecStart="/usr/bin/python3" "/opt/cmcc/run_all.py" "--xxl" "--log" "/opt/cmcc/logs/morning.log"

# cmcc.morning.timer
[Unit]
Description=CMCC schedule
[Timer]
OnCalendar=*-*-* 11:40:00
Persistent=true
[Install]
WantedBy=timers.target
```

### 3.1 修复前审查记录

下表及 3.2 是修复前记录：L1–L4 的代码修复和 L6 高频补跑修复已完成，未真机验证；L4 的用户会话与 linger 要求仍然适用。

| 项 | 结论 |
|---|---|
| 单元路径 | 写到 `~/.config/systemd/user/`，`systemctl --user` 能找到；**但没跟随 `XDG_CONFIG_HOME`**（见 L2） |
| 时间格式 | `OnCalendar=*-*-* HH:MM:00` 合法；`_unit_quote` 对 `%`、`$`、`"`、`\` 的转义正确 |
| 日志 | 任务脚本自己写 `logs/*.log`；systemd 侧走 journal。位置在程序目录（见 L3） |
| `Persistent=true` | 对 `daily` 补跑合理；对 `15m`/`10m`/`hourly`/`90m` 也会补跑一次（见 L6） |
| linger | 未在代码中处理；不开 linger 时用户管理器随登出退出，定时任务停摆（见 L4） |
| 安全性 | 只允许 4 个固定任务名、参数逐个加引号、不拼 shell，未发现注入面 |

### 3.2 问题清单

| 编号 | 优先级 | 位置 | 现象 | 建议 |
|---|---|---|---|---|
| L1 | 高 | `scheduler.py:175` | `Type=oneshot` 未设 `TimeoutStartSec`，systemd 默认 90s。`morning` 会在脚本内部等到 11:59:50 再秒杀，整轮远超 90s，**会被 systemd 杀掉** | 加 `TimeoutStartSec=infinity`（或 ≥ 1h） |
| L2 | 高 | `scheduler.py:248` | 硬编码 `~/.config/systemd/user`。若用户设置了 `XDG_CONFIG_HOME`，systemd 不再搜索 `~/.config`，文件写了也加载不到，`enable` 报 unit not found | 用 `Path(os.environ.get("XDG_CONFIG_HOME") or Path.home()/".config")/"systemd"/"user"` |
| L3 | 中 | `scheduler.py:132`、`:259` | `logs/` 建在程序目录，`--log` 也指过去；装到只读的 `/opt` 时 `mkdir` 直接抛错，注册失败；即使能写，日志也会随升级丢失 | 日志放 `paths.data_dir()/logs`，或注册时检测可写并回退 |
| L4 | 高 | `process.py:11`、`dashboard.py:886` | 打包版（frozen）`pythonw()` 只找 `pythonw`/`python`。多数发行版只有 `python3` → 返回空，注册被 `_NO_PYW_ERR` 拦下，提示还写着 `pythonw.exe`（Windows 文案）。另外在 cron / root / 纯 SSH 等没有用户会话与 DBus 的场景，`systemctl --user` 会报 “Failed to connect to bus” | `pythonw()` 增加 `python3`；错误文案按平台区分；文档要求 `loginctl enable-linger`，并说明注册需在用户会话内执行 |
| L5 | 中 | `scheduler.py:276` | `query()` 只返回 `state`，`at`/`next`/`last`/`time` 全为空。界面「下次运行/上次结果」显示 `—`，时间输入框也不会回填（`static/js/ops.js:55` 读 `s.time`） | 用 `systemctl --user list-timers --output=json` 补 `next`/`last`，从 timer 文件解析 `OnCalendar` 补 `at`/`time` |
| L6 | 中 | `scheduler.py:179` | 所有触发器都写 `Persistent=true`。`10m` 的 timer 有 144 条 `OnCalendar`，休眠/关机后恢复只补跑一次，但会在登录瞬间立刻执行一轮 | `daily` 保留；高频任务可去掉或改成 `Persistent=false`，需产品确认 |
| L7 | 中 | 单元内容 | 没有网络就绪依赖。用户级 unit 引用不了系统的 `network-online.target`，登录即触发时网络可能还没起来 | 文档说明 + 任务脚本已有失败重试/通知；或在 `run_all` 开头加连通性等待 |
| L8 | 中 | `scheduler.py:178` | `OnCalendar` 用系统本地时区。服务器是 UTC 时 11:40 会变成北京时间 19:40 | 文档要求 `timedatectl set-timezone Asia/Shanghai`，或在 `OnCalendar` 末尾显式带 `Asia/Shanghai` |
| L9 | 低 | `scheduler.py:181` | 默认 `AccuracySec=1min`，触发可能晚至 1 分钟。秒杀在 `morning` 内部等待，影响可控 | 需要精确时加 `AccuracySec=1s` |
| L10 | 低 | `scheduler.py:175`、`:181` | 四个任务的 `Description` 完全相同，`systemctl --user status` 里分不清是哪个 | 按任务名生成 Description |
| L11 | 低 | `scheduler.py:254` | 先写文件再 `daemon-reload/enable`，中途失败会留下孤儿 unit；`unregister` 在 `disable` 失败时不会删文件 | 失败时回滚文件；`disable` 失败仍继续清理 |
| L12 | 低 | `scheduler.py:266` | `unregister_all` 每个任务都触发一次 `daemon-reload` | 批量注销后统一 reload 一次 |

### 3.3 关于 `Persistent=true`

- `daily`：机器关机/休眠错过 11:40，下次用户管理器启动会补跑一次，符合「当天要签到」的预期。
- `10m`/`hourly`/`90m`：补跑只有一次，不会把错过的 144 次全部执行；但补跑时刻是登录瞬间，
  可能与手动操作/网络初始化撞车。是否保留由任务性质决定，不建议一刀切。
- `Persistent` 只对**已 enable 的 timer** 生效；用户管理器未运行（没开 linger、未登录）时不会补跑。

## 4. 仍需 dashboard / process 侧配合的遗留项

监听配置与每请求鉴权已由 D03 落地（`build_server_config`、`Handler._authorized`、
`make_server(host, port, auth)`），`headless.py` 直接复用，不再维护第二套判断，
本节原先提出的 bind 请求已完成。仍有两项影响无头/打包体验：

1. `_NO_PYW_ERR`（`dashboard.py:886`）文案写死 `pythonw.exe`。Linux 上应提示安装
   `python3` 并确保在 `PATH` 里，而不是让用户去「勾选 Add Python to PATH」。
2. `cmcc_platform/process.py:14` 冻结态只查 `pythonw` / `python`。多数发行版只有
   `python3`，打包版点「注册定时任务」会直接失败；补一个 `python3` 候选即可。

另外 `dashboard.make_server()` 在回环地址上会顺延 10 个端口，而 `headless.py`
刻意固定端口（systemd / 容器端口映射需要确定性）。两者行为差异已在文档写明，
如需统一，可给 `make_server` 增加「不顺延」参数，而不是各自复制绑定逻辑。

## 5. 未真机验证

以下均**未在 Linux 真机执行**，只做了静态检查/Windows 上的纯 Python 单测：

- [ ] Linux 上源码运行 `python headless.py`（Windows 上已验证启动与 HTTP 200；停止流程由单测覆盖）
- [ ] 非回环监听 + Bearer token + Host/Origin 白名单的真实请求（仅做了配置层单测）
- [ ] `packaging/linux/build.sh` 在 x64 Linux 上构建
- [ ] `--arch arm64` 在 aarch64 上构建
- [ ] PyInstaller onedir 产物启动、`--run-script` 执行任务脚本
- [ ] tar.gz 解压到 `~/.local/opt` 与只读 `/opt` 两种布局
- [ ] `cmcc-console.service` + `loginctl enable-linger`
- [ ] `.desktop` 在 GNOME/KDE 下的启动与图标
- [ ] `SystemdScheduler.register/query/unregister` 真实 `systemctl --user` 行为
- [ ] `TimeoutStartSec=90s` 导致长任务被杀的复现
- [ ] 时区/休眠补跑（`Persistent`）行为

## 6. 测试

```bash
python -m pytest -q
```

基线：`2 failed, 827 passed, 1 skipped`（其中新增 `tests/test_platform_headless.py` 17 项）。
两个失败均为 `tests/test_coc.py` 固定日期（2026-12-03）导致，与本次改动无关。


## 调度器与数据目录修复状态

未真机验证。已修复计划任务使用用户数据及日志目录、打包版任务入口、状态查询和开发中功能门控；系统调度行为仍需在对应平台实机验证。

> 平台矩阵、验证状态与安装指引见 [README_PLATFORMS.md](../README_PLATFORMS.md)。
