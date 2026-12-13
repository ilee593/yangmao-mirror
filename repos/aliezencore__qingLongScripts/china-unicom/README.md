# 中国联通签到与日常任务

中国联通 Python 脚本，当前文件版本为 **v1.0.5**。支持多账号、服务密码登录、Token 登录及登录缓存，可在青龙面板或本地运行。

## 功能与默认配置

功能开关位于 [chinaUnicom.py](chinaUnicom.py) 顶部的 `globalConfig` 字典，使用 Python 的 `True` / `False`；这些开关不是环境变量。

| 开关 | 功能 | 默认 |
| --- | --- | --- |
| `enable_sign` | 首页签到与任务 | 开启 |
| `enable_ttlxj` | 天天领现金 | 开启 |
| `enable_ltzf` | 联通祝福 | 开启 |
| `enable_market` | 权益超市 | 开启 |
| `enable_security` | 安全管家 | 开启 |
| `enable_ltyp` | 联通云盘 | 开启 |
| `enable_aiting` | 联通爱听 | 开启 |
| `enable_wostore` | 沃云手机 | 开启 |
| `enable_regional` | 新疆、河南、云南区域活动 | 开启 |
| `enable_woread` | 联通阅读 | 关闭 |

`sign_config.run_grab_coupon` 默认关闭；`market_config` 中浇水、任务、会员中心、抽奖、领奖均默认开启。`refresh_device_id` 默认关闭，可通过 `chinaUnicomUuid` 指定设备标识。

**默认行为包含抽奖，以及云盘文件上传和重复文件清理。** 安全管家还会调用号码标记、黑名单和通讯录同步接口。只需要首页签到时，将其他 `enable_*` 开关设为 `False`，并保留抢兑关闭。活动是否可用取决于账号、归属地及服务端规则。

## 文件与依赖

```text
china-unicom/
├── chinaUnicom.py      # 主脚本
├── requirements.txt   # requests、PySocks、PyCryptodome
├── .env.example       # 环境变量示例
└── README.md
```

使用 Python 3。在当前目录安装：

```bash
python3 -m pip install -r requirements.txt
```

青龙中也可在“依赖管理 → Python3”分别添加 `requests`、`pycryptodome`、`PySocks`。`Crypto` 模块由 `pycryptodome` 提供，不要安装名为 `crypto` 的包。`PySocks` 用于可选的 SOCKS 代理。

## 青龙部署

1. 在“脚本管理”中新建 `china-unicom` 目录，上传 `chinaUnicom.py`。
2. 安装上述依赖。
3. 在“环境变量”添加并启用 `chinaUnicomCookie`，值为 `你的手机号#你的联通服务密码`，不加引号。服务密码不是短信验证码。
4. 创建以下任务，选择单实例模式，先手动运行检查登录与各任务日志，再启用定时。

| 字段 | 内容 |
| --- | --- |
| 名称 | 联通每日签到 |
| 命令 | `task china-unicom/chinaUnicom.py` |
| 定时规则 | `0 10 8 * * *` |

六段规则表示运行环境时间每天 08:10:00，容器时区应为 `Asia/Shanghai`。若按[仓库首页](../README.md)整仓库克隆，命令改为 `task qingLongScripts/china-unicom/chinaUnicom.py`；订阅拉取后按实际目录调整。

### 账号格式

| 格式 | 说明 |
| --- | --- |
| `手机号#服务密码` | 首次登录获取 Token，后续尝试复用缓存 |
| `token_online#AppId` | 使用已有 Token 和对应 AppId |
| `token_online#AppId#手机号` | 显式提供手机号，便于关联账号缓存 |
| `token_online` | 兼容旧格式；优先使用带 AppId 的格式 |

多账号用 `&` 或换行分隔，例如：

```text
手机号A#密码A&手机号B#密码B
```

仅填手机号时依赖已有缓存，不适合首次配置。Token 失效后需更新凭据；若返回登录风控或身份验证要求，先在联通 App 完成本人验证。电信项目的设备授权工具不适用于联通。

## 本地运行

在脚本目录执行；Windows 可将 `python3` 换成 `python`。

**Linux / macOS：**

```bash
export chinaUnicomCookie='你的手机号#你的服务密码'
python3 chinaUnicom.py
```

