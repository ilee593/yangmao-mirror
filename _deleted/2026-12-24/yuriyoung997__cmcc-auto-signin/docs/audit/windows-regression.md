# Windows 零回退审计

- 审计对象：`integration/multiplatform` 合入后的工作树（`git merge integration/multiplatform`，合并提交见文末）
- Windows 基线：`main` @ `f97060f962e431dff7e61c217b351104f0bbd3cb`
- 审计方式：`git diff f97060f...HEAD` 逐文件比对运行时代码；对 schtasks/PowerShell 脚本用 main 的原实现做逐字符基线断言（`tests/test_windows_regression.py`）
- 约束：未修改任何业务代码；仅新增本报告与 `tests/test_windows_regression.py`

## 结论

Windows 运行时行为**未发现高等级回退**。调度命令、数据目录、文件锁、无窗口子进程、
控制台默认监听、周三充值日/晨间一站式、配置与统计格式、PyInstaller 打包配置均与基线一致。
发现 1 个中等级问题（冻结版下新包不从磁盘热加载），2 个低等级行为变化/观察项，均不影响日常签到。

## 发现清单

### 中

**M1. 冻结版 Windows 下 `cmcc_platform` 包不会从磁盘加载，调度器/路径修复需重建 exe 才生效**

- 位置：`disk_imports.py:41-47`（`find_spec` 对含 `.` 的完整名直接返回 `None`，只接管顶层 `*.py`）、`disk_imports.py:70-75`（安装时只清理顶层模块）、`cmcc_platform/__init__.py:4-15`
- 复现：
  1. 用 `build_exe.bat` 打出 `签到领福利.exe`，连同项目 `.py` 一起放好；
  2. 只修改 `cmcc_platform/scheduler.py` 里的 PowerShell 片段（不重建 exe）；
  3. 在控制台注册计划任务，任务仍是旧片段。
- 原因：`app_desktop._disk_first()` 执行磁盘版 `disk_imports.py` 时，该文件第 23 行已 `import cmcc_platform.paths`，此时 `sys.path` 里只有 `_MEIPASS`，于是包被冻结副本占住 `sys.modules`；`install()` 只按顶层文件名清理，不会清 `cmcc_platform*`。
- 影响：重构前调度逻辑在 `dashboard.py`（顶层模块，受磁盘优先保护），重构后迁到 `cmcc_platform` 包内。用户按既有习惯"改 `.py` 不重建 exe"时，调度器/`paths`/`process` 的修改不生效。不是崩溃，但削弱了项目的热更新承诺。
- 建议修复（主控另派）：让 `_DiskProjectFinder` 支持包（为 `base/<pkg>/__init__.py` 构造带 `submodule_search_locations` 的 spec），或在 `install()` 里同时清理 `sys.modules` 中以 `cmcc_platform` 开头的项，并把 `base` 插入 `sys.path[0]` 后重新导入。

### 低

**L1. WIP 门控默认关闭了 main 上原本可直接使用的可选功能（设计如此，但属用户可见变化）**

- 位置：`features.py:5-14`、`run_all.py:641-642`、`run_all.py:917-918`、`run_all.py:1143-1144`、`dashboard.py:1090-1093`、`dashboard.py:1146-1148`
- 复现：不设 `CMCC_ENABLE_WIP` 时，直接运行 `python cmcc_luck.py`、`python cmcc_qqt.py`、`python cmcc_cut.py`、`python cmcc_fj_clock.py`、`python cmcc_coc.py` 均打印"开发中"并退出 0；`run_all --platform cut` 同样跳过；控制台里"满意度 / 漳州翻卡"即使开启 WIP 也返回"该功能尚未接入平台批量运行入口"。
- 影响：`main` 上 `luck / qqt / coc / cut / fjclock` 是可用功能，合入后默认不可用（需 `CMCC_ENABLE_WIP=<id>` 或 `*`）。任务要求的稳定功能未受影响：`cmcc_wed.py` 未被改动，`run_all --wed/--wed-only` 不经过任何门控，晨间任务的 `task_arguments` 仍带 `--wed`（见测试 `test_wip_gate_does_not_touch_wednesday_recharge`、`test_wednesday_only_still_runs_without_wip_opt_in`）。若产品上不打算收紧这些功能，建议把这些 id 从 `WIP_FEATURES` 移出，或发布说明里明确启用方式。
- 建议：确认这是预期的发布边界；无需改代码即可恢复（文档/发布说明给出 `CMCC_ENABLE_WIP`）。

**L2. 控制台数据根与代码根分离的边界（Windows + `CMCC_DATA_DIR` 时才出现）**

- 位置：`dashboard.py:56-61`（`_data_root`）、`cmcc_platform/paths.py:13-19`
- 说明：Windows 未设置 `CMCC_DATA_DIR` 时 `_data_root() == BASE`（exe/源码目录），与基线完全一致；显式设置后配置/统计走覆盖目录，而 `preflight`、`static`、`mail_watch.py`、`run_hidden.py`、计划任务工作目录仍用 `BASE`。这是"代码 vs 数据"的有意拆分，但运维时容易混淆，建议在文档中写明覆盖目录只影响数据。
- 复现：`set CMCC_DATA_DIR=D:\data` 后启动控制台，账号配置文件从 `D:\data\configs` 读取，而计划任务仍以 exe 目录为 `WorkingDirectory`。

