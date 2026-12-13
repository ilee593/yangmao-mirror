# WorkBuddy 每日签到 + 成长中心

[← 返回脚本总览](../README.md)

WorkBuddy 桌面端（`copilot.tencent.com`）的**每日签到领积分** + **成长中心**自动化：
签到 → 查积分余额 → 领 Buddy 旅行礼物 → 派 Buddy 出发 → 开盲盒 → 领任务奖励，
并在 Token 即将过期时在通知里提醒更新。

纯协议，只代替手指点按钮，不伪造任何数据。

> 接口取自桌面端逆向，**非官方**，随时可能变动且不另行通知，使用风险自负。
> `token` / `uid` 是账号敏感凭证，只放青龙环境变量或本地不提交的 `config.yaml`。

---

## 获取 token / uid

**推荐：短信验证码登录**（不用装客户端、不用抓包，任何系统都能跑）

```bash
cd workbuddy/login
python3 login.py --verify --name 主号      # 手机号 → 验证码 → 拿到 token
python3 export_env.py --write-config        # 生成 ../config.yaml
```

走官方插件登录接口 `/v2/plugin/login/*`，服务端直接下发明文 `accessToken` /
`refreshToken`；`uid` 自动取自 token 的 `sub` 字段。详见
[login/README.md](./login/README.md)。

> ⚠️ **不要再读桌面端 auth 文件**：WorkBuddy 5.6.2 起该文件里的 token 已变成
> AES-256-GCM 加密信封（`{"$wbEncrypted":1,"envelope":"..."}`），解密密钥只在
> 运行中的客户端内存里、不落盘，读文件拿不到明文。且官网**没有 Linux 客户端**。

备选：登录 `https://www.workbuddy.cn` 后按 F12 → Network，找发往
`copilot.tencent.com` 请求头里的 `Authorization: Bearer eyJ...`（token）和
`X-User-Id`（uid）。

`token` 约 30 天过期，脚本解析 JWT `exp`，到期前在通知里提醒重新登录。
企业版 / 私有部署才需要 `enterprise_id`（`account.enterpriseId`）和
`domain`（`auth.domain`）。

---

## 账号格式

青龙 → 环境变量 → 新建。

**推荐变量：`WORKBUDDY_ACCOUNTS`**

```text
备注#token#uid
备注#token#uid#enterprise_id#domain#endpoint
```

多账号用 `&` 或换行分隔。也兼容旧写法（按 `&` 一一对应）：

- `WORKBUDDY_TOKEN` + `WORKBUDDY_UID`
- `WORKBUDDY_EXTRA`（可选）= `enterpriseId#domain#endpoint`

---

## 青龙

### 依赖

```text
requests
```

### 环境变量

| 变量 | 说明 |
|------|------|
| `WORKBUDDY_ACCOUNTS` | 推荐，`备注#token#uid[#enterprise_id#domain#endpoint]`，多账号 `&` 或换行 |
| `WORKBUDDY_TOKEN` / `WORKBUDDY_UID` | 兼容旧写法，多账号 `&` 分隔，数量需一致 |
| `WORKBUDDY_EXTRA` | 可选，`enterpriseId#domain#endpoint`，与旧写法按序对应 |
| `WORKBUDDY_ENDPOINT` | 接口域名，默认 `https://copilot.tencent.com` |
| `WORKBUDDY_TOKEN_WARN_DAYS` | Token 过期预警天数，默认 `2` |
| `WORKBUDDY_GROWTH` | `0` = 只签到，不跑成长中心（默认开） |
| `WORKBUDDY_MODE` | `run` / `dry-run` |
| `WORKBUDDY_TIMEOUT` | 单请求超时秒，默认 `30` |
| `WORKBUDDY_INTERVAL` | 多账号间隔秒，默认随机 2~5 |
| `WORKBUDDY_DELAY` | 启动前随机延迟秒数上限 |
| `BARK_URL` / `BARK_KEY` / `BARK_SERVER` / `BARK_GROUP` / `BARK_SOUND` / `BARK_ICON` / `BARK_LEVEL` | Bark 通知 |
| `SERVERCHAN_KEY` / `WEBHOOK_URL` / `PUSHPLUS_TOKEN` | Server酱 / 自定义 Webhook / PushPlus |

