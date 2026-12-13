# WPS 每日任务

WPS 任务中心、天天领福利、办公助手、新版任务中心与超级会员小程序的每日签到/任务/抽奖脚本。多账号、可选并发与代理，可在青龙面板或本地运行。

## 功能与默认配置

模块开关位于 [WPS.py](WPS.py) 顶部的 `CFG_MODULES` 字典，使用 Python 的 `True` / `False`；这些开关不是环境变量。

| 模块 | 键 | 行为 | 默认 |
| --- | --- | --- | --- |
| WPS 任务中心 | `task_center` | 签到、执行任务、抽奖 | 开启 |
| 天天领福利 | `fragment_collect` | 签到、碎片抽奖 | 开启 |
| 办公助手 | `assistant` | 领取任务奖励、抽奖 | 开启 |
| 新版任务中心 | `pc_task_center` | 只做 allowlist 内的补充任务、抽奖 | 开启 |
| 超级会员小程序 | `svip_applet` | 小程序打卡签到 | 开启 |

**默认会执行任务并消耗抽奖次数**（抽奖次数单模块最多循环 10 次）。任务中心里带“消费、邀请、微博、苏宁易购、开通会员”字样的任务会被跳过；新版任务中心只处理 `PC_EXTRA_TASK_TITLES` 中的 7 个任务，避免误做邀请/消费/认证类。

任务中心签到依赖**第三方签名服务** `py.leishennb.icu`：先用内置公钥加密，再向该服务换取签名。服务不可用或返回异常时，这一步签到会失败，其余模块不受影响。

## 文件与依赖

```text
wps-daily-tasks/
├── WPS.py              # 主脚本
├── requirements.txt    # requests、loguru
├── .env.example        # 环境变量示例
└── README.md
```

使用 Python 3。在当前目录安装：

```bash
python3 -m pip install -r requirements.txt
```

青龙中也可在“依赖管理 → Python3”添加 `requests`、`loguru`。脚本关闭了 SSL 校验并会忽略 `urllib3` 的告警，这是为了兼容证书异常的接口，不是配置错误。

## 青龙部署

1. 在“脚本管理”中新建 `wps-daily-tasks` 目录，上传 `WPS.py`。
2. 安装上述依赖。
3. 在“环境变量”添加并启用 `WPS_TASK_CK`，见下方账号格式。
4. 创建以下任务，选择单实例模式，先手动运行确认 Cookie 有效，再启用定时。

| 字段 | 内容 |
| --- | --- |
| 名称 | WPS 每日任务 |
| 命令 | `task wps-daily-tasks/WPS.py` |
| 定时规则 | `0 30 8 * * *` |

六段规则表示运行环境时间每天 08:30:00，容器时区应为 `Asia/Shanghai`。若按[仓库首页](../README.md)整仓库克隆，命令改为 `task qingLongScripts/wps-daily-tasks/WPS.py`；订阅拉取后按实际目录调整。

### 账号格式

| 格式 | 说明 |
| --- | --- |
| `备注#cookie` | 备注只用于日志区分，cookie 是完整请求头字符串 |
| `cookie` | 只填 cookie，账号名自动生成 `User_N` |

多账号用换行或 `&` 分隔：

```text
账号A#uid=...; act_csrf_token=...; 其他字段=值
账号B#uid=...; act_csrf_token=...; 其他字段=值
```

Cookie 获取方式：浏览器登录 <https://account.wps.cn/>，打开开发者工具，在 `https://account.wps.cn/p/auth/check` 请求的请求头里复制完整 `cookie`。**必须包含 `uid` 与 `act_csrf_token`**，后者缺失会导致签到与任务接口返回失败。缺少 `uid` 时账号会显示为 `Unknown`，基本等于无效。

Cookie 会过期。签到或任务开始返回未登录/无权限时，重新抓取一次即可，不需要改脚本。

## 本地运行

在脚本目录执行；Windows 可将 `python3` 换成 `python`。

**Linux / macOS：**

```bash
export WPS_TASK_CK='账号A#uid=...; act_csrf_token=...'
python3 WPS.py
```

**Windows PowerShell：**

```powershell
$env:WPS_TASK_CK = '账号A#uid=...; act_csrf_token=...'
python WPS.py
```

脚本直接读取环境变量，不会自动加载 `.env`。shell 中要给完整值加引号，避免 `&` 和分号被解释成命令符号。

## 环境变量参考

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `WPS_TASK_CK` | 无 | 必填，账号 Cookie 配置 |
| `WPS_CONCURRENCY` | `3` | 并发线程数 |
| `WPS_PROXY_API` | 空 | 代理提取接口，支持 JSON 或 `ip:port` 纯文本；不是直接代理地址 |
| `WPS_DELAY_START` | `0` | 启动随机延时上限（秒），在 `1~N` 之间随机等待 |

并发与代理的关系需要留意：

- **未配置 `WPS_PROXY_API` 时直接使用本机 IP**，多账号同时请求容易被风控，账号多时把 `WPS_CONCURRENCY` 降到 1~2。
- **配置了代理后，某个账号拿不到可用代理就会跳过执行**（结果标记为 `🚫 跳过`），这是刻意保守的设计，不会回落到本机 IP。
- 代理提取受全局锁保护，提取后固定等待 1.5 秒，适配常见的 1 次/秒限流；验证失败会重试，最多 3 轮。

## 输出与通知

运行结束会打印账号汇总表，并推送同样内容：

| 列 | 含义 |
| --- | --- |
| 账号 | `备注(脱敏UID)`，UID 显示为 `前2位***后2位` |
| 签到 | 成功签到模块数 / 3（任务中心、天天领福利、小程序） |
| 任务 | 已完成任务总数 |
| 抽奖 | 抽奖成功总次数 |
| 积分 | 最后从接口读到的积分 |
| 状态 | `✅ 正常` / `❌ 无效`（Cookie 失效）/ `❌ 异常` / `🚫 跳过`（代理失败） |

汇总之后还会逐账号列出各模块明细。通知使用可选的 `notify.send`，标题为“WPS每日任务PRO”；未配置 `notify.py` 时只在控制台输出，日志会提示“未配置推送”。

脚本**不写任何缓存文件**，Cookie 只在内存中使用；账号多时每次运行都会重新登录式请求。

## 排查与验证

| 现象 | 处理 |
| --- | --- |
| 无法获取用户信息，Cookie 可能失效 | 重新抓取 Cookie，确认 `uid`、`act_csrf_token` 都在 |
| 获取签名参数失败 | 第三方签名服务不可用或改变了协议，属于外部依赖问题 |
| 签到提示“今日已签到” | 正常，计为签到成功 |
| 任务日志显示跳过 | 命中 `skip_keywords` 或被 allowlist 排除，属于预期行为 |
| 抽奖立即结束 | 当天次数已用完或接口拒绝，看日志里的 `msg` |
| 代理模式下账号被跳过 | 代理 API 无法返回可用 IP，检查配额与返回值格式 |
| 结果表格里 UID 是 `Unknown` | Cookie 缺 `uid` 字段 |
| 线程执行异常 | 多为网络超时；降低并发重试 |

离线语法检查：

```bash
python3 -m py_compile WPS.py
```

当前目录无自动化回归测试。活动 ID、组件 ID、页面参数都是硬编码在脚本里的，WPS 调整活动后需要同步更新；反馈问题时附运行环境与脱敏日志，**不要贴原始 Cookie**。
