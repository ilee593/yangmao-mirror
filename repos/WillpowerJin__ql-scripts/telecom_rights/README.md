# 电信等级会员权益兑换

[← 返回脚本总览](../README.md)

独立的电信等级会员权益项目：账密登录 → Ticket → `jt-sign` SSO → 查询等级权益 →
准点兑换 → 只读回查。默认领取标题包含“话费”的权益，具体面额、资格和库存以
账号实际等级及当期接口返回为准。

登录、Ticket、`jt-sign` SSO 和通用加密由 [`telecom_common`](../telecom_common/)
提供；`tianyi` 也使用同一模块。业务代码完全独立，某个权益下线时直接停用本项目
即可，不影响营业厅签到/金豆/转盘。

> 账号、服务密码、AndroidID 只放在青龙环境变量或本地不提交的 `config.yaml`。
> 状态目录含登录 Token 和领取记录，已 gitignore。

---

## 账号格式

青龙 → 环境变量 → 新建。

**推荐变量：`TELECOM_RIGHTS_ACCOUNTS`**

```text
手机号#服务密码#AndroidID
手机号#服务密码#AndroidID#备注
手机号#服务密码##备注
```

多账号用 `&` 或换行分隔。也兼容：

- `chinaTelecomAccount`
- `TIANYI_ACCOUNT`
- `TELECOM_ACCOUNTS`

AndroidID 是 16 位十六进制设备 ID。首次登录建议提供；之后有 Token 缓存时可省略。

也支持 JSON 数组：

```json
[
  {
    "name": "主号",
    "phone": "13800000000",
    "password": "服务密码",
    "android_id": "0123456789abcdef"
  }
]
```

---

## 青龙

### 订阅白名单

本项目依赖共享登录模块。白名单只放 `telecom_rights`，把 `telecom_common` 填到依赖文件：

```text
hifiti|xijiu|quark|bilibili|fanghua|fun|tuiguangbao|aliyun_dev|kuailefeng|dianxin|jinpinghu|tianyi|telecom_rights|bing|kugou|huazhu|ikea|sfsy|1kf|hykb|zhixuanbao|baidu
```

依赖文件：

```text
telecom_common
```

依赖文件只会复制到脚本目录，不会单独建定时任务。如果只拉 `telecom_rights` 而没有
把 `telecom_common` 放进依赖文件，脚本会提示缺少共享登录模块。

### 依赖

```text
requests
pycryptodome
certifi
```

### 环境变量

| 变量 | 说明 |
|------|------|
| `TELECOM_RIGHTS_ACCOUNTS` | 推荐，账号分隔字符串或 JSON 数组 |
| `chinaTelecomAccount` / `TIANYI_ACCOUNT` | 兼容旧账号变量 |
| `TELECOM_RIGHTS_MODE` | `run` / `login-check` / `dry-run` |
| `TELECOM_RIGHTS_HOUR` / `TELECOM_RIGHTS_MINUTE` | 北京时间开抢点，默认 `0:00` |
| `TELECOM_RIGHTS_WINDOW_SECONDS` | 兑换窗口，默认 `60` |
| `TELECOM_RIGHTS_KEYWORD` | 权益标题关键词，默认 `话费` |
| `TELECOM_RIGHTS_ID` | 精确指定权益 `activityId`，优先于关键词 |
| `TELECOM_RIGHTS_STATE_DIR` | 状态目录，青龙默认 `/ql/data/telecom_rights` |
| `BARK_URL` / `BARK_KEY` | Bark 通知 |
| `PUSHPLUS_TOKEN` / `PUSHPLUS_TOPIC` | PushPlus 通知 |

高级参数还兼容下载脚本的 `DXQY_*` 变量名。

### 定时

```text
58 23 * * *
```

脚本会在 00:00 前自动登录、拿 Sign，并在 00:00 发起兑换。脚本按手机号记录
“当月已领取”，成功后当月后续运行会跳过。

如果 `tianyi` 和本项目同时使用同一账号，建议错开 `tianyi` 的定时任务；本项目
会独立登录，避免和签到任务在同一秒争抢会话。

---

## 本地运行

```bash
cd telecom_rights
pip install -r requirements.txt
cp config.example.yaml config.yaml
python3 daily.py --check-config
python3 daily.py --login-check
python3 daily.py --dry-run
python3 daily.py --run
```

指定配置：

```bash
python3 daily.py -c /path/to/config.yaml
```

`--dry-run` 会打印当前等级、目标权益标题和领取字段，不发起兑换。建议先看到目标
权益后再正式运行。

---

## 文件

```text
telecom_rights/
  daily.py
  config.example.yaml
  requirements.txt
  README.md
  state/                  # 本地状态，已 gitignore
```

共享模块：

```text
telecom_common/
  auth.py                 # 登录 / Ticket / jt-sign / 通用加密
```

---

## 说明

- 默认按“标题包含关键词且只匹配到一个权益”选择；匹配多个时用 `rights_id` 明确指定。
- 结果不确定时先只读回查，连续确认未领取才允许有限重试，避免重复兑换。
- 本脚本只负责等级权益；不会执行签到、金豆、宠物或转盘。
- 仅供学习交流，请遵守电信服务条款；账号与资产风险自负。

