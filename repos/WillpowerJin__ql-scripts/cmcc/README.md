# 中国移动每日签到

[← 返回脚本总览](../README.md)

中国移动 App 每日签到：SSO 登录 → `appTokenLogin` 换会话 → 活动页取
`SESSION_TOKEN` → `markstatus` 查状态 → `domark` 签到 → `taskAward` 领累计/连签奖励。

只代替手指点签到按钮，请求内容与 App 真实发出的一致，不伪造任何数据。

> `app_token` 与换出的 jwt 都是账号敏感凭证，只放青龙环境变量或本地不提交的
> `config.yaml`；凭证缓存目录已 gitignore。
> 本脚本基于已归档的 [yupaiLy/cmcc-auto-checkin](https://github.com/yupaiLy/cmcc-auto-checkin)
> 精简改写，接口随时可能随 App 版本变更，首次使用先跑 `--dry-run`。

---

## 抓包拿凭证（只需一次）

### 准备

手机装抓包工具（Reqable / Charles / Stream 等），对中国移动 App 开启 HTTPS 抓包。
移动 App 可能需要先信任抓包工具的 CA 证书；抓不到 HTTPS 明文就先处理证书信任。

### 操作

1. 打开中国移动 App → 我的 → 签到领流量，进入签到页
2. 在抓包记录里搜 `appTokenLogin`，找到
   `POST https://wx.10086.cn/qwhdsso/appTokenLogin` 这条请求
3. 看它的**请求体**（不是响应、不是请求头），里面有这几个字段：

| 字段 | 填到哪 | 说明 |
|------|--------|------|
| `token` | `app_token` | **要完整复制**，见下方格式说明 |
| `provinceCode` | `province_code` | 省编码，北京是 `100` |
| `cityCode` | `city_code` | 市编码，北京是 `010` |
| `carrierOperator` | `carrier_operator` | 抓不到就留默认 `002` |
| `appVersionCode` | `app_version_code` | 抓不到就留默认 `12.5.4` |

### `token` 长什么样

它**不是**一串短 token，而是一整段 Cookie 样式的字符串，形如：

```text
JSESSIONID=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx; UID=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx; Comment=SessionServer-unity; Path=/;HTTPOnly; ticketID=NingBo
```

要点：

- 从 `JSESSIONID=` 开始一直复制到最后一个属性，**中间的空格和分号都要保留**
- 尾部的 `ticketID=xxx` 属性标记可以留也可以删，不影响使用
- 整段就是 `app_token` 的值，不要只截其中一段
- 里面不含 `#` 和 `&`，所以放进 `CMCC_ACCOUNTS=手机号#app_token` 不会被切断；
  写进 `config.yaml` 时带不带引号都能正确解析

### 之后

脚本会用 `app_token` 换一个长期 jwt 缓存 30 天，不用反复抓包。
只有同时出现「jwt 续期失败」和「登录失败」时才需要重新抓包。
App 内切换登录不影响 jwt 续期。

> jwt 续期时请求体必须**同时带上 `app_token`**。只传 jwt 而把 `token` 留空会被
> 服务端判为「APP登录状态已过期」——上游项目就是这么写的，本仓库已修正。

### 抓不到 / 跑不通

| 现象 | 原因与处理 |
|------|-----------|
| 抓包列表里没有 `appTokenLogin` | 必须**进入签到页**才会触发；只停在首页不会发这个请求。退出重进签到页再试 |
| 只有 `CONNECT` 隧道、没有明文 | CA 证书未被 App 信任，按抓包工具指引安装并信任证书 |
| `appTokenLogin 失败` | `app_token` 复制不全（只截了一段），或已过期；重新完整复制 |
| 日志出现「jwt 续期失败」 | 正常现象，会自动回落 `app_token`；只要最终能查到状态就不影响签到 |
| 报「活动页 URL 不在白名单」 | 抓到的不是 `wx.10086.cn`，确认请求域名 |
| 签到成功但地区码不确定 | 以抓包请求体里的 `provinceCode` / `cityCode` 为准，覆盖默认值 |

---

## 账号格式

青龙 → 环境变量 → 新建。

**推荐变量：`CMCC_ACCOUNTS`**

```text
手机号#app_token
手机号#app_token#备注
```

多账号用 `&` 或换行分隔。也兼容单账号旧写法：

- `CMCC_PHONE` + `CMCC_APP_TOKEN`

---

## 青龙

### 依赖

```text
requests
```

### 环境变量

| 变量 | 说明 |
|------|------|
| `CMCC_ACCOUNTS` | 推荐，`手机号#app_token[#备注]`，多账号 `&` 或换行 |
| `CMCC_PHONE` / `CMCC_APP_TOKEN` | 兼容单账号写法 |
| `CMCC_PROVINCE_CODE` / `CMCC_CITY_CODE` | 省/市编码，**默认北京 `100` / `010`** |
| `CMCC_CARRIER_OPERATOR` | 默认 `002` |
| `CMCC_APP_VERSION_CODE` | 默认 `12.5.4` |
| `CMCC_ACTIVITY_ID` / `CMCC_CHANNEL_ID` | 活动与渠道 ID，默认 `1021122301` / `P00000109876` |
| `CMCC_MODE` | `run` / `dry-run` |
| `CMCC_CLAIM` | `0` 表示只签到不领奖 |
| `CMCC_DELAY` | 启动前随机延迟秒数上限 |
| `CMCC_STATE_DIR` | 凭证缓存目录，青龙默认 `/ql/data/cmcc` |
| `BARK_URL` / `PUSHPLUS_TOKEN` | 本地通知；青龙自动走 `notify.py` |

### 定时

```text
5 8 * * *
```

建议加 `CMCC_DELAY=600` 错峰。脚本按手机号缓存 jwt，同一账号无需重复引导登录。

---

## 地区码

`provinceCode` / `cityCode` 必须与你号码归属地一致，否则 `appTokenLogin` 会失败。
默认值是**北京 `100` / `010`**，其它地区按抓包值填写：

| 地区 | province_code | city_code |
|------|---------------|-----------|
| 北京 | `100` | `010` |
| 辽宁 | `240` | `0429` |
| 湖南 | `731` | `0731` |

**注意 `provinceCode` 不是区号**：北京区号是 `010`，但省编码是 `100`。
只有 `cityCode` 才是区号。

另外 `token` 末尾的 `ticketID=xxx`（如 `ShanDong`）与省份没有对应关系，
不用因为它去改地区码。

抓包请求体里的值是权威来源，上表仅供对照。

---

## 本地运行

```bash
cd cmcc
pip install -r requirements.txt
cp config.example.yaml config.yaml   # 填 app_token 和 phone
python3 daily.py --check-config     # 只校验配置，不联网
python3 daily.py --dry-run          # 只查状态，不签到不领奖
python3 daily.py                    # 正式签到 + 领奖
```

指定配置：

```bash
python3 daily.py -c /path/to/config.yaml
```

其它参数：

```bash
python3 daily.py --no-claim   # 只签到，不领奖
python3 daily.py --delay 600  # 启动前随机延迟 0~600 秒
python3 daily.py -v           # 调试日志
```

退出码：`0` = 成功或今日已签；`1` = 失败。

---

## 文件

```text
cmcc/
  daily.py
  config.example.yaml
  requirements.txt
  README.md
  state/                  # 凭证缓存，已 gitignore
```

---

## 说明

- `wx.10086.cn` 只接受老式 TLS 套件，脚本用 `DEFAULT@SECLEVEL=1` 适配。
- 活动页 URL 有白名单校验（必须 `https` + `wx.10086.cn`），防止被重定向到别处。
- `s.trust_env = False`，不走系统代理。
- 领奖之间有 1~2 秒随机间隔，多账号之间有 2~5 秒间隔。
- 通知失败不影响主流程；全部账号无收益且无失败时静默不推送。
- 仅供学习交流，请遵守中国移动服务条款；账号与资产风险自负。
