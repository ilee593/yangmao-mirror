# 智选宝（即融AI 小程序）福利中心签到 · YYB 版

微信小程序「即融AI / 智选宝」福利中心的**每日签到**。纯协议，靠 **YYB Go** 现场取微信凭据自动登录，**不抓包、不存 token**。

## 为什么必须配 YYB

登录接口 `POST /auth/wxmini/login?code=&phoneCode=` 的两个参数都是微信客户端生成的一次性凭据：

| 参数 | 来源 | 说明 |
|------|------|------|
| `code` | `wx.login()` | 服务端拿去 code2session，伪造会被拒（「微信登录凭证无效」） |
| `phoneCode` | 手机号授权按钮 | 64 位 hex，缺了直接报「微信手机号授权码不能为空」 |

原版脚本只能吃抓包 token，2 小时过期，每天都要重抓。YYB Go 常驻一台扫码登录过的微信，按需调用即可：

```
POST /wxapp/getCode        {ref, app_id} -> result.code
POST /wxapp/getPhoneNumber {ref, app_id} -> result.code（phoneCode）+ result.data.mobile
```

本脚本每次运行**现场登录**，token 用完即弃，因此不存在续期问题。

> YYB Go 部署见本机 `yyb-go/fnOS部署与拓扑.md`（仓库外文档）。

## 青龙环境变量（账号，二选一）

```text
YYB_GO=http://192.168.3.177:8100@你的OpenID#备注
```

- 多账号换行，**一个微信号 = 一个智选宝账号**
- 也兼容不带协议的旧写法 `104.223.57.15:18000@openid`（自动补 `http://`）
- OpenID 在 YYB 控制台 `/accounts` 查看，或 `curl http://192.168.3.177:8100/accounts`

## 可选变量

| 变量 | 默认 | 说明 |
|------|------|------|
| `ZXB_APPID` | `wx06e7f75695cf12b1` | 即融AI 小程序 appid（取自 Referer） |
| `ZXB_BASE` | `https://jirong.zhixuanbao.cn` | 接口域名 |
| `ZXB_DEVICE_ID` | 内置抓包值 | 请求头 `X-Device-Id` |
| `ZXB_APP_VERSION` | `1.3.1` | 请求头 `X-App-Version` |
| `ZXB_TIMEOUT` | `20` | 单请求超时秒 |
| `ZXB_INTERVAL` | `5` | 账号间隔秒 |
| `ZXB_QUIET` | 空 | `1` = 日志只显示备注，不打印昵称/手机号 |
| `ZXB_PRINT_TASKS` | 空 | `1` = 签到前打印福利任务列表（只读，不领取） |

通知沿用仓库其它脚本：`BARK_URL` / `BARK_KEY` / `BARK_SERVER` / `BARK_GROUP` / `BARK_SOUND` / `BARK_ICON` / `BARK_LEVEL`、`SERVERCHAN_KEY`、`WEBHOOK_URL`。

## 本地 config.yaml（可选）

```bash
cp config.example.yaml config.yaml   # config.yaml 已在 .gitignore 里
```

```yaml
accounts:
  - name: "主号"
    yyb: "http://192.168.3.177:8100"
    ref: "你的OpenID"
```

命令行参数：

| 参数 | 说明 |
|------|------|
| `-c/--config` | 指定 yaml 配置路径 |
| `--print-tasks` | 只读打印福利任务列表 |
| `--debug` | 输出调试日志 |

## 定时

```text
5 9 * * *
```

单账号 2~3 秒，超时给 5 分钟足够。

## 奖励说明

- 签到 `+1500` 融豆，`10000 融豆 = 1 元`（签到约 0.15 元/天）
- 融豆在「兑好礼」兑成余额，再在钱包提现微信
- **首次提现需在 App 内实名认证**（姓名 + 身份证），提现环节会要求下载「即融AI」App
- `/welfare/tasks` 的 8 个任务多为「首次体验 XX 功能」，需真实使用产品，**本脚本只做签到**

## 接口备忘（实测 2026-12-05）

| 接口 | 说明 |
|------|------|
| `POST /auth/wxmini/login?code=&phoneCode=` | 免鉴权。返回**顶层** `token` / `refreshToken` / `user`（不在 `data` 里） |
| `GET /users/current` | 需要 `Authorization: Bearer <token>` |
| `GET /welfare/home` | `checkIn.checkedToday`、`balance`、`approxValue` |
| `POST /welfare/check-in` | body `{}`；重复签到返回 `duplicated: true` |
| `GET /welfare/tasks` | 福利任务列表 |
| `POST /welfare/tasks/{taskId}/claim` | 领任务奖励 |
| `POST /welfare/exchange` | 融豆兑余额 |
| `POST /token/refresh` | **只要** `X-Refresh-Token` 头，无需 Authorization；返回 `data.token` |

其它要点：

- `refreshToken` 格式为 `base64(userId)-32位hex`（如 `ODgxODg=-f0ffbe44…`），服务端校验格式；本脚本用不到续期
- `/token/` 前缀有 nginx WAF，必须带完整小程序头（UA / Referer / X-App-Version / X-Client-Type / X-Device-Id / env），否则返回 403 HTML
- 该站点 `/v3/api-docs` 公开可读，392 个接口可直接查

## 依赖

```bash
pip install -r requirements.txt          # 只跑青龙：requests
pip install -r requirements.txt PyYAML   # 本地用 config.yaml
```

## 跑法

```bash
# 青龙 / 环境变量
YYB_GO='http://192.168.3.177:8100@你的OpenID#主号' python3 daily.py

# 本地 config.yaml
python3 daily.py --print-tasks
```
