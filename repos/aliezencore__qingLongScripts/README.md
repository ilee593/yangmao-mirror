# 青龙签到脚本合集

集中管理电信、联通、统一茄皇与 WPS 的 Python 签到脚本。每个项目独立配置、独立运行，可部署到青龙面板或在本地执行。

## 项目导航

| 目录 | 功能 | 使用说明 |
| --- | --- | --- |
| [ct-jindou-sign](ct-jindou-sign/) | 电信签到、赚金豆、云宝及可选转盘 | [README](ct-jindou-sign/README.md) · [设备授权与青龙部署](ct-jindou-sign/QINGLONG_SETUP.md) |
| [china-unicom](china-unicom/) | 联通签到、权益任务、云盘及区域活动 | [README](china-unicom/README.md) · [环境变量示例](china-unicom/.env.example) |
| [tyqh](tyqh/) | 统一茄皇签到、任务、好友能量与浇水 | [README](tyqh/README.md) · [环境变量示例](tyqh/.env.example) |
| [wps-daily-tasks](wps-daily-tasks/) | WPS 任务中心、天天领福利、办公助手及小程序签到 | [README](wps-daily-tasks/README.md) · [环境变量示例](wps-daily-tasks/.env.example) |

```text
qingLongScripts/
├── ct-jindou-sign/    # 电信脚本、设备授权工具、离线测试
├── china-unicom/      # 联通 chinaUnicom.py、依赖与配置说明
├── tyqh/              # 统一茄皇 tyqh.py、依赖与配置说明
└── wps-daily-tasks/   # WPS WPS.py、依赖与配置说明
```

## 部署方式

### 整仓库管理

有容器终端访问权限时，可以将仓库克隆到青龙脚本目录：

```bash
cd /ql/data/scripts
git clone https://github.com/aliezencore/qingLongScripts.git
cd qingLongScripts
python3 -m pip install -r ct-jindou-sign/requirements.txt
python3 -m pip install -r china-unicom/requirements.txt
python3 -m pip install -r tyqh/requirements.txt
python3 -m pip install -r wps-daily-tasks/requirements.txt
```

也可在青龙“依赖管理 → Python3”安装 `requests`、`pycryptodome`、`PySocks`、`cryptography`、`loguru`。其中电信只必需 `requests`，联通必需 `requests` 和 `pycryptodome`，SOCKS 代理需要 `PySocks`；统一茄皇需要 `cryptography`，WPS 需要 `loguru`。

按各项目 README 配置环境变量后，创建四个独立任务：

| 名称 | 命令 | 六段定时规则 |
| --- | --- | --- |
| 电信签到赚豆 | `task qingLongScripts/ct-jindou-sign/main.py` | `0 5 8 * * *` |
| 联通每日签到 | `task qingLongScripts/china-unicom/chinaUnicom.py` | `0 10 8 * * *` |
| 统一茄皇每日任务 | `task qingLongScripts/tyqh/tyqh.py` | `0 0 7,12,18 * * *` |
| WPS 每日任务 | `task qingLongScripts/wps-daily-tasks/WPS.py` | `0 30 8 * * *` |

示例分别在每天 08:05、08:10、07/12/18 点、08:30 执行；容器时区应为 `Asia/Shanghai`，任务使用单实例模式。电信首次运行前需在电脑完成设备授权，并设置 `CT_TASKS=sign,earn,yunbao`。联通的功能开关在脚本顶部 `globalConfig`，统一茄皇的邀请开关在脚本顶部常量，WPS 的模块开关在 `CFG_MODULES`，请先阅读各自的默认行为。

脚本路径以青龙“脚本管理”中的实际目录为准；使用订阅管理拉取时，目录名称可能不同。电信的 `purecrypto.py` 必须与 `main.py` 同目录。

更新代码：

```bash
cd /ql/data/scripts/qingLongScripts
git pull --ff-only
```

若修改过联通 `globalConfig`、统一茄皇的邀请常量或 WPS 的 `CFG_MODULES`，先保存本地改动再更新，合并时保留自己的开关设置。

### 手动上传

下载仓库后，按各项目 README 将文件上传到青龙中的 `ct-jindou-sign/`、`china-unicom/`、`tyqh/` 和 `wps-daily-tasks/` 目录。此时任务命令去掉前面的 `qingLongScripts/`。先手动运行并查看业务日志，再启用定时；已有相同任务时更新其路径，避免重复执行。

## 配置与验证

- 电信账号变量为 `CT_PHONE`、`CT_PASSWORD`；联通为 `chinaUnicomCookie`；统一茄皇为 `TYQH`；WPS 为 `WPS_TASK_CK`。分别管理，不要混用。
- `.env.example` 仅提供示例，各脚本均不会自动加载 `.env`。
- 账号、密码、token、cookie、登录缓存和运行日志不要提交；仓库已配置相应忽略规则。
- 电信提供离线回归测试，见其 [开发与测试说明](ct-jindou-sign/README.md#开发与测试)。其余项目目前仅做语法检查，实际任务是否成功需看接口结果。
- 统一茄皇默认会绑定脚本内的邀请人，WPS 默认会执行任务与抽奖；首次运行前先确认这两个默认行为是否可接受。
- 外部活动和接口会变化；反馈问题时附脚本版本、运行环境与脱敏日志。
