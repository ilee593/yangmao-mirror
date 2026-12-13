# 中国移动签到全家桶

> 全自动 JWT 管理：抓一次包后长期自动续期，无需反复抓包。

---

## 功能列表

| 脚本 | 功能 | 收益 |
|------|------|------|
| `cmcc_sign.py` | 每日签到 + AI豆任务 + 拓展活动 | 流量 / 话费券 |
| `cmcc_seckill.py` | 每天 12:00 秒杀抢券 | 1元话费券 |
| `cmcc_wed.py` | 周三充值日拼图抽奖 | 话费折扣券 |
| `cmcc_gold.py` | AI豆兑换话费券 | 1~5元话费券 |
| `cmcc_seed.py` | AI豆苗养成记（需 coc3_ticket） | 视频会员 / 话费券 |
| `cmcc_rate.py` | 每周满分评价 + 评价币兑换 | 流量 / 话费券 |

---

## 青龙面板任务配置

> 路径统一为 `/ql/data/scripts/yidong`，按实际部署路径修改。

### 1. 每日签到（必跑，含AI豆任务+拓展活动）

```
名称：移动每日签到
命令：cd /ql/data/scripts/yidong && python3 cmcc_sign.py --config config.json --tasks --games
定时：1 0 * * *
```

如需同时跑 AI豆苗 和 AI豆兑换，改用 `--all`：

```
命令：cd /ql/data/scripts/yidong && python3 cmcc_sign.py --config config.json --all
```

### 2. 每日秒杀（11:50 启动，自动等到 12:00 抢）

```
名称：移动秒杀抢券
命令：cd /ql/data/scripts/yidong && python3 cmcc_seckill.py --config config.json
定时：50 11 * * *
```

### 3. 周三充值日拼图

```
名称：移动周三充值日
命令：cd /ql/data/scripts/yidong && python3 cmcc_wed.py --config config.json
定时：5 0 * * 3
```

### 4. AI豆兑换话费券（每日）

```
名称：移动AI豆兑换
命令：cd /ql/data/scripts/yidong && python3 cmcc_gold.py --config config.json
定时：10 0 * * *
```

### 5. AI豆苗养成记（需 coc3_ticket，每日）

```
名称：移动AI豆苗
命令：cd /ql/data/scripts/yidong && python3 cmcc_seed.py --config config.json
定时：15 0 * * *
```

### 6. 评价有礼（每周一次即可，周一跑）

```
名称：移动评价有礼
命令：cd /ql/data/scripts/yidong && python3 cmcc_rate.py --config config.json --exchange
定时：0 1 * * 1
```

---

## 配置文件 config.json

```json
{
  "app_token": "JSESSIONID=...; UID=...; ticketID=...",
  "phone": "1xxxxxxxxxx",
  "province_code": "731",
  "city_code": "0731",
  "carrier_operator": "002",
  "app_version_code": "12.5.2",
  "activity_id": "1021122301",
  "channel_id": "P00000109876",
  "coc3_ticket": "",
  "voucher_uid": "",
  "serverchan_sendkey": "",
  "bark_url": "",
  "pushplus_token": "",
  "tg_bot_token": "",
  "tg_user_id": ""
}
```

| 字段 | 必填 | 说明 |
|------|:----:|------|
| `app_token` | ✅ | 抓包获取，格式 `JSESSIONID=...; UID=...; ticketID=...` |
| `phone` | ✅ | 手机号 |
| `province_code` | ✅ | 省编码，湖南=731，[查询表](#省市编码) |
| `city_code` | ✅ | 市编码，长沙=0731 |
| `coc3_ticket` | △ | AI豆苗需要，格式同 app_token |
| `tg_bot_token` / `tg_user_id` | △ | Telegram 推送 |
| `bark_url` | △ | Bark 推送地址 |
| `pushplus_token` | △ | PushPlus 令牌 |
| `serverchan_sendkey` | △ | Server酱 SendKey |

---

## 青龙环境变量（可替代 config.json 中的凭证）

在青龙面板「环境变量」中添加，优先级高于 config.json：

| 变量名 | 对应字段 |
|--------|---------|
| `CMCC_APP_TOKEN` | `app_token` |
| `CMCC_PHONE` | `phone` |
| `CMCC_PROVINCE_CODE` | `province_code` |
| `CMCC_CITY_CODE` | `city_code` |
| `TG_BOT_TOKEN` | `tg_bot_token` |
| `TG_USER_ID` | `tg_user_id` |
| `CMCC_BARK_URL` | `bark_url` |
| `CMCC_SERVERCHAN_SENDKEY` | `serverchan_sendkey` |
| `CMCC_PUSHPLUS_TOKEN` | `pushplus_token` |

---

## 首次配置

### 第一步：抓包

1. 手机安装 HTTP Catcher，开启抓包
2. 冷启动中国移动 App（从后台划掉重新打开）
3. 找到 `POST client.app.coc.10086.cn/biz-orange/LN/uamonekeylogin/login`
4. 导出 `http_req_*.hcy` 和 `http_res_*.hcy` 两个文件

### 第二步：导入 profile（只需一次）

```bash
cd /ql/data/scripts/yidong
python3 cmcc_session.py --har 抓包.har --config config.json
```

### 第三步：验证

```bash
python3 cmcc_sign.py --config config.json --dry-run
```

看到 `jwt 续期成功` 或 `活动会话建立成功` 即可正式运行。

---

## 全自动 JWT 原理

每次签到前 `common.auto_refresh_token()` 自动执行以下流程：

```
① 读缓存 jwt → 尝试 appTokenLogin（不消耗 autoLogin 配额）
      ↓ 成功：直接登录，不需要 app_token
      ↓ 失败
② cmcc_session.mint_cookie() 现签新 app_token → 再次 appTokenLogin
      ↓ 成功：自动回写 config.json 的 app_token
      ↓ 失败
③ 推送通知「app_token 失效，请重新抓包」→ 本次签到跳过
```

**正常情况下每天只走第①步**，app_token 只在 jwt 真正失效后才需要更新。

---

## 省市编码参考

| 省份 | province_code | 主要城市 | city_code |
|------|:---:|------|:---:|
| 湖南 | 731 | 长沙 | 0731 |
| 广东 | 020 | 广州 | 020 |
| 广东 | 020 | 深圳 | 0755 |
| 北京 | 010 | 北京 | 010 |
| 上海 | 021 | 上海 | 021 |
| 江苏 | 025 | 南京 | 025 |
| 浙江 | 0571 | 杭州 | 0571 |
| 四川 | 028 | 成都 | 028 |
| 湖北 | 027 | 武汉 | 027 |

> 省市编码以手机号归属地为准，可在中国移动 App「我的」→「套餐详情」查看归属地后对照填写。
