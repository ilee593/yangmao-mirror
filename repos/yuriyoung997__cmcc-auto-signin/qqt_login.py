#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qqt_login.py —— 全球通「一键取号」自动登录，换取 qqt access_token

链路全部来自 qqt 自己的前端脚本（qqt-res 的 autoAcquirecommon.js /
loginxdrNew.js / leadeon.js），与 HAR 对照一致：

  0. GET  /res/wap/xdrNormal.html?sspId=...        拿 JSESSIONID
  1. 本地拼  ydrzSign = appId + traceId + 时间戳 + traceId + version
  2. POST /acquire/tokenParam.action {ydrzSign}    → sign(172 字符) 等参数
  3. POST https://verify.cmpassport.com/h5/getPreMobile
         → token（一次性取号票；由运营商网关按「来源 IP」识别本机号码）
  4. POST /acquire/validateTokenHttps {token, userInformation, preLogin, sspid}
         → phone + preToken
  5. POST /login.action {phone, preToken}          → Set-Cookie access_token(32)

关键限制（实测）：第 3 步必须走**手机蜂窝数据**。电脑/宽带/WiFi 出口 IP 不在
运营商 WAP 网关白名单，服务端直接回 ``103111 WAP网关IP错误``。第 1–2 步不依赖
网络身份，任何环境都能跑，所以 ``--probe`` 可以单独验证协议与签名拼装。

用法：
  python qqt_login.py --sspid 12345 --probe     # 只跑 1–2 步，验证协议/连通性
  python qqt_login.py --sspid 12345             # 完整链路（需蜂窝网络）
  python qqt_login.py --config configs/4167.json --save   # 成功后写回配置

本脚本不会打印、也不会把 token 写到日志；``--save`` 是显式开关。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import logging
import os
import secrets
import sys
import time
from pathlib import Path

import requests

from common import (atomic_write_json, emit_result, file_lock, load_json,
                    mask_phone, setup_utf8)

setup_utf8()

log = logging.getLogger("qqt.login")

APP_ID = "300011877466"
VERSION = "1.0"
API_BASE = "https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy"
ACTIVITY = API_BASE + "/res/wap/xdrNormal.html"
PRE_MOBILE_URL = "https://verify.cmpassport.com/h5/getPreMobile"

UA_TMPL = ("Mozilla/5.0 (Linux; Android {android}; {model} Build/{build}) "
           "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 "
           "Chrome/104.0.5112.97 Mobile Safari/537.36 leadeon/{ver}/CMCCIT")

# 预取号成功码（cmpassport 约定），其余一律视为失败
RESULT_OK = "103000"


class LoginBlocked(RuntimeError):
    """取号被环境挡住（例如出口 IP 不是蜂窝网关）。"""

    def __init__(self, code: str, desc: str):
        self.code = code
        self.desc = desc
        super().__init__(f"取号失败：{code} {desc}".strip())


class LoginError(RuntimeError):
    """协议层失败（参数、服务端拒绝等）。"""


# ---------------------------------------------------------------- 协议拼装

def ydrz_sign(app_id: str = APP_ID, version: str = VERSION, *,
              trace_id: str | None = None,
              timestamp: str | None = None) -> tuple[str, str, str]:
    """复刻 ywAuth.getSign()：traceId 是 32 位十六进制，拼起来即可，无加密。

    返回 (ydrzSign, traceId, timestamp)，后两个要原样带到第 3 步。
    """
    tid = trace_id or secrets.token_hex(16)
    ts = timestamp or (time.strftime("%Y%m%d%H%M%S")
                       + "%03d" % (int(time.time() * 1000) % 1000))
    return f"{app_id}{tid}{ts}{tid}{version}", tid, ts


def user_information(ua: str, *, platform: str = "Linux armv8l",
                     app_version: str = "5.0", cookie_enabled: str = "true",
                     cpu_class: str = "undefined", hardware_concurrency: str = "8",
                     language: str = "zh-CN", plugins: str = "undefined",
                     screen_width: str = "412", screen_height: str = "undefined",
                     color_depth: str = "24", tz_offset: str = "-480") -> str:
    """复刻 ywAuth 的 userInformation：指纹串 → base64（请求体里不再二次编码）。"""
    raw = "@@".join([platform, ua, app_version, cookie_enabled, cpu_class,
                     hardware_concurrency, language, plugins, screen_width,
                     screen_height, color_depth, tz_offset])
    outer = "@@".join([platform, ua[:100], hashlib.md5(raw.encode("utf-8")).hexdigest()])
    return base64.b64encode(outer.encode("utf-8")).decode("ascii")


def make_session(ua: str, sspid: str = "") -> requests.Session:
    s = requests.Session()
    s.trust_env = False   # 直连，避免本机抓包/MITM 代理干扰网关识别
    referer = f"{ACTIVITY}?sspId={sspid}" if sspid else ACTIVITY
    s.headers.update({
        "User-Agent": ua,
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": "https://qqt.cmicrwx.cn",
        "Referer": referer,
    })
    return s


