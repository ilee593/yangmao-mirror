# AI世界 每日任务 / 领取服务器产出 / 查询资产

[← 返回脚本总览](../README.md)

AI世界（`aiworld.start0699.top`）账密登录 → 校验登录态 → 按任务执行：

- `daily`：查每日任务进度 → 按剩余次数逐次上报看广告（每次 +0.5 算力）→
  复查进度，看满后收取今日 XQ（需已实名）
- `server`：领取已质押服务器的产出
- `assets`：查询算力 / XQ / 金币 / 实名状态 / 今日可收 XQ

多账号并发、可配代理，逻辑与社区原脚本一致。


---

## 任务

| `AIW_TASK` | 做什么 |
|------------|--------|
| `daily`（默认） | 每日任务：看广告上报 + 看满后收取今日 XQ |
| `server` | 查询并领取已质押服务器的产出 |
| `assets` | 只查询，不领取 |

`AIW_MODE=dry-run`（或 `--dry-run`）只登录查询，不上报不领取。

---

## 账号格式

青龙 → 环境变量 → 新建。

**推荐变量：`AIW`**

```text
手机号#密码
手机号#密码#备注
```

也兼容原脚本写法 `手机号----密码`。多账号用 `&` 或换行分隔。

---

## 青龙

### 依赖

```text
requests
```

### 环境变量

| 变量 | 说明 |
|------|------|
| `AIW` | 推荐，`手机号#密码[#备注]`，多账号 `&` 或换行 |
| `AIWORLD` | 兼容旧格式 `手机号----密码` |
| `AIW_TASK` | `daily` / `server` / `assets`，默认 `daily` |
| `AIW_CONCURRENCY` | 并发账号数，默认 2 |
| `AIW_DELAY_MIN` | 看广告间隔下限秒，默认 5 |
| `AIW_DELAY_MAX` | 看广告间隔上限秒，默认 30 |
| `AIW_CHANNELS` | 广告渠道，默认 `8,28,29` |
| `AIW_MODE` | `run` / `dry-run`（dry-run 只查询，不上报不领取） |
| `AIW_DELAY` | 启动前随机延迟秒数上限 |
| `AIW_PROXY_API` | 代理提取接口，返回文本含 `ip:port` 即可；每个账号整轮绑定一个 |
| `AIW_STATE_DIR` | 凭证缓存目录，青龙默认 `/ql/data/aiworld` |
| `BARK_URL` / `PUSHPLUS_TOKEN` | 本地通知；青龙自动走 `notify.py` |

### 定时

```text
20 8 * * *
```

看广告有 5~30 秒随机间隔，任务会跑一阵；建议加 `AIW_DELAY=600` 错峰。

---

## 本地运行

```bash
cd aiworld
pip install -r requirements.txt
cp config.example.yaml config.yaml   # 填手机号和密码
python3 daily.py --check-config     # 只校验配置，不联网
python3 daily.py --dry-run          # 只登录查询，不上报不领取
python3 daily.py                    # 跑默认 daily 任务
```

其它参数：

```bash
python3 daily.py -c /path/to/config.yaml
python3 daily.py --task assets        # 只查询资产
python3 daily.py --task server        # 只领服务器产出
python3 daily.py --task daily         # 每日任务（看广告 + 收 XQ）
python3 daily.py --delay-min 10 --delay-max 60
python3 daily.py --channels 8,28,29
python3 daily.py --concurrency 3
python3 daily.py --delay 600          # 启动前随机延迟 0~600 秒
python3 daily.py -v                   # 调试日志（打印每次请求）
```

退出码：`0` = 全部成功；`1` = 有账号失败或配置无效。

---

## 文件

```text
aiworld/
  daily.py
  config.example.yaml
  requirements.txt
  README.md
  state/                  # 凭证缓存，已 gitignore
```

---

## 说明

- 设备号按 `md5("aiworld:" + 手机号)[:16]` 固定生成，与原脚本一致。
- token 缓存到状态目录（权限 `600`），仅用于排查，不影响登录流程。
- 未配置 `AIW_PROXY_API` 时 `session.trust_env = False`，不走系统代理。
- 手机号、token 输出前已脱敏。
- 通知失败不影响主流程。
- 仅供学习交流，请遵守平台服务条款；账号与资产风险自负。
