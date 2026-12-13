# 平台适配开发指南

面向要给控制台新增一个操作系统支持的开发者。先读
[README_PLATFORMS.md](README_PLATFORMS.md) 的平台矩阵与验证状态。

核心原则：

1. 业务脚本（`cmcc_*.py`、`run_all.py`、`common.py` 等）**不直接出现** OS 专属调用：
   `powershell`、`schtasks`、`msvcrt`、`creationflags`、`pythonw`、`.exe`、`launchctl`、
   `systemctl` 一律走 `cmcc_platform/` 适配层。
2. Windows 行为零回退。适配层改动后必须在 Windows 上跑完整测试并实际用一次计划任务。
3. 不提交真实手机号、token、Cookie、HAR、账号配置或邮箱授权码。
4. 未在真机验证的能力，文档必须写明「未真机验证」；**CI 通过不等于验证**。

## 1. 适配层契约

```
cmcc_platform/
├── __init__.py       # 只有 docstring 与 current() 工厂
├── scheduler.py      # 计划任务：query / register / unregister / unregister_all
├── process.py        # 解释器定位、无窗口子进程、终止进程
├── paths.py          # 代码目录与持久化数据目录
└── docker_runner.py  # 容器内定时循环（不是 OS 调度器）
```

### 1.1 `Scheduler`（`scheduler.py`）

抽象基类，构造签名为 `Scheduler(definitions, base, python)`：

| 参数 | 含义 |
| --- | --- |
| `definitions` | `kind -> (显示名, 批处理文件名, 触发器, 说明文案)`；`kind` 固定为 `morning` / `daily` / `mail` |
| `base` | 程序目录（源码根或 frozen 后的可执行文件目录） |
| `python` | 任务要用的解释器；Unix 侧为空时回退 `shutil.which('python3')` |

必须实现：

- `query()` → `list[dict]`，字段 `name`、`state`、`at`、`next`、`last`、`code`。
  取不到的字段用 `None` 或空串，不要伪造。查询失败应抛异常，由控制台统一展示
  「读取失败」，不要静默返回「未注册」。
- `register(kind, time)` — `time` 必须是 `HH:MM`（`valid_hhmm` 校验），
  未知 `kind` 抛 `ValueError`。
- `unregister(kind)` — 对不存在的任务应幂等，不抛异常。
- `unregister_all()` — 默认逐个调用 `unregister`，批量实现可覆盖。

内置实现：

| 类 | 平台 | 机制 | 关键路径 |
| --- | --- | --- | --- |
| `WindowsScheduler` | Windows | PowerShell `ScheduledTasks`，`pythonw` + `run_hidden.py`，停止用 `taskkill /T /F` | 系统任务库 |
| `LaunchdScheduler` | macOS | `launchd` plist（`cmcc.<kind>`），`launchctl bootstrap/bootout gui/<uid>` | `~/Library/LaunchAgents` |
| `SystemdScheduler` | Linux | 用户级 `systemd` service + timer，`systemctl --user` | `$XDG_CONFIG_HOME/systemd/user`（默认 `~/.config/systemd/user`） |
| `docker_runner` | Docker | 进程内循环，按 `DEFAULT_PLAN` 计算下一次执行 | 无系统任务 |

工厂：`cmcc_platform.current(definitions, base, python)` 按 `sys.platform`
选择实现，未知平台抛 `NotImplementedError`。

安全约束（改调度器时必须保持）：

- `kind` 只接受固定白名单，禁止把外部字符串拼进任务名或路径；
- 所有写进命令/unit/plist 的路径与参数都要转义（PowerShell `'` → `''`；
  systemd `_unit_quote` 处理 `\ " % $`；launchd 用 `plistlib` 而不是拼 XML）；
- 不拼 shell 字符串，`subprocess` 传列表；
- 日志写到 `data_dir()/logs`，不要写进程序目录或 app 包；
- 定时任务参数由 `task_arguments()` 统一生成，新增平台不要复制第三份。

### 1.2 `process.py`

- `NO_WINDOW`：Windows 下等于 `CREATE_NO_WINDOW`，其他平台为 `0`；
  `WINDOWS_NO_WINDOW` 仅供需要显式传 `creationflags` 的 Windows 路径使用。
- `pythonw()`：非 frozen 时取同目录 `pythonw.exe`；frozen 时避免返回自身，
  在 `PATH` 里找解释器。**打包版任务应优先用 `--run-script` 走自带运行时**
  （`task_arguments()` 已处理），不要依赖用户另装 Python。
- `popen_task(cmd, *, windows=None, **kwargs)` 在 Windows 使用 `CREATE_NO_WINDOW`，在 Unix 创建独立会话。
- `terminate(proc, timeout=5, windows=None, *, process_group=False)` 在 Windows 使用 `taskkill /T /F`。Unix 默认处理直接子进程。控制台对 `popen_task()` 启动的任务传入 `process_group=True`，先向进程组发送 `SIGTERM`，宽限期后向残留进程发送 `SIGKILL`。Unix 分支已用 mock 验证，Linux 和 macOS 未真机验证。
- 控制台手动任务每步默认限时 21600 秒（6 小时，仅兜进程卡死）。启动控制台前设置 `CMCC_TASK_STEP_TIMEOUT_SECONDS` 可覆盖此值，设为 0 不限时。终止在状态锁之外执行，Unix 进程组终止、Windows taskkill 失败后的兜底 kill 均「未真机验证」。等待开抢的单号秒杀和批量秒杀保留脚本原有等待时间。超时会写入运行日志并停止任务序列。

### 1.3 `paths.py`

