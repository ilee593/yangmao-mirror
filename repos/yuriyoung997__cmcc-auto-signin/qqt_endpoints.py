#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全球通（qqt）已发现接口清单：哪些能脚本化，哪些卡在哪里。

这不是新的登录方案，而是一份**带状态的接口台账**，来源是 2026-12-03 的
多份 ProxyPin 抓包与 qqt 前端脚本。写它的目的：把「已经抓到并且能调用」
和「抓到了但端外复现不了」分开，免得每次重新调查。

状态含义：
  implemented     已写进 cmcc_qqt.py / qqt_login.py，可直接调用
  needs_cellular  协议已还原，但取号必须走运营商蜂窝网关（103111 挡宽带）
  needs_root      请求格式已知，但加密/签名在 App 原生层，无 root 手机
                  拿不到算法，端外无法构造合法请求
  observed_blocked 抓包里出现过，但当前证据显示无法 bootstrap 登录

用法：
  python qqt_endpoints.py            # 打印清单
  python qqt_endpoints.py --status needs_root
"""
from __future__ import annotations

import argparse
import sys

IMPLEMENTED = "implemented"
NEEDS_CELLULAR = "needs_cellular"
NEEDS_ROOT = "needs_root"
OBSERVED_BLOCKED = "observed_blocked"

STATUS_LABEL = {
    IMPLEMENTED: "已实现",
    NEEDS_CELLULAR: "需蜂窝网络",
    NEEDS_ROOT: "需 root 手机逆向",
    OBSERVED_BLOCKED: "已发现但走不通",
}

# url 里只写到接口路径；参数名写进 note，不写任何真实凭证值。
ENDPOINTS = [
    # ---- 签到 / 补签（已实现）----
    dict(id="sign.info", name="签到状态", method="GET",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/sign/info",
         auth="Cookie: access_token", status=IMPLEMENTED,
         evidence="12-03 多份 HAR；cmcc_qqt.py:get_info",
         note="返回 signDates / reSignNum；status=1 为成功"),
    dict(id="sign.sign", name="每日签到", method="POST",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/sign/sign",
         auth="Cookie: access_token", status=IMPLEMENTED,
         evidence="12-03 HAR；cmcc_qqt.py:run",
         note="body {sspid:5位}，sspId 来自活动页 URL"),
    dict(id="sign.resign", name="补签", method="POST",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/sign/finshResignTask",
         auth="Cookie: access_token", status=IMPLEMENTED,
         evidence="12-03 HAR；cmcc_qqt.py:run",
         note="body {dayNum, taskId, sspid}；只在服务端显式 reSign=true 时调"),

    # ---- 端外一键取号（协议已还原，卡在网关 IP）----
    dict(id="login.page", name="活动页", method="GET",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/res/wap/xdrNormal.html",
         auth="无", status=IMPLEMENTED,
         evidence="qqt-res 前端脚本 autoAcquirecommon.js",
         note="query sspId；拿 JSESSIONID"),
    dict(id="login.tokenParam", name="取号参数", method="POST",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/acquire/tokenParam.action",
         auth="无", status=IMPLEMENTED,
         evidence="电脑实测可用；qqt_login.py:token_param",
         note="body {ydrzSign}；ydrzSign = appId+traceId+时间戳+traceId+version，"
              "纯字符串拼接不加密"),
    dict(id="login.preMobile", name="预取本机号码", method="POST",
         url="https://verify.cmpassport.com/h5/getPreMobile",
         auth="无（按出口 IP 识别号码）", status=NEEDS_CELLULAR,
         evidence="两次实测均 103111 WAP网关IP错误；18:27 HAR 再次复现",
         note="成功返回 token / phonescrip；宽带、WiFi、电脑一律失败"),
    dict(id="login.validateToken", name="校验取号票", method="POST",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/acquire/validateTokenHttps",
         auth="无", status=IMPLEMENTED,
         evidence="无效 token 探测 status=0（端点与参数名正确）",
         note="body {token, userInformation, preLogin:1, sspId} → phone + preToken"),
    dict(id="login.action", name="登录换票", method="POST",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/login.action",
         auth="无", status=IMPLEMENTED,
         evidence="来自 leadeon.js，未实跑（前置步骤需蜂窝）",
         note="body {phone, preToken} → Set-Cookie access_token(32 位十六进制)"),

    # ---- 原生 checkUID 链路（抓到但端外复现不了）----
    dict(id="native.checkUID", name="原生取 uid", method="POST",
         url="https://client.app.coc.10086.cn/biz-orange/LN/checkUIDAction/checkUID",
         auth="Cookie: JSESSIONID/UID/ticketID + x-sign/x-nonce/x-token",
         status=NEEDS_ROOT,
         evidence="13:04、18:27 HAR；请求 Cookie 与 configs 的 app_token 同名",
         note="body 是随机加密 blob（896/1004B），仅前 341 字符相同，无法重放。"
              "响应 uid 为 RSA 密文，加密在 App 原生层，需 root 手机取算法/内存"),
    dict(id="native.leadeonLogin", name="App 内换 qqt token", method="POST",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/leadeonLogin.action",
         auth="Cookie + 加密 body", status=NEEDS_ROOT,
         evidence="12-03 HAR；leadeon.js 注释 token=res.uid（RSA 后 uid）",
         note="下发 access_token，Max-Age=3600，无刷新接口。"
              "必须先在 App 内完成 checkUID，端外无法构造"),
    dict(id="native.checkLoginStatus", name="登录态检查", method="GET",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/checkLoginStatus",
         auth="access_token", status=OBSERVED_BLOCKED,
         evidence="12-03 HAR",
         note="未登录时触发 unLoginCallback → leadeonLogin；本身不签发新 token"),
    dict(id="native.getCmpSSOTokenNew", name="跨业务 SSO", method="POST",
         url="https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/getCmpSSOTokenNew.action",
         auth="需要已有 qqt 会话", status=OBSERVED_BLOCKED,
         evidence="无 Cookie→500；带旧 Cookie→status=1 data=\"\"；"
                  "旧 ssoToken 放 URL→200 且无 Set-Cookie",
         note="不是刷新令牌，不能 bootstrap 新 access_token"),

    # ---- 看起来相关但不通向 qqt token ----
    dict(id="other.appendYDRZ", name="QWHD 取号票", method="POST",
         url="https://wx.10086.cn/hlwyxhdhub/user/appendYDRZToken",
         auth="App 会话", status=OBSERVED_BLOCKED,
         evidence="13:04 HAR",
         note="下发 ydrzToken / QWHD_YDRZ，仅 qwhd/BASS 用，未观察到桥接到 qqt"),
    dict(id="other.codeEncryptPhone", name="加密手机号", method="GET",
         url="https://dev.coc.10086.cn/coc3/gr/login/specialRightsSso/codeEncryptPhone",
         auth="App 会话", status=OBSERVED_BLOCKED,
         evidence="13:04、18:27 HAR",
         note="只回 24 位密文手机号，不能换 qqt token"),
]


def all_endpoints() -> tuple:
    """返回全部接口（tuple of dict，调用方不要修改）。"""
    return tuple(ENDPOINTS)


def by_status(status: str) -> list:
    return [e for e in ENDPOINTS if e["status"] == status]


def render(status: str | None = None) -> str:
    items = by_status(status) if status else list(ENDPOINTS)
    lines = ["全球通（qqt）接口台账 —— 状态：已实现 / 需蜂窝网络 / 需 root 手机逆向 / 已发现但走不通", ""]
    cur = None
    for e in items:
        if e["status"] != cur:
            cur = e["status"]
            lines.append(f"## {STATUS_LABEL.get(cur, cur)}")
        lines.append(f"- [{e['id']}] {e['name']}  {e['method']} {e['url']}")
        lines.append(f"    鉴权：{e['auth']}")
        lines.append(f"    依据：{e['evidence']}")
        lines.append(f"    说明：{e['note']}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="全球通已发现接口清单")
    ap.add_argument("--status", choices=sorted(STATUS_LABEL),
                    help="只看某一种状态")
    args = ap.parse_args()
    print(render(args.status))
    return 0


if __name__ == "__main__":
    sys.exit(main())
