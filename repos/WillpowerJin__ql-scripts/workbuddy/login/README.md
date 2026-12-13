# WorkBuddy 短信验证码登录（方式 A）

Ubuntu / Linux 上**没有 WorkBuddy 桌面端**（官网只发 Windows / macOS / Android / iOS），
读本地 auth 文件那条路也已被官方加密封死。这里直接走**官方插件登录接口**，
服务端下发明文 `accessToken` / `refreshToken`——**不用装客户端、不用抓包**。

> 凭据是账号敏感信息：`credentials.json` 权限 `0600`、已被 `.gitignore` 屏蔽，**不要提交**。

---

## 一条命令

```bash
cd /home/jin/scripts/workbuddy/login
python3 login.py --verify --name 主号
```

跑起来是这样：

```text
╔══════════════════════════════════════════════╗
║ 🔐 WorkBuddy 短信验证码登录（方式 A）         ║
║ 手机号 → 验证码 → 拿到 AT/RT，不用装客户端    ║
╚══════════════════════════════════════════════╝
[1/5] 准备登录...
  ✅ 目标：https://www.workbuddy.cn
[2/5] 发送短信验证码到 138****0000 ...
  ✅ 验证码已发送（有效期 300 秒）
  📱 请输入收到的验证码: ******
[3/5] 提交登录...
  ✅ 登录成功
[4/5] 校验凭据结构...
  ✅ AT：JWT typ=Bearer 长度=xxxx
  ✅ RT：JWT typ=Offline 长度=xxxx
[5/5] 验证刷新令牌...
  ✅ 刷新令牌可用（已成功换发新 AT）
```

**验证码 5 分钟内有效**，收到就尽快填。手机号需与 WorkBuddy 账号绑定。

---

## 参数

| 参数 | 说明 |
|------|------|
| （无） | 交互式：提示输入手机号 → 发码 → 输入验证码 |
| `手机号` | 跳过手机号输入 |
| `手机号 验证码` | 两个都给就**跳过发码**，直接提交（适合验证码已在手上） |
| `--verify` | 登录后用 RT 调一次刷新接口，确认凭据真的可用（**建议加**） |
| `--name 备注` | 账号备注，写进环境变量行，多账号时区分 |
| `--print-env` | 打印含**明文 token** 的 `WORKBUDDY_ACCOUNTS` 行 |

---

## 拿到之后怎么用

### 方式 1：本地直接跑（最快验证）

```bash
python3 export_env.py --write-config     # 生成 ../config.yaml
cd ..
python3 daily.py --check-config          # 校验配置，不联网
python3 daily.py --dry-run               # 只查状态，不签到不领奖
python3 daily.py                         # 正式跑
```

### 方式 2：填青龙环境变量

```bash
python3 export_env.py                    # 打印 WORKBUDDY_ACCOUNTS=备注#token#uid
```

把打印出来那行粘到青龙「环境变量」，多账号用 `&` 或换行分隔。

### 导出工具参数

| 命令 | 输出 |
|------|------|
| `python3 export_env.py` | `WORKBUDDY_ACCOUNTS=备注#token#uid`（多账号 `&` 连） |
| `python3 export_env.py --refresh` | `手机号:AT:RT`（给支持续期的脚本用） |
| `python3 export_env.py --json` | 脱敏 JSON，token 只显示首尾 |
| `python3 export_env.py --write-config` | 写 `../config.yaml`（本地跑 `daily.py`） |

---

## 接口（已实测可达）

| 用途 | 接口 |
|------|------|
| 发短信验证码 | `POST https://www.workbuddy.cn/v2/plugin/login/send-sms`，body `{"phone":"1xxxxxxxxxx"}` |
| 换 token | `POST https://www.workbuddy.cn/v2/plugin/login/token`，body `{"login_method":"phone","phone":"...","sms_code":"..."}` |
| 验证 / 续期 | `POST https://copilot.tencent.com/v2/plugin/auth/token/refresh`，头 `X-Refresh-Token` + `X-Auth-Refresh-Source: plugin` |

成功判据：响应 `code == 0`，`data.accessToken` / `data.refreshToken`。

常见错误（实测）：

| 返回 | 含义 |
|------|------|
| `code 10000` + `keycloak SPI returned status=400`（HTTP 500） | 手机号格式不对或不支持短信登录 |
| `code 14705 invalid_phone`（HTTP 400） | 手机号不被接受 |
| `code 12153 refresh token failed`（HTTP 401） | RT 无效 / 已轮换 / 已撤销 |

---

## 凭据校验做了什么

写盘前会拒绝坏凭据，避免把错误值带进签到脚本：

- AT / RT 必须是 `eyJ` 开头三段式 JWT
- `typ`：AT 应为 `Bearer`，RT 应为 `Offline`（防 AT/RT 写反）
- `iss`：必须是已知国内签发域（`*.workbuddy.cn` / `*.codebuddy.cn` / `copilot.tencent.com` 的 `auth/realms/copilot`）
- 解析 `exp` 并打印 AT 到期时间

`--verify` 会真的用 RT 换一次新 AT——通过才落盘。

---

## 文件

```text
workbuddy/login/
  login.py            # 短信验证码登录
  export_env.py       # 导出环境变量 / 写 config.yaml
  requirements.txt    # requests
  README.md
  credentials.json    # 登录后生成，0600，勿提交
```

---

## 注意

- **AT 约 30 天过期**。当前 `daily.py` 只用 AT，到期前 2 天通知里会提醒重跑 `login.py`。
- RT 存在 `credentials.json` 里备用（`export_env.py --refresh` 可取），但**当前 `daily.py` 还没接自动续期**——要长期免维护得再加一段 refresh 逻辑。
- 短信验证码有频率限制，别连续重发。
- 官方接口随时可能变更；非官方用途，风险自负。
