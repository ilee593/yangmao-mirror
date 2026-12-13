#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cmcc_cut.py —— 福建移动「天天抽立减券 / 砍价助力」自动化

抓包证据（2026-12-03，ProxyPin HAR）：
  GET  /bass-midActivity2023Server/H5Api/recharge/every/home
       → data.ownCard.orderId（当前可砍的卡券订单）、canCut（今天能否自砍）、
         state / cutDiscountPage / totalCutPrice 等状态。
  POST .../recharge/every/cutDiscountBySelf  {orderId}                 自己砍一刀
  POST .../recharge/every/cutDiscount        {orderId, imgCode}         帮别人砍
  POST .../recharge/every/cutDiscountPageInit {orderId}                 助力页初始化
  POST .../recharge/every/getHelpPage        {orderId, currentPage...}  助力记录
  GET  /bass-midActivity2023Server/verifyCode/getImgCode               图形验证码 PNG

鉴权：Authorization: Bearer <token>，token 存在活动页 localStorage
（authToken_0），由 App 注入的 sso.token 经 auth/pageInit 换取；端外无法凭
app_token 自动换取新 token，只能沿用抓包得到的 bearer（configs_fj/*.json
的 bearer_token 或本脚本的 cut_bearer_token）。有新鲜 sso.token 时可用
refresh_bearer() 走一次 pageInit 尝试换新。

2026-12-03 抓包补充：福建 App 侧现在主要走另一条换票链路
  POST /bass-applet-authServer/auth/loginByHangYan
  {"appId":26,"timestamp":...,"openId":"1231","token":"YZsidssolg<40hex>"}
  → {"data":{"bind":true,"token":"<36位UUID>", ...}}
入参的 YZsidssolg 票就是航眼 SSO 票（同一份 HAR 里 pageInit 也用同名格式）。
两条路换到的 Bearer 都能调 bass-* 业务接口，所以 refresh_bearer(kind="hangyan")
也支持它；HAR 里若同时有多个 Bearer，har_credentials() 优先取「换取接口响应里
新签发的那张」，其次才取最后一个请求头里的（旧请求头常带已被替换的旧票）。

imgCode 不是验证码答案本身：前端把用户输入的 4 位字符做
「9 位随机字母数字前缀 + AES-CBC(key='8cc70bf2a955c6bf',
iv='1692bc56e8b783f4', ZeroPadding) 的 base64」。实测解密抓包里的
imgCode 得到 "HZHF"，与验证码图片一致，故格式可纯 Python 复现；
验证码文字仍需 OCR（可选 ddddocr）或人工输入 captcha_text。

本脚本**不抽卡、不领取、不提现**：只查状态码、必要时自砍一次、可选互助一次。
日志/结果里不打印完整 Cookie、Authorization 和手机号（只留尾号 4 位）。

用法：
  python cmcc_cut.py --config configs_fj/6415.json                # 只读查状态
  python cmcc_cut.py --config configs_fj/6415.json --self         # 自砍一次
  python cmcc_cut.py --config configs_fj/6415.json --help-cut \
      --target-order-id <orderId> [--captcha-text ABCD]           # 互助一次
  python cmcc_cut.py --config configs/3239.json --coupon          # 卡券只读查询
  python cmcc_cut.py --har ProxyPin12-3_15_27_36.har --dry-run    # 从抓包读凭证
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import random
import re
import string
import sys
from pathlib import Path

from Crypto.Cipher import AES

from common import (_swallow, api_get, api_post, emit_result, load_json,
                    make_session, mask_phone, now_ms, setup_utf8)

setup_utf8()

log = logging.getLogger("cut")

HOST = "https://wap.fj.10086.cn"
BASE = HOST + "/bass-midActivity2023Server/H5Api/recharge/every"
DEFAULT_REFERER = HOST + "/bass-rechargeDrawH5/"
PAGE_INIT = HOST + "/bass-applet-authServer/auth/pageInit"
LOGIN_HANGYAN = HOST + "/bass-applet-authServer/auth/loginByHangYan"
LUCK_SUB = HOST + "/bass-preferentialAreaServer/luck/qrySubscription"
CAPTCHA_URL = HOST + "/bass-midActivity2023Server/verifyCode/getImgCode"

# 航眼换票请求要带小程序 referer，运气/权益类接口只认这个来源
HANGYAN_REFERER = ("https://3998516324156551.h5app.10086.cn/3998516324156551/"
                   "1.0.84.1597/index.html#pages/index/index")

# 来自 /bass-rechargeDrawH5/assets/index-CpXWkTtk.js 的 Ww()
IMG_KEY = b"8cc70bf2a955c6bf"
IMG_IV = b"1692bc56e8b783f4"
IMG_PREFIX_LEN = 9
IMG_CHARS = string.digits + string.ascii_lowercase + string.ascii_uppercase

# cutDiscount 的业务码（来自 prizePopup 组件）
CAPTCHA_WRONG = ("5003",)      # 验证码错，需要换新图
SELF_HELP = ("5004",)          # 不可以给自己助力


class CredentialExpired(RuntimeError):
    """Bearer token 失效（HTTP 401 / 未登陆），需重新抓包。"""


class CaptchaUnavailable(RuntimeError):
    """无法得到验证码文字（未装 OCR 且未给 captcha_text）。"""


# ---------------------------------------------------------------- 凭证与会话

def _cfg(account) -> tuple[dict, str]:
    """account 可以是配置 dict，也可以是配置文件路径。"""
    if isinstance(account, dict):
        return account, ""
    p = str(account or "")
    cfg = load_json(p, {}) or {}
    return (cfg if isinstance(cfg, dict) else {}), p


def _resp_json(entry) -> dict:
    """取响应体 JSON；不是 JSON（比如纯文本 success）就返回空 dict。"""
    txt = ((entry.get("response") or {}).get("content") or {}).get("text") or ""
    try:
        j = json.loads(txt)
    except Exception:
        return {}
    return j if isinstance(j, dict) else {}


def har_credentials(path) -> dict:
    """只读提取 bearer / sso.token / orderId；不写盘、不打印值。

    Bearer 的取值顺序（2026-12-03 修正）：先看 auth 接口**响应里新签发**的
    token，再回落到最后一个请求头。抓包里常见「旧会话的请求头」排在换票请求
    之后（那张票其实已经被换票接口替换掉了），按位置取「最后一个
    Authorization」会拿到过期票，所以这里按抓包时间取最新签发的一张。
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8", errors="ignore"))
    except Exception as e:
        log.warning("HAR 解析失败：%s", e)
        return {}
    out = {}
    last_auth = ""
    issued = ""
    issued_ts = ""
    for e in (data.get("log") or {}).get("entries") or []:
        req = e.get("request") or {}
        url = str(req.get("url") or "")
        if "wap.fj.10086.cn" not in url:
            continue
        for h in req.get("headers") or []:
            if str(h.get("name") or "").lower() == "authorization":
                v = str(h.get("value") or "").strip()
                if v.lower().startswith("bearer ") and len(v) > 10:
                    last_auth = v[7:].strip()   # 后面的覆盖前面的
        body = (req.get("postData") or {}).get("text") or ""
        if "pageInit" in url or "loginByHangYan" in url:
            d = _resp_json(e).get("data") or {}
            tok = str(d.get("token") or "")
            # bind=false 的票换到了也用不了，不能当成可用 Bearer
            if tok and str(d.get("bind")).lower() in ("true", "1"):
                # 同一份 HAR 会重复打开活动页（同一次换票出现两遍），
                # 所以按抓包时间取最新，而不是按条目顺序。
                ts = str(e.get("startedDateTime") or "")
                if not issued or ts >= issued_ts:
                    issued, issued_ts = tok, ts
        if body and "pageInit" in url and "sso" in body:
            try:
                tok = (json.loads(body).get("sso") or {}).get("token")
                if tok:
                    out["sso_token"] = str(tok)
            except Exception as e:
                _swallow("cut.har_sso", e)
        if body and "loginByHangYan" in url:
            try:
                j = json.loads(body)
                tok = str(j.get("token") or "")
                if tok:
                    out["hangyan_token"] = tok
                    out["hangyan_open_id"] = str(j.get("openId") or "1231")
                    out["hangyan_app_id"] = j.get("appId") or 26
            except Exception as e:
                _swallow("cut.har_hangyan", e)
        if body and "/recharge/every/" in url:
            try:
                oid = (json.loads(body)).get("orderId")
                if oid:
                    out.setdefault("order_id", str(oid))
            except Exception as e:
                _swallow("cut.har_order", e)
        if "/recharge/every/home" in url:
            try:
                d = _resp_json(e).get("data") or {}
                oid = (d.get("ownCard") or {}).get("orderId")
                if oid:
                    out.setdefault("order_id", str(oid))
            except Exception as e:
                _swallow("cut.har_order", e)
    if issued:
        out["bearer"] = issued
    elif last_auth:
        out["bearer"] = last_auth
    return out


def bearer_of(account, har: dict | None = None, cli_token: str = "") -> str:
    """命令行 > 环境变量 > 配置 > HAR。"""
    cfg, _ = _cfg(account)
    for v in (cli_token, os.environ.get("CMCC_CUT_BEARER"),
              cfg.get("cut_bearer_token"), cfg.get("bearer_token"),
              (har or {}).get("bearer")):
        s = str(v or "").strip()
        if s and len(s) >= 16 and "xxxx" not in s.lower():
            return s
    return ""


def make_cut_session(bearer: str, *, referer: str = DEFAULT_REFERER):
    """复用 BASS 通用会话：直连、Bearer 头、移动端 UA。"""
    return make_session(token=bearer, referer=referer or DEFAULT_REFERER)


def refresh_bearer(sso_token: str, *, referer: str = DEFAULT_REFERER,
                   kind: str = "pageInit", app_id: int = 26,
                   open_id: str = "1231", verify: str = "") -> str:
    """用 App 注入的 sso.token / 航眼 SSO 票换一张新 Bearer。

    kind="pageInit"：POST auth/pageInit，票放在 body.sso.token（活动页 H5 链路）。
    kind="hangyan" ：POST auth/loginByHangYan，票放在 body.token（App 小程序链路，
                     2026-12-03 的福建抓包里业务请求用的就是它换出来的票）。

    换到票不算数，必须再用**只读**接口回读一次：pageInit 用砍价 home（能顺带
    确认这个号有没有卡券），hangyan 用 luck/qrySubscription（任何有效 bass 票
    都能查，不挑活动）。失败一律抛 CredentialExpired。
    """
    tok = str(sso_token or "").strip()
    if not tok:
        raise CredentialExpired("缺少 sso token")
    if kind == "hangyan":
        url = LOGIN_HANGYAN
        body = {"appId": int(app_id), "timestamp": int(now_ms()),
                "openId": str(open_id or "1231"), "token": tok}
        # 航眼票只能在 h5app 小程序的 referer 下换/用，活动页 referer 会 BASS-0001
        sess_referer = verify or HANGYAN_REFERER
    else:
        url = PAGE_INIT
        body = {"appId": 0, "timestamp": int(now_ms()), "scope": 0,
                "url": referer, "sso": {"token": tok}}
        sess_referer = referer
    s = make_session(referer=sess_referer)
    try:
        r = s.post(url, json=body, timeout=20)
        j = r.json()
    except Exception as e:
        raise CredentialExpired(f"{kind} 换票请求失败：{e}") from e
    d = j.get("data") or {}
    new_tok = str(d.get("token") or "")
    if str(j.get("code")) != "0000" or not new_tok or not d.get("bind"):
        raise CredentialExpired(
            f"{kind} 未换到已绑定账号的 token（sso.token 可能已过期）")
    s2 = make_cut_session(new_tok, referer=sess_referer)
    if kind == "hangyan":
        check = api_get(s2, LUCK_SUB, params={"appId": int(app_id),
                                              "timestamp": now_ms()})
    else:
        check = api_get(s2, BASE + "/home", params={"appId": 0, "timestamp": now_ms()})
    if not check.get("ok"):
        raise CredentialExpired(
            f"{kind} 换到的 token 仍不可用（code={check.get('code')}）")
    return new_tok


def refresh_bearer_any(*, page_sso: str = "", hangyan_sso: str = "",
                       referer: str = DEFAULT_REFERER, app_id: int = 26,
                       open_id: str = "1231") -> str:
    """两条换票链路都试：先 pageInit（活动页票），再 loginByHangYan（航眼票）。"""
    errors = []
    for kind, token in (("pageInit", page_sso), ("hangyan", hangyan_sso)):
        if not str(token or "").strip():
            continue
        try:
            return refresh_bearer(token, referer=referer, kind=kind,
                                  app_id=app_id, open_id=open_id)
        except CredentialExpired as e:
            errors.append(str(e))
    raise CredentialExpired("；".join(errors) or "没有可用的 sso token")


def refresh_from_sources(account, har: dict | None = None) -> str:
    """按「配置 > HAR」取 sso 票换 Bearer（不落盘、不打印票值）。

    cut_sso_token / cut_hangyan_token 是手工填的两个入口（活动页票 / 航眼票），
    HAR 里两种 body 都能自动识别，所以 --har 模式下不用填。两条都试一遍。
    """
    cfg, _ = _cfg(account)
    h = har or {}
    return refresh_bearer_any(
        page_sso=str(cfg.get("cut_sso_token") or h.get("sso_token") or ""),
        hangyan_sso=str(cfg.get("cut_hangyan_token") or h.get("hangyan_token") or ""),
        referer=str(cfg.get("cut_referer") or DEFAULT_REFERER),
        app_id=int(h.get("hangyan_app_id") or cfg.get("cut_hangyan_app_id") or 26),
        open_id=str(h.get("hangyan_open_id") or cfg.get("cut_hangyan_open_id") or "1231"),
    )


def _expired(res: dict) -> bool:
    code = str(res.get("code"))
    msg = str(res.get("msg") or "")
    return code == "401" or "未登陆" in msg or "未登录" in msg


def _post(s, path: str, extra: dict | None = None) -> dict:
    body = {"appId": 0, "timestamp": int(now_ms())}
    body.update(extra or {})
    return api_post(s, BASE + path, body=body)


# ---------------------------------------------------------------- 状态码查询

def query_status(account, *, har: dict | None = None, cli_token: str = "",
                 bearer: str = "") -> dict:
    """GET home，读 ownCard.orderId / canCut / state。只读，不改活动状态。"""
    cfg, _ = _cfg(account)
    token = bearer or bearer_of(cfg, har, cli_token)
    if not token:
        return {"plat": "cut", "token": "missing", "ok": False,
                "skipped": True, "reason": "缺少 bearer token"}
    s = make_cut_session(token, referer=str(cfg.get("cut_referer") or DEFAULT_REFERER))
    res = api_get(s, BASE + "/home", params={"appId": 0, "timestamp": now_ms()})
    if _expired(res):
        raise CredentialExpired("bearer token 失效（401 未登陆），请重新抓包更新")
    if not res.get("ok"):
        return {"plat": "cut", "token": "ok", "ok": False,
                "code": res.get("code"), "msg": res.get("msg")}
    d = res.get("data") or {}
    card = d.get("ownCard") or {}
    oid = str(card.get("orderId") or "")
    out = {
        "plat": "cut", "token": "ok", "ok": True, "code": res.get("code"),
        "order_id": oid,
        "can_cut": str(d.get("canCut")) in ("1", "True", "true"),
        "state": card.get("state"),
        "count": d.get("count"),
        "bonus_amount": card.get("bonusAmount"),
        "total_cut_price": d.get("totalCutPrice"),
        "need_discount": d.get("needDiscount"),
        "phone_tail": str(cfg.get("phone") or d.get("phoneNo") or "")[-4:],
        "has_card": bool(oid),
    }
    log.info("%s  可砍=%s 卡券=%s 已砍=%s orderId=%s",
             mask_phone(out["phone_tail"]) or "(未提供号码)",
             out["can_cut"], out["state"], out["total_cut_price"],
             _mask_oid(oid))
    return out


def _mask_oid(oid: str) -> str:
    s = str(oid or "")
    return (s[:6] + "***" + s[-4:]) if len(s) > 12 else (s or "-")


# ---------------------------------------------------------------- 自己砍

def cut_self(account, *, har: dict | None = None, cli_token: str = "",
             dry_run: bool = False) -> dict:
    """查状态；仅当 canCut=1 且有 orderId 时 POST cutDiscountBySelf 一次。"""
    st = query_status(account, har=har, cli_token=cli_token)
    if not st.get("ok"):
        return {**st, "cut_done": False}
    if not st.get("has_card"):
        return {**st, "cut_done": False, "skipped": True,
                "reason": "没有自己的卡券订单（需先在 App 内抽卡，本脚本不抽奖）"}
    if not st.get("can_cut"):
        return {**st, "cut_done": False, "skipped": True,
                "reason": "今天已砍或不可砍（canCut=0）"}
    if dry_run:
        return {**st, "cut_done": False, "dry_run": True,
                "skipped": True, "reason": "--dry-run 不执行"}
    cfg, _ = _cfg(account)
    s = make_cut_session(bearer_of(cfg, har, cli_token),
                         referer=str(cfg.get("cut_referer") or DEFAULT_REFERER))
    res = _post(s, "/cutDiscountBySelf", {"orderId": st["order_id"]})
    if _expired(res):
        raise CredentialExpired("bearer token 失效（401 未登陆）")
    if not res.get("ok"):
        log.info("自己砍价失败：code=%s %s", res.get("code"), res.get("msg"))
        return {**st, "cut_done": False, "code": res.get("code"),
                "msg": res.get("msg")}
    d = res.get("data") or {}
    log.info("自砍成功：%s（最高可减 %s）", d.get("discountDesc"), d.get("maxCutPrice"))
    return {**st, "cut_done": True, "discount_desc": d.get("discountDesc"),
            "max_cut_price": d.get("maxCutPrice")}


# ---------------------------------------------------------------- 帮别人砍

def _captcha_png(s) -> bytes:
    """GET 图形验证码，兼容纯文本 data URI 与 JSON 包裹两种响应。"""
    r = s.get(CAPTCHA_URL, params={"appId": 0, "timestamp": now_ms()}, timeout=20)
    r.raise_for_status()
    text = str(r.text or "").strip().strip('"')
    if not text:
        raise RuntimeError("验证码接口返回空内容")
    try:
        j = json.loads(text)
        if isinstance(j, dict):
            text = str(j.get("data") or j.get("img") or j.get("captcha") or "")
        elif isinstance(j, str):
            text = j
    except Exception as e:
        _swallow("cut.captcha_json", e)
    if text.startswith("data:"):
        text = text.split(",", 1)[-1]
    raw = base64.b64decode(text)
    if not raw.startswith(b"\x89PNG"):
        raise RuntimeError("验证码不是 PNG 图片")
    return raw


def solve_captcha(png: bytes, *, captcha_text: str = "") -> str:
    """captcha_text 优先；否则尝试可选依赖 ddddocr。"""
    text = str(captcha_text or "").strip()
    if not text:
        try:
            import ddddocr  # 可选依赖：pip install ddddocr
        except ImportError as e:
            raise CaptchaUnavailable("未安装 ddddocr，请用 --captcha-text 输入验证码文字") from e
        text = str(ddddocr.DdddOcr(show_ad=False).classification(png)).strip()
    # 抓包里的明文是大写（OCR 常输出小写），统一转大写再加密
    text = text.upper()
    if not text or len(text) > 16 or not re.fullmatch(r"[0-9A-Za-z]+", text):
        raise CaptchaUnavailable("验证码文字格式不对（需 1~16 位字母数字）")
    return text


def encode_img_code(captcha_text: str) -> str:
    """复现前端 Ww()：9 位随机前缀 + AES-CBC/ZeroPadding 的 base64。"""
    raw = str(captcha_text).encode("utf-8")
    pad = (-len(raw)) % 16 or 16           # CryptoJS ZeroPadding：对齐时也补一整块
    ct = AES.new(IMG_KEY, AES.MODE_CBC, IMG_IV).encrypt(raw + b"\x00" * pad)
    prefix = "".join(random.choice(IMG_CHARS) for _ in range(IMG_PREFIX_LEN))
    return prefix + base64.b64encode(ct).decode("ascii")


def help_cut(helper_account, target_order_id: str, *, captcha_text: str = "",
             har: dict | None = None, cli_token: str = "",
             dry_run: bool = False, verify_target: bool = True) -> dict:
    """账号 A 帮 orderId=B 砍一次。不重试、不领取。"""
    oid = str(target_order_id or "").strip()
    if not oid:
        return {"plat": "cut", "token": "ok", "ok": False,
                "help_done": False, "reason": "缺少目标 orderId"}
    cfg, _ = _cfg(helper_account)
    token = bearer_of(cfg, har, cli_token)
    if not token:
        return {"plat": "cut", "token": "missing", "ok": False,
                "help_done": False, "reason": "缺少 bearer token"}
    s = make_cut_session(token, referer=str(cfg.get("cut_referer") or DEFAULT_REFERER))
    if dry_run:
        return {"plat": "cut", "token": "ok", "ok": True, "help_done": False,
                "dry_run": True, "target_order_id": oid, "skipped": True}

    # 先读一次助力页：验证目标订单存在，并确认不是自己的单（接口会返回 5004）。
    # 调用方已单独验过目标时可用 verify_target=False，避免重复读。
    if verify_target:
        init = _post(s, "/cutDiscountPageInit", {"orderId": oid})
        if _expired(init):
            raise CredentialExpired("bearer token 失效（401 未登陆）")
        if not init.get("ok"):
            return {"plat": "cut", "token": "ok", "ok": False, "help_done": False,
                    "code": init.get("code"), "msg": init.get("msg"),
                    "reason": "目标订单助力页初始化失败"}
    # 给了文字就不再抓图，保证文字与提交的验证码是同一张图、也少一次请求
    png = b"" if captcha_text else _captcha_png(s)
    text = solve_captcha(png, captcha_text=captcha_text)
    res = _post(s, "/cutDiscount", {"orderId": oid, "imgCode": encode_img_code(text)})
    if _expired(res):
        raise CredentialExpired("bearer token 失效（401 未登陆）")
    code = str(res.get("code"))
    if code in CAPTCHA_WRONG:
        return {"plat": "cut", "token": "ok", "ok": False, "help_done": False,
                "code": code, "msg": res.get("msg"), "reason": "验证码错误，未重试"}
    if not res.get("ok"):
        return {"plat": "cut", "token": "ok", "ok": False, "help_done": False,
                "code": code, "msg": res.get("msg"),
                "reason": "自己不能给自己助力" if code in SELF_HELP else "助力失败"}
    d = res.get("data") or {}
    log.info("互助成功：目标 %s，最高减 %s", _mask_oid(oid), d.get("maxCutPrice"))
    return {"plat": "cut", "token": "ok", "ok": True, "help_done": True,
            "target_order_id": oid, "discount_desc": d.get("discountDesc"),
            "max_cut_price": d.get("maxCutPrice"),
            "phone_tail": str(cfg.get("phone") or "")[-4:]}


# ---------------------------------------------------------------- 卡券只读查询

def coupon_readonly(account) -> dict:
    """只读整理 touch.10086.cn 券池（不领券）。需要 configs/*.json 的 app_token。"""
    cfg, path = _cfg(account)
    if not path:
        return {"plat": "cut", "ok": False, "reason": "卡券查询需传配置文件路径"}
    try:
        from cmcc_sign import Config
        import cmcc_voucher
        vc = Config(path)
        if not vc.app_token or not vc.phone:
            return {"plat": "cut", "ok": False, "reason": "配置缺少 app_token / phone"}
        sess = cmcc_voucher.open_session(vc, cmcc_voucher.voucher_uid(vc))
        rows = cmcc_voucher.coupon_query(sess, vc)
        claimable = cmcc_voucher.claimable(rows)
        return {"plat": "cut", "ok": True, "coupon_rows": len(rows),
                "claimable": len(claimable),
                "phone_tail": str(vc.phone)[-4:]}
    except Exception as e:
        _swallow("cut.coupon", e)
        return {"plat": "cut", "ok": False, "reason": str(e)[:160]}


# ---------------------------------------------------------------- 入口

def main() -> int:
    from features import blocked
    if blocked("cut"):
        return 0
    ap = argparse.ArgumentParser(description="福建移动砍价/助力（wap.fj.10086.cn）")
    ap.add_argument("--config", default="config.json", help="账号配置文件")
    ap.add_argument("--bearer", default="", help="Bearer token（也可放配置/环境变量）")
    ap.add_argument("--har", default="", help="从 HAR 只读提取凭证与 orderId")
    ap.add_argument("--self", action="store_true", help="自砍一次（默认只查状态）")
    ap.add_argument("--help-cut", action="store_true", help="帮别人砍一次")
    ap.add_argument("--target-order-id", default="", help="被助力账号的 orderId")
    ap.add_argument("--captcha-text", default="", help="验证码图片上的 4 位字符")
    ap.add_argument("--coupon", action="store_true", help="只读查询券池，不领券")
    ap.add_argument("--refresh", action="store_true",
                    help="用配置/HAR 里的 sso 票走 pageInit 或 loginByHangYan 换新 Bearer")
    ap.add_argument("--dry-run", action="store_true", help="只查状态，不写操作")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")
    har = har_credentials(args.har) if args.har else {}
    if args.coupon:
        res = coupon_readonly(args.config)
        log.info("券池只读查询：%s 张，当前可领 %s 张",
                 res.get("coupon_rows", 0), res.get("claimable", 0))
        emit_result(res)
        return 0 if res.get("ok") else 1
    # 换票是只读动作（不碰活动状态）：没票或显式 --refresh 时才做一次。
    # 抓包里的 sso 票通常比 Bearer 短命，换失败就按普通缺票处理，不影响后续分支。
    if args.refresh or not bearer_of(args.config, har, args.bearer):
        try:
            args.bearer = refresh_from_sources(args.config, har)
            log.info("已用 sso 票换到新 Bearer")
        except CredentialExpired as e:
            log.info("换票未成功（%s），继续用现有 Bearer", e)
        except Exception as e:
            _swallow("cut.refresh", e)
            log.info("换票异常（%s），继续用现有 Bearer", type(e).__name__)
    try:
        if args.help_cut:
            oid = args.target_order_id or har.get("order_id", "")
            res = help_cut(args.config, oid, captcha_text=args.captcha_text,
                           har=har, cli_token=args.bearer, dry_run=args.dry_run)
        elif args.self:
            res = cut_self(args.config, har=har, cli_token=args.bearer,
                           dry_run=args.dry_run)
        else:
            res = query_status(args.config, har=har, cli_token=args.bearer)
    except CredentialExpired as e:
        log.error("%s", e)
        emit_result({"plat": "cut", "token": "expired", "error": str(e)[:200]})
        return 1
    except Exception as e:
        if args.debug:
            log.exception("执行失败")
        else:
            log.error("执行失败：%s", e)
        emit_result({"plat": "cut", "token": "error", "error": str(e)[:200]})
        return 1
    emit_result(res)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
