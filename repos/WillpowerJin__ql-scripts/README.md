# 青龙脚本集合

个人维护的 [青龙面板](https://github.com/whyour/qinglong) 订阅脚本。

- 文档在各子目录 `README.md`；**订阅时建议用黑名单跳过说明文档**，只拉 `.py`。
- 账号、Cookie、密码、Bark 等**不要写进仓库**，请用青龙「环境变量」或本地不提交的 `config.yaml`。

仓库地址：<https://github.com/WillpowerJin/ql-scripts>

---

## 脚本列表（仓库已发布）

下表列出仓库内维护的项目；本地新增目录在首次推送前，GitHub 链接可能暂时 404。

| 目录 | 入口脚本 | 说明 | README |
|------|----------|------|--------|
| [hifiti](./hifiti/) | `checkin.py` | [HiFiNi 音乐磁场](https://www.hifiti.com/) 每日签到（Cookie 优先，失效可密码重登） | [README](./hifiti/README.md) |
| [xijiu](./xijiu/) | `daily.py` | 习酒君品荟：酒谷签到/种养/任务（原积分签到已移除） | [README](./xijiu/README.md) |
| [quark](./quark/) | `quark_checkin.py` | 夸克网盘每日签到领空间（需抓包参数） | [README](./quark/README.md) |
| [bilibili](./bilibili/) | `get_cookie.py` + `daily.py` | B 站：扫码拿 Cookie + 每日任务（**默认不投币，保硬币**） | [README](./bilibili/README.md) |
| [fanghua](./fanghua/) | `main.py` | 芳华未来：Token / 短信验证码登录 + 签到/刷视频挂机（密码登录已关闭） | [README](./fanghua/README.md) |
| [fun](./fun/) | `mine.py` | FUN 矿池：登录收矿/可选升级 + Bark（本地 `config.yaml` 或青龙 `FUN`；首次新设备短信绑定） | [README](./fun/README.md) |
| [tuiguangbao](./tuiguangbao/) | `daily.py` | 推广宝：登录看广告领奖（对齐 2.5 + Bark） | [README](./tuiguangbao/README.md) |
| [aliyun_dev](./aliyun_dev/) | `daily.py` | 阿里云开发者社区：签到/互动/领积分（支持账密或 Cookie） | [README](./aliyun_dev/README.md) |
| [kuailefeng](./kuailefeng/) | `daily.py` | 快乐蜂：手机号密码登录 + 免费/转盘抽奖（`/check` 自适应）+ Bark | [README](./kuailefeng/README.md) |
| [dianxin](./dianxin/) | `daily.py` | 电信 AI 奇遇：账密登录 + 创作任务攒积分换话费/抽奖 + Bark | [README](./dianxin/README.md) |
| [jinpinghu](./jinpinghu/) | `daily.py` | 今平湖：帐密登录 + 阅读任务 + 自动抽奖（多账号隔离，滑块支持 cv2/ddddocr/外部 OCR） | [README](./jinpinghu/README.md) |
| [tianyi](./tianyi/) | `daily.py` | 电信营业厅：签到 + 金豆任务 + 宠物喂养 + 金豆转盘（手机号/服务密码/AndroidID） | [README](./tianyi/README.md) |
| [telecom_rights](./telecom_rights/) | `daily.py` | 电信等级会员权益：准点查询/兑换话费等权益（依赖 `telecom_common`） | [README](./telecom_rights/README.md) |
| [bing](./bing/) | `daily.py` | 必应积分（国内版）：Cookie 登录 + 每日搜索/每日集/问答/精选任务 + 领取积分 + Bark | [README](./bing/README.md) |
| [kugou](./kugou/) | `daily.py` | 酷狗概念版：token 多账号 + 签到/满链任务/1105 循环/翻牌/福利中心 + Bark | [README](./kugou/README.md) |
| [huazhu](./huazhu/) | `daily.py` | 华住会：签到 + 积分/连签查询（**风控适配**：同盾 deviceToken + 极验验证码人工过，辅助页一键完成） | [README](./huazhu/README.md) |
| [ikea](./ikea/) | `daily.py` | 宜家家居：IKEA Token 每日签到（可选 `pull_token.py` 手机提取 Token） | [README](./ikea/README.md) |
| [sfsy](./sfsy/) | `daily.py` | 顺丰速运：APP/小程序签到 + 积分任务 + 生活特权（积分页 Cookie） | [README](./sfsy/README.md) |
| [1kf](./1kf/) | `daily.py` | 1KF 会员中心：Cookie 签到 + 可选抽奖 + 积分兑换余额（**一人一号**） | [README](./1kf/README.md) |
| [hykb](./hykb/) | `daily.py` | 好游快爆：爆米花农场/每日任务/口令/战令/爆友分（scookie 协议，奖励为虚拟爆米花） | [README](./hykb/README.md) |
| [zhixuanbao](./zhixuanbao/) | `daily.py` | 智选宝（即融AI）：YYB 代登录 + 福利中心签到（依赖自建 yyb-go） | [README](./zhixuanbao/README.md) |
| [baidu](./baidu/) | `daily.py` | 百度推荐官（优选推荐官）：账密/Cookie 登录 + 商品点击/随机搜索/穿搭攒金币，可自动兑换提现 | [README](./baidu/README.md) |
| [cmcc](./cmcc/) | `daily.py` | 中国移动 App 每日签到 + 领累计/连签奖励（需抓包 `app_token`，默认北京） | [README](./cmcc/README.md) |
| [workbuddy](./workbuddy/) | `daily.py` | WorkBuddy 桌面端：每日签到领积分 + 成长中心（旅行礼物/派 Buddy/盲盒/任务奖）+ Token 过期预警 | [README](./workbuddy/README.md) |
| [aiworld](./aiworld/) | `daily.py` | AI世界：账密登录 + 每日看广告任务/收取 XQ + 领取已质押服务器产出 + 算力/XQ/金币/实名查询（多账号并发/代理） | [README](./aiworld/README.md) |

`telecom_common/` 是 `tianyi` 与 `telecom_rights` 共用的电信登录 / Ticket / jt-sign 模块。
青龙订阅时请把它填到 **依赖文件**，不要放白名单；依赖文件会复制到脚本目录，但不会单独建任务。

### 入口与定时建议

| 脚本 | 青龙任务建议 | 备注 |
|------|----------------|------|
| `hifiti/checkin.py` | 每天定时 | 环境变量见子目录 README |
| `xijiu/daily.py` | 每天定时 | `XIJIU_ACCOUNTS` / `XIJIU_LOGIN_CODE`；酒谷滑块建议 `XIJIU_OCR_SERVER` |
| `quark/quark_checkin.py` | 每天定时 | `COOKIE_QUARK` 等 |
| `bilibili/get_cookie.py` | **手动**（Cookie 失效时） | 手机 B 站扫码 |
| `bilibili/daily.py` | 每天定时 | 依赖扫码缓存的 Cookie |
| `fanghua/main.py` | 每天定时 | 首次本地 `--sms-login` 拿 AppToken（或填 `FANGHUA_TOKEN`）；单号默认最长约 2h，任务超时请调大 |
| `fun/mine.py` | 每天定时 | 青龙 `FUN` / 本地 `config.yaml`；**首次新设备要短信绑定**（`FUN_CAPTCHA` 或 `--captcha`），之后定时即可；收矿开、升级建议先关 |
| `tuiguangbao/daily.py` | 每天定时 `0 9 * * *` | 环境变量 `TGB` 或 `TGB_ACCOUNTS`；超时建议 ≥15～20min |
| `aliyun_dev/daily.py` | 每天 **两次** `0 7,13 * * *`（都跑完整版） | Cookie：`aliyunWeb_data` / `ALIYUN_ACCOUNTS`；含领待收积分；超时 ≥15min |
| `kuailefeng/daily.py` | 每天定时 `0 9 * * *` | `KLF_ACCOUNTS` 或 `KLF=手机号#密码`；间隔默认随机 5–8s |
| `dianxin/daily.py` | 每 6 小时 `0 */6 * * *` | `DIANXIN=手机号#密码[#AndroidID][#备注]`；首次建议 `DIANXIN_MODE=observe` 试跑 |
| `jinpinghu/daily.py` | 每天定时 `5 9 * * *`（任务集 09:00 刷新） | `JPH=手机号#密码`（多账号 `&`）；首次先在 App 重置密码并绑定提现微信；滑块默认 cv2，也可 `JPH_OCR=remote` |
| `tianyi/daily.py` | 每天定时 `30 8 * * *` | `chinaTelecomAccount=手机号#服务密码#AndroidID[#备注]` 或 `TIANYI_ACCOUNTS`；直播任务较久，超时建议 ≥20min |
| `telecom_rights/daily.py` | 每天定时 `58 23 * * *` | `TELECOM_RIGHTS_ACCOUNTS=手机号#服务密码#AndroidID[#备注]`；依赖文件填 `telecom_common`；首次先 `--dry-run` |
| `bing/daily.py` | 每天两次 `20 8,20 * * *` | `BING_COOKIE`（兼容原变量 `by`）；签到需必应 App；超时建议 ≥20min |
| `kugou/daily.py` | 每天定时 `5 0 * * *` | `KUGOU_ACCOUNTS` 或 `KGGNB=备注#token#userid[#mid#dfid#devid]`；默认含 1105 循环，超时建议 ≥6h，快速跑用 `--once` |
| `huazhu/daily.py` | 每天定时 `15 8 * * *` | `HZ_TOKEN=userToken`（多账号 `&`）；**2026-12 起签到接口强制同盾 deviceToken + 极验验证码**：deviceToken 自动获取并持久化，极验需人工点一次（辅助页 URL 会推送），只查状态加 `--check` |
| `ikea/daily.py` | 每天定时 `20 8 * * *` | `IKEA_TOKEN=JWT`（多账号 `&`）；`pull_token.py` 仅本地用，订阅黑名单排除 |
| `sfsy/daily.py` | 每天定时 `0 8 * * *` | `sfsyUrl` / `SFSY_COOKIE` / `SFSY_ACCOUNTS`；Cookie 失效需重新抓积分页 |
| `1kf/daily.py` | 每天定时 `0 8 * * *` | `KF_ACCOUNTS` 或 `KF_COOKIE`（浏览器 Cookie）；抽奖默认关，积分 ≥20 自动兑余额 |
| `hykb/daily.py` | 每天定时 `10 8 * * *` | `HYKB_ACCOUNTS` 或 `HYKB_COOKIE`（活动 scookie，不是 Cookie 头）；安全模式默认开，超时 ≥30min |
| `zhixuanbao/daily.py` | 每天定时 `5 9 * * *` | `YYB_GO=http://yyb地址@OpenID[#备注]`；需先部署 yyb-go 并扫码绑号 |
| `baidu/daily.py` | 每天定时 `20 9 * * *`（可补 `30 21 * * *`） | `BAIDU_ACCOUNTS=备注#手机号#密码` 或 `BAIDU_COOKIE`；提现先绑支付宝；超时建议 ≥20min |
| `cmcc/daily.py` | 每天定时 `5 8 * * *` | `CMCC_ACCOUNTS=手机号#app_token[#备注]`；默认北京，非北京需设 `CMCC_PROVINCE_CODE` / `CMCC_CITY_CODE`；首次先 `--dry-run` |
| `workbuddy/daily.py` | 每天定时 `5 0 * * *` | `WORKBUDDY_ACCOUNTS=备注#token#uid`（多账号 `&`）或 `WORKBUDDY_TOKEN` + `WORKBUDDY_UID`；token/uid 用 `workbuddy/login/login.py` 短信验证码登录获取（不用装客户端）；`WORKBUDDY_GROWTH=0` 只签到 |
| `aiworld/daily.py` | 每天定时 `20 8 * * *` | `AIW=手机号#密码[#备注]`（多账号 `&`，兼容 `手机号----密码`）；`AIW_TASK=daily\|server\|assets`，`AIW_DELAY_MIN` / `AIW_DELAY_MAX` 看广告间隔、`AIW_CHANNELS` 渠道、`AIW_CONCURRENCY` 并发、`AIW_PROXY_API` 代理；首次先 `--dry-run` |

---

## 青龙订阅

### 面板怎么填（复制下面代码块，不要带 `\`）

青龙 → **订阅管理** → **创建订阅**。

青龙的白/黑名单规则是：**路径字符串是否包含关键字**（多个用英文竖线分隔），**不是正则**。  
因此不要写 `\.md`，也不要把 Markdown 表格里的 `\|` 原样粘进去。

```text
名称：     ql-scripts
类型：     公开仓库
链接：     https://github.com/WillpowerJin/ql-scripts.git
分支：     main
白名单：   hifiti|xijiu|quark|bilibili|fanghua|fun|tuiguangbao|aliyun_dev|kuailefeng|dianxin|jinpinghu|tianyi|telecom_rights|bing|kugou|huazhu|ikea|sfsy|1kf|hykb|zhixuanbao|baidu|cmcc|workbuddy|aiworld
黑名单：   pull_token|workbuddy/login
依赖文件： telecom_common
扩展名：   py
定时规则： 30 8 * * *
```

**只复制黑名单（不要加 crypto_api，否则芳华 main 会缺文件）：**

```text
pull_token|workbuddy/login
```

**只复制白名单：**

```text
hifiti|xijiu|quark|bilibili|fanghua|fun|tuiguangbao|aliyun_dev|kuailefeng|dianxin|jinpinghu|tianyi|telecom_rights|bing|kugou|huazhu|ikea|sfsy|1kf|hykb|zhixuanbao|baidu|cmcc|workbuddy
```

| 字段 | 说明 |
|------|------|
| 链接 | 只要 git 地址；不要填 README 网页，也不要整段 `ql repo ...` |
| 白名单 | 用**目录名**，一次拉齐该目录下入口脚本 |
| 黑名单 | `pull_token`（宜家本地抓 Token）、`workbuddy/login`（本地短信登录工具，会被误建成定时任务）。**不要**把 `crypto_api` 写进黑名单——那是芳华库文件，黑了会不下载，`main.py` 直接报错 |
| 依赖文件 | 填 `telecom_common`；共享登录库只复制，不建定时任务 |
| 扩展名 | 填 `py` |
| 定时 | 只控制「自动拉库」 |

改完后：**保存 → 再点运行**订阅。

芳华会拉到两个 `.py`：`main.py`（任务入口）+ `crypto_api.py`（库）。若青龙自动给 `crypto_api` 建了定时任务，**禁用即可，不要从脚本目录删文件**。

若直连 GitHub 失败，链接可改用镜像（按你环境可用的为准），例如：

```text
https://ghfast.top/https://github.com/WillpowerJin/ql-scripts.git
```

### 命令行等价

在青龙容器内：

```bash
ql repo https://github.com/WillpowerJin/ql-scripts.git "hifiti|xijiu|quark|bilibili|fanghua|fun|tuiguangbao|aliyun_dev|kuailefeng|dianxin|jinpinghu|tianyi|telecom_rights|bing|kugou|huazhu|ikea|sfsy|1kf|hykb|zhixuanbao|baidu|cmcc|workbuddy|aiworld" "pull_token|workbuddy/login" "telecom_common" "main" "py"
```

拉取成功后，脚本管理中应类似：

```text
…/hifiti/checkin.py
…/xijiu/daily.py
…/quark/quark_checkin.py
…/bilibili/daily.py
…/bilibili/get_cookie.py
…/fanghua/main.py
…/fanghua/crypto_api.py      ← 库文件，若自动生成任务请「禁用」勿删
…/fun/mine.py
…/tuiguangbao/daily.py       ← 推广宝任务入口
…/aliyun_dev/daily.py        ← 阿里云开发者社区
…/kuailefeng/daily.py        ← 快乐蜂抽奖
…/dianxin/daily.py          ← 电信 AI 奇遇
…/jinpinghu/daily.py        ← 今平湖阅读红包
…/tianyi/daily.py           ← 电信营业厅签到/金豆/转盘
…/telecom_common/auth.py    ← 电信共享登录模块（依赖文件，不建任务）
…/telecom_rights/daily.py   ← 电信等级会员权益
…/bing/daily.py             ← 必应积分日常任务
…/kugou/daily.py            ← 酷狗概念版金币任务
…/huazhu/daily.py           ← 华住会签到
…/ikea/daily.py             ← 宜家签到
…/sfsy/daily.py             ← 顺丰速运积分任务
…/1kf/daily.py              ← 1KF 会员中心签到/兑换
…/hykb/daily.py             ← 好游快爆爆米花/战令
…/zhixuanbao/daily.py       ← 智选宝（即融AI）签到（需 yyb-go）
…/baidu/daily.py            ← 百度推荐官金币任务
…/cmcc/daily.py              ← 中国移动每日签到
…/workbuddy/daily.py         ← WorkBuddy 签到 + 成长中心
…/aiworld/daily.py           ← AI世界每日任务/服务器产出/资产查询
```

不应把 `pull_token.py` 建成任务（黑名单已排除）。

### 公共通知（Bark）

多数脚本共用：

- `BARK_URL` 完整推送地址，或  
- `BARK_KEY` + 可选 `BARK_SERVER`  

细节见 [hifiti/README.md](./hifiti/README.md)、[kuailefeng/README.md](./kuailefeng/README.md)。

---

## 目录结构（与 main 分支一致）

```text
.
├── README.md                 # 本页
├── requirements.txt          # 本地开发：根虚拟环境依赖汇总
├── .venv/                    # 本地开发用（不进 git）
├── hifiti/
│   ├── checkin.py
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── xijiu/
│   ├── daily.py              # 酒谷签到/种养/任务
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── quark/
│   ├── quark_checkin.py
│   ├── config.example.yaml
│   ├── requirements.txt
│   ├── quantumultx/
│   └── README.md
├── bilibili/
│   ├── get_cookie.py         # 扫码拿 Cookie（手动）
│   ├── daily.py              # 每日任务（定时，默认不投币）
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── fanghua/
│   ├── main.py               # 芳华未来挂机入口
│   ├── crypto_api.py         # 加解密 / API
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── fun/
│   ├── mine.py               # FUN 矿池收矿/升级 + Bark
│   ├── config.example.yaml   # 本地复制为 config.yaml
│   ├── requirements.txt
│   └── README.md
├── tuiguangbao/
│   ├── daily.py              # 推广宝每日看广告领奖
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── aliyun_dev/
│   ├── daily.py              # 阿里云开发者社区日常
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── kuailefeng/
│   ├── daily.py              # 快乐蜂转盘抽奖（账密登录 + /check 自适应）
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── dianxin/
│   ├── daily.py              # 电信 AI 奇遇（创作积分换话费/抽奖）
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── bing/
│   ├── daily.py              # 必应积分：搜索/每日集/问答/精选任务
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── kugou/
│   ├── daily.py              # 酷狗概念版：签到/满链任务/1105/翻牌/福利
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── tianyi/
│   ├── daily.py              # 电信营业厅签到 + 金豆任务 + 宠物 + 转盘
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── telecom_common/
│   ├── auth.py               # 电信共享登录 / Ticket / jt-sign
│   └── README.md
├── telecom_rights/
│   ├── daily.py              # 电信等级会员权益兑换
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── huazhu/
│   ├── daily.py              # 华住会签到（userToken）
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── ikea/
│   ├── daily.py              # 宜家签到（IKEA Token）
│   ├── pull_token.py         # 本地抓 Token；订阅黑名单可排除
│   ├── config.example.yaml
│   ├── requirements.txt
│   ├── quantumultx/
│   └── README.md
├── sfsy/
│   ├── daily.py              # 顺丰速运积分任务（积分页 Cookie）
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── jinpinghu/
│   ├── daily.py              # 今平湖阅读红包（阅读任务 + 自动抽奖）
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
├── 1kf/
│   ├── daily.py              # 1KF 会员中心签到 + 积分兑换
│   ├── config.example.yaml
│   ├── requirements.txt
│   └── README.md
└── hykb/
    ├── daily.py              # 好游快爆爆米花/每日任务/战令/爆友分
    ├── config.example.yaml
    ├── requirements.txt
    └── README.md
```

---

## 本地开发

本仓库是多脚本 monorepo，**推荐在仓库根目录共用一个虚拟环境**（各子目录 `requirements.txt` 仍保留作清单）。

```bash
git clone https://github.com/WillpowerJin/ql-scripts.git
cd ql-scripts

# 创建根 venv 并安装全部本地依赖（推荐用 uv；也可用 python3 -m venv）
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
# 或：python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt

source .venv/bin/activate

# 示例：B 站
cd bilibili
python get_cookie.py          # 扫码
python daily.py               # 任务

# 示例：快乐蜂
cd ../kuailefeng
cp config.example.yaml config.yaml   # 填写后勿提交
python daily.py --dry-run
```

青龙面板侧仍按各脚本文档用系统/容器环境安装依赖，不必使用本机的根 `.venv`。

`config.yaml`、Cookie 缓存、`.venv/` 等已在 `.gitignore` 中忽略。

---

## License

仅供学习交流，请遵守目标网站 / App 服务条款与当地法律法规。
