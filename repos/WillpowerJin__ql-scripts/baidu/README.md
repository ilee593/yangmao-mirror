# 百度推荐官（优选推荐官）

[← 返回脚本总览](../README.md)

社区脚本「百度体验官 1.1」重写为仓库统一风格：`daily.py`。
已移除原脚本的**邀请绑定逻辑**与推广内容，只做任务和提现。

账密登录（RSA 加密，支持短信二次验证）或 Cookie 登录：

```text
wappass /wp/api/login（裸 RSA 加密账密，固定设备指纹）
 → 必要时短信二次验证（/v3/api/auth/widget）
 → BDUSS → 组装完整 Cookie，缓存在本地 state/accounts.json
 → shopping /koc/v2/async 拉任务面板
 → cardclk/register 领搜索词 → 访问搜索结果页
 → 打开结果里的任务落地页（询价=spu/item，知识=spu/params，攻略=rank/self 或 sf 二楼页）
 → 取落地页「运营球」yun-ying-ball 挂载的 ftask_info
 → /api/fission/complete 领奖（金币）
 → 可选 /koc/v2/convert 兑换 + /koc/v2/withdraw 提现
```

> 注意：领奖的 ftask_info 必须取自任务落地页里的运营球，
> 直接用搜索页 URL 里带的那份会被服务端软拒（status=0 但 errText=网络开小差了）。

> 仅供学习。账号与资产风险自负。密码只用于登录换 BDUSS，
> 登录态只缓存在本地/青龙状态目录（600 权限），不入仓库。

## 上车前置（手动做一次）

1. 手机装**百度 App**，登录要跑的账号，搜索「百度推荐官」进入活动页，
   确认能看到金币和任务面板（部分账号需要先报名/开通活动）。
2. 想自动提现：电脑打开 [百付宝](https://epay.baidu.com) 登录同账号，**绑定支付宝**
   （提现最低 0.5 元，14000 金币 = 1 元）。
3. 准备账号凭证，二选一：
   - **手机号 + 密码**（推荐）：首次登录若触发短信验证，按提示在 60 秒内填验证码，
     之后登录态缓存免密；
   - **抓包 Cookie**：抓百度 App 任意请求，复制含 `BDUSS` 的整串 Cookie（会过期）。
4. （可选，更稳）抓包百度 App 请求 URL 里的 `zid` 参数，配到 `BAIDU_ZID` / `zid`，
   用自己真机的设备指纹比内置值更不容易触发风控。

## 会做什么

1. 登录（账密 RSA / Cookie / 本地缓存登录态，三级回退）
2. 拉取任务面板并打印金币、等级、今日进度
3. 按类型做任务（顺序：随机搜索 → 京东券 → 穿搭 → 商品点击，风控严的放最后）：
   - `randomsearch` 随机搜商品点击（发金币）
   - `jump` 领京东券（不发金币）
   - `dress` 穿搭助手对话（发金币）
   - `cardclk` 商品询价/知识/攻略点击（发金币，风控最严）
4. 可选：金币兑换现金 + 提现到支付宝（`cash_out` / `--cash-out`）
5. 汇总日志 + 青龙统一通知 / Bark / PushPlus

## 本地（电脑）

```bash
cd baidu
cp config.example.yaml config.yaml   # 填写账号
pip install -r requirements.txt
python3 daily.py                     # 跑任务
python3 daily.py --info              # 只查金币/进度
python3 daily.py --cash-out          # 跑完强制兑换+提现
```

首次账密登录触发短信验证时，本地直接在终端输入验证码即可。

## 青龙

- 定时建议：`20 9 * * *`，晚上补一次 `30 21 * * *`；超时建议 ≥20min
- 依赖：Python3 `requests`
- 环境变量：

| 变量 | 必填 | 说明 |
|------|------|------|
| `BAIDU_ACCOUNTS` | 二选一 | `备注#手机号#密码[#代理]`，多账号 `&` 或换行 |
| `BAIDU_COOKIE` | 二选一 | `备注#BDUSS=xxx; ...`，多账号 `&` 或换行 |
| `BAIDU_TASK_TYPES` | 否 | 默认 `cardclk,randomsearch,jump,dress`（环境变量优先于 config.yaml） |
| `BAIDU_MAX_PER_TASK` | 否 | 每任务最多次数，默认 0 = 跑满 |
| `BAIDU_CASH_OUT` | 否 | `1` = 做完自动兑换 + 提现 |
| `SMS_CODE` | 需要时 | 登录触发短信验证时，面板里填入收到的验证码（默认等 60 秒） |
| `BAIDU_SMS_WAIT` | 否 | 等验证码秒数，默认 60 |
| `BAIDU_CUID` / `BAIDU_ZID` | 否 | 设备指纹，建议填真机抓包值 |
| `BAIDU_PROXY_POOL` | 否 | 全局代理池，换行分隔；触发 anti 风控时轮换 |
| `BAIDU_DELAY` | 否 | 任务间隔秒，`"5-10"` |
| `BAIDU_TIMEOUT` | 否 | 请求超时秒，默认 25 |

代理格式（账号行第 4 段或代理池）：`host:port` / `host:port:user:pass` /
`user:pass@host:port`，末尾带到期日期会自动忽略。

## 注意事项

- **风控**：`anti` / `50052` 是百度风控。登录被拦换网络或等 10–30 分钟；
  做任务被拦可配代理池（一账号一固定 IP 效果最好），无代理时该项当天跳过。
- **设备指纹**：内置 zid 是别人真机的值，多账号共用同一指纹有连坐风险，
  建议每个环境换成自己的 `BAIDU_CUID` / `BAIDU_ZID`。
- **登录态缓存**：`state/accounts.json` 存 BDUSS/Cookie（敏感，勿提交，已入 .gitignore）；
  Cookie 失效删掉该文件对应账号即可重登。
- **收益量级**：14000 金币 ≈ 1 元，单日单号收益有限，别指望发财。
