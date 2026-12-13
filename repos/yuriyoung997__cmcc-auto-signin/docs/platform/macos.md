# macOS 平台适配与打包（D01）

> 状态：**代码与脚本已提交，未在真机验证，本次也未在 CI 上实际跑过 macOS 构建。**
> 开发者没有 Mac，只能靠 GitHub Actions 的 `macos-15`（arm64）与
> `macos-15-intel`（x86_64）runner 构建；下文所有「构建成功」只代表构建期检查
> （`lipo`/`codesign`）通过，不代表有人在 Mac 上双击运行过。凡涉及运行时行为的
> 结论未经验证时均已标注「未真机验证」。

## 1. 打包

| 文件 | 作用 |
|---|---|
| `packaging/macos/签到领福利.spec` | macOS 专用 PyInstaller 配置，产出 `签到领福利.app` |
| `packaging/macos/build_macos.sh` | 装依赖 → 构建 → ad-hoc 签名 → 生成 DMG → 出 SHA256 |
| `packaging/macos/README.md` | 使用说明与限制 |

```bash
./packaging/macos/build_macos.sh arm64     # 在 macos-15 runner
./packaging/macos/build_macos.sh x86_64    # 在 macos-15-intel runner
```

产物：`dist/macos/签到领福利.app`、`dist/macos/cmcc-auto-signin-macos-<arch>.dmg`、
同名 `.sha256`。

关键设计：

- **扁平布局**：spec 用 `contents_directory='.'`，把项目 `.py`、`cmcc_platform/`、`static/`
  放到 `Contents/MacOS/`，紧挨可执行文件。这样 `app_desktop.py` 的
  `preflight()`/`disk_imports.py`（只认「可执行文件同目录的 .py」）才能工作，
  打包版也因此保留「改磁盘脚本不用重新打包」的能力。
- **按架构分别构建**：`CMCC_MACOS_ARCH` 传给 spec 的 `target_arch` 并做 `lipo -archs`
  校验。arm64 与 x86_64 不能在同一条 runner 上互转（除非 universal2 Python），
  所以是两个独立产物、两个 runner。
- **ad-hoc 签名**：`codesign --force --deep --sign -`，未公证、无开发者证书。
  从 DMG/网上打开时 Gatekeeper 仍会拦截（见 README 的绕过说明）。

## 2. app_desktop.py 的 macOS 适配（本次改动）

只改平台相关的最小片段，未动 Windows 路径：

1. **数据/日志目录（仅 frozen）**：macOS 打包版用
   `~/Library/Application Support/中国移动自动签到/gui_data`，源码运行仍是项目内
   `gui_data/`，行为不变。与 `common.data_dir()` 的约定对齐（数据根 + `gui_data`），
   保证 dashboard 的 stats/runs 与任务脚本写的是同一份。原因：`.app` 从 DMG 或下载
   目录首次启动会被 Gatekeeper 移进随机只读路径（App Translocation），写包内
   `gui_data/` 会直接失败。`startup.log` 也在这里。
2. **`CMCC_DASHBOARD_DATA`**：在 `import dashboard` 之前设默认值指向上述目录。
   `dashboard.py` 在 import 阶段就 `mkdir(gui_data)`（dashboard.py:608），不改这一处
   打包版启动即崩。Windows 与源码运行逻辑不变。
3. **错误弹窗**：`_fail()` 原来直接 `ctypes.windll`，macOS 必抛 `AttributeError`
   （被 `_swallow` 吞掉，用户什么也看不到）。现在 Windows 走 MessageBox，
   macOS 走 `osascript` 的 `display alert`，消息体通过 argv 传入，不拼 AppleScript。
   未真机验证（无 Mac）。
4. pywebview 在 macOS 用 Cocoa/WKWebView；`webview.start(icon=...)` 在 Cocoa 下被忽略
   （pywebview 文档：图标仅 GTK/QT），不影响启动，保留原调用以便代码统一。

## 3. pywebview 依赖

`requirements.txt` 增加：

```
pywebview>=4.0; sys_platform == "darwin"
```

pywebview 自己声明了 `pyobjc-core / pyobjc-framework-Cocoa / Quartz / WebKit /
security / UniformTypeIdentifiers`，pip 会在 macOS 上自动带下来；不逐个锁定，
避免和 pywebview 版本组合冲突。Windows 由 `build_exe.bat` 单独安装 pywebview
（环境标记不含 `win32`），Linux 无头环境不受影响。

## 4. LaunchdScheduler 历史审查记录

审查对象：`cmcc_platform/scheduler.py`（merge `integration/multiplatform` 后的版本）。
以下 B1–B6 为修复前的审查记录，现已在代码中修复；**未在真机 `launchctl` 上验证**。

### B1（高）重复型任务的状态查询会抛异常

`_query_one()` 假定 `StartCalendarInterval` 是 dict：

```python
at = data.get('StartCalendarInterval', {})
t = f"{at['Hour']:02d}:{at['Minute']:02d}" if at else ''
```

但 `launchd_plist()` 对 `hourly`/`90m`/`15m`/`10m` 生成的是 **list**（scheduler.py:160），
`at['Hour']` 会抛 `TypeError: list indices must be integers`。`daily`/`mail` 两个任务
注册后，控制台的状态查询（`UnixScheduler.query()` → `_query_one`）整体失败，
`dashboard._sched_read_sync` 捕获后把 `_SCHED_CACHE["ok"]` 置 False，界面会把
「已注册」误报成读取失败/被策略拦截。建议：`at[0]` 或取列表第一项格式化。

### B2（高）路径指向程序目录，不是 Application Support