青龙环境下会自动走 `notify.py`；上面这些只在本地跑时生效。

### 定时

```text
5 0 * * *
```

单账号几秒内完成，超时给 5 分钟足够。建议加 `WORKBUDDY_DELAY=600` 错峰。

---

## 本地运行

```bash
cd workbuddy
pip install -r requirements.txt
cp config.example.yaml config.yaml   # 填 token 和 uid
python3 daily.py --check-config     # 只校验配置，不联网
python3 daily.py --dry-run          # 只查状态，不签到不领奖
python3 daily.py                    # 正式签到 + 成长中心
```

其它参数：

```bash
python3 daily.py --no-growth     # 只签到，不跑成长中心
python3 daily.py --delay 600     # 启动前随机延迟 0~600 秒
python3 daily.py -c /path/to/config.yaml
python3 daily.py -v              # 调试日志
```

退出码：`0` = 成功或今日已签；`1` = 有账号失败。

---

## 奖励与口径

- 签到**幂等**：先查 `checkin-activity-status`，未签才调 `daily-checkin`；
  服务端判定已领取（`code 10001` / 含「已签」）也按已签处理。
- 积分余额口径与桌面端一致：汇总所有资源包的 `CycleCapacityRemainPrecise`。
- 成长中心活跃天数有两个口径，脚本都汇报：
  - `streak.days`：当前**连续活跃**天数，需每天完成一次对话才记录，断一天清零
  - `streak.month_total_days`：月内累计活跃天数（仅签到未对话的天不算）

## 接口备忘

| 接口 | 说明 |
|------|------|
| `POST /v2/billing/meter/checkin-activity-status` | 签到状态：`active` / `today_checked_in` / `streak_days` / `is_streak_day` |
| `POST /v2/billing/meter/daily-checkin` | 领取签到积分，返回 `credit`；重复领返回 `code 10001` |
| `POST /v2/billing/meter/get-user-resource` | 资源包列表，取 `CycleCapacityRemainPrecise` 求和 |
| `GET /v2/activity/growth/energy` | 能量余额 |
| `GET /v2/activity/growth/buddy/travel/status` | Buddy 旅行状态：`arrived` / `idle` / `traveling` |
| `POST /v2/activity/growth/buddy/travel/claim` | 领旅行礼物 |
| `GET /v2/activity/growth/buddy/travel/config` | 可选旅行地点 |
| `POST /v2/activity/growth/buddy/travel/depart` | 派 Buddy 出发 |
| `GET /v2/activity/growth/lottery/chances` | 盲盒剩余次数 |
| `POST /v2/activity/growth/lottery/draw` | 开盲盒 |
| `GET /v2/activity/growth/tasks` | 任务列表 |
| `POST /v2/activity/growth/tasks/accept` | 领任务奖励 |
| `GET /v2/activity/growth/streak` | 活跃天数统计 |

请求头：`Authorization: Bearer <token>`、`X-User-Id: <uid>`、`User-Agent: WorkBuddy`
（企业版再加 `X-Enterprise-Id` / `X-Tenant-Id` / `X-Domain`）。

---

## 文件

```text
workbuddy/
  daily.py
  config.example.yaml
  requirements.txt
  README.md
```

## 说明

- 通知在子线程发送，主线程最多等 20 秒；结束后用 `os._exit` 强制退出，
  避免 `notify.py` 内部外部服务挂死导致青龙任务一直「运行中」。
- 通知失败、余额查询失败都不影响签到主流程。
- `token` 是长期登录态，请勿提交到仓库；`config.yaml` 已在 `.gitignore`。