- `code_dir()`：frozen 时是可执行文件目录，否则是仓库根目录。
- `data_dir()`：`CMCC_DATA_DIR` 优先；否则 Windows 保持程序目录；macOS 打包版用
  `~/Library/Application Support/中国移动自动签到`；其他 Unix 用
  `${XDG_DATA_HOME:-~/.local/share}/中国移动自动签到`。
- 旧布局兼容：非 Windows 上如果程序目录已有 `gui_data/`、`configs*/`，继续沿用，
  **不自动迁移**。新增平台要明确这条规则，避免升级后数据“消失”。
- 控制台状态单独由 `CMCC_DASHBOARD_DATA` 指定，默认 `data_dir()/gui_data`；
  `headless.py` 与 `app_desktop.py` 在 import `dashboard` 之前设置它。

### 1.4 远程控制台鉴权（`webauth.py` + `dashboard.py`）

- 默认只监听 `127.0.0.1`，无 token。
- 非回环绑定：`bind_policy()` 要求 token，否则拒绝启动。
- 每请求 `Handler._authorized` 校验 Bearer；`valid_host_origin()` 校验
  Host/Origin 是否在显式白名单内，白名单不从请求头推导。
- token 只从 `CMCC_DASH_TOKEN` / `CMCC_DASH_TOKEN_FILE` 读取，禁止 URL、日志、
  命令行参数。
- 反向代理必须自行加访问认证；HTTPS 只解决传输加密。
- 文件权限 0600 在 Windows 不产生私有 ACL，需要用 `icacls` 收紧。

## 2. 新增平台步骤

1. **盘点差异**：调度机制、数据目录、解释器/进程终止、GUI 依赖（pywebview）、
   打包格式、开机/登录常驻方式。写进 `docs/platform/<os>.md`。
2. **实现调度器**：在 `scheduler.py` 新增 `Scheduler` 子类，覆盖四个方法；
   复用 `_check`/`valid_hhmm`/`task_arguments`/`sched_start`，不要另造参数表。
   查询结果字段与现有实现保持一致，取不到的填 `None`。
3. **接工厂**：在 `cmcc_platform/__init__.py` 的 `current()` 里按 `sys.platform`
   增加分支；保持未知平台抛 `NotImplementedError`。
4. **数据目录**：在 `paths.py` 的 `data_dir()` 增加分支；确认
   `CMCC_DATA_DIR` 覆盖优先、旧布局仍可用、打包版不写只读安装目录。
5. **进程与入口**：需要新入口（如 `headless.py`）时复用 `dashboard` 的
   `build_server_config` / `Handler`，不要复制第二套绑定与鉴权逻辑。
6. **打包**：在 `packaging/<os>/` 提供独立脚本与 `README.md`；产物命名统一为
   `cmcc-auto-signin-<tag>-<platform>-<arch>`；脚本要拒绝跨架构构建并做 `--help` 冒烟。
7. **文档**：新增 `docs/platform/<os>.md`，在 `README_PLATFORMS.md` 矩阵加一行，
   状态写「未真机验证」，并列出手工验证清单。已有的 `docs/platform/*.md`
   只补充链接，不改写事实。
8. **测试**：新增/扩展 `tests/test_platform_*.py`（见下一节），在 CI 上跑通，
   并在目标系统上按清单实机验证。

## 3. 测试要求

### 3.1 必须运行的命令

```bash
python -m pytest -q
ruff check .
npm run lint:js && npm run test:js
```

基准：Windows 上 `python -m pytest -q` 除 `tests/test_coc.py` 两个固定日期用例外应为全绿；
那两个失败是日期相关，与平台改动无关。CI 矩阵为 Windows / Linux x64 / Linux arm64 /
macOS arm64 / macOS x86_64 × Python 3.9、3.12。

### 3.2 新增平台至少覆盖

- `valid_hhmm` 与未知 `kind` 的拒绝；
- 任务名只来自白名单，构造不出路径穿越；
- 生成的命令/unit/plist 中，含空格、引号、`%`、`$` 的路径被正确转义；
- `query()` 的字段映射：未注册、已注册、查询失败三种情况；
- `unregister()` 对不存在任务幂等；
- frozen 与非 frozen 的解释器选择；
- `data_dir()`：`CMCC_DATA_DIR` 优先级、旧布局沿用、新平台默认路径；
- 非回环绑定缺 token 必须拒绝启动；白名单解析与 Host/Origin 校验；
- 无头入口：绑定端口、首页 200、`serve()` 停止后线程退出。

### 3.3 测试边界

- 全部使用临时目录与假响应，**不读取 `configs/`、不发真实请求、不注册真实系统任务**；
- `subprocess` 用 mock/替身，断言调用参数，不在 CI 上执行 `launchctl` / `systemctl`；
- `tests/_guard.py` 的审计钩子必须保留，不得为了让测试通过而放宽；
- 不删除、不削弱现有测试与安全校验。

### 3.4 实机验证清单（每个新平台都要写）

- [ ] 源码运行与打包产物都能启动控制台，页面正常渲染
- [ ] 注册 / 查询 / 注销定时任务，重启后仍存在
- [ ] 定时任务真实触发，日志落到数据目录，退出码可见
- [ ] 升级/替换程序后数据与任务不丢
- [ ] 非回环 + token + 白名单的真实请求被正确接受/拒绝
- [ ] 睡眠、关机、跨时区后的补跑行为符合文档描述

清单未全部勾选前，平台状态只能写「未真机验证」。

## 4. 提交与审查

- 独立 worktree + 分支，只改任务书列出的文件；**不提交 `main`**。
- 公共接口变更同步更新本文件与相关测试。
- 涉及认证/安全边界的改动需要额外审查。
- 汇报格式：变更摘要、测试结果、已知问题（含未验证项）、commit id。