### 观察（无缺陷）

- `WindowsScheduler.register_script` 新增了对任务名、提示语、路径的 `_ps_quote` 单引号转义（`cmcc_platform/scheduler.py:43-44,69-88`）。路径/提示语不含 `'` 时输出与基线逐字符一致（已被基线断言覆盖）；含 `'` 时新实现更安全。
- `WindowsScheduler.command()` 与基线命令数组一致：注册/注销/查询为 `powershell -NoProfile -Command`，后台状态读取为 `powershell -NoProfile -NonInteractive -Command`。
- `_sched_read_sync` 对非 `StartBoundary` 形态的时间增加了 `HH:MM` 兜底（`dashboard.py:2071`），只影响 Unix 返回的 `at` 回填，Windows 分支输出不变。

## 逐项审计结果

| # | 审计项 | 结果 | 证据 |
| - | ------ | ---- | ---- |
| 1 | `WindowsScheduler` 的 schtasks/PowerShell 构造与改动前一致 | 通过 | `test_register_script_matches_main_baseline`（3 种触发器逐字符）、`test_query_and_state_scripts_match_main_baseline`、`test_unregister_scripts_match_main_baseline`、`test_dashboard_effective_commands_match_baseline` |
| 2 | Windows 数据目录仍指向 exe/源码目录，旧 `gui_data/configs/logs` 原地可读 | 通过 | `test_windows_source_data_dir_is_project_dir`、`test_windows_frozen_data_dir_is_exe_dir_and_legacy_files_readable`、`test_windows_data_dir_override_still_opt_in`、`test_dashboard_data_root_defaults_to_project_on_windows` |
| 3 | msvcrt 文件锁、creationflags/无窗口子进程保持 | 通过 | `test_msvcrt_lock_path_still_used_on_windows`、`test_lock_timeout_uses_monotonic`、`test_no_window_flags_unchanged`、`test_terminate_windows_uses_taskkill_tree` |
| 4 | dashboard 默认仅监听 127.0.0.1、本机无需 token | 通过 | `test_dashboard_defaults_to_loopback_without_token`、`test_local_request_needs_no_authorization`、`test_remote_binding_requires_token`；`app_desktop` 仍无参调用 `make_server()` |
| 5 | WIP 门控不影响周三充值日/晨间一站式 `--wed` | 通过 | `test_wip_gate_does_not_touch_wednesday_recharge`、`test_wednesday_only_still_runs_without_wip_opt_in`、`test_default_platforms_are_not_wip_blocked`；`cmcc_wed.py` 不在 diff 中 |
| 6 | 配置/凭证/统计数据读写格式未变 | 通过 | `test_config_and_stats_json_format_unchanged`（`atomic_write_json` 输出逐字节断言）、`test_stats_fields_unchanged` |
| 7 | 打包路径（spec、exe 命名、`sys.frozen`）未被改坏 | 通过 | `test_windows_spec_still_builds_same_exe`、`test_frozen_script_path_prefers_exe_dir_then_bundle`、`test_desktop_state_dir_windows_unchanged`；`签到领福利.spec`、`build_exe.bat`、`*.bat` 均未在 diff 中 |

## 关键 diff 复核

- `common.app_base()` 改为 `data_dir()`：Windows 下 `data_dir()` 直接返回 `code_dir()`（冻结=exe 目录，源码=项目根），与旧实现等价；仅当显式设置 `CMCC_DATA_DIR` 时才走覆盖。
- `common.script_path()` 改用 `code_dir()` 而非 `BASE`：Windows 下二者相同；配合 `CMCC_DATA_DIR` 时反而修正了"去数据目录找脚本"的隐患。
- `file_lock`：`time.time()` → `time.monotonic()`，msvcrt / fcntl 两条分支与锁文件内容 `b"0"` 均保留；单调时钟避免系统时间回拨导致超时判定错乱。
- `run_hidden.py` / `mail_watch.py`：`CREATE_NO_WINDOW` 改从 `cmcc_platform.process` 取常量，值仍为 `0x08000000`。
- `dashboard.TaskRunner`：`Popen(cwd=BASE)` → `cwd=_data_root()`、`terminate()` 委托给 `process.terminate`，Windows 仍 `taskkill /T /F` + `CREATE_NO_WINDOW`。
- `har_import._assert_writable`：改为比较 `data_dir()` 与 `BASE`；Windows 下两者相同，行为不变。

## 测试与提交

- 新增：`tests/test_windows_regression.py`（27 个断言，全部 mock，不调用 schtasks、不写项目数据）
- 全量：`python -m pytest -q` → **881 passed, 1 skipped, 2 failed**
  - 已知失败：`tests/test_coc.py::MockSessionTest::test_already_signed_skips_clockin` 与 `test_unsigned_calls_clockin_once_then_verifies`（用例写死 `20261203`，当前日期 2026-12-05，与本次改动无关）
- 合并：`git merge integration/multiplatform` 无冲突
- 提交：见本次提交记录（仅包含本报告与测试文件）
