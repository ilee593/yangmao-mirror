# 中国电信签到与金豆任务

使用 Python 执行中国电信 App 签到、赚金豆和云宝任务，支持青龙面板与本地运行、多账号以及登录缓存。

首次使用时，在电脑浏览器完成设备授权；日常任务交给青龙定时执行。设备授权需要本人完成滑块和短信验证。

本项目位于 [qingLongScripts 合集](../README.md) 的 `ct-jindou-sign/` 目录。以下本地命令均在本目录执行；整仓库克隆到青龙时，任务路径需加上实际仓库目录前缀，例如 `task qingLongScripts/ct-jindou-sign/main.py`。

## 功能

| 任务 | 配置值 | 说明 |
| --- | --- | --- |
| 每日签到 | `sign` | 查询签到状态，未签到时执行签到 |
| 赚金豆 | `earn` | 处理接口支持的访问、分享和领取任务，最多检查三轮 |
| 云宝 | `yunbao` | 领取当前等级金豆、喂养，并在每次喂养后检查等级权益 |
| 转盘 | `wheel` | 日常、签到、福利及月度转盘；按奖池和成本判断是否执行 |

视频播放、直播、充值等需要真实行为的任务会跳过。实际奖励和可用任务由服务端决定，不保证固定收益。

**快速开始使用 `sign,earn,yunbao`。代码在未设置 `CT_TASKS` 时默认包含 `wheel`，转盘可能消耗金豆，请显式配置任务范围。** 连签抽奖另由 `CT_SIGN_LOTTERY` 控制，默认关闭。

## 项目结构

```text
.
├── main.py                  # 日常任务、登录、接口与缓存
├── get_deviceid.py          # 本地设备授权网页
├── purecrypto.py            # 纯 Python 加密后备实现
├── requirements.txt         # 必需依赖
├── .env.example             # 环境变量说明
├── tests/test_regressions.py # 离线回归测试
├── QINGLONG_SETUP.md        # 青龙部署步骤
├── REVIEW.md                # 缺陷复核与修复记录
└── AGENTS.md                # 贡献指南
```

## 运行环境

- Python 3，当前回归测试使用 Python 3.12。
- 必需依赖：`requests>=2.28.0`。
- 可选依赖：`pycryptodome`。未安装时自动使用同目录的 `purecrypto.py`，无需编译 C 扩展。
- 已在青龙 2.23.0 验证签到、赚豆和云宝流程；其他版本的界面和路径可能不同。

在项目目录安装依赖：

```bash
python -m pip install -r requirements.txt
```

如果系统使用 `python3` 命令，将示例中的 `python` 替换为 `python3`。

## 第一步：设备授权

在有浏览器的电脑上运行：

```bash
python get_deviceid.py
```