def _json(resp: requests.Response, what: str) -> dict:
    try:
        obj = resp.json()
    except ValueError:
        raise LoginError(f"{what} 非 JSON 响应（HTTP {resp.status_code}）") from None
    if not isinstance(obj, dict):
        raise LoginError(f"{what} 响应不是对象")
    return obj


# ---------------------------------------------------------------- 各步骤

def open_page(s: requests.Session, sspid: str) -> None:
    """访问活动页拿 JSESSIONID；失败不致命，后续请求可能仍可用。"""
    try:
        s.get(f"{ACTIVITY}?sspId={sspid}", timeout=20)
    except requests.RequestException as e:
        log.warning("活动页加载失败（继续）：%s", e)


def token_param(s: requests.Session, ydrz: str) -> dict:
    """第 2 步：用本地拼的 ydrzSign 换服务端 sign。"""
    try:
        r = s.post(f"{API_BASE}/acquire/tokenParam.action",
                   data={"ydrzSign": ydrz}, timeout=20)
    except requests.RequestException as e:
        raise LoginError(f"tokenParam 请求异常：{e}") from None
    j = _json(r, "tokenParam")
    data = j.get("data")
    if str(j.get("status")) != "1" or not isinstance(data, dict) or not data.get("sign"):
        raise LoginError(f"tokenParam 失败：status={j.get('status')} msg={j.get('msg')}")
    return data


def pre_mobile(s: requests.Session, params: dict, *, trace_id: str,
               timestamp: str, user_info: str, full_url: str) -> str:
    """第 3 步：向 cmpassport 预取本机号码，拿到一次性 token。

    这是唯一依赖运营商网关的一步；出口不是蜂窝网络时抛 LoginBlocked。
    """
    body = {
        "version": params.get("version") or VERSION,
        "timestamp": timestamp,
        "appId": params.get("appId") or APP_ID,
        "traceId": trace_id,
        "sign": params["sign"],
        "userInformation": user_info,
        "expandParams": params.get("expandParams") or "",
        "msgId": trace_id,
        "reqType": int(params.get("reqType") or 0),
        "getNetwork": "",
        "getMsisdnMask": "",
        "fullUrl": full_url,
    }
    try:
        r = s.post(PRE_MOBILE_URL, json=body, timeout=25,
                   headers={"Referer": full_url, "Content-Type": "application/json"})
    except requests.RequestException as e:
        raise LoginError(f"getPreMobile 请求异常：{e}") from None
    j = _json(r, "getPreMobile")
    b = j.get("body") or {}
    code = str(b.get("resultCode") or "")
    if code != RESULT_OK:
        desc = str(b.get("resultDesc") or "")
        raise LoginBlocked(code or "?", desc)
    token = b.get("token") or b.get("phonescrip") or ""
    if not token:
        raise LoginError("getPreMobile 成功但未返回 token")
    return token


def validate_token(s: requests.Session, token: str, user_info: str, sspid: str) -> dict:
    """第 4 步：qqt 服务端校验取号票，换取 phone + preToken。"""
    try:
        r = s.post(f"{API_BASE}/acquire/validateTokenHttps",
                   data={"token": token, "userInformation": user_info,
                         "preLogin": 1, "sspId": sspid}, timeout=25)
    except requests.RequestException as e:
        raise LoginError(f"validateTokenHttps 请求异常：{e}") from None
    j = _json(r, "validateTokenHttps")
    data = j.get("data") or {}
    if str(j.get("status")) != "1" or not data.get("phone"):
        raise LoginError(f"validateTokenHttps 失败：status={j.get('status')} "
                         f"msg={j.get('msg')}")
    return data


def login(s: requests.Session, phone: str, pre_token: str) -> str:
    """第 5 步：用 phone + preToken 登录，返回 Set-Cookie 里的 access_token。"""
    try:
        r = s.post(f"{API_BASE}/login.action",
                   data={"phone": phone, "preToken": pre_token}, timeout=25)
    except requests.RequestException as e:
        raise LoginError(f"login.action 请求异常：{e}") from None
    j = _json(r, "login.action")
    if str(j.get("status")) != "1":
        raise LoginError(f"login.action 失败：status={j.get('status')} msg={j.get('msg')}")
    tok = s.cookies.get("access_token") or ""
    if not tok:
        # 有些网关会按域名分区存储，兜底直接看本次响应的 CookieJar
        for c in r.cookies:
            if c.name == "access_token":
                tok = c.value
                break
    if len(tok) != 32:
        raise LoginError("登录成功但没拿到 32 位 access_token Cookie")
    return tok


