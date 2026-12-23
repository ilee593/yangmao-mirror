# qwhdhub（wx.10086.cn）接口

全国签到平台，凭证是 App 原生票据 `app_token`，形如：

```
JSESSIONID=<uuid>; UID=<32位hex>; Comment=SessionServer-unity; Path=/;HTTPOnly; ticketID=NingBo
```

- `app_token` 有效期随机（服务端单次签发，实测 10 分钟~11 小时不等）；**续期有三条路**：
  ① App 原生 `refreshSession`（`cmcc_session.py` / `run_all.py --app-keepalive`）每 ≤15 分钟滑动续期，
  前提是配置有 `xk` 与账号级 `device` 指纹；② 过期后 App 原生短信验证码登录
  （`cmcc_sms_login.py`，2026-12-23 实测）重新拿一张（真登录，会生成新会话，同设备多号可能互踢）；
  ③ 重新 HAR 导入。缓存 jwt 链只算时好时坏的加速兜底（见下文「jwt 续期」），不能当长期根凭证。
- 凭证失效可由 `MobileMailWatch` + 任务失败推送发现，收到新 HAR 后自动补跑；
  过期也不一定需要抓包——工作台号码卡打开右侧抽屉即可用短信验证码双出续登。
- `ticketID` 是城市标识（如 `NingBo`、`Luoyang`、`POD9`）
- `province_code` / `city_code` 由 HAR 导入从 App 自己发的 `appTokenLogin` / `refreshSession`
  请求体里取（见 `region.py`）；登录响应若带地区字段也会以它为准回写（尚无带响应体的抓包，未实测）。
  都没有时留空、日志提示「未识别」，不再默认某个省
- `carrier_operator` 等字段同样从登录请求体里取

### app_token 本质是「中国移动 App 自己的会话 cookie」

HAR 里 appTokenLogin 的请求体 token 形如：

```
JSESSIONID=<uuid>; UID=<32位hex>; Comment=SessionServer-unity; Path=/;HTTPOnly; ticketID=ShanDong; Secure
```

这与 App 访问 `client.app.coc.10086.cn` 时的 Cookie **完全同格式**（同 UID、同 ticketID 体系）。
即：qwhdhub 的票据 = 中国移动 App 的主站会话，服务端只认它。

**实测（2026-11-20 07:49）**：把 HAR 里 App 主站会话 cookie 直接喂给 `/qwhdsso/appTokenLogin`
→ 一律 `FAILED APP登录状态已过期`。App 主站会话过期后，qwhdhub 票据同样作废，
两者寿命是**同一条**曲线，不存在「App 会话还活着但 qwhdhub 票据先死」的情况。

## 登录

| 端点 | 说明 |
|---|---|
| `POST /qwhdsso/login` | 账号密码登录 |
| `/qwhdsso` | SSO 相关 |

## 签到类

| 端点 | 说明 |
|---|---|
| `POST /qwhdhub/api/diyVideoDayRedesign/sign/doSign` | 每日签到 |
| `GET /qwhdhub/api/diyVideoDayRedesign/sign/querySignStatus` | 查询签到状态（含累计天数） |
| `GET /qwhdhub/api/diySaturdayGame/getClockInStatus` | 周六游戏打卡状态 |
| `POST /qwhdhub/api/diySaturdayGame/clockIn` | 周六游戏打卡 |

## 任务类

| 端点 | 说明 |
|---|---|
| `GET /qwhdhub/api/mark/task/taskList` | 任务列表 |
| `GET /qwhdhub/api/mark/task/taskInfo` | 任务详情 |
| `POST /qwhdhub/api/mark/task/finishTask` | 完成任务 |
| `POST /qwhdhub/api/mark/task/getTaskAward` | 领取任务奖励 |
| `POST /qwhdhub/api/mark` | 标记（活动参与） |

## 拓展活动（`cmcc_extra.py`）