浏览器会打开 [本机授权页面](http://127.0.0.1:8765/)。若未自动打开，可手动访问终端打印的地址。

1. 输入与日常任务配置相同的电信手机号，点击“获取滑块”。
2. 拖动滑块对准缺口，点击“发送短信”。
3. 填写短信验证码并提交，等待“授权成功”。
4. 可在成功卡片中输入电信服务密码，点击“验证”确认生效。
5. 全部号码授权完成后，按 `Ctrl+C` 关闭服务。

每个号码分别授权。设备可信状态由电信服务端维护；脚本按手机号计算 DeviceId，**无需手动填写 DeviceId，也无需把电脑上的缓存复制到青龙**。如果以后返回 `3006`，重新完成授权。

常用启动参数：

```bash
python get_deviceid.py --no-browser             # 不自动打开浏览器
python get_deviceid.py --port 18765             # 默认端口被占用时更换端口
python get_deviceid.py --host 0.0.0.0            # 允许局域网访问
```

默认仅监听 `127.0.0.1`。使用局域网模式时，在其他设备访问电脑的局域网 IP；仅在可信网络中使用，用完关闭服务。多个号码按顺序操作，不要同时在多个标签页授权。

## 第二步：部署到青龙

### 上传文件与安装依赖

在“脚本管理”创建 `ct-jindou-sign` 目录，上传 `main.py`、`purecrypto.py` 和 `get_deviceid.py`。保持三个文件在同一目录；设备授权脚本不需要加入定时任务。

常见 Docker 部署的文件位置：

```text
/ql/data/scripts/ct-jindou-sign/main.py
/ql/data/scripts/ct-jindou-sign/purecrypto.py
/ql/data/scripts/ct-jindou-sign/get_deviceid.py
```

在“依赖管理 → Python3”添加 `requests`，等待安装成功。无需额外安装 `pycryptodome`。

### 配置环境变量

在“环境变量”中添加并启用：

| 名称 | 示例值 |
| --- | --- |
| `CT_PHONE` | 你的电信手机号 |
| `CT_PASSWORD` | 你的电信服务密码 |
| `CT_TASKS` | `sign,earn,yunbao` |

面板中直接填值，不加引号。服务密码不是短信验证码，开头的 `0` 需要保留。

**脚本直接读取系统环境变量，不会自动加载 `.env`。** `.env.example` 仅作为配置参考。

### 创建定时任务

| 字段 | 内容 |
| --- | --- |
| 名称 | 电信签到赚豆 |
| 命令 | `task ct-jindou-sign/main.py` |
| 定时规则 | `0 5 8 * * *` |
| 实例模式 | 单实例 |

这里的脚本路径相对青龙脚本目录。定时规则是六段格式，表示**运行环境时间每天 08:05:00**；请确认容器时区为 `Asia/Shanghai`。

也可用以下已验证的命令固定本任务的执行范围。非标准安装需调整绝对路径：

```bash
env CT_TASKS=sign,earn,yunbao python3 /ql/data/scripts/ct-jindou-sign/main.py
```

命令中的 `CT_TASKS` 会覆盖面板同名变量。青龙执行器下需要使用 `env`，直接以 `CT_TASKS=...` 开头可能报 `command not found`。

保存后先手动运行一次，在日志中确认“登录成功”、各任务结果以及最终账号统计。确认成功后启用定时。需要补做动态任务时，可改为 `0 5 8,12,20 * * *`，对应每天 08:05、12:05、20:05。

## 本地运行

先完成设备授权，再在项目目录设置环境变量。

**Linux / macOS：**

```bash
export CT_PHONE='你的手机号'
export CT_PASSWORD='你的服务密码'
export CT_TASKS='sign,earn,yunbao'
python main.py
```

**Windows PowerShell：**

```powershell
$env:CT_PHONE = '你的手机号'
$env:CT_PASSWORD = '你的服务密码'
$env:CT_TASKS = 'sign,earn,yunbao'
python main.py
```

`.ct_cache.json` 会在脚本目录生成，用于复用登录 token。缓存写入采用临时文件和原子替换；请保证目录可写，并避免多个进程同时运行同一份脚本。

## 配置参考

| 变量 | 代码默认值 | 说明 |
| --- | --- | --- |
| `CT_PHONE` | 无 | 手机号；支持 `&` 或换行分隔多个账号 |
| `CT_PASSWORD` | 无 | 电信服务密码；支持逐账号配置或共用一个密码 |
| `CT_TASKS` | `sign,earn,wheel,yunbao` | 逗号分隔；执行顺序固定为签到、赚豆、转盘、云宝 |
| `CT_SIGN_LOTTERY` | `false` | 连签 7、15、28 天对应档位抽奖，与 `wheel` 独立 |
| `CT_WHEEL_TIMES` | `3` | 每个转盘本次运行最多尝试次数，仍受服务端限制；`0` 不抽 |
| `CT_WHEEL_REQUIRE_PHONE` | `true` | 开启奖池筛选；有话费可执行，否则检查金豆概率和收益期望 |
| `CT_WHEEL_MIN_BEAN_RATE` | `0.4` | 无话费时的最低金豆概率，同时要求期望收益不低于成本 |
| `CT_YUNBAO_FEED` | `-1` | `-1` 喂至服务端停止，`0` 只领奖，正数限制次数 |
| `CT_PROXY` | 无 | HTTP/HTTPS 代理地址，例如 `http://127.0.0.1:7890` |

`CT_WHEEL_REQUIRE_PHONE=false` 会绕过奖池筛选，但不会绕过次数、余额等限制。月度转盘未公开单次成本时跳过。`CT_YUNBAO_FEED=-1` 另有 1000 次异常保护上限。

青龙容器中的 `127.0.0.1` 指容器自身，不是运行浏览器的电脑。

### 多账号

以下是变量的值示例。在 shell 中设置时，按上面的方式加引号，避免 `&` 被当作命令符号。

```ini
# 手机号与密码一一对应
CT_PHONE=手机号A&手机号B
CT_PASSWORD=密码A&密码B

# 或者把每个账号的密码写在手机号后；此时无需 CT_PASSWORD
CT_PHONE=手机号A#密码A&手机号B#密码B
```

也可将 `&` 换成换行。如果所有号码共用密码，`CT_PASSWORD` 只填一个值。不要混用带 `#密码` 和不带密码的账号格式；每个号码都需单独授权。

## 错误处理与排查

| 现象 | 处理方式 |
| --- | --- |
| `3006` / 设备未信任 | 在电脑运行授权脚本，为相同号码完成滑块和短信验证 |
| 授权页面打不开或打开了其他应用 | 查看终端报错，使用 `--port 18765` 并访问对应端口 |
| 获取滑块失败 | 查看页面底部错误，检查电脑到电信接口的连接及代理配置 |
| `No module named requests` | 在实际运行脚本的 Python 环境安装依赖 |
| `No module named purecrypto` | 将 `purecrypto.py` 放到主脚本同目录 |
| 缺少账号或密码 | 检查环境变量是否启用、拼写和分隔顺序是否正确 |
| 定时与预期相差 8 小时 | 检查青龙容器时区和日志时间 |
| 任务返回成功但没增加金豆 | 服务端可能校验真实行为或延迟结算，以余额和任务状态为准 |

网络请求最多尝试三次；重试耗尽会报告错误。子任务异常会被隔离，后续任务仍继续。余额查询失败按“未知”处理，不将其当成零计算收益。

退出码：`0` 表示账号流程未报告失败，`1` 表示存在失败账号或未处理异常，`2` 表示账号列表为空或任务配置无效。**退出码不是逐项奖励到账凭据，仍需结合日志判断**；部分服务端返回会以跳过或停止处理。

云宝在喂养前领取当前等级权益，每次喂养后重新检查，领取失败则停止喂养。服务端已不允许领取的旧等级奖励无法通过本脚本补领。

## 开发与测试

安装依赖后执行：

```bash
python -m unittest discover -s tests -v
python -m py_compile main.py get_deviceid.py purecrypto.py
python purecrypto.py
```

回归测试使用标准库 `unittest` 和模拟接口，不触发真实短信或抽奖；加密自检成功时输出 `purecrypto self-test OK`。测试覆盖账号解析、网络重试、任务隔离、余额未知、等级领奖顺序、奖池判断和缓存写入失败等场景。

贡献约定见 [AGENTS.md](AGENTS.md)，缺陷复核记录见 [REVIEW.md](REVIEW.md)。修改配置时同步更新本文件与 `.env.example`。

## 凭据与日志

手机号、服务密码由环境变量提供；短信验证码在授权页面输入。不要提交真实 `.env`、`.ct_cache.json` 或授权日志，这些文件已加入 `.gitignore`。提交 Issue 时只附脱敏日志，不附 token、验证码或服务密码。

项目目前通过标准输出记录结果，未集成外部通知推送。服务端接口、奖励及活动规则可能变化，问题反馈请注明 Python、青龙版本和脱敏后的错误信息。