def acquire(sspid: str, *, ua: str, probe_only: bool = False,
            user_info: str | None = None) -> dict:
    """跑完整链路（或只跑到 tokenParam）。返回结果，不打印凭证。"""
    s = make_session(ua, sspid)
    if probe_only:
        ydrz, tid, ts = ydrz_sign()
        data = token_param(s, ydrz)
        return {"sspid": sspid, "trace_id": tid, "timestamp": ts,
                "appId": data.get("appId"), "version": data.get("version"),
                "reqType": data.get("reqType"), "sign_len": len(data.get("sign", "")),
                "probe": True}

    open_page(s, sspid)
    ydrz, tid, ts = ydrz_sign()
    params = token_param(s, ydrz)
    info = user_info or user_information(ua)
    token = pre_mobile(s, params, trace_id=tid, timestamp=ts, user_info=info,
                       full_url=f"{ACTIVITY}?sspId={sspid}")
    got = validate_token(s, token, info, sspid)
    access_token = login(s, str(got["phone"]), str(got["preToken"]))
    return {"sspid": sspid, "phone": str(got["phone"]),
            "access_token": access_token, "jsessionid": s.cookies.get("JSESSIONID") or ""}


# ---------------------------------------------------------------- 入口

def default_ua(app_version: str = "12.5.8") -> str:
    return UA_TMPL.format(android="14", model="V2425A", build="AP3A.240905.015",
                          ver=app_version)


def _save_config(path: Path, *, access_token: str, sspid: str, referer: str,
                 phone: str) -> None:
    """把新凭证写回配置。只改这三个字段，其余原样保留。"""
    with file_lock(str(path) + ".lock"):
        cfg = load_json(path, {}) or {}
        if not isinstance(cfg, dict):
            cfg = {}
        cfg["qqt_access_token"] = access_token
        cfg["qqt_sspid"] = sspid
        cfg["qqt_referer"] = referer
        if phone and not cfg.get("phone"):
            cfg["phone"] = phone
        atomic_write_json(path, cfg, indent=2)


def main() -> int:
    ap = argparse.ArgumentParser(description="全球通一键取号登录（qqt access_token）")
    ap.add_argument("--config", default=None, help="配置文件（读 qqt_sspid/phone，--save 时回写）")
    ap.add_argument("--sspid", default=None, help="5 位 sspId")
    ap.add_argument("--probe", action="store_true", help="只跑到 tokenParam，验证协议/连通性")
    ap.add_argument("--save", action="store_true", help="成功后写回配置（需 --config）")
    ap.add_argument("--ua-version", default="12.5.8", help="UA 里的 leadeon 版本，默认 12.5.8")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")

    cfg = load_json(args.config, {}) if args.config else {}
    if not isinstance(cfg, dict):
        cfg = {}
    sspid = str(args.sspid or os.environ.get("CMCC_QQT_SSPID") or cfg.get("qqt_sspid") or "").strip()
    if not sspid:
        log.error("缺少 sspId：用 --sspid 或配置 qqt_sspid 指定")
        emit_result({"plat": "qqt_login", "token": "missing", "error": "sspid required"})
        return 1

    ua = default_ua(args.ua_version)
    try:
        res = acquire(sspid, ua=ua, probe_only=args.probe)
    except LoginBlocked as e:
        log.error("%s", e)
        if e.code == "103111" or "网关" in e.desc or "IP" in e.desc:
            log.error("出口不是手机蜂窝网络，运营商无法识别本机号码。"
                      "请在手机移动数据下运行，或让电脑走手机热点后再试。")
        emit_result({"plat": "qqt_login", "token": "blocked", "code": e.code})
        return 2
    except Exception as e:
        if args.debug:
            log.exception("登录失败")
        else:
            log.error("登录失败：%s", e)
        emit_result({"plat": "qqt_login", "token": "error", "error": str(e)[:160]})
        return 1

    if res.get("probe"):
        log.info("tokenParam 正常：appId=%s version=%s reqType=%s sign=%s 位",
                 res["appId"], res["version"], res["reqType"], res["sign_len"])
        log.info("下一步需要蜂窝网络：去掉 --probe 再跑一次")
        emit_result({"plat": "qqt_login", "token": "probe", "sspid": sspid})
        return 0

    log.info("登录成功：手机号 %s，access_token %s 位",
             mask_phone(res["phone"]), len(res["access_token"]))
    if args.save:
        if not args.config:
            log.error("--save 需要 --config 指定要写回的配置文件")
            emit_result({"plat": "qqt_login", "token": "ok", "saved": False})
            return 1
        _save_config(Path(args.config), access_token=res["access_token"], sspid=sspid,
                     referer=f"{ACTIVITY}?sspId={sspid}", phone=res["phone"])
        log.info("已写入 %s", args.config)
    emit_result({"plat": "qqt_login", "token": "ok",
                 "phone_masked": mask_phone(res["phone"]),
                 "saved": bool(args.save)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
