# 中国移动自动领福利助手（福建版） · cmcc-auto-signin

> 全国签到秒杀通用 + 福建活动深度全覆盖：每日签到、养成喂养、消消乐、寻宝抽奖、手气红包与 12:00 秒杀全自动托管。
> 开箱即用桌面控制台 · 多平台支持（Windows 已验证；macOS / Linux / Docker 为 Beta） · 多账号并发 · 计划任务 · 邮箱自动收 HAR · 异常合并推送。

[![Python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20(Beta)%20%7C%20Linux%20(Beta)%20%7C%20Docker%20(Beta)-lightgrey.svg)](#多平台支持)

---

**当前源码的新功能**：导入账号时自动识别省市；已识别为漳州的号码可随一键签到运行翻卡；全国评价优先使用同一账号续期后的 BASS 凭证。

**目录**

- 日常用：[功能一览](#功能一览) · [多平台支持](#多平台支持) · [快速开始](#快速开始) · [图形控制台](#图形控制台) · [定时任务](#定时任务) · [停止与卸载](#停止与卸载)
- 活动与玩法：[秒杀抢券](#秒杀抢券每天-1200-抢-1-元话费券) · [功能详解](#功能详解)
- 运维与排障：[Token 获取与刷新](#token-获取与刷新) · [设置与推送](#设置与推送) · [安全与性质说明](#安全与性质说明) · [已知限制](#已知限制)
- 开发与参考：[目录结构](#目录结构) · [常用参数](#常用参数) · [数据与接口文档](#数据与接口文档) · [开发与测试](#开发与测试)

---

## 功能一览

| 平台 | 域名 | 覆盖范围 | 凭证格式 | 实测寿命 |
|---|---|---|---|---|
| **qwhdhub** | `wx.10086.cn` | 全国签到、月签、群签、任务、秒杀 | `app_token` = `JSESSIONID=…; UID=…; ticketID=…` | 随机（10 分钟 ~ 11 小时不等，分钟级实测） |
| **BASS** | `wap.fj.10086.cn` | 福建养成游戏、流量银行、消消乐、优惠抽奖 | `Bearer token` = 36 位 UUID | **≥20 小时**（实测仍存活） |

**已覆盖的活动**（🚧 = 开发中，尚未验证：控制台里入口置灰，批量运行与计划任务默认跳过；开发者可用 `CMCC_ENABLE_WIP=<id>` 或 `*` 显式开启，id 见 `features.py`）

| 活动 | 说明 | 每日收益 |
|---|---|---|
| 全国签到 | qwhdhub 每日 / 每月 / 群签、任务与 AI豆任务（握手型支持，第三方 App 跳转类不做）、秒杀 | 流量 + 话费券 |
| 养成游戏签到 | BASS 连续签到，06:00 开放 | 600g → 900g → 1200g 累进 |
| 每日奖励三档 | 阶段一 / 二 / 三，各间隔 60 分钟 | 750 饲料/天 |
| 流量银行 | 浏览类任务 + 点数兑换 | 实测 352MB → 1.5GB |
| 福袋 | 累计喂食达到门槛触发（实测 300 → 500 → 800 递增） | 随机 |
| 优惠抽奖 | 转盘，刷任务换次数 | 流量券 / 话费券 |
| 一起消消乐 | 每次读取真实关卡再上报；自动做金币任务换体力 | 每天约 5 点体力 + 金币兑换 |
| 环闽寻宝记 | 投骰子走棋盘 + 藏宝阁开箱 + 多号互助力换骰子 | 流量包 / 话费券 |
| 拓展活动三合一 | 周六游戏中心 / 追剧领福利 / 全民掼蛋挑战赛 | 游戏币抽奖 / 流量券 |
| 2026年度通信人设 | `cmcc_bill26.py`：换 hlwyxhdhub 会话 → 生成年度报告 → 用完抽奖券（`entry`/`prepare`/`draw`，`--games` 默认带上）；`cmcc_bill26_match.py` 多号互填暗号（双方各 +1 券，每天 1 次） | 流量日包兑换券 / iPhone 等 |
| 手气红包拆包 | `cmcc_redpacket.py`：查分享码 + 小程序渠道多号互拆 | 流量日包（需微信抓一次小程序包） |
| **AI豆苗养成记** | `cmcc_doumi.py`：移动爱购签到 + 浏览/分享任务 + 逐条领取阳光值；付费/真实操作类自动跳过 | 阳光值（攒满兑视频会员/话费券/流量券） |
| 🚧 全球通签到 | `cmcc_qqt.py`：qqt 每日签到 + 严格条件补签（只补服务端明确标记可补、taskId 齐全的日期） | 签到奖励 / 补签 |
| 🚧 幸运三日签 | `cmcc_coc.py --lucky3`：COC3 `task/accumulateSign`，先查今日是否已签，未签才签一次并回读；token 优先用配置的 `coc_user_token`，没有则用 `app_token` 现换（`userLoginV2`） | 累签进度（不抽奖、不领奖） |
| 🚧 福建砍价 / 互助 | `cmcc_cut.py`：`recharge/every` 砍价与助力，需账号已有可砍卡券；Bearer 需抓包获取 | 话费 / 流量券 |
| 领券中心 | `cmcc_voucher.py`：默认只领免费无门槛券（话费券、活动券），重复领自动跳过；5GB/10GB「通用流量业务券」要花钱订购、充值/首充/开业务/助力类券有门槛，一律跳过（确需领取加 `--include-paid` / `--include-threshold`） | 免费话费券 / 流量券（需先导入新鲜 HAR） |
| 🚧 全国评价送流量 | `cmcc_satisfaction.py`：满意度2026（集团渠道）点引导 → 评分 → 抽完赠送机会，中奖自动入账 | 2GB 流量日包 / 话费券（需 BASS Bearer） |
| 漳州专属翻卡 | `cmcc_zhangzhou.py`：山海漳州·感恩四季（`flipcard/1026091528`）查机会 → `lotterySafely` 抽奖，中奖自动入账；只限漳州移动号，一键签到 / 晨间任务对已识别为漳州的号自动带上，活动到 2026-12-31 结束后自动不跑 | 5GB 流量包 |

> **登录态寿命**：所有链路的根是 `app_token`（`JSESSIONID=…`），寿命是服务端单次签发的随机值（实测 10 分钟 ~ 11 小时不等）。缓存 `jwtToken` 与 `nguac/model/sso/jsession` 的 `authCode` 都不是续期口子（`authCode` 只用于灵犀 AI 聊天）；**2026-12-23 起**过期可以用 App 原生短信验证码登录重新拿一张 `app_token`（`cmcc_sms_login.py`），并在刚登录的新鲜窗口内一并换出福建 BASS Bearer。普通旧 `app_token` 仍换不出 BASS（`getBigNetToken` 只认刚登录后的几分钟，见「短信验证码登录」与「实测踩坑与结论」），平时 BASS 仍可 HAR 导入或依赖短信双出。周三充值日（`cmcc_wed.py`，2026-12-09 已转正、无需开关）里的「7日打卡」由 `cmcc_wed.py` 负责（`signFinishTask` 上报首个待做打卡任务并回读），与 COC `dailyLoginEvent` 不是同一个活动。
>
> **2026-12-09 新增**：App 原生 `refreshSession` 已打通（`cmcc_session.py`），**它是滑动续期，能延命**：`python run_all.py --app-keepalive` 每次调用都会把空闲计时清零。前提是账号配置有 `xk`、且账号级 `device` 有设备指纹——两者都由 HAR 导入自动写入。qwhdhub 与本脚本共用同一张会话。
> **边界（23:30 定稿，三次实测）**：空闲窗口 **< 30 分钟**（最可能 28~30 分钟，与 App 侧 28 分钟节奏吻合）。实测 22:09 的票每 2 分钟续一次，连续 76 分钟不掉线；而 21:24→21:54 恰好 30 分钟就判失效、18:41 之后空 1h46m 也判失效——**失败原因是间隔太长，不是接口不续命**。所以定时任务要 **≤ 15 分钟**一次，30 分钟会踩线翻车。
>
> **运行环境（重要）**：`--app-keepalive` 请求的是 `client.app.coc.10086.cn`，该站要求 TLS legacy renegotiation，只有 **Python 3.12+ / OpenSSL 3.2+** 提供 `ssl.OP_LEGACY_SERVER_CONNECT`；**Python 3.11 及以下会直接 SSLError**。签到、活动、jwt 换票等其余功能在 3.9+ 均可运行。项目内 `.venv`（3.12）建成后，`run_*.bat`、`run_gui.bat`、`build_exe.bat` 都会**自动优先使用它**（venv 不存在时静默回落系统 Python），因此打包出的 exe 内置解释器同样为 3.12，各入口行为一致。`requirements.txt` 已含 `cryptography`。
>
> **注册方式（推荐）**：打开控制台「定时任务」页，点「一键配置全部（推荐方案）」或只启用「会话续期」。它会注册 `MobileAppKeepalive`（每 15 分钟一次，脚本 `run_app_keepalive.bat`，自动优先使用项目 `.venv` 的 Python 3.12）。
>
> 备选：不想开控制台时，也可手动注册（每 15 分钟，用 venv 解释器，日志按天轮转）。先用 Python 3.12+ 建独立 venv，主流程的 3.9+ 环境不受影响：
>
> ```powershell
> # 一次性：建 venv 并装依赖（uv 或官网安装的 3.12 均可）
> uv python install 3.12
> uv venv --python 3.12 .venv
> .\.venv\Scripts\python.exe -m pip install -r requirements.txt
>
> # 注册每 15 分钟续期任务（空闲窗口 <30 分钟，30 分钟一次会踩线）
> $py  = "<项目目录>\.venv\Scripts\pythonw.exe"
> $arg = '"<项目目录>\run_all.py" --app-keepalive --log "<项目目录>\gui_data\app_keepalive.log"'
> $act = New-ScheduledTaskAction -Execute $py -Argument $arg -WorkingDirectory "<项目目录>"
> $trg = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration (New-TimeSpan -Days 3650)
> $set = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
> Register-ScheduledTask -TaskName "CMCC-AppKeepalive" -Action $act -Trigger $trg -Settings $set -Force
> ```
>
> **已手动注册过 `CMCC-AppKeepalive` 的用户**：在控制台启用「会话续期」前，先删除旧任务，否则两个任务会各跑一遍、重复请求：
> `Unregister-ScheduledTask -TaskName "CMCC-AppKeepalive" -Confirm:$false`
>
> 注意：venv 的 `home` 指向创建它的基础解释器（uv 装的在 `%APPDATA%\uv\python`），该目录若被清理需重建 venv。`.venv/` 已在 `.gitignore` 内。

> Windows 日常只需双击 `签到领福利.exe`，macOS / Linux / Docker 部署见下方「多平台支持」，其余章节用于排障与进阶配置。

---

## 多平台支持

> 结论只写已做过的验证：**Windows 已在本机验证，其余平台均未真机验证**（CI 通过不等于真机运行过），发布时按 Beta 标注。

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
[CONTRIBUTING_PLATFORM.md](docs/CONTRIBUTING_PLATFORM.md)。

各平台安装、运行与验证清单见 [docs/README_PLATFORMS.md](docs/README_PLATFORMS.md)；[macOS](docs/platform/macos.md) · [Linux](docs/platform/linux.md) · [Docker](docs/platform/docker.md) · [发布流程](docs/release/RELEASING.md)。
控制台默认只监听 127.0.0.1；非回环监听必须启用 token 认证，否则拒绝启动。

---

## 快速开始

> **开箱即用（推荐）**：Windows 用户可直接前往仓库右侧 **Releases** 下载最新的 `cmcc-auto-signin-v*-win64.zip`，解压后双击 `签到领福利.exe` 即可使用（无需安装 Python；仅注册 Windows 计划任务时需安装 Python 3.9+）。

> **其他平台（Beta，未真机验证）**：macOS（arm64 / x86_64 `.dmg`）、Linux（x64 / arm64 无头版 `.tar.gz`）与 Docker（`docker-compose.yml`）安装与运行方式见 [docs/README_PLATFORMS.md](docs/README_PLATFORMS.md)。

> **Docker（Beta）**：镜像 `ghcr.io/yuriyoung997/cmcc-auto-signin:<版本号>`（amd64 / arm64）。最简步骤：克隆仓库，在仓库目录里先 `mkdir -p secrets` 并生成 `secrets/cmcc_dash_token.txt`（命令见文件开头注释），再 `docker compose up -d --build`（本地构建；想直接用 GHCR 镜像，把 compose 里的 `image` 改成上面的镜像并去掉 `build`），浏览器访问 `http://127.0.0.1:8765`，用 token 登录。局域网访问必须配置可信地址白名单，公网务必放在带 TLS 与访问认证的反向代理后面，详见 [docs/platform/docker.md](docs/platform/docker.md)。没法传 HAR 文件时，控制台「导入抓包文件」里可以直接**粘贴 HAR 文本**（需完整 HAR；只贴 Cookie / JSESSIONID 无法验证归属，不会被接受）。

> **运行环境说明**：双击 `签到领福利.exe` 在界面里点按钮时，任务脚本由 exe 自带运行时解释执行（`--run-script`），**不需要本机安装 Python**，只需确保 exe 与 `cmcc_*.py`、`static/` 在同一目录。但如果要使用 **Windows 计划任务**（`run_*.bat`）或双击 `run_gui.bat` 在浏览器运行，电脑上仍需安装 Python 3.9+ 与 `requests` 等依赖。

### 首次使用（图形界面，无需命令行）

1. **新建账号**：进入「工作台」或「自动化与设置 → 凭证与账号」，点 **新建账号**，选择平台并填写手机号（文件名会自动使用尾号）。
2. **手机抓包**：用手机抓包导出 HAR 并微信发送到电脑——「自动化与设置 → HAR 导入工具」内「第一次用？」提供了**分步抓包引导**。
3. **扫描并导入**：进入「自动化与设置 → HAR 导入工具」→ **扫描并导入**，工具会同时扫描项目目录 / 下载目录 / 微信接收目录，报告中会写明「✓ 实测登录成功」；福建活动配置不存在时会**自动新建**。
4. **注册计划任务**：进入「自动化与设置 → 定时任务」→ **一键配置全部（推荐方案）**，一次性注册 4 个计划任务（含每 15 分钟的「会话续期」）。
5. **查看待办**：回到「工作台」查看**「现在需要你做什么」**与异常置顶号码卡片；日常凭证过期优先点卡片打开右侧抽屉用短信验证码双出续登。

### 从源码运行或使用计划任务

1. 安装 Python 3.9+（64 位），安装时勾选 `Add Python to PATH`。
   > 签到、活动、jwt 换票用 3.9+ 即可；**只有 `--app-keepalive`（App 原生票据续期）需要 Python 3.12+**，原因见上文「登录态寿命」的运行环境说明。
2. 在项目目录地址栏输入 `cmd`，执行：
   ```bash
   pip install -r requirements.txt
   ```
3. 双击 `签到领福利.exe`（或双击 `run_gui.bat` 在浏览器中打开）。

命令行等价运行：

```bash
python run_all.py --luck       # 签到领福利：优惠专区刷任务 + 把转盘次数抽完
python run_all.py --platform doumi   # AI豆苗养成记：单独跑（或加 --doumi 跟签到一起跑）
python run_all.py --platform qqt     # 全球通签到：只跑「全球通」类型且配置了 qqt_access_token 的账号
python cmcc_doumi.py --config configs\3239.json --dry-run   # 只查阳光值和待做任务
```

> **全球通签到**与全国签到共用 `configs/*.json`，但凭证是独立的：先在「凭证与账号」把该账号
> 的**账号类型**改为「全球通」，再导入抓包文件。服务端通常只回脱敏号码（如 `138****4167`），
> 导入时先用同一 HAR 里全国登录确认的完整手机号核对可见位；没有全国号码证据时，再按可见前
> 3 位 + 后 4 位在**全球通**账号里唯一匹配。匹配不到、多个全球通候选、或同一号码对应多份配置
> 时一律不写（普通账号和旧账号也不写），不会只凭标签硬塞。也可以手工把 qqt 的
> `access_token`（32 字符）写进 `qqt_access_token`，活动页 URL 里的 5 位 `sspId` 写进
> `qqt_sspid`。普通账号（含没有 `account_type` 字段的旧配置）不能运行全球通任务；补签默认
> 只在「服务端标记可补 + taskId 明确」时执行，条件不明一律跳过（可用 `--no-resign` 关闭）。
> `python cmcc_qqt.py --endpoints` 可打印已发现接口台账：`sign/*` 与一键取号协议已实现；
> `checkUID` / `leadeonLogin` 的加密在 App 原生层，没有 root 手机暂时无法逆向，端外只能靠
> 抓包里的 `access_token`（1 小时有效）或蜂窝网络下一键取号。

> **AI豆苗养成记**与全国签到共用 `configs/*.json` 的 `app_token`（当 ticket 用），无需单独配置。
> 任务上报有频率限制，脚本逐条间隔 1~2 秒；付费订购/关注/助力/消费类任务自动跳过。
> 任务完成后阳光值先进「待领列表」，脚本会逐条领取（实测 40 → 90）。

### 手动配置凭证（命令行方式）

Windows 的 `cmd` 中没有 `cp`，请使用 `copy`：

```bat
copy config.example.json    configs\3239.json     :: qwhdhub（全国签到）
copy config_fj.example.json configs_fj\3239.json   :: BASS（福建活动）
```

填好后先做一次只读检查，确认凭证有效（看到 `2/2 成功` 即正常）：

```bash
python run_all.py --dry-run
```

> 抓包与免抓包获取方式见 [Token 获取与刷新](#token-获取与刷新)。控制台「自动化与设置 → HAR 导入工具」支持从同一份 HAR 同时更新 qwhdhub 与 BASS 凭证并自动按手机号归位；全球通凭证只在 `account_type=global` 的账号上、结合全国登录完整号码与脱敏号码可见位唯一匹配后写入，多候选或无法关联时不写；手机号和失败推送（Bark / Server酱 / PushPlus）也可直接在界面中修改。

---

## 图形控制台

v3.3 起控制台收敛为 **4 页**：

| 页面 | 内容与特性 |
|---|---|
| **工作台** | 4 格收益 KPI（本月/本日流量与话费；本月流量拆月包/券包/日包，话费拆大额/碎券）；**「现在需要你做什么」待办条**；异常/过期号码自动置顶卡片（全国 + 福建双槽状态、今日完成度、设备独立/共用、单号 4 项收益，不再显示饲料余额），支持卡片 / 列表 / 按设备分组视图与 `/` 搜索；卡片/抽屉内 **短信验证码登录（一次双出全国 app_token + 福建 BASS）**，带同设备互踢预警、发码 60 秒冷却、部分成功与同设备待复验提示；右侧抽屉还有该号收益结构、近 7 天柱图与单号快捷操作；最近到账 / 最近运行摘要；折叠的「凭证与账号」双槽表与批量短信入口 |
| **活动中心** | 8 个子标签：每日养成（每日奖励 & 福袋）/ 手动执行（领奖、阶段选项、喂养等）/ 优惠专区抽奖 / 环闽寻宝 / 流量银行 / 消消乐 / 秒杀抢券 / 拓展活动（游戏中心、追剧、掼蛋）；沿用各脚本真实能力、只读探测与结构化结果区 |
| **收益与日志** | **到账台账**：默认仅本月 + 按天/号/来源合并（可切近 600 条与逐条明细），按号码/类型/来源筛选；顶部动态 4 项小计（含已删配置的历史号码，与工作台 KPI 对平）；本月流量来源占比条随全部/单号联动；区分月包/券包/日包与券类/直充包（不显示未同步的兑换状态）。**运行记录**与**实时日志**（关键字/级别过滤、复制、清屏、回到底部） |
| **自动化与设置** | 子标签：定时任务（真实状态、改时间、一键配置、每行日志弹窗）、自动策略（喂养/阶段、转盘/寻宝/券来世界联动、消消乐、秒杀时刻）、推送与邮箱（Bark / Server酱 / PushPlus、IMAP 收 HAR）、**HAR 导入工具**（拖拽/扫描/粘贴；一份 HAR 同时更新双平台，分步抓包引导）、开发中 / 关于与更新检查；表单含未保存修改提示 |
| **顶栏与外观** | **深色 / 浅色**主题切换；**80% ~ 160% 界面缩放**（根节点 `rem` 与 `--ui-scale`）；任务运行状态胶囊 / 停止 / 刷新；底部可折叠实时日志抽屉 |

**界面约定**

- **操作反馈**：执行时按钮统一置灰并显示 `忙碌` 状态，顶栏展示实时运行摘要。
- **结构化输出容器**：脚本运行后直接在卡片下方展开输出框，带状态徽章（执行中 / 执行完成 / 含异常）、执行耗时与时间戳，支持一键复制整段日志。
- **容错与终止**：点击**「停止」**会安全终止整棵子进程树并跳过剩余未执行步骤。

统计数据写入 `gui_data/`，运行越久记录越完整。

### 打包 exe

```bat
双击 build_exe.bat          # 首次约 2~5 分钟
dist\签到领福利.exe → 复制到项目根目录
```

打包要求：64 位 Python + `pywebview` + `pyinstaller`。常见问题排查：

- `.bat` 换行必须是 CRLF（若被保存为 LF 会解析错乱）。
- 依赖源建议使用默认 PyPI（部分镜像源曾缺 `pywebview`）。
- `static/` 目录必须完整在位：前端采用零构建原生 ES Modules + 事件委托 + 默认转义模板架构（`index.html`、`app.css`、`app.js` 及 `js/core.js`、`js/dash.js`、`js/activities.js`、`js/ops.js`、`js/runner.js`、`js/logs.js`、`js/update.js`），由 `签到领福利.spec` 的 `datas` 统一打包进 exe。
- 打包配置以 **spec 为唯一来源**：`build_exe.bat` 直接构建 spec；若改回命令行参数构建，PyInstaller 会重新生成 spec 并覆盖手工维护的 `datas`/图标配置。
- 成功标志为日志末尾出现 `Build complete!`，生成约 24MB 的 `dist\签到领福利.exe`。

窗口无法拉起时程序会自动回退到浏览器模式，启动日志记录在 `gui_data/startup.log`。

> **桌面版不依赖系统 Python**：在界面点击按钮时，exe 通过内置解释器以 `签到领福利.exe --run-script cmcc_sign.py --config ...` 执行脚本；源码运行则走 `python cmcc_sign.py ...`，两条路径均由 `common.child_cmd` 调度。（仅 Windows 计划任务通过 `run_*.bat` 调用时，仍需要系统 `pythonw.exe`。）

---

## 定时任务

不同平台的后台调度由 `cmcc_platform/scheduler.py` 统一适配：Windows 走任务计划程序、macOS 走 `launchd`、Linux 走 `systemd --user`（无 systemd 时可用 cron 兜底）、Docker 走容器内调度循环（详见 [docs/README_PLATFORMS.md](docs/README_PLATFORMS.md)）。

Windows 推荐注册以下四个计划任务（已精简，原来的 8 个合并/删除）：

| 任务 | 时间 | 脚本 | 作用 |
|---|---|---|---|
| `MobileMorning` | 每天 **11:40** | `run_morning.bat` | `run_all.py --xxl --games --doumi --voucher --seckill --seckill-at 11:59:50`，一次跑完 qwhdhub + BASS + 签到 + 消消乐 + 拓展活动 + AI豆苗 + 领券 + 秒杀。秒杀脚本内部等到 11:59:50 抢 1 元话费券，全部共用一张新鲜票 |
| `MobileDailyReward` | 每天 **00:00 起每小时**（长期重复） | `run_daily_reward.bat` | `run_all.py --daily-only`，补签到 + 领每日奖励三档 + 触发自动策略（喂养/转盘/寻宝/券来世界） |
| `MobileMailWatch` | 每天 **00:00 起每 10 分钟**（长期重复） | `run_mail_watch.bat` | 凭证失效且当日未完成时查收 HAR 邮件并自动导入与补跑 |
| `MobileAppKeepalive` | 每天 **00:00 起每 15 分钟**（长期重复） | `run_app_keepalive.bat` | `run_all.py --app-keepalive`，滑动续期 App 原生 `JSESSIONID`，不签到、不推送。空闲窗口 **< 30 分钟**，只在电脑持续开机且每 ≤15 分钟续一次时有效；关机/休眠超窗、App 切号或服务端回收后失效，可短信续登或补抓 HAR；脚本自动优先用项目 `.venv`（Python 3.12+） |

> **为什么精简**：探测类任务（票据寿命 / JWT 保活）只探状态、探到过期也没有动作，已随探测脚本一并移除；`MobileSessionRefresh`/`MobileSignIn`/`MobileSeckill`/`MobileGames`/`MobileVoucher` 原本拆成 5 个任务，但一张票能覆盖 11:40→12:00 的全部流程，秒杀脚本自身会等到点，合并成一个 `MobileMorning` 即可。**DailyReward 必须保留**：BASS 三档奖励间隔 60 分钟，单次只能领一档；BASS Bearer 实测存活 ≥20 小时，到期后可用短信登录双出刷新，不是永久票。

> **抓一次包即可维持**：qwhdhub 的 `app_token` 是服务端单次签发的随机寿命（实测 10 分钟 ~ 11 小时不等）。**2026-12-09 的 `--app-keepalive` 是滑动续期**，每 15 分钟跑一次就不会掉线（30 分钟会踩窗口边缘，见下文「会话保活」）；**11:30~11:40 抓包 → 立即发到监控邮箱**，`MobileMailWatch` 每 10 分钟扫描并自动导入；`MobileMorning` 11:40 启动，用同一张票跑完签到 → 消消乐 → 拓展 → 豆苗 → 领券 → 周三充值日 → 秒杀。票据从在 App 内抓包那一刻起算，久放不发等于白抓。若中途过期导致部分失败，补一张新 HAR 后 MailWatch 会自动补跑一次；**也可以直接在工作台点号码卡打开抽屉，用短信验证码登录双出刷新（全国 + 福建 BASS）**，不再必须抓包。BASS（福建）Bearer 实测存活 ≥20 小时，过期同样可短信双出或重抓。

> **无黑窗口运行**：计划任务通过 `pythonw.exe` + `run_hidden.py` 启动 bat，子进程带 `CREATE_NO_WINDOW`，桌面不会弹出控制台窗口；`MobileAppKeepalive` 也走 `run_app_keepalive.bat`，同样无窗口。

### 为什么需要 `MobileDailyReward`（每小时任务）

1. 每日奖励三档（150 / 250 / 350 饲料）之间必须间隔 60 分钟，单次运行只能领一档，每小时轮询才能领齐全天 750 饲料（本地记录已领满时 1 秒退出）。
2. BASS 签到 **06:00 才开放**（`signBeginHour=6`），奖励按连续签到累进（第 1 天 600g → 第 2 天 900g → 第 3 天 1200g），**断签一天即重置回 600g**。起始时间定在 `06:03` 而非 `06:00`，是为了避开整点数据刷新边界。

### 会话保活：jwt 单独续不了，App 原生票可以（滑动续期，窗口 <30 分钟）

`appTokenLogin` 请求体中同时包含 `jwtToken` 与 `token`。**2026-11-20 对照实验**已证伪「`jwtToken` 可免票据长期续期」的假设：

| 组合 | 结果 |
|---|---|
| `jwtToken` + `token=""` | FAILED　APP登录状态已过期 |
| `jwtToken` + 伪造的 token | FAILED　APP登录状态已过期 |
| `jwtToken` + 真实 `app_token` | **SUCCESS** |

**2026-12-01 曾复测「可续」**：服务端当时接受只带 `jwtToken`（`token` 留空）的登录，4 个全国账号当天全部续期成功（凭证链龄 1.7 ~ 11.5 天）。

**2026-12-04 复测结论又失效**：`cmcc_sign.exchange_session` 用缓存 jwt（`use_jwt_cache=True`）和抓包里新鲜的 `JSESSIONID=…; ticketID=…` 两条路都返回 `appTokenLogin 失败: FAILED APP登录状态已过期`。另外 `nguac/model/sso/jsession` 的 `authCode` 经抓包追踪只作为 `authToken` 头用于灵犀 AI 聊天，与 qwhd 会话无关，**不是续期口子**。

**2026-12-09 结论（23:30 定稿）**：`refreshSession`（`run_all.py --app-keepalive`）**是滑动续期、确实能延命**。证据：22:09 抓的票每 2 分钟打一次，连续 76 分钟 39 次全 SUCCESS；反之 21:24 成功后整整 30 分钟不打，21:54 就判失效——差别只在间隔。所以空闲窗口 **< 30 分钟**（最可能 28~30 分钟），定时任务要 **≤ 15 分钟**；30 分钟正好踩线，会翻车。中途 22:10 那版「只校验不延长 / 60 分钟硬过期」是拿两次失败反推的，已被 76 分钟不掉线证伪。jwt 由这张根票现换，根票活着 jwt 就能一直换。

### 命令行管理与注册

```bat
python cmcc_fj.py --config configs_fj/3239.json --daily-only   # 单号每日奖励
python run_all.py --daily-only                                 # 所有 BASS 账号每日奖励
python run_all.py --keepalive                                  # 只试登录，不签到
python run_all.py --app-keepalive                              # 只续 App 原生票据（需 xk + 设备指纹，Python 3.12+）
```

建议直接在控制台「定时任务」页点击「一键配置全部」，等价 PowerShell 注册命令如下：

```powershell
# 1. 晨间一站式（签到+消消乐+拓展+豆苗+领券+秒杀，一张票跑完）
$a = New-ScheduledTaskAction -Execute "pythonw.exe" -Argument '"<项目目录>\run_hidden.py" "<项目目录>\run_morning.bat"' -WorkingDirectory "<项目目录>"
$t = New-ScheduledTaskTrigger -Daily -At 11:40
Register-ScheduledTask -TaskName "MobileMorning" -Action $a -Trigger $t -Force

# 2. 长期重复任务（PowerShell 5.1 需在 New-ScheduledTaskTrigger 直接传 Repetition 参数）
$start = (Get-Date).AddMinutes(2).ToString("HH:mm")
$a2 = New-ScheduledTaskAction -Execute "pythonw.exe" -Argument '"<项目目录>\run_hidden.py" "<项目目录>\run_daily_reward.bat"' -WorkingDirectory "<项目目录>"
$t2 = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 3650)
Register-ScheduledTask -TaskName "MobileDailyReward" -Action $a2 -Trigger $t2 -Force
```

> 重复型任务（`MobileDailyReward`、`MobileMailWatch`）均使用未来起点 + `-RepetitionDuration (New-TimeSpan -Days 3650)`，避免过去时刻被推迟到次日或隔天停摆。

---

## 停止与卸载

Windows 桌面版没有后台常驻守护进程（daemon），实时任务由图形控制台或命令行触发，后台自动化全部依赖上面 3 个 Windows 计划任务（macOS `launchd` / Linux `systemd --user` / Docker 容器的停止与清理方式见 `docs/platform/`）。

### 1. 停止正在运行的任务

- **图形控制台**：直接点击界面中的 **「停止」** 按钮，会安全终止整棵子进程树并跳过剩余未执行步骤。
- **命令行**：在对应终端窗口按 `Ctrl + C` 即可中断。

### 2. 暂停或彻底关闭后台自动运行

你可以通过控制台「定时任务」页逐个禁用/删除任务，也可以在管理员 PowerShell 中批量操作：

**仅暂停（禁用计划任务，后续可随时恢复）：**

```powershell
$tasks = @(
  "MobileMorning",
  "MobileDailyReward",
  "MobileMailWatch"
)
$tasks | ForEach-Object { Disable-ScheduledTask -TaskName $_ -ErrorAction SilentlyContinue }
```

**彻底清理（注销并删除全部计划任务）：**

```powershell
$tasks = @(
  "MobileMorning",
  "MobileDailyReward",
  "MobileMailWatch"
)
$tasks | ForEach-Object { Unregister-ScheduledTask -TaskName $_ -Confirm:$false -ErrorAction SilentlyContinue }
```

### 3. 卸载软件

完成上述「注销全部计划任务」后，直接删除整个项目目录即可完成卸载（如需保留账号配置或历史台账，请提前备份 `configs/`、`configs_fj/` 与 `gui_data/`）。

---

## 秒杀抢券（每天 12:00 抢 1 元话费券）

签到页面里的「每周秒杀」**每天 12:00 ~ 13:00 开抢**，奖品为 1 元话费券，每个账号每周限抢 1 次，领取资格每周重置。实现见 `cmcc_seckill.py`，接口细节见 [docs/seckill.md](docs/seckill.md)。

```bash
python cmcc_seckill.py --config configs/3239.json --dry-run   # 只查场次与资格
python cmcc_seckill.py --config configs/3239.json --once      # 立即打一次看响应
python cmcc_seckill.py --config configs/3239.json             # 等下一场自动抢
```

**关键机制：会话 Cookie 可脱离 `app_token` 复用——但建立后 2 小时硬过期。**
实测注入 `QWHD_SESSION_TOKEN` cookie 即可调用全部秒杀接口（含 `redeem`）：

- 每次 qwhdhub 签到成功后自动保存会话到 `gui_data/seckill_session_<尾号>.json`。
- 秒杀脚本优先读取已保存会话（探活失败才回落到 `app_token` 重新登录）。
- 会话建立后 2 小时硬过期（两次独立探测均在 120 分钟准时返回 `GOTO_LOGIN`），请求、带 jwt 或重访 SSO 链接均无法续期（根票 `app_token` 的空闲窗口更短、约 30 分钟，但可由 `--app-keepalive` 滑动续住，见「会话保活」）：

| 签到时刻 | 会话失效 | 覆盖 12:00？ |
|---|---|---|
| 08:30 | 10:30 | ❌ |
| **11:40** | **13:40** | ✅ |

因此 `MobileMorning` 定在 **11:40** 签到建会话，2 小时内足以覆盖 12:00 秒杀；该步骤仍需有效 `app_token`。

**并发与重试细节**

- 服务器时间比本机快约 1 秒，脚本通过 `markSeckill/sysTime` 校准后**提前 0.4 秒**出手；被拒后每 2 秒核对一次库存（实测 `leaveStock=0` 仍可能中奖，不会因库存显示为 0 而提前放弃），直至拿到终态码或达上限才停手。
- 多账号**并发**等待同一时刻一起出手；`run_all.py` 会按 `--seckill-at` 距当前时间动态计算超时上限。
- 启动时拿不到会话会每 15 秒重试一次直到 `11:59:50 + 60 秒`，且**每轮重读配置文件**，等待期间导入新 HAR 可自动生效，无需重启。

> 限制：已实测 12:00 开抢中奖（如 2 元话费券），但每天仅 12:00 ~ 13:00 一场且高峰限流严重，库存通常只有 1 份；资格要求当日已签到（脚本会自动补签）。

---

## 功能详解

### 签到页 AI豆任务（`cmcc_extra.py`）

主签到之外还有一套 `mark/task` 任务：`taskList` 查待办（`status=0`）→ `finishTask` 上报 → `getTaskAward` 领取。服务端最小校验是目标页 PV 到访 + `Referer` 为任务跳转页 + 停留 `scanTime`；前端 JS 算的 sign/random 服务端不校验。

- **握手型任务**：`jumpUrl` 指向 cmlive 直播/视频站（`v.cmcc-cs.cn`）或 `hlwyxhdhub` 活动页时，App 不调 `finishTask`，而是拿 `taskInfo.data.taskToken` 去目标站做 `getOneTaskInfo` → 停留 → `openFinish`，握手成功回主站领奖；两种握手复用同一份 mark 会话（JWT + `wx.10086.cn` Cookie），无需单独换票。
- **第三方 App 跳转类任务不做**：这类任务要在第三方 App 里完成广告回测（归因上报），脚本无法也不模拟真实 App 行为，一律计入跳过；付费订购、关注、助力、消费类同理。

### 养成游戏签到

`GET /sign/getSignInfo` 返回 `signBeginHour`（开放小时）与 `signDateList`（未来累进奖励），`GET /sign/doSign` 领取。断签会让 `cycleDay` 重置回 1，签到由每小时任务兜底。

### 每日奖励（三档）

`GET /index/getDailyReceiveTask` 返回三档，**共 750 饲料/天**：

| 档位 | 饲料 | 间隔 |
|---|---|---|
| 阶段一 | 150 | — |
| 阶段二 | 250 | 60 分钟 |
| 阶段三 | **350** | 60 分钟 |

判断依据为 `currentTask=true`（`taskStatus` 仅有 `RECEIVED` / `UN_DO`）。未到间隔返回 `1504`，控制台直接显示服务端返回的 `limitReceiveTime` 与 `surplusTime`。常规运行与每小时任务也会顺带领取已开放的「投喂累计奖励」（`getNextReceiveTask`）：`1503` 当日已领、`1600` 前置任务未完成（当天还没喂）都视为「无待领」，其它失败会打印 code/msg。

### 券来世界（`--coupon-world`）

养成任务 **id=24「APP首页访问活动」**，落地页为 `https://wap.fj.10086.cn/bass-feedPrizeH5/?ch=jituan_02`，每天一次，奖励 **500 饲料**。脚本会先 `GET` 一次券来世界页面，再调用 `POST /bass-cultivateGameServer/task/doTask/24`；在每小时轮询短路判断前会先检查该任务是否完成，避免被跳过。

### 福袋与喂养策略

- **福袋**：`GET /luckyBag/nearTrigger` → `{nextTriggerCount, currentFeedCount, needMoreFeeds}`，累计喂食达到门槛触发一次，门槛逐级递增（实测 300 → 500 → 800）。福袋开出的随机奖励目前接口不回传，脚本无法识别记账，需在 App 内查看。
- **喂养**：`GET /stage/batchFeed` 每次消耗 250 饲料、计 5 次喂食、阶段进度 +250；已接入 `doMeet` 轮次解锁（老号返回 `1606 非新人` 自动跳过）。新人号 `sign_info` 回 `1600 前置任务未完成` 时，脚本会自动 `getMeetTask` → 领取见面礼 `doMeet`，仍失败再补一次首次喂养 `stage/feed`（`2026-12-23` HAR 实测 0160：见面礼 +100 饲料、首次喂养 -50 饲料后签到恢复），不会对 `first=false` 或饲料不足的号乱喂。

在控制台「设置 → 自动策略」保存后（存盘于 `gui_data/policy.json`），由 `MobileDailyReward` 自动读取执行：

| 字段 | 含义 |
|---|---|
| `feed` / `feed_hour` | 每天在指定时间**之后**、且**该账号**三档饲料（150/250/350）全部领齐后一次性喂几轮（每轮 250 饲料，0 = 不喂）。**按账号判断**：某个号票失效或三档没领完，不影响其它号喂养；每号每天只喂一次（子进程确认真喂了才记，状态在 `gui_data/feed_state.json`） |
| `feed_all` | `true` = **喂到饲料用完**（按 `饲料 // 250` 自动算轮数，不足 250 自动停手），默认 `false` |
| `on_stage_full` | `stop` 停手 / `claim` 领本阶奖品后继续喂（`--auto-claim`）/ `continue` 放弃奖品直接升阶（`--continue-stage`，互斥） |
| `prize` | 领奖档位（`fee` / `flow` / `discount`），当前服务端均为权重随机开奖；六阶「换其他档位」接口暂未实现 |
| `tasks` / `fb_tasks` | 空报浏览类任务开关，默认 `false` |
| `luck` / `luck_tasks` | 是否自动抽完「优惠专区 · 天天大转盘」及是否先做加次数任务，默认均 `true`（「请好友帮忙」自己上报不加次数，默认跳过） |
| `xunbao` / `xunbao_tasks` | 是否自动投完「环闽寻宝记」骰子并开宝箱，及是否上报「参与天天大转盘」换骰子（好友助力永不代报），默认均 `true` |
| `coupon_world` | 是否每天做一次「券来世界」访问任务（500 饲料），默认 `true` |
| `sign_claim` | 全国签到后自动领取已达成的连签/累计签到奖励（如「5签5GB流量券」，不是空报），默认 `true`；保活任务不领 |

手动单号喂到用完：`python cmcc_fj.py --config configs_fj/3239.json --feed-all`（与 `--feed N` 互斥，可加 `--dry-run` 预览）。

### 到账台账（`gui_data/awards.json`）

脚本在**领到奖品那一刻**通过 `common.record_award()` 写入流水（同号同奖品同分钟内自动去重）。文件只保留最近 600 条（约 30 天）；工作台与 v3.3 台账由 `/api/state.v3` 的 `_v3_view()` 汇总（月包/券包/日包、大额/碎券、来源占比与单号小计），旧的 `_awards_view()` 仍供设置/汇总兼容：

| 字段 | 说明 |
|---|---|
| `at` / `account` / `source` | 到手时间、号码、来源（天天大转盘 / 养成领奖 / 每日签到） |
| `name` / `kind` | 奖品名；`flow` 流量 / `fee` 话费券 / `coupon` 折扣券 |
| `size_mb` | 流量折算 MB（1GB=1024MB），话费券为 0 |
| `need_recharge` | `true` = 需充值/满减才生效（如「充值9.9折券」），**界面不列入台账**，仅单独计数 |
| `url` | 兑换/领取链接 |
| `bucket` / `voucher`（v3 派生，不写回原文件） | 流量按名称归为 `month`（月包）/ `pack`（券包）/ `day`（日包），话费为 `fee`；`voucher` = 名称含「券」标为券类（手厅兑换状态未同步，不标「待兑」） |

### 流量银行

`POST /flowBank/doTask`，body `{appId, timestamp, taskId}`。`completeStatus`：0=未做（需请求两次 0→2→1）、2=进行中（一次）、1=已完成。内置 3.5~5.5 秒间隔以规避 `1006 操作太快` 频控。`taskCycle` 为 **1=每月一次，2=每周一次**，本地状态记在 `gui_data/flowbank_state.json`。

### 消消乐

逆向自 `assets/main/index.js`：`playEnd` 的 `gameLevel` / `score` 为本地 AES-CBC 加密（key=`8cc70bf2a955c6bf`、iv=`1692bc56e8b783f4`、ZeroPadding、前拼 9 位随机字母），`score` 为星级（0~3）。关卡每次现读 `indexInfo.gameLevel`（`--level` 仅作兜底）。

开启 `--tasks` 后：`taskType=2`（浏览/访问）先打开页面再 `doTask`，`taskType=3`（分享）直接 `doTask`，各 +200 金币；`taskType=1`（好友助力）支持自有账号互调 `help/{码}`（面板写「每天5次」，但同一对号每月只算一次，日额度只有换未配对的新号才用得掉；状态记在 `gui_data/xxl_assist_state.json`，本月号对用完后控制台明确提示）。拿到金币后自动将 `propType=12`（道具爱心）按 **200 金币/点**兑换体力（每日最多 20 次）。

三个限制：
1. 中奖由服务端抽奖池决定，与关卡/星级无关；「谢谢参与」会被过滤不记入台账。
2. 每天基础 5 点体力（`dayLimit=100` 为假上限），可用金币兑换补充；新号换完体力后当日可玩次数会**超过 5 局**，`--times 5` 是硬上限，加 `--auto-times`（策略 `xxl.auto_times=true`）就玩到体力/当日上限为止。`--times 0` 仍是「只做任务/兑换、不玩」。
3. 体力不足时部分接口返回 `-100`，不代表 token 失效；脚本遇「体力」关键词或关卡未推进会提前停止。

### 优惠专区抽奖与手气红包

三个接口均为 GET，只需 `appId` + `timestamp`，共用 `configs_fj/*.json` 的 `bearer_token`（无需额外抓包）：

```
GET /bass-preferentialAreaServer/luck/index              → 剩余次数 + taskList
GET /bass-preferentialAreaServer/luck/doTask/{type}/{id} → 完成任务
GET /bass-preferentialAreaServer/luck/join               → 抽奖
```

支持「中国移动APP中参与 / 浏览调研页面 / 逛移动爱购商城」等加次数任务，已完成（`complete:true`）会自动跳过；上报后次数没涨会提示「上报 N 个任务但抽奖次数未增加」。「请好友帮忙」必须由好友在微信小程序里真实助力才加次数，自己上报只回 `0000` 不涨次数，**默认跳过**（`--report-assist` 可强制上报）。`luck/index` 在 bearer 失效后仍会返回数据，所以脚本以 `qrySubscription` 的 `401` 判定凭证失效，只读检查也能发现。

**手气红包拆包（`cmcc_redpacket.py`）**：转盘抽中手气红包只是待分享状态，需分享给好友当日拆包双方才各得同等面值（每号每期仅限帮拆 1 次）。

> **前提**：每个「拆包号」需先用微信打开一次活动小程序并抓一次包（ProxyPin 抓 `wxAppletService/wx/code2session` 即可），拆包接口仅认**小程序渠道**签发的 bass token（APP token 会返回 `BASS-0001`）。分享码 `encodeJoinId` 每次现查现用，脚本默认 dry-run，实际拆包需加 `--go`（自动跳过自己的包）。接口细节见 [docs/bass.md](docs/bass.md#手气红包拆包2026-11-26-抓包实测脚本-cmcc_redpacketpy)。

### 环闽寻宝记（`cmcc_xunbao.py`）

活动页 `https://wap.fj.10086.cn/bass-activityH5/pages/nationalDay2026/index`，后端 `bass-commonAreaServer/H5Api/hmxb/*`（POST JSON，body 为 `appId` + `timestamp`）：

```
activity/status  activity/init   dice/balance   dice/roll
task/list        task/report     treasure/open  treasure/poolPreview
prize/list       prize/claim     assist/create  assist/detail  assist/do
```

注意事项：
1. **UA 必须带 App 标记** `leadeon/12.5.7/CMCCIT`（仅写 `leadeon/12` 会回 `2004 请前往中国移动App参与活动`）。
2. **活动期与结束自动跳过**：环闽寻宝记活动已延期至 **2027-03-31**（服务端 `endTime` 为 `20270331235959`）。每轮运行前先查 `activity/status`，活动结束后（已过 `endTime` 或接口回 `7013 本期活动已结束`）程序会自动整段跳过（含多号互助力），新一期上线后自动恢复，无需改开关。骰子当日清零；「打开消息提醒」与空报好友助力一律不代报（`SKIP_TASKS`）；支持 `--mutual-assist` 多号真实互点助力（每号每天最多助他人 3 次，会换不同号对把日额度用满；同一对号码每月限互相助力 1 次，日额度刷新也不会解开月限制；状态按「月 + 号对」记在 `gui_data/xunbao_assist_state.json`，本月已互助的号对直接跳过，服务端回 `-100 当月不可为同一人助力` 也记为已做；所有号对都用完时控制台明确提示「每日3次额度刷新也用不上」，不再静默跳过）；任一接口回 `401` 即判该号凭证失效并计入失败与提醒；「参与一起消消乐 / 参与天天大转盘」两个加骰子任务**按账号**判断，只有该号今天真玩成过消消乐（`gui_data/xxl_daily_state.json`）、本轮真抽过转盘才上报；「15元购10GB」等付费券包按 `common.PAY_WORDS` 归类为有门槛，不计入已得流量。

```bash
python cmcc_xunbao.py --dry-run          # 只查进度/骰子/任务/奖品
python cmcc_xunbao.py                    # 投掉现有骰子
python cmcc_xunbao.py --key 4167 --tasks  # 顺手上报大转盘任务换骰子
python cmcc_xunbao.py --mutual-assist    # 多号真实互点助力换骰子
python cmcc_xunbao.py --key 3239 --invite # 生成好友助力链接
```

---

## Token 获取与刷新

凭证等同账号钥匙，仅在个人电脑操作，切勿外传或上传网盘。

### 刷新 qwhdhub

1. 手机抓包，打开中国移动 App → 我的 → 签到领流量。
2. 在包里找到下面任一种**明文** qwhd 票据（文件导入和剪贴板粘贴都靠它，没有就不会写入）：
   - 首选 `appTokenLogin` 请求体的 `"token": "JSESSIONID=…; UID=…; ticketID=…"`；
   - App 已登录、没有触发 `appTokenLogin` 时，退而求其次看 `wx.10086.cn` 请求的 `x-token` 头，**值本身必须就是 `JSESSIONID=…` 票据**。如果 `x-token` 是密文（形如 `PgE96W5…` 的 base64 串），导入器不会识别，要先在 App 里退出该账号再重新登录、让 `appTokenLogin` 出现后重抓。
   - 账号归属由 `/qwhdhub/api/mark/user/info` 响应里的脱敏手机号（如 `138****3239`）确认。`QWHD_SESSION_TOKEN` 这类 H5 会话 Cookie 不是 `app_token`，不会被导入。
3. 导入方式二选一，走同一套校验，且都会立即实测登录一次，成功后才写入：
   - **文件**：控制台「自动化与设置 → HAR 导入工具」，直接选择或拖拽 `.har` 文件。
   - **剪贴板粘贴**：同一界面展开「没法传文件？直接粘贴 HAR 内容」，把**整份 HAR 文本**（以 `{"log"` 开头的完整 JSON，在抓包 App 里复制全文）粘进输入框，点「导入粘贴内容」。Docker / NAS / 手机浏览器没法传文件时用这个；只贴 Cookie / JSESSIONID 等零散字段不会接受。
   - **自动查找**：自动扫描项目目录 / 下载目录 / 微信接收目录，按时间顺序落地并避免旧票据覆盖新票据。**导入成功、或 HAR 里一个凭证都没有时自动删除原抓包文件**（含微信接收目录里的只读文件）；找到凭证但实测/写入失败、或文件解析失败时保留以便重试。

> **注意事项**：在 App 内切换账号会把该设备的本地会话覆盖成新号，旧票可能被服务端提前作废，多号尽量分设备登录、不要在同一个 App 里来回切。但**脚本侧不会因续期产生新会话**：`refreshSession` 实测不返回 Set-Cookie、`JSESSIONID` 不变，只是校验现有会话，多个号各自保存的配置互不干扰。手机号短信验证码登录（`cmcc_sms_login.py`）会在该账号配置的设备上产生一个**新会话**（真登录），同设备多号可能互踢，因此仍建议分设备。

### 短信验证码登录（过期后用，可同时刷新福建 BASS）

控制台图形入口：工作台过期/异常号码卡片点开右侧抽屉即可输入验证码登录（一次双出）；「工作台 → 凭证与账号」折叠区也提供页面级短信入口。发码 60 秒冷却、验证码不落盘不写日志。


2026-12-23 实测打通：`cmcc_sms_login.py` 走 App 原生短信登录域（`sendMsgLoginNew` → `uamthreenetworklogin/login`），登录成功拿到新的 `app_token`，并在刚登录的新鲜窗口内顺手换出福建 BASS Bearer（`openidAndUnionidCreate` → `getBigNetToken` → `loginByHangYan`）。

```bash
# 1) 发短信验证码（默认读 configs/<尾号>.json 里的手机号）
python cmcc_sms_login.py --config configs/3239.json --send
# 2) 输入验证码登录；--save 会先实测 refreshSession，通过后备份并写入 app_token；
#    若 configs_fj/<同名>.json 存在，还会验票后一并写入新的 BASS bearer_token
python cmcc_sms_login.py --config configs/3239.json --login --save
```

- 验证码在交互提示中无回显输入（`--code` 仅给脚本用），只在内存中使用，不写入磁盘、不写日志。
- **前提**：账号配置里已有 `device` 与 `xk`（即之前用 HAR 导入过）。首次录设备指纹、更新全球通 / 砍价 / COC 等独立凭证仍必须走 HAR。
- **BASS 窗口**：`getBigNetToken` 只认刚短信登录后的几分钟，`refreshSession` 不延长；若提示「请重新登录」或超过窗口，需要重新短信登录。`--no-bass` 可跳过。若全国票已更新、BASS 换票失败，控制台会显示「部分成功」并保留全国票据；`configs_fj/` 下没有同号配置时不算部分成功。
- 短信登录接口细节：`sendMsgLoginNew` 的 `cellNum` 是明文 11 位手机号；`uamthreenetworklogin/login` 的 `cellNum` 是 `base64(RSA_PKCS1v15("leadeon"+手机号+YYYYMMDDHHMMSS))`（172 字符，`libjni.so` 的 `rsa_s` 公钥，纯 Python 可复刻），外层 `x-qen=2` 标准 AES-CBC，**不需要 qen=14 / libnet.so**，无 Cookie 时 `x-sign` 用字面量 `null`。LN 登录域要求 `LegacyTLSAdapter`（Python 3.12/OpenSSL 3.2+）；`curl_cffi` 会在握手阶段被拒。
- 写入前会备份原文件（`*.bak-smslogin-<时间>`）；实测失败不会覆盖原配置。

### 实测踩坑与结论（短信 / BASS / 养成 / 台账）

- **BASS 换票链**：短信登录成功 → `openidAndUnionidCreate`（`{cellNum: 完整11位真号, appId:"3998516324156551"}`）拿新 `openId` → `getBigNetToken`（`sourceid:"028002"`, 同 `appId`, 页面 `url`, **`cellNum` 必须是完整 11 位真号，不能传脱敏号**）拿 42 位 `YZsidssolg…` SSO → `loginByHangYan`（`appId:26`, `timestamp`, 新 `openId`, SSO）换 36 位 BASS Bearer。实测登录后 +4/+12 分钟仍可换，+2.5 小时即使 `refreshSession` 一直成功也失败——**`refreshSession` 不能延长 `getBigNetToken` 的新鲜窗口**，必须登录成功立刻换。
- **登录域 110001 的旧误判**：曾以为 `110001 当前网络异常` 是 TLS/指纹问题；对照实测 `requests+LegacyTLSAdapter` 已能过 TLS 且 `curl_cffi` 会握手被拒，真正的卡点是手机号 RSA 加密与请求参数补齐。旧结论 `reqBody.cellNum` 要传脱敏号也是误读（HAR 90/95 解出的是完整 11 位真号）；传脱敏号只会回「请重新登录」。
- **同设备互踢**：短信验证码登录是**真登录**（新会话），同设备/同 `xk` 多号可能互踢；后端用 `/api/state.v3` 的 `device_group` / `xk_shared_with`（`xk_shared_with` 原本是 key，前端统一解析成手机号）做脱敏设备分组与互踢预警。`0160/4167/5056` 当前共用 iPhone11,6 与同一个 `xk`，`3239` 是独立 iPhone18,2；短信登录成功后同设备其他号会立即标「待复验」。
- **keepalive 与统计时间戳**：`refreshSession` 是滑动续期（间隔必须 ≤15 分钟，30 分钟踩线），但不返回新 Cookie、不改变 `JSESSIONID`；`--app-keepalive` 本身不更新 `stats.json` 的 `token_qwhd_at` / `last_run`，所以工作台可能显示「待复验」而 keepalive 仍报「会话仍有效」——以最近一次实际运行/日志为准，点「再查一次」或跑一次全国签到会刷新状态。App 内切号或重新登录仍会让旧 `app_token` 立即失效。
- **福建养成新人前置**：0160 这类新人号 `getSignInfo` 回 `1600 前置任务未完成` 不是票失效。实测流程：`getMeetTask` 显示 `first=true` 且有「见面礼」`COMPLETED` → `doMeet` 领取（+100 饲料，解锁第一轮）→ 首次 `stage/feed`（-50 饲料，`first` true→false）→ `sign_info` 恢复 `0000`。脚本只在仍回 1600 时做这两步，`first=false` 或饲料 <50 不乱喂；老号 `getMeetTask` 回 `1606 非新人` 自动跳过。
- **到账台账口径**：`gui_data/awards.json` 只保留最近 600 条（约 30 天），界面写「近 600 条」不是完整历史；已删配置的历史号码仍留在流水里，月度总数与「全部号码」小计必须按流水统计（不能只按当前配置号求和，否则对不上），旧流水里的 4 位裸尾号会按同尾号唯一完整号归并。`common.load_awards()` 会按最新规则重判：付费/有门槛券、话费手气红包与旧的「需激活」记录被剔除；v1.8.0 起新领到的「需激活」奖会自动激活，激活成功后才入账。分类只按名称可确定的信息：流量拆 **月包 / 券包 / 日包**，话费拆 **大额 ≥¥1 / 碎券**，名称含「券」标 **券类**、否则 **直充包**；手厅兑换状态没有同步接口，**不要写「待兑」**。
- **前端 v3.3 口径**：8 页旧入口统一映射到四页；工作台 4 格 KPI、单号卡片、抽屉、台账小计都读 `/api/state.v3`（老后端缺 `v3` 时前端用 `awards.recent` 近似兜底）。台账默认**仅本月 + 按天/号/来源合并**，可切近 600 条/逐条；台账小计按流水现算，保证「全部号码」与顶部 KPI 对平；来源占比条随单号联动。旧 8 页测试与 `tests/browser_smoke.py` 选择器已同步到四页结构。

> **多号正确姿势**（2026-12-09，23:30 定稿）：一次抓包 → 导入时自动提取共享的 `xk` 与设备指纹 → 每个号各自导入自己的 `app_token` → 每 **15 分钟**跑一次 `--app-keepalive`。票只要不空过 30 分钟就一直活着，全程不用开 App，也就没有切号顶号。

### 号码地区与地区活动

每个号的省份和地市（如「福建·漳州」）在导入抓包时自动识别，来源是抓包里 App 自己发出的 `appTokenLogin`（`provinceCode` / `cityCode`）或 `refreshSession`（`prov` / `city`）请求；只抓到续期请求、没有新票据时也会补上地区。控制台工作台 → 折叠的「凭证与账号」账号表与账号卡片/抽屉都有「地区」信息，鼠标停在上面能看到该号能参加的本地活动。手动填配置时 `province_code` / `city_code` 留空即可，没识别的号显示「未识别」，**不再默认成某个省**（以前全国签到默认湖南 731/0731、导入默认漳州 591/0596）。

活动面向哪里登记在 `region.py` 的 `ACTIVITIES` 表里：全国活动所有号都跑；福建活动（BASS、砍价、天天打卡、优惠专区、消消乐、环闽寻宝）只跑福建号；地市活动（目前是漳州翻卡）只跑该地市的号。`run_all.py` 按这张表给每个平台挑账号，地区对不上的号会打一行「跳过」说明。地区还没识别的号：全国和全省活动照常尝试，交给服务端判断；地市活动在自动运行时不盲试，导入一次该号的抓包、识别出地区后自动加入（手动单独跑脚本仍会尝试）。

漳州翻卡已接入自动运行：一键签到和晨间任务（`run_all.py`，默认 `--platform all`）会对识别为漳州（0596）的号顺带查机会、有机会就抽，中奖自动入账；也可以 `python run_all.py --platform zhangzhou` 单独跑。活动在表里登记了结束日期（`ends`，2026-12-31），过了这天整个平台自动不跑。

以后接新的地市活动，在表里加一行（有结束日期就填 `ends`）、再写活动脚本并在 `run_all.PLATFORMS` 登记即可。

### 策略包（联网更新活动配置）

活动的开关、起止日期、适用地区和少数登记过的参数（如漳州翻卡的活动页地址）可以发一个**签了名的策略包**来改，不用重新发 exe：配置发布公钥后，程序运行 `run_all.py` 时最多每 6 小时从仓库拉取一次 `strategy/pack.json`，验签通过才替换本地那份；拉不到、签名不对、版本比本地旧都继续用上次的，一份都没有就用内置登记表。包里只有数据，程序不执行包里的任何东西，全新逻辑的活动还是要发新版。从 v1.7.0 起内置发布公钥。以后活动开关、日期、地区和已支持参数的小改走策略包，不单独发新版；新增功能、关键修复或兼容性变动仍会发布新版。生成密钥、签名和发布步骤见 [docs/strategy.md](docs/strategy.md)。

### 全国评价送流量（实验功能）

先只读检查，不提交评分、不抽奖：

```bash
python cmcc_satisfaction.py --config config.json --dry-run
```

未显式指定凭证时，脚本按配置里的手机号匹配同号 `configs_fj/` 里的 BASS 凭证；没有匹配项才回退到旧活动配置或指定的 HAR。只读查询返回「未评价」不代表凭证有效：活动可能对失效凭证返回匿名状态。遇到 HTTP 401，请先在官方 App 确认该账号的登录状态。

### 刷新 BASS

**首选：短信验证码登录双出**（见上文）。只要该号有全国配置（`device` + `xk`），工作台点号码卡打开抽屉发码登录，在刚登录的新鲜窗口内会顺带换出 BASS Bearer 并写入 `configs_fj/<尾号>.json`；窗口错过会显示「部分成功」，重登一次或走 HAR 兜底即可。

**HAR 兜底**：抓包任意 `wap.fj.10086.cn` 请求的 `Authorization: Bearer <36位UUID>`，用 HAR 导入会自动按手机号归入 `configs_fj/<尾号>.json`。这是**账号级 BASS 平台票，跨活动通用**——灵宠、环闽寻宝、周三充值、满意度2026 共用一个 Bearer，不必从某个活动单独抓。

**免抓包路线**（需手机蜂窝网络，不可用 WiFi）：

```bash
pkg install python && pip install requests
python pull_token_phone.py --save     # Android Termux
```

原理为 `pageInit → getMobile → getSign → getToken → validateToken`（本机号码一键登录），PC 端会返回 `网关未插入手机号`。iPhone 可使用 `pull_token_iphone.js`。该链路换出的是 BASS 平台凭证，不适用于 qwhdhub。

---

## 设置与推送

### 设置页（`gui_data/settings.json` / `gui_data/policy.json` / `gui_data/mail_settings.json`）

- **推送设置**：统一配置 Bark / Server酱 / PushPlus，可发测试消息。
- **邮箱收 HAR**：配置邮箱、IMAP 授权码与允许发件人，每 10 分钟检查一次。仅在「凭证失效且当天任务未完成」时连邮箱；收到 `.har` 附件自动导入并推送结果，且仅在报告确认「实测成功」时自动补跑当天签到。支持 QQ / 139 / 163 邮箱授权码（139 授权码有效期 90 天；**Gmail 已转向 OAuth2，不支持密码方式**）。
- **自动策略**：集中管理喂养、领奖档位、转盘/寻宝/券来世界、消消乐与秒杀参数，修改后即时生效。
- **任务限时**：控制台手动任务的每个步骤默认最长跑 6 小时，卡死会自动停止并记失败；启动控制台前设环境变量 `CMCC_TASK_STEP_TIMEOUT_SECONDS` 可调整（秒，`0` = 不限时）。等待开抢的秒杀命令不受此限。

### 今日战报与失败推送

- **今日战报**：有真实收获或跑完非只读任务时推送一次汇总（20 小时内不重复），仅显示账号尾号；话费型手气红包、话费加赠券、付费券包及有门槛券不计入到手流量。
- **失败推送去重**：凭证过期类错误合并为一条（12 小时内不重复），其余失败汇总为一条（20 小时内不重复）；批量运行时子脚本通知由 `CMCC_NOTIFY_BATCH=1` 抑制，状态通过 `file_lock` 原子写入 `gui_data/notify_state.json`。
- **安全校验**：自定义推送 URL 强制防 SSRF 校验（拦截内网与回环 IP），并校验 HTTP 状态码与业务返回码。

| 通道 | 填写内容 | 获取方式 |
|---|---|---|
| Bark | 推送地址，如 `https://api.day.app/你的key` | Bark App |
| Server酱 | SendKey（字母数字） | `sct.ftqq.com` |
| PushPlus | 32 位十六进制令牌 | `pushplus.plus`「我的令牌」 |

优先级：**环境变量**（`CMCC_BARK_URL` / `CMCC_SERVERCHAN_SENDKEY` / `CMCC_PUSHPLUS_TOKEN`）> **设置页** > **单账号配置**。

---

## 安全与性质说明

- `configs/`、`configs_fj/` 包含账号凭证，**切勿外传**；控制台默认仅监听 `127.0.0.1`，非回环监听必须配置 Bearer token（`CMCC_DASH_TOKEN` 或 `CMCC_DASH_TOKEN_FILE`）并校验显式 Host/Origin 白名单，未配置认证拒绝启动（详见 [docs/README_PLATFORMS.md](docs/README_PLATFORMS.md#4-远程控制台安全)）。
- **不要使用 GitHub Actions 运行签到任务**（避免将个人凭证上传至第三方环境）。
- **空报浏览**（`--tasks` / `--fb-tasks` / 抽奖 `doTask`）属跳过真实浏览的上报行为，默认不勾选，界面带 ⚠ 提示。
- **消消乐**：模拟通关成绩上报，与签到主流程独立。
- **安全警示**：曾逆向过的「省钱宝」外挂申请 `READ_SMS`（可读取银行验证码）且走明文 HTTP，切勿安装。
- 本项目仅供学习交流，使用前请自行确认是否符合运营商服务条款。

---

## 已知限制

- qwhdhub 的 `app_token` 本质为中国移动 App 主站会话 Cookie，寿命随机（10 分钟 ~ 11 小时不等），`jwtToken` 无法单独续期（2026-12-04 复测）；可由 `refreshSession` 每 15 分钟滑动续期，过期可用短信验证码登录双出重新获取，或抓包导入。
- 活动会话 `QWHD_SESSION_TOKEN` 标称 `Max-Age=1800`（30 分钟），但响应每次重发同一个值、服务端 TTL 实测长于 30 分钟（22:22 签发、22:54 仍可用）；不要仅按 30 分钟判断它已过期。
- BASS 是目前最稳定的凭证（实测存活 ≥20.6 小时，仍会过期），目前仅适配福建站（`wap.fj.10086.cn`）；过期可用短信登录新鲜窗口双出刷新（`getBigNetToken` 窗口仅几分钟，`refreshSession` 不延长），或 HAR 导入。
- 打包成 onefile exe 后，所有数据路径统一通过 `common.app_base()` 指向 exe 所在目录（避免写入 `_MEIxxxx` 临时目录导致重启丢失）。
- BASS 签到在凌晨返回 `1502 未到可签到时间` 属正常；每日奖励三档间隔 60 分钟，未启用 `MobileDailyReward` 只能领到第一档；自动喂养需等三档领齐（约 3 小时）后统一执行。
- 消消乐每天约 5 点基础体力，中奖概率低。
- 拓展活动由 `MobileMorning`（11:40）每日运行：周六游戏中心全周可抽（10 币/次，31 天周期清零），追剧领福利仅周日开放抽奖（其余日子攒次数），全民掼蛋挑战赛任务与抽奖均自动完成；遇到「未中奖」会继续抽完剩余次数，同次中多张相同奖品逐张记账。
- 周三充值日（`cmcc_wed.py`）的签到打卡已用有效票据实测：`querySignActInfo` 查当日签到态，未签则上报 `signFinishTask({"taskId":"llym"})`（「浏览签到活动页面」），回读确认；偶发 `160030 网络异常` 会重试。邀请助力、真实充值一律不代做；秒杀抽奖的 `constId` 由前端现场生成、来源未确认，暂不自动化。
- 秒杀 12:00 场次限流严重且库存通常只有 1 份，依赖 11:54 建立的新会话与有效 `app_token`。

---

## 目录结构

```
.
├── 签到领福利.exe          桌面版入口（用 build_exe.bat 构建，不入库）
├── run_gui.bat             无 exe 时用浏览器打开控制台（跑 python dashboard.py）
├── run_morning.bat         晨间一站式（11:40：签到+消消乐+拓展+豆苗+领券+秒杀）
├── run_daily_reward.bat    定时领每日奖励（每小时，BASS 三档间隔 60 分钟）
├── run_mail_watch.bat      定时查收邮箱 HAR 附件并自动导入（每 10 分钟）
├── run_hidden.py           无窗口启动器（计划任务用它跑 bat，不再闪黑窗口）
├── common.py               共用基础设施：原子写、文件锁、通知、会话、接口调用、日志轮转
├── features.py             开发中功能清单与 CMCC_ENABLE_WIP 显式启用开关
├── webauth.py              非回环绑定认证：Bearer token、Host/Origin 白名单校验
├── cmcc_platform/          跨平台适配层（paths / process / scheduler / docker_runner）
├── disk_imports.py         冻结环境下优先从磁盘加载项目 .py 模块
├── run_all.py              批量调度（多账号并发、失败推送、日志轮转）
├── cmcc_sign.py            qwhdhub 签到（全国）
├── cmcc_qqt.py             全球通签到/补签（qqt.cmicrwx.cn，access_token Cookie）
├── cmcc_satisfaction.py    全国满意度2026 评价送流量（点引导 → 评分 → 抽奖 → 入账）
├── qqt_endpoints.py        全球通接口台账：已实现 / 需蜂窝网络 / 需 root 手机逆向 / 走不通
├── cmcc_extra.py           qwhdhub 拓展活动模块
├── cmcc_bill26.py          2026年度通信人设（hlwyxhdhub bill26 抽奖）
├── cmcc_bill26_match.py    2026年度通信人设多号互填暗号（reportId）
├── cmcc_lingxi.py          灵犀福利官每日打卡
├── cmcc_fj.py              BASS 签到 + 喂养 + 每日奖励 + 流量银行 + 福袋（新人前置见面礼/首次喂养自动解锁）
├── cmcc_sms_login.py       App 原生短信验证码登录（一次双出全国 app_token + 福建 BASS Bearer）
├── cmcc_xiaoxiaole.py      消消乐
├── cmcc_luck.py            优惠专区转盘抽奖（加次数任务 + 抽完次数）
├── cmcc_redpacket.py       优惠专区手气红包查分享码与小程序渠道拆包
├── cmcc_xunbao.py          环闽寻宝记（投骰子、开宝箱、奖品领取）
├── cmcc_seckill.py         签到有礼每周秒杀（12:00 抢话费券）
├── cmcc_wed.py             周三充值日（拼图任务、抽奖、集齐领券）
├── cmcc_coc.py             COC 幸运三日签（app_token 换 token）；COC 7日打卡（dailyLoginEvent，未验证，不入每日任务）
├── coc_crypto.py           COC 加密：纯 Python aurora（AES+RSA）与 wasm roto() 的 Node 桥
├── cmcc_cut.py             福建砍价 / 互助（imgCode 为 AES-CBC）
├── cmcc_zhangzhou.py       漳州专属翻卡抽奖
├── cmcc_fj_clock.py        福建天天打卡（checkOpen → doClockIn → 回读，领未领取卡券）
├── har_import.py           从 HAR 提取 qwhdhub + BASS 凭证并写配置
├── region.py               号码地区识别（省份 / 地市）与活动适用地区登记表
├── strategy.py             策略包：联网拉取、验签、覆盖活动登记表（tools/strategy_pack.py 签名发布）
├── mail_watch.py           邮箱收 HAR 附件并自动导入与补跑
├── dashboard.py            图形控制台后端（HTTP API + 任务调度）
├── static/                 控制台前端静态资源（打包时由 spec 的 datas 整体带上）
│   ├── index.html          主页面（深色/浅色、外观设置弹层、子标签页、表单脏状态提示）
│   ├── app.css             样式与主题变量（rem 缩放、骨架屏、状态徽章、响应式输入网格）
│   ├── app.js              入口与路由、分片脏渲染、统一轮询与集中式事件委托
│   └── js/                 原生 ES Modules 业务模块
│       ├── core.js         共享状态、SafeHtml 默认转义模板、弹层/气泡、缩放与深浅色主题
│       ├── dash.js         v3.3 工作台（4 格 KPI、号码卡、右侧抽屉）、v3 数据归一、到账台账与运行记录
│       ├── activities.js   活动中心子 Tab、账号弹窗/聚合账号表、短信登录弹窗、大转盘/寻宝/流量银行/秒杀面板
│       ├── ops.js          计划任务列表与弹窗日志、配置脏状态追踪、HAR 导入
│       ├── runner.js       各活动手动执行入口与结构化输出捕获（CAP）
│       ├── logs.js         实时日志过滤、复制与迷你抽屉
│       └── update.js       版本显示与 GitHub Releases 更新检测
├── app_desktop.py          桌面版入口（pywebview 原生窗口 + --run-script 调度）
├── headless.py             无头 Web 控制台入口（Linux / Docker 使用）
├── Dockerfile              多架构无头镜像定义（linux/amd64、linux/arm64）
├── docker-compose.yml      容器编排（dashboard + scheduler 共享 /data）
├── packaging/              跨平台打包脚本与配置（macos/ .app+DMG；linux/ onedir+systemd）
├── tools/                  版本校验（check_version.py）等工程脚本
├── pull_token_phone.py     手机一键登录换 BASS token（免抓包）
├── pull_token_iphone.js    同上，iPhone Scriptable 版
├── probe_fj.py             只读探测 BASS 接口
├── config.example.json     qwhdhub 配置模板
├── config_fj.example.json  BASS 配置模板
├── eslint.config.mjs       前端 ESLint 9 规则（ESM、安全模板与样式约束）
├── package.json            前端 lint:js / test:js 脚本与开发依赖
├── tests/                  单元、回归与前端行为测试（含 tests/frontend/，全部用假响应）
├── docs/                   接口文档、多平台部署指南（platform/）与发布流程（release/）
├── configs/                真实 qwhdhub 配置（不入库）
├── configs_fj/             真实 BASS 配置（不入库）
├── gui_data/               运行状态与统计（不入库）
└── logs/                   运行日志（不入库）
```

---

## 常用参数

```bash
python run_all.py --xxl                                         # 全部 + 消消乐
python run_all.py --platform bass --dry-run                     # 仅 BASS 只读检查
python run_all.py --log logs/daily.log                          # 同时写入按天轮转日志
python cmcc_fj.py --config configs_fj/3239.json --claim          # 领阶段奖励
python cmcc_fj.py --config configs_fj/3239.json --feed 3         # 喂养 3 次（每次 250 饲料）
python cmcc_fj.py --config configs_fj/3239.json --fb-tasks       # 流量银行任务（按周期门控）
python cmcc_fj.py --config configs_fj/3239.json --fb-tasks --fb-all  # 忽略周期强制尝试
python cmcc_luck.py --key 4167 --dry-run                         # 抽奖：只查次数
python cmcc_luck.py --key 4167                                   # 刷任务时默认跳过「请好友帮忙」
python cmcc_redpacket.py --mine --har 我的APP包.har             # 列我抽到的手气红包与实时分享码
python cmcc_redpacket.py --har 拆包号的小程序包.har --go        # 真拆别人的红包（不可逆）
python cmcc_xiaoxiaole.py --config configs_fj/3239.json --detect-level --times 5
```

---

## 数据与接口文档

### 本地运行数据

| 文件 | 内容 |
|---|---|
| `gui_data/stats.json` | 累计流量/任务数、近 7 天记录、token 状态 |
| `gui_data/daily_state.json` | 每日三档奖励、连续签到状态、福袋进度 |
| `gui_data/flowbank_state.json` | 流量银行任务周期与上次完成时间（显示时优先用只读接口实时回查，查不到会标注记录日期） |
| `gui_data/feed_state.json` | 各账号当天是否已自动喂养 |
| `gui_data/xxl_daily_state.json` | 当天真正玩成过消消乐的账号（寻宝按号上报「参与消消乐」用） |
| `gui_data/xxl_state.json` | 各账号消消乐剩余体力、今日通关、当前关卡与近期明细 |
| `gui_data/luck_state.json` | 抽奖次数与中奖记录 |
| `gui_data/runs.json` | 运行次数、成功率、机器工时 |
| `logs/daily.log` | 定时任务日志（按天轮转，保留 7 天） |

> 统计口径：流量只计入**带 MB/GB 的奖品**（话费券不计入）；喂养单列 `feeds`。

### 文档索引（[docs/](docs/)）

- **多平台与发布**：[docs/README_PLATFORMS.md](docs/README_PLATFORMS.md)（多平台安装、远程安全与验证清单） · [docs/CONTRIBUTING_PLATFORM.md](docs/CONTRIBUTING_PLATFORM.md)（适配层契约） · [docs/release/RELEASING.md](docs/release/RELEASING.md)（多平台发布与人工审批流程）
- [docs/qwhdhub.md](docs/qwhdhub.md) —— 全国签到平台端点与凭证获取
- [docs/bass.md](docs/bass.md) —— 福建站养成游戏、流量银行、抽奖、消消乐、手气红包拆包（含 APP / 小程序双 token 分工与实测失败码）
- [docs/seckill.md](docs/seckill.md) —— 每周秒杀接口细节
- [docs/wedrecharge.md](docs/wedrecharge.md) —— 周三充值日（独立活动，含服务器时间戳）

---

## 开发与测试

```bash
pip install -r requirements-dev.txt         # 运行依赖 + pytest / pyyaml / ruff / pytest-cov
python -m pytest -q                          # 1000+ 用例，覆盖业务、多平台适配、安全与界面
ruff check .                                 # Python 代码检查（规则见 pyproject.toml）
npm ci && npm run lint:js && npm run test:js # 前端 ESLint 规则检查 + jsdom 行为测试
python tests/browser_smoke.py                # 可选：真实浏览器冒烟（需 playwright）
```

所有单元测试均使用临时目录与假响应，**不读取 `configs/`、不发起任何真实网络请求**。`tests/_guard.py` 通过审计钩子硬性禁止测试写入真实的 `gui_data/`、`configs/`、`configs_fj/` 与凭证缓存，任何遗漏都会直接报错。仓库配置了仅用于测试和构建产物的 GitHub Actions：

- `.github/workflows/tests.yml`：单元测试覆盖 Windows / Linux（x64、arm64）/ macOS（arm64、x86_64）共 5 个 runner × Python 3.9/3.12，另设 `ruff` 代码检查与 `js-lint` 前端 ESLint + 行为测试 job。
- `.github/workflows/release.yml`：构建 Windows x64、macOS arm64/x86_64、Linux x64/arm64 产物与 Docker 多架构镜像并生成 `SHA256SUMS.txt`；默认仅上传 artifact，正式发布需手动勾选并经 `release` environment 人工审批（详见 [docs/release/RELEASING.md](docs/release/RELEASING.md)）。

- `tests/test_regressions.py`：覆盖真实修复过的回归缺陷（保活参数丢失、消消乐退出码、HAR 签发时刻跨号污染、并发写状态冲突、路径穿越与跨站请求、冻结态计划任务解释器、停止按钮终止孙子进程、首屏阻塞、全新安装建号等）。
- `tests/test_ui.py`：守卫前端界面契约（中文标题、待办条、真实任务状态、不暴露命令行参数、消消乐默认不勾、忙时按钮置灰、ES 模块分层与 `data-act` 委托完整性、无内联事件与裸 HTML 拼接、`rem` 缩放与外观弹层契约等）。
- `tests/frontend/ui.test.mjs`、`tests/frontend/sms_login_dash.test.mjs`、`tests/frontend/v3_workspace.test.mjs`：基于 `node:test` + `jsdom` 的前端行为测试（四页切换、v3 指标/卡片/抽屉/台账合并与历史号码对账、短信双出与部分成功、确认弹窗与接口载荷、表单脏状态、日志过滤、忙态置灰、主题缩放与 XSS 转义）。

三个测试文件均支持直接独立运行（如 `python tests/test_smoke.py`）。

---

## 相关项目

- [yupaiLy/cmcc-auto-checkin](https://github.com/yupaiLy/cmcc-auto-checkin) —— 同为中国移动签到自动化的开源项目，按省份分目录组织，本项目 qwhdhub 部分思路与其相近，在此致谢。

## License

MIT
