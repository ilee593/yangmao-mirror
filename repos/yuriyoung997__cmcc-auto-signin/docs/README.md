# 接口文档

按平台归档已摸清的活动接口，方便二次开发或换省份适配时参考。

| 文档 | 平台 | 域名 |
|---|---|---|
| [qwhdhub.md](qwhdhub.md) | 全国签到 | `wx.10086.cn` |
| [seckill.md](seckill.md) | 签到有礼每周秒杀（12:00 抢话费券） | `wx.10086.cn` |
| [wedrecharge.md](wedrecharge.md) | 周三充值日（独立活动） | `wx.10086.cn` |
| [bass.md](bass.md) | 福建站活动 | `wap.fj.10086.cn` |

> 文档里的字段名与状态值来自实际抓包与接口返回，**不是猜测**。
> 标注「实测」的是已经跑通并验证过的结论。

## 平台与部署文档

| 文档 | 内容 |
|---|---|
| [README_PLATFORMS.md](README_PLATFORMS.md) | 平台矩阵、验证状态、安装运行与远程控制台安全 |
| [platform/macos.md](platform/macos.md) | macOS 打包、launchd 适配与未验证清单 |
| [platform/linux.md](platform/linux.md) | Linux 无头入口、systemd 与打包 |
| [platform/docker.md](platform/docker.md) | Docker / NAS 部署与反向代理 |
| [CONTRIBUTING_PLATFORM.md](CONTRIBUTING_PLATFORM.md) | 适配层契约与新增平台步骤 |