**Windows PowerShell：**

```powershell
$env:chinaUnicomCookie = '你的手机号#你的服务密码'
python chinaUnicom.py
```

脚本直接读取环境变量，不会自动加载 `.env`。shell 中要给账号值加引号，避免 `&` 被解释成命令符号。

## 环境变量参考

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `chinaUnicomCookie` | 无 | 必填，账号或 Token 配置 |
| `chinaUnicomUuid` | 自动生成 | 可选设备 UUID；强制刷新开关开启时忽略此值 |
| `UNICOM_TEST_MODE` | 空 | 设置 `query` 时仅查询资产；正常运行时删除或禁用 |
| `UNICOM_PROXY_API` | 无 | 代理提取接口，支持 JSON/TXT；不是直接代理地址 |
| `UNICOM_PROXY_TYPE` | `socks5` | 代理类型，可选 `http` 或 `socks5` |
| `UNICOM_GRAB_AMOUNT` | `5` | 抢兑面额，仅对应功能开启时使用 |
| `UNICOM_GRAB_URL` | 内置联通接口 | 可选覆盖抢兑接口 |
| `UNICOM_ATTEMPT_COUNT` | `1` | 新疆月度抽奖尝试次数，最小为 1 |
| `XJ_ACTIVITY_YEAR` / `XJ_ACTIVITY_MONTH` | 当前年月 | 新疆活动选择；月份用 `Jan`、`Feb` 等英文缩写 |
| `XJ_USER_AGENT` | 内置 UA | 新疆活动请求的 User-Agent |
| `UNICOM_CLOUD_UPLOAD_TIMEOUT` | `120` | 云盘上传超时秒数 |
| `UNICOM_CLOUD_UPLOAD_PROGRESS_BYTES` | `6376590` | 云盘上传进度字节数及默认测试文件大小 |
| `UNICOM_CLOUD_UPLOAD_FILENAME` | `8648` | 云盘上传文件名 |
| `UNICOM_CLOUD_UPLOAD_FILE` | 自动生成测试图片 | 指定上传文件路径；填写后会上传该文件 |
| `UNICOM_CLOUD_LOTTERY_ACTIVITY_ID` | 自动识别 | 可选指定云盘抽奖活动 |

未设置 `UNICOM_PROXY_API` 时，脚本会移除进程中的 `http_proxy` / `https_proxy` 及其大写形式。如需代理，请使用脚本提供的变量。

`UNICOM_TEST_MODE=query` **不是离线测试**：仍会登录、请求服务端、更新缓存及尝试发送通知。

## 缓存与通知

- 登录缓存保存在脚本同目录的 `unicom_token_cache.json`，目录需要可写；迁移脚本目录后缓存不会自动迁移。该文件包含登录信息，已加入仓库忽略规则。
- 通知使用可选的 `notify.send`。需要推送时，将自行配置的兼容 `notify.py` 放到脚本同目录，或确保它在 Python 模块搜索路径中，并配置相应渠道。仓库不包含通知组件。
- 未配置通知时，末尾可能显示推送失败，不代表前面的签到失败。执行结果以各业务日志为准。

## 排查与验证

| 现象 | 处理 |
| --- | --- |
| 找不到 `Crypto` | 在实际运行脚本的 Python 环境安装 `pycryptodome` |
| 找不到 `requests` 或 SOCKS 支持 | 安装 `requirements.txt` 中的依赖 |
| 未找到账号配置 | 检查 `chinaUnicomCookie` 的大小写、值与启用状态 |
| 登录失败 | 检查服务密码或更新 Token；先在 App 排查账号状态 |
| 活动接口失败、任务无奖励 | 检查活动是否结束及账号资格，以 App 和服务端状态为准 |
| 面板显示成功但业务未完成 | 查看账号和任务日志；当前脚本不会把所有业务失败转换为非零退出码 |

离线语法检查：

```bash
python3 -m py_compile chinaUnicom.py
```

当前目录尚无自动化回归测试；语法检查不代表所有线上活动已验证。保留原文件版本说明；本次入库整理未重新执行真实账号任务。反馈问题前请移除日志中的手机号、AppId、Token、密码及代理凭据。