三个 qwhdhub 侧的拓展活动，代码早写好了但**此前从未被调用**（`run_all` 不传 `--games`、
界面无入口），2026-11-20 13:1x 才真正接上：

| 活动 | 入口 | 消耗窗口 |
|---|---|---|
| 周六游戏中心 | `/qwhdhub/diy-client/1126086939` | 游戏币抽奖 **周六 12:00 起**（余额按 31 天清零） |
| 追剧领福利 | `/qwhdhub/diy-client/1126082530` | 抽奖次数**仅周日**开放 |
| 玩游戏抽话费（周任务） | `/qwhdhub/diy-client/1126090514` | 无抽奖，只有每周一刷新的周任务 |

各自的端点：

| 端点 | 说明 |
|---|---|
| `GET /hlwyxhdhub/api/open/_pub/task/getOneTaskInfo` | 活动任务信息 |
| `POST /hlwyxhdhub/api/open/_pub/task/openFinish` | 完成活动任务 |
| `POST /qwhdhub/diyTask/list/<componentId>` | 代币任务清单（`taskStage=UNDO/DONE`） |
| `POST /qwhdhub/diyTask/finish/<taskId>` | 完成代币任务（服务端不校验真实行为） |
| `POST /qwhdhub/diyLottery/period/remain/<componentId>` | 抽奖余额与剩余次数（只读） |
| `GET /qwhdhub/diyLottery/lotterySafely/<componentId>` | 执行一次抽奖 |

入口页：`hlwyxhdhub/act-wedrecharge/index.html?pageId=<活动id>`

### 怎么跑

```bash
python cmcc_sign.py --config configs/3239.json --games          # 单号
python cmcc_sign.py --config configs/3239.json --games --dry-run # 只查余额
python run_all.py --games-only                                   # 全部账号
```

拓展活动已并入 `MobileMorning` → `run_morning.bat`：每天 **11:40** 随签到一起跑（`--games`）。
**周六 12:00** 正是游戏币抽奖窗口开启的时刻；其它日子只报余额、不消耗。
控制台「拓展活动」页也有单号手动执行入口。

## 获取凭证

两条路线：

1. **HAR 导入**（通用）：抓包找 `appTokenLogin` 请求，body 里的 `token` 就是 `app_token`；
   手机号在 `userCheckId` 字段（十六进制编码的十进制号码），由 `har_import.py` 自动反解归位。
2. **手机短信验证码登录**（2026-12-23 起）：`cmcc_sms_login.py` 走 App 原生 LN 链路
   （`client.app.coc.10086.cn` 的 `sendMsgLoginNew` → `uamthreenetworklogin/login`，
   不是旧的 `login.10086.cn` H5），登录成功拿新的 `app_token`，并在新鲜窗口内一并换出
   福建 BASS Bearer（见 [bass.md](bass.md)）。要求账号配置已有 `device` 与 `xk`（先 HAR 导入一次）；
   登录是**真登录**，同设备多号可能互踢。控制台工作台抽屉与 `python cmcc_sms_login.py` 都可用。
3. **手机一键登录**（只适用 BASS）：见 [bass.md](bass.md) 的 Termux 方案，
   换出的是 BASS 凭证，**不能用于 qwhdhub**。

> 旧的 `login.10086.cn` H5 短信登录（`sendRandomCodeAction.action` 稳定返回 `6`、
> `loadSendflag.htm` 返回空）在 2026-05 改版后已不可用并移除；现在恢复的是 App 原生短信登录域，
> `x-qen=2` 自产 body 即可，不需要 qen=14 / libnet.so。手机号用 RSA-1024 PKCS#1 v1.5
> 加密（`"leadeon"+手机号+YYYYMMDDHHMMSS`，base64 172 字符），无 Cookie 时 `x-sign` 用 `null`。

### App 内切号的坑

`appTokenLogin` 的响应里会下发 `data.jwt` 和 `QWHD_SESSION_TOKEN`，而 **App 内切号会让
另一个号的 `app_token` 立即失效**。多号请分设备登录，或一次只抓一个号。

