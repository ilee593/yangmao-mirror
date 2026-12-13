# 华住会自动签到脚本 (Python)

[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL-3.0-green.svg)](https://opensource.org/licenses/GPL-3.0)

华住会 App / 微信小程序每日签到 + 积分与连签天数查询，支持青龙面板、Bark、PushPlus 通知。

---

## 🔐 2026-12 风控说明（必读）

华住给签到接口加了风控。签到不再是「一个 GET 就完事」，而是四步（均取自官方 H5 `hzapp-signinfe` 的实现）：

| 步骤 | 请求 | 说明 |
|---|---|---|
| 1 | `GET /game/sign_in?date=<epoch>&deviceToken=<TDID>` | `businessCode`：`1000` 成功 / `5004` 今日已签 / `9002` 设备指纹被拦 / `9000` 需要极验（`content.riskResult.requestId`） |
| 2 | `POST /risk/verify/api/riskAuth/init` | body `{supplierType:"geetest", scene:"risk_member_clock_in", requestId, appId:"common-risk"}` → `content.geetestInitDto.{gt, challenge}` |
| 3 | 极验 v3（`product=bind`） | **人工完成**：脚本起一个本地辅助页，你在浏览器里点一下 |
| 4 | `GET /game/sign_in` 再带 `challengeType=GEETEST&supplierType=geetest3&requestId&deviceToken&geetestResult.geetestChallenge/Validate/Seccode` | 提交签到 |

旧备用通道 `hweb-mbf.huazhu.com/api/signIn` 已彻底下线，脚本已移除。

**脚本做什么 / 不做什么**

- ✅ 1、2、4 步全自动（纯 HTTP）。
- ✅ `deviceToken` 由**华住官方 TDID SDK**（`res-pub.huazhu.com/jssdk/TDID-2.1.4-private.js`，参数与官方页面一致：`channel=105962` / `apiUrl=https://turing.huazhu.com` / `appid=bdfdcb60806149a547`）**在你自己的浏览器里生成**，拿到后持久化复用。
- ✅ 极验由**你本人**完成，脚本只负责取参数、拼请求、提交结果。
- ❌ 不破解验证码、不伪造设备指纹、不绕过风控。

**能不能完全无人值守？** 取决于华住风控在一次成功验证后是否信任该 `deviceToken`：
信任 → 之后每天第 1 步直接 `1000`，全自动；不信任 → 每天需要你点一次验证码。
两种情况脚本都能跑，不用改代码。

---

## 🌟 功能特性

- **纯 HTTP 驱动**：签到请求全部走 `appgw.huazhu.com`，无需模拟器 / ADB / 常驻 App。
- **风控链路完整实现**：deviceToken 携带、`riskAuth/init` 初始化极验、极验结果回填提交，遇到 `9002` / `9000` 自动进入对应流程。
- **本地辅助页**：`/tdid` 取 deviceToken、`/solve` 过极验，URL 带随机 key，可推送 Bark / 青龙通知，手机点开即可。
- **状态查询**：`--check` 查询会员总积分与今年累计签到天数。
- **智能凭据识别**：支持纯 token、Cookie（`userToken=xxxx; ...`）、URL、请求头多种形式。
- **滑动续期 + 重试**：服务端下发新 `userToken` 自动保存；遇 429 / 5xx 读 `Retry-After` 退避重试。
- **多渠道推送**：青龙统一通知（`notify.py`）、Bark（iOS）、PushPlus（微信）。

---

## 🔑 凭据获取

### 1. `userToken`（必需）

1. 手机装抓包工具（iOS：Stream / Reqable / Thor；Android：Reqable / HttpCanary）。
2. 打开华住会 App → 「会员」/「签到」页面。
3. 过滤 `huazhu.com`，在任意请求的请求头里找 `Cookie: userToken=xxxx`（或 `User-Token: xxxx`）。
4. 复制 `userToken=` 后面的值（整段 Cookie 复制也行，脚本会自动提纯）。

### 2. `deviceToken`（同盾设备指纹，自动获取）

不用手动抓。首次运行（或被 `9002` 拦截）时脚本会打印并推送一个辅助页地址：

```text
🔑 缺少 deviceToken（同盾设备指纹），请在浏览器打开以下地址获取：
   http://127.0.0.1:8765/tdid?k=xxxxxxxx
   http://192.168.x.x:8765/tdid?k=xxxxxxxx
```

浏览器打开 → 页面加载官方 TDID SDK 生成指纹 → 自动回传给脚本 → 脚本写入 `device_token_file`（权限 `600`）并继续签到。

也可以提前单独获取：

```bash
python3 huazhu/daily.py --get-device-token
```

手动兜底：浏览器打开 <https://cdn.huazhu.com/hzapp-signinfe/>（先在控制台 `document.cookie="userToken=你的token; domain=.huazhu.com; path=/"`），等页面加载完后控制台执行 `window.deviceToken`，把值填进 `device_token` 或 `HZ_DEVICE_TOKEN`。

---

## ⚙️ 配置说明

### 方式 A：本地配置文件

```bash
cp huazhu/config.example.yaml huazhu/config.yaml
```

```yaml
accounts:
  - name: "主号"
    token: "你的_userToken"

device_token: ""          # 留空则自动获取并持久化
helper:
  host: "0.0.0.0"         # 只本机访问就填 127.0.0.1
  port: 8765
  wait_seconds: 300
```

### 方式 B：青龙面板环境变量

| 变量名 | 说明 | 示例 |
|---|---|---|
| `HZ_TOKEN` | 必填，`userToken`（多账号 `&` 或换行分隔） | `abc123&def456` |
| `HUAZHU_ACCOUNTS` | 可选，JSON 多账号 | `[{"name":"主号","token":"xxx"}]` |
| `HZ_DEVICE_TOKEN` | 可选，同盾 deviceToken（不填自动获取并持久化） | `tdid-xxxx` |
| `HZ_DEVICE_TOKEN_FILE` | 可选，deviceToken 持久化路径 | `/ql/data/huazhu/device_token.txt` |
| `HZ_SERVE_HOST` | 可选，辅助页监听地址（默认 `0.0.0.0`） | `127.0.0.1` |
| `HZ_SERVE_PORT` | 可选，辅助页端口（默认 `8765`，占用顺延） | `8765` |
| `HZ_GEETEST_WAIT` | 可选，等待人工完成的最长秒数（默认 `300`） | `300` |
| `RANDOM_DELAY` | 可选，青龙运行前随机错峰上限秒数 | `300` |
| `RETRY_TIMES` / `RETRY_DELAY` | 可选，429/5xx 重试次数与基础间隔 | `3` / `30` |

> 通知：青龙环境下无需单独配 Bark / PushPlus，脚本自动调 `notify.py`。
> 辅助页默认监听 `0.0.0.0`（方便手机在同一局域网打开），URL 里带一次性随机 key；只本机用就设 `HZ_SERVE_HOST=127.0.0.1`。

---

## 🚀 运行方法

```bash
pip install -r huazhu/requirements.txt

# 1. 默认签到（青龙推荐，无需参数）
task huazhu/daily.py
python3 huazhu/daily.py

# 2. 只查积分 / 连签天数，不签到
python3 huazhu/daily.py --check

# 3. 只获取并保存 deviceToken
python3 huazhu/daily.py --get-device-token

# 4. 零成本自检（不签到）：验证 deviceToken 辅助页 + riskAuth/init + 极验辅助页
python3 huazhu/daily.py --selftest

# 4. 常驻后台每天定时（无青龙的 VPS）
python3 huazhu/daily.py --loop

# 5. 调试日志（打印 sign_in / riskAuth / sign_header 原始响应）
python3 huazhu/daily.py --debug
```

青龙任务建议：`15 8 * * *`，命令 `task huazhu/daily.py`。

---

## 🔄 一次完整签到会经历什么

```text
👤 正在执行账号: 【iPhone】
  🔑 凭据校验: 有效 (Token: 67f6***2268)
  📡 正在请求官方签到通道 (appgw)...
  🧬 设备指纹: 已携带 deviceToken (tdid-12***)
  ↩️ 首次请求: 需要图形验证码 (9000) ❌
  🛡️ 风控会话 requestId=8f2c1a3b9d***，正在初始化极验...
  🧩 需要人工完成极验验证码，请在浏览器打开以下地址：
     http://192.168.3.10:8765/solve?k=...&gt=...&challenge=...
  ✅ 已拿到极验结果，正在提交签到...
  ↩️ 提交结果: 签到成功 🎉
  💰 会员总积分: 101,256
  📅 今年累计签到: 38 天
```

---

## ❓ 常见问题 (FAQ)

### Q1：`userToken` 会过期吗？
通常数周到数月。失效时脚本报「凭据已失效 (Token Expired)」并推送提醒，重新抓一次即可。

### Q2：日志报「被设备指纹风控拦截 (9002)」？
没带 `deviceToken`，或带的那个被风控拒了。脚本会自动起辅助页让你重新获取；仍然 9002 说明该设备/网络环境被华住限制，换浏览器或网络再试。

### Q3：每天都弹极验，是不是没救了？
不一定。第一次成功验证后，华住风控可能把该 `deviceToken` 记为可信设备，之后第 1 步直接成功。脚本会把 token 持久化在 `device_token_file`，每天复用，别删。

### Q4：极验辅助页打不开 / 加载失败？
- 页面要能访问 `static.geetest.com` 和 `res-pub.huazhu.com`。
- 手机访问时确认和脚本在同一局域网，且 `HZ_SERVE_HOST=0.0.0.0`。
- 端口被占用会自动顺延，以日志里打印的地址为准。

### Q5：只想查状态，不想触发签到？
命令加 `--check`，只请求 `appgw.huazhu.com/game/sign_header`。

### Q6：`deviceToken` 存在哪、会不会泄露？
本地 `huazhu/state/device_token.txt`，青龙 `/ql/data/huazhu/device_token.txt`，权限 `600`，已在 `.gitignore` 里。它是设备指纹不是账号密码，但也不建议公开分享。
