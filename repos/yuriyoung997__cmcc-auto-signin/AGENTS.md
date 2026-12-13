# AGENTS.md — 多平台升级统一开发规范

## 目标
统一 Python 核心 + pywebview + 原生 HTML/CSS/JS，多平台运行：Windows x64、macOS arm64/x86_64、Linux x64/arm64、Docker、Web 控制台；Android 为后续阶段，不做 iOS。不换框架、不全量重写。

## 架构契约
- 业务逻辑（cmcc_*.py、run_all.py、common.py）不得直接出现 OS 专属调用（powershell/schtasks/msvcrt/creationflags/pythonw/.exe）；一律走 `cmcc_platform/` 适配层：
  - `scheduler.py`：`Scheduler` 接口（query/register/unregister/unregister_all），实现 Windows(schtasks/PowerShell，保持现有行为)、macOS(launchd)、Linux(systemd --user / cron 兜底)、Docker(内置循环)。
  - `process.py`：无窗口子进程、解释器定位、优雅退出。控制台用 `popen_task()` 启动任务，配对调用 `terminate(..., process_group=True)` 终止 Unix 进程组。Windows 仍用 `CREATE_NO_WINDOW` 与 `taskkill /T /F`。
  - `paths.py`：数据目录（Windows 保持 exe/源码目录，旧数据原地兼容；macOS ~/Library/Application Support；Linux XDG；环境变量 `CMCC_DATA_DIR` 覆盖）。
  - `filelock.py`：Windows / Unix 跨进程文件锁，业务代码继续使用 `common.file_lock()`。
- `cmcc_platform/__init__.py` 只放 docstring 与 `current()` 工厂，其余模块各由负责人独占。
- 控制台默认只监听 127.0.0.1。非回环绑定必须启用 token 认证（`webauth.py`），无认证拒绝启动。
- Windows 行为零回退；现有配置/凭证/统计数据格式不变。
- 手动任务的每个步骤默认限时 21600 秒（6 小时，设 0 不限时），可在控制台启动前用 `CMCC_TASK_STEP_TIMEOUT_SECONDS` 设置。等待开抢的秒杀命令保留脚本原有等待。`TaskRunner.request_stop()` 返回受理的任务名称，空闲时返回 `None`。`kill()` 返回是否受理，也接受子进程尚未登记时的停止请求。

## 工作规则
1. 每个 Agent 独立 worktree + 分支，只改任务书列出的文件范围，不扩大范围。
2. 不提交到 main；完成后汇报：变更摘要、测试结果、已知问题、commit id。
3. 不删除/削弱有效测试与安全校验；公共接口变更同步更新测试与本文件。
4. 禁止提交真实手机号、Token、Cookie、HAR、账号配置、邮箱授权码；CI 不跑真实签到。
5. 未在真机验证的平台功能须在 docs 中标记「未真机验证」，CI 通过不等于验证。
6. 基线：`python -m pytest -q` **1091 passed, 1 skipped, 126 subtests**（项目 `.venv`，Python 3.12）；最低 Python 3.9，但 `run_all.py --app-keepalive` 需 3.12+（`ssl.OP_LEGACY_SERVER_CONNECT`）。
7. 新活动 / 新平台要在 `region.ACTIVITIES` 登记适用地区（全国 / 省 / 地市），`tests/test_region.py` 会检查 `run_all.PLATFORMS` 无遗漏；有截止日期的活动填 `ends`，过期 `run_all` 自动跳过；地市活动自动运行时只跑已识别地区的号（`region.auto_gate`）。不要再在业务代码里写死省市编码。
10. 活动登记以 `region.activity(id)` 为准（内置表 + 策略包覆盖），不要直接读 `region.ACTIVITIES[id]` 的字段；开不开看 `region.offline(id)`。策略包只承载数据：新增可改参数要在 `strategy.PARAMS` 登记校验器（地址类必须锁主机和路径前缀），不得让包里的内容被执行或决定请求发往未登记的主机。私钥不进仓库。
8. 账号目录枚举一律用 `common.account_configs()`（自动跳过 `_` 开头的元数据如 `_device.json`），不要再写裸 `glob("*.json")`。
9. 涉及认证/安全边界的变更须经 Codex 审查。
