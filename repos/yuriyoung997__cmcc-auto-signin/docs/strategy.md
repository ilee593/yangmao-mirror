# 策略包：不发 exe 也能改活动配置

程序把 `region.py` 里的活动登记表当默认值；你在仓库里发一个**签了名的策略包**
（`strategy/pack.json`），各台机器上的程序会自己联网拉下来覆盖这些字段：

| 字段 | 作用 |
|---|---|
| `enabled` | `false` 停掉这个活动（所有号都跳过）；`true` 只是不停。开发中的功能仍要本机设 `CMCC_ENABLE_WIP` 才放行，包打不开它 |
| `starts` / `ends` | 开放的起止日期（北京时间，`YYYY-MM-DD`，当天都算开着）；延期、提前结束都改这里 |
| `provinces` / `cities` | 适用地区：省份 3 位编码（591 = 福建），地市带 0 的区号（0596 = 漳州）；两个都空 = 全国 |
| `name` | 显示名 |
| `params` | 活动专用参数，只认 `strategy.PARAMS` 里登记过的；目前有漳州翻卡的活动页地址 `url`（只能是 `https://wx.10086.cn/qwhdhub/flipcard/...`）和灵犀福利官的卡片频道映射 `channels`（卡片 topText → channelName，新活动日补一行即可） |

包里**只有数据**：程序不会执行包里的任何东西，也不认识新活动。要接全新逻辑的活动，还是得发新版 exe。

## 安全设计

- **必须签名**：Ed25519。公钥写死在 `strategy.py` 的 `PUBLIC_KEYS`，私钥只在你自己电脑上。没签名、签错、格式不对、版本号比本地旧的包一律拒收。
- **参数锁死域名**：地址类参数只能落在登记过的主机和路径前缀上。就算私钥泄露，也没法用包把账号票据引到别的网站。
- **严格校验**：多一个不认识的字段、日期写错、重复字段，整包拒收，继续用上一份好的。包结构版本（`schema`）比程序新的也拒收。
- **断网照跑**：联网只在 `run_all.py` 开头做，成功后 6 小时、失败后 1 小时内不再查；拉不到就用本地存的那份（`gui_data/strategy_pack.json`，每次读都重新验签），一份好的都没有就用内置登记表。子脚本只读本地，从不联网。
- **两个地址**：先 `raw.githubusercontent.com`，拉不到再试 jsDelivr 镜像（镜像可能慢几个小时；镜像返回的包同样验签，版本旧了会被忽略）。
- `PUBLIC_KEYS` 为空时整个功能不生效：不联网、不读包，行为和以前一样。

## 第一次准备（只做一次）

```
python tools/strategy_pack.py keygen --install
```

- 私钥存到 `~/.cmcc-strategy/strategy-<编号>.pem`（仓库外，权限 600）。**自己备份好，别提交、别发给任何人。** 仓库的 `.gitignore` 也挡了 `*.pem` / `*.key`。
- 公钥自动写进 `strategy.py`。提交后**发一版 exe**——从这一版起程序才认你签的包。
- 然后签出第一份包并推上去：

```
python tools/strategy_pack.py sign
git add strategy/ strategy.py && git commit -m "chore: 启用策略包" && git push
```

## 以后每次改活动（不用发 exe）

1. 改 `strategy/pack.src.json`，比如漳州翻卡延期到 1 月底：`"ends": "2027-01-31"`；换期就改 `params.url`。
2. `python tools/strategy_pack.py sign --bump`（校验 → 版本号 +1 → 签名 → 写 `strategy/pack.json`）
3. `git add strategy/ && git commit -m "strategy: ..." && git push`

各机器下次运行 `run_all`（最多 6 小时内）会拉到。想马上生效：在那台机器上运行 `python strategy.py --update`。
`python strategy.py` 显示本地是第几版。

## 换钥匙

私钥丢了或可能泄露：`keygen --install` 生成新的（旧的会保留在 `PUBLIC_KEYS` 里），发一版 exe；
等大家都升级后，把旧公钥从 `PUBLIC_KEYS` 删掉再发一版。泄露的情况下应尽快删旧公钥。