`task_arguments()` 把日志写成 `base/logs/*.log`（scheduler.py:134-138），
`launchd_plist()` 的 `WorkingDirectory` 也是 `base`（scheduler.py:155），
`register()` 还会 `mkdir(base/'logs')`（scheduler.py:220）。macOS 打包后 `base` 是
`.app/Contents/MacOS`：

- 从 DMG/下载目录启动（translocation）时该目录只读 → `mkdir` 抛 `PermissionError`，
  注册直接失败；
- 即使可写，日志写进 app 包内，升级/替换 app 就丢，且签名被破坏。

建议：macOS 上日志与 `WorkingDirectory` 改用 `cmcc_platform.paths.data_dir()` /
`data_dir()/"logs"`，并在 plist 里显式给 `StandardOutPath`/`StandardErrorPath`
（见 B4）。

### B3（高）ProgramArguments 用系统 Python，打包版没有可用的解释器

`UnixScheduler._args()` 用 `self.python` 作为 `ProgramArguments[0]`。macOS 打包版里
`dashboard._pythonw()` → `process.pythonw()`（process.py:11-25）在 Finder 启动的
精简 PATH 下通常返回 `""`，注册按钮直接报「找不到系统 Python（pythonw.exe）」
（报错文案还是 Windows 的 `pythonw.exe`，dashboard.py:772-773）；即便找到
`/usr/bin/python3`，它也没有 `requests`，定时任务必然失败。

`app_desktop.py` 已支持 `签到领福利 --run-script <script.py> ...`（自带运行时），
建议 macOS 打包态改为：

```python
ProgramArguments = [app_executable, '--run-script', str(scripts/'run_all.py'), ...]
```

这样不需要用户装 Python。此项涉及 dashboard 的 `_pythonw()` 语义与 scheduler 的
参数拼装，两个文件都不在 D01 范围内。

### B4（中）launchd 没有 stdout/stderr 落盘

plist 只有 `ProgramArguments`/`WorkingDirectory`/`StartCalendarInterval`
（scheduler.py:152-161），launchd 会丢弃进程的 stdout/stderr。脚本自己带 `--log`
才有日志；启动失败（如解释器不存在、plist 加载错误）在界面上完全不可见。
建议加：

```python
result['StandardOutPath'] = str(log_dir / 'launchd.out.log')
result['StandardErrorPath'] = str(log_dir / 'launchd.err.log')
```

### B5（中）注销不存在于 launchd 的任务会抛异常

`unregister()` 对存在的 plist 用 `launchctl bootout ... check=True`
（scheduler.py:228-232）。若 plist 在、服务未 bootstrap（手动删过、上次注册失败），
`bootout` 返回非 0 → `CalledProcessError`，`unregister_all()` 在第一个任务就中断，
后面的任务不注销。建议 `check=False` 并继续删除 plist。

### B6（中）打包版的配置目录仍在 app 包内（阻塞项，需 dashboard 适配）

`dashboard.BASE` 是「可执行文件所在目录」（dashboard.py:43-47），`configs/`、
`configs_fj/` 都相对 `BASE` 读写。macOS 打包后即 `.app/Contents/MacOS/configs`：
translocation 下只读，用户无法新建/编辑账号；不 translocation 时写入 app 包也会
在升级后丢失。更糟的是 `paths.data_dir()` 的「旧布局」判断会检查
`code_dir()/configs` 是否存在（paths.py:20-21）：一旦 app 包内真的生成了 `configs/`，
任务脚本就会把数据目录切回 app 包，绕过 §2 的 `CMCC_DASHBOARD_DATA` 重定向。
本次仅通过 `CMCC_DASHBOARD_DATA` 把 `gui_data` 移出包外（见 §2），
**配置目录未处理**，打包版在配置读写上仍不可用。建议 dashboard 在 macOS 上把
`configs*` 根目录也切到 `cmcc_platform.paths.data_dir()`，并让 `data_dir()` 在
frozen 下不再做 legacy 目录探测，同时提供首次启动从 `config.example.json`
复制模板的逻辑。

### B7（低）其它

- `launchctl print` 失败时状态一律 `Disabled`，与「未加载」不可区分；
  `next`/`last` 恒为空——UI 上属于已知显示缺口。
- `bootstrap` 失败信息（如 `Bootstrap failed: 5: Input/output error`）没有落盘，
  只会在 dashboard 的运行日志里看到一条命令失败，排查困难。
- LaunchAgents 目录权限未校验（正常 0700 即可），未发现安全问题。

## 5. 未真机验证清单

以下全部**没有在真实 Mac 上执行过**：

- [ ] `.app` 双击启动、WKWebView 正常显示控制台（不是回退浏览器）
- [ ] DMG 挂载、拖入 Applications、首次打开（Gatekeeper 拦截与右键打开流程）
- [ ] `codesign --verify` 在干净机器上的结果
- [ ] `launchctl bootstrap/bootout` 在真实 GUI session 下的行为（B1/B5 修复后需复测）
- [ ] 定时任务真实触发、日志落盘、跨睡眠/唤醒
- [ ] arm64 与 x86_64 产物在对应硬件上的运行
- [ ] 打包版账号配置读写（B6 已修复，待实机复测）
- [ ] `osascript` 错误弹窗

CI 能覆盖的只有：单测矩阵（含 macOS x86_64/arm64 的 Python 单测）、
`import app_desktop` 自检、以及构建脚本在 runner 上的产出与 `lipo`/`codesign` 校验。
**CI 通过 ≠ 真机验证。**


## 调度器与数据目录修复状态

未真机验证。已修复计划任务使用用户数据及日志目录、打包版任务入口、状态查询和开发中功能门控；系统调度行为仍需在对应平台实机验证。

> 平台矩阵、验证状态与安装指引见 [README_PLATFORMS.md](../README_PLATFORMS.md)。