### act_url 参数

`exchange_session()` 读取 `cfg.act_url` 属性，不直接接受 `act_url=` 关键字参数。
跑周三充值日 / 2026年度通信人设 / 漳州翻卡等独立活动时，用 `cmcc_extra.ActConfig(base_cfg, 活动页地址)`
包装配置覆盖 `act_url`（`cmcc_bill26.py`、`cmcc_bill26_match.py` 等已这样做）；`cfg.act_url` 默认生成
`https://wx.10086.cn/qwhdhub/qwhdmark/<activity_id>?channelId=<channel_id>`。

### jwt 续期（时好时坏，只作加速兜底）

`appTokenLogin` 的请求体里 `jwtToken` 与 `token` 同时出现，App 端两个值都是现成的。
历史对照实验：
- **2026-11-20**：`jwtToken` + `token=""` 或伪造 token 均 `FAILED APP登录状态已过期`；
  只有 `jwtToken` + 真实 `app_token` 才 `SUCCESS` —— 服务端真正校验的是 `token`（App 票据）。
- **2026-12-01**：服务端短暂放开，仅带缓存 jwt（`token=""`）也能续期，4 个账号凭证链龄 1.7~11.5 天。
- **2026-12-04 复测**：缓存 jwt 与新鲜 `app_token` 两条路都返回 `FAILED APP登录状态已过期`。

**结论**：`jwtToken` 单独作续期依据**时好时坏，不能依赖**。`cmcc_sign.exchange_session` 的策略是
先用缓存 jwt 尝试（成功省一次 app_token），失败立即回落 `appTokenLogin(jwtToken=旧jwt, token=真实app_token)`。
缓存 jwt 过期是常态，日志里的 `jwt 续期失败，回落 appTokenLogin` 属预期降级，后续 `活动会话建立成功` 即成功；
真正需要人工处理的是 `appTokenLogin` 也失败（app_token 失效）——此时用短信登录或重新 HAR 导入。

实际链路（兜底 ③）：

```
app_token（新鲜或短信登录所得；HAR 抓包约 30 分钟寿命）
  → appTokenLogin(jwtToken=旧jwt 或 null, token=app_token)
  → 响应 data.jwt（新 jwt）+ 下发 QWHD_SESSION_TOKEN
  → 后续 API 带 x-token 头 / QWHD_SESSION_TOKEN cookie
```

- `x-token` 头在 HAR 里出现 60+ 次，App 的 qwhdhub 请求基本都带它
- `QWHD_SESSION_TOKEN` 同时也会落在 cookie 里，本项目用 cookie 方式（已验证可用）
- 登录成功后服务端会下发**新的 jwt**（与传入的不同），仍写回 `.cmcc_jwt_cache_<尾号>.json`
- `jwt` 是账号级凭证，跨活动/跨 hub 通用；`ActConfig` 换票不会消耗新的 `app_token`
- **净效果**：登录最终仍依赖 `app_token`；根票由 `refreshSession` 每 15 分钟滑动续期（空闲窗口 <30 分钟），
  过期/掉线用短信登录双出或 HAR 重新获取，不能只靠缓存 jwt。

## 限时秒杀（markSeckill）

| 端点 | 说明 |
|---|---|
| `POST /qwhdhub/api/mark/markSeckill/secConfig` | 秒杀场次配置（本次抓包连接被重置，未取到内容） |
| `POST /qwhdhub/api/mark/markSeckill/todayMarkStatus` | 当天秒杀状态，实测返回 `{"markStatus": "marked"}` |

## 周三充值日

另见 [wedrecharge.md](wedrecharge.md) —— 独立活动，接口自成一套
（`/hlwyxhdhub/api/wedrecharge/*`），并带服务器时间戳可用于秒杀对点。

## 注意事项

- **App 内切号会让另一个号的 `app_token` 失效**，多号请分设备登录。
- 奖品统计只算带 MB/GB 的流量券，话费券单独记。
