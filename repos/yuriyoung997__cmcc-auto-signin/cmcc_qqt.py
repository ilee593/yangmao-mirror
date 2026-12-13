#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cmcc_qqt.py —— 全球通「签到 + 补签」自动化（qqt.cmicrwx.cn）

依据 har_analysis/analysis_report.md 的抓包分析实现，与现有 qwhdhub mark31
是两套独立活动：

  GET  /sign/info            签到状态：7 日奖励、reSignNum（可补签次数）
  POST /sign/sign            签到，体 {"sspid": 5位}
  POST /sign/finshResignTask 补签，体 {"dayNum": int, "taskId": int, "sspid": str}

鉴权：qqt 只认 Cookie 里的 ``access_token``（32 字符，由 leadeonLogin.action
下发），部分请求还带 ``JSESSIONID``。脚本不尝试自动登录——登录 token 由 App
安全组件在本地生成，脱离 App 无法复现（见分析报告第 5 节），因此沿用项目现有
模式：人工抓包 → 提取 access_token → 纯 HTTP 跑签到。

凭证来源（优先级从高到低）：
  1. ``--token`` / ``--jsessionid``（命令行，注意别留在 shell 历史里）
  2. 环境变量 ``CMCC_QQT_ACCESS_TOKEN`` / ``CMCC_QQT_JSESSIONID``
  3. 配置文件字段 ``qqt_access_token`` / ``qqt_jsessionid``
  4. ``--har`` 从抓包文件里提取（只读，不落盘）

sspId 来源：``--sspid`` > ``CMCC_QQT_SSPID`` > 配置 ``qqt_sspid`` > ``--har``
里的 leadeonLogin 请求体。签到和补签都需要它。

账号类型：配置文件必须显式写 ``"account_type": "global"``；旧账号没有该字段
按普通账号处理，脚本会拒绝运行。只有纯 ``--har``/``--token`` 诊断（没有账号
配置）才不要求账号类型。

补签策略（保守）：
  · 默认只在签到成功后判断，避免把「今天的未签」误当补签消耗次数；
  · 只处理服务端**显式**标记 ``reSign=true``、``signStatus`` 未签、且
    ``task.taskId`` 明确的日期；
  · ``reSignNum``（剩余次数）为 0 或解析不出时一律跳过；
  · dayNum 语义在 HAR 中无法确认，故用「签到前后 signStatus 差集」识别今天，
    今天的条目永不补签；
  · 每次最多补 ``--max-resign`` 天（默认 3），``--no-resign`` 可完全关闭。
  任何一条不满足都只记录原因，不发请求。

用法：
  python cmcc_qqt.py --config configs/3239.json --dry-run
  python cmcc_qqt.py --config configs/3239.json
  python cmcc_qqt.py --config configs/3239.json --no-resign
  python cmcc_qqt.py --har ProxyPin.har --dry-run

退出码：0 = 成功 / 已签 / 未配置凭证而跳过；1 = 失败或凭证过期。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

from common import (_swallow, emit_result, load_json, mask_phone,
                    notify as _common_notify, setup_utf8)

setup_utf8()

log = logging.getLogger("qqt")

API = "https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy"
DEFAULT_REFERER = "https://qqt-res.cmicrwx.cn/"
UA_TMPL = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
           "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview "
           "leadeon/{ver}/CMCCIT")

P_INFO = "/sign/info"
P_SIGN = "/sign/sign"
P_RESIGN = "/sign/finshResignTask"


class CredentialExpired(RuntimeError):
    """access_token 失效，需要重新抓包。"""


def is_global_account(cfg: dict) -> bool:
    """账号是否明确标记为全球通。

    旧配置没有 account_type 字段，按普通账号处理（不得运行全球通任务）；
    只有显式 global 才放行。
    """
    return str((cfg or {}).get("account_type") or "") == "global"


# ---------------------------------------------------------------- HAR 提取

def _cookie_value(cookie: str, name: str) -> str:
    m = re.search(rf"(?:^|;\s*){re.escape(name)}=([^;]+)", cookie or "")
    return m.group(1).strip() if m else ""


def har_credentials(path) -> dict:
    """从 HAR 里只取 qqt 的 access_token / JSESSIONID / sspId / Referer。

    只返回值，不写盘、不打印；抓包文件按只读方式打开。
    找不到的键不出现，由调用方回落到配置或环境变量。
    """
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception as e:
        log.warning("HAR 解析失败：%s", e)
        return {}

    out = {}
    entries = (data.get("log") or {}).get("entries") or []
    for e in entries:
        url = str((e.get("request") or {}).get("url") or "")
        if "qqt.cmicrwx.cn" not in url and "qqt-res.cmicrwx.cn" not in url:
            continue
        m_ssp = re.search(r"[?&]sspId=(\d{5})", url)
        if m_ssp:
            out.setdefault("sspid", m_ssp.group(1))
        req = e.get("request") or {}
        for h in req.get("headers") or []:
            name = str(h.get("name") or "").lower()
            val = str(h.get("value") or "")
            if name == "cookie":
                tok = _cookie_value(val, "access_token")
                if tok:
                    out["access_token"] = tok
                jsid = _cookie_value(val, "JSESSIONID")
                if jsid:
                    out["jsessionid"] = jsid
            elif name == "referer" and val:
                out["referer"] = val

        if "leadeonLogin.action" in url:
            body = req.get("postData") or {}
            text = body.get("text")
            if text:
                try:
                    obj = json.loads(text)
                except Exception:
                    obj = {}
                if obj.get("sspId"):
                    out["sspid"] = str(obj["sspId"])

        # 响应里的 Set-Cookie 也能拿到 access_token（HAR 结构差异兜底）
        for h in (e.get("response") or {}).get("headers") or []:
            if str(h.get("name") or "").lower() == "set-cookie":
                tok = _cookie_value(str(h.get("value") or ""), "access_token")
                if tok:
                    out.setdefault("access_token", tok)

    return out


# ---------------------------------------------------------------- HTTP 层

def make_session(access_token: str, *, jsessionid: str = "", referer: str = DEFAULT_REFERER,
                 app_version: str = "12.5.8") -> requests.Session:
    s = requests.Session()
    s.trust_env = False   # 直连，避免本机抓包工具 MITM 干扰
    s.headers.update({
        "User-Agent": UA_TMPL.format(ver=app_version or "12.5.8"),
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": referer or DEFAULT_REFERER,
    })
    s.cookies.set("access_token", access_token,
                  domain=urlparse(API).hostname or "qqt.cmicrwx.cn", path="/")
    if jsessionid:
        s.cookies.set("JSESSIONID", jsessionid,
                      domain=urlparse(API).hostname or "qqt.cmicrwx.cn", path="/")
    return s


def call(s: requests.Session, method: str, path: str, body: dict | None = None) -> dict:
    """调一个 qqt 接口并返回 JSON。网络/解析异常统一成 status=-1。"""
    url = API + path
    try:
        r = s.request(method, url, json=body, timeout=25)
        r.raise_for_status()
        j = r.json()
    except Exception as e:
        return {"status": "-1", "msg": f"请求异常: {e}", "data": None}
    return j if isinstance(j, dict) else {"status": "-1", "msg": "响应非对象", "data": None}


def as_ok(resp: dict) -> bool:
    return str(resp.get("status")) == "1"


def looks_expired(resp: dict) -> bool:
    msg = str(resp.get("msg") or "")
    return str(resp.get("status")) == "0" and any(
        k in msg for k in ("登录", "登陆", "失效", "过期", "未授权", "token"))


def get_info(s: requests.Session) -> dict:
    """取签到信息；网络异常抛 RuntimeError，鉴权失败抛 CredentialExpired。"""
    resp = call(s, "GET", P_INFO)
    if as_ok(resp):
        data = resp.get("data")
        return data if isinstance(data, dict) else {}
    if looks_expired(resp):
        raise CredentialExpired("access_token 失效，请重新抓包更新凭证")
    raise RuntimeError(f"sign/info 失败: {resp.get('status')} {resp.get('msg') or ''}".strip())


# ---------------------------------------------------------------- 纯逻辑

def _signed(entry: dict) -> bool:
    v = entry.get("signStatus")
    return str(v) in ("1", "True", "true")


def signed_days(info: dict) -> set:
    """已签 dayNum 集合（dayNum 缺失的条目忽略）。"""
    out = set()
    for d in info.get("signDates") or []:
        if isinstance(d, dict) and d.get("dayNum") is not None:
            if _signed(d):
                out.add(str(d.get("dayNum")))
    return out


def _day_sort_key(entry: dict):
    try:
        return (0, int(entry.get("dayNum")))
    except (TypeError, ValueError):
        return (1, str(entry.get("dayNum")))


def resign_plan(info: dict, *, today_day=None, max_n: int = 3) -> tuple:
    """按严格条件挑出可以补签的条目，返回 (可执行列表, 跳过原因列表)。

    只认服务端明确给全的信号；任何一项缺失就跳过，宁可少补也不误耗次数。
    """
    try:
        remaining = int(info.get("reSignNum") or 0)
    except (TypeError, ValueError):
        remaining = 0

    todo, skipped = [], []
    if remaining <= 0:
        return todo, skipped

    days = [d for d in (info.get("signDates") or []) if isinstance(d, dict)]
    days.sort(key=_day_sort_key)

    for d in days:
        day = d.get("dayNum")
        if day is None:
            continue
        if today_day is not None and str(day) == str(today_day):
            skipped.append((day, "今天，不补"))
            continue
        if _signed(d):
            continue
        if d.get("reSign") is not True:
            skipped.append((day, "服务端未标记可补签"))
            continue
        task = d.get("task")
        tid = task.get("taskId") if isinstance(task, dict) else None
        if tid is None and isinstance(task, dict):
            tid = task.get("id")
        try:
            tid = int(tid)
        except (TypeError, ValueError):
            skipped.append((day, "缺少 taskId，条件不明"))
            continue
        if len(todo) >= min(max_n, remaining):
            skipped.append((day, "达到本轮补签上限"))
            continue
        todo.append({"dayNum": day, "taskId": tid})
    return todo, skipped


def describe(info: dict) -> str:
    days = info.get("signDates") or []
    done = len(signed_days(info))
    try:
        left = int(info.get("reSignNum") or 0)
    except (TypeError, ValueError):
        left = 0
    return f"7 日内已签 {done}/{len(days)} 天，可补签 {left} 次"


# ---------------------------------------------------------------- 主流程

def run(cfg: dict, *, access_token: str, sspid: str, jsessionid: str = "",
        referer: str = DEFAULT_REFERER, dry_run: bool = False,
        resign: bool = True, max_resign: int = 3, phone: str = "") -> dict:
    """跑一个账号。返回结构化结果（含 @@RESULT 所需字段）。"""
    # 普通账号不得运行全球通任务：带了账号配置就必须显式标记 global。
    # cfg 为空仅用于 --token/--har 的只读诊断，不涉及具体账号。
    if cfg and not is_global_account(cfg):
        raise RuntimeError("该账号不是全球通类型（需要在「凭证与账号」把账号类型改为全球通）")
    if not access_token:
        return {"plat": "qqt", "token": "missing", "skipped": True}
    if not sspid:
        # 只读查询可能不需要 sspid；写操作一定需要，故先允许 dry-run
        if not dry_run:
            raise RuntimeError("缺少 sspId（配置 qqt_sspid / --sspid / --har），"
                               "无法签到；可先用 --dry-run 查询状态")

    s = make_session(access_token, jsessionid=jsessionid, referer=referer,
                     app_version=str(cfg.get("app_version_code") or "12.5.8"))
    before = get_info(s)
    log.info("%s  %s", mask_phone(phone) or "(未提供号码)", describe(before))

    result = {"plat": "qqt", "token": "ok", "today_signed": False,
              "resign_done": 0, "dry_run": bool(dry_run),
              "reSignNum": int(before.get("reSignNum") or 0)}

    if dry_run:
        plan, skipped = resign_plan(before, max_n=max_resign) if resign else ([], [])
        for day, why in skipped:
            log.info("[补签计划] dayNum=%s 跳过：%s", day, why)
        for item in plan:
            log.info("[补签计划] dayNum=%s taskId=%s（--dry-run 不执行）",
                     item["dayNum"], item["taskId"])
        return result

    if not sspid:
        raise RuntimeError("缺少 sspId，无法签到")

    # ① 签到（服务端幂等语义未知，只调一次；重复签的提示不算失败）
    resp = call(s, "POST", P_SIGN, {"sspid": str(sspid)})
    if as_ok(resp):
        result["today_signed"] = True
        log.info("签到成功")
    elif looks_expired(resp):
        raise CredentialExpired("access_token 失效，请重新抓包更新凭证")
    elif "已签" in str(resp.get("msg") or ""):
        result["today_signed"] = True
        log.info("今日已签到（%s）", resp.get("msg"))
    else:
        raise RuntimeError(f"签到失败: {resp.get('status')} {resp.get('msg') or ''}".strip())

    time.sleep(random.uniform(0.5, 1.2))
    try:
        after = get_info(s)
    except Exception as exc:
        # 签到已经成功；回读失败不能反过来报签到失败。但没有签到前后差集就
        # 无法安全识别「今天」，补签一律不做。
        log.warning("签到后查询状态失败（%s），本轮跳过补签", exc)
        return result
    result["reSignNum"] = int(after.get("reSignNum") or 0)

    # 用签到前后的差集识别「今天」：本次新变成已签的那一天就是今天
    today_day = None
    newly = signed_days(after) - signed_days(before)
    if len(newly) == 1:
        today_day = next(iter(newly))

    if not resign:
        log.info("补签已关闭（--no-resign）")
        log.info("签到后：%s", describe(after))
        return result

    # ② 补签（严格条件；任何不明项都跳过）
    plan, skipped = resign_plan(after, today_day=today_day, max_n=max_resign)
    for day, why in skipped:
        log.info("[补签] dayNum=%s 跳过：%s", day, why)
    if not plan:
        log.info("[补签] 没有同时满足「可补签标记 + 未签 + taskId 明确」的日期，跳过")
        return result

    for item in plan:
        r = call(s, "POST", P_RESIGN,
                 {"dayNum": int(item["dayNum"]), "taskId": int(item["taskId"]),
                  "sspid": str(sspid)})
        if as_ok(r):
            result["resign_done"] += 1
            log.info("[补签] dayNum=%s 成功", item["dayNum"])
        elif looks_expired(r):
            raise CredentialExpired("access_token 失效，请重新抓包更新凭证")
        else:
            log.info("[补签] dayNum=%s 失败：%s %s",
                     item["dayNum"], r.get("status"), r.get("msg") or "")
            break   # 语义未知，失败就收手，避免连错
        time.sleep(random.uniform(0.8, 1.5))

    try:
        final = get_info(s)
        result["reSignNum"] = int(final.get("reSignNum") or 0)
        log.info("补签后：%s", describe(final))
    except Exception as exc:
        _swallow("qqt.final_info", exc)
    return result


# ---------------------------------------------------------------- 入口

def _pick(cfg: dict, args, har: dict, env_name: str, key: str,
          arg_val=None, har_key: str | None = None) -> str:
    return str(arg_val or os.environ.get(env_name) or cfg.get(key)
               or har.get(har_key or key) or "").strip()


def main() -> int:
    from features import blocked
    if blocked("qqt"):
        return 0
    ap = argparse.ArgumentParser(description="全球通签到/补签（qqt.cmicrwx.cn）")
    ap.add_argument("--config", default="config.json", help="配置文件（复用 configs/*.json）")
    ap.add_argument("--token", default=None, help="access_token（也可用环境变量/配置）")
    ap.add_argument("--jsessionid", default=None, help="可选 JSESSIONID")
    ap.add_argument("--sspid", default=None, help="5 位 sspId（签到必填）")
    ap.add_argument("--har", default=None, help="从 HAR 只读提取凭证与 sspId")
    ap.add_argument("--dry-run", action="store_true", help="只查状态，不签到不补签")
    ap.add_argument("--no-resign", action="store_true", help="只签到，不补签")
    ap.add_argument("--max-resign", type=int, default=3, help="每次最多补几天，默认 3")
    ap.add_argument("--endpoints", action="store_true",
                    help="打印已发现的全球通接口台账（含逆向断点）后退出")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    if args.endpoints:
        from qqt_endpoints import render
        print(render())
        return 0

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")

    cfg = load_json(args.config, {}) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    # 只要指定了真实存在的账号配置，就必须是全球通；普通账号直接拒绝。
    # 没有配置文件时（纯 --token/--har 诊断）不涉及账号归属，交给下面凭证检查。
    if Path(args.config).is_file() and not is_global_account(cfg):
        msg = ("该账号不是全球通类型，已拒绝运行全球通签到。"
               "请先在「凭证与账号」把账号类型改为全球通。")
        print(msg)
        emit_result({"plat": "qqt", "token": "blocked", "error": msg})
        return 1
    har = har_credentials(args.har) if args.har else {}

    token = _pick(cfg, args, har, "CMCC_QQT_ACCESS_TOKEN", "qqt_access_token",
                  args.token, "access_token")
    jsid = _pick(cfg, args, har, "CMCC_QQT_JSESSIONID", "qqt_jsessionid",
                 args.jsessionid, "jsessionid")
    sspid = _pick(cfg, args, har, "CMCC_QQT_SSPID", "qqt_sspid", args.sspid, "sspid")
    referer = str(cfg.get("qqt_referer") or har.get("referer") or DEFAULT_REFERER)
    phone = str(cfg.get("phone") or "")

    if not token:
        # 没配凭证是常态（全球通为可选接入），安全跳过而不是报错
        print("未配置 qqt_access_token，跳过全球通签到。"
              "抓包后把 access_token 写进配置，或用 --har 指定抓包文件。")
        emit_result({"plat": "qqt", "token": "missing", "skipped": True})
        return 0

    try:
        res = run(cfg, access_token=token, sspid=sspid, jsessionid=jsid,
                  referer=referer, dry_run=args.dry_run,
                  resign=not args.no_resign, max_resign=max(0, args.max_resign),
                  phone=phone)
    except CredentialExpired as e:
        log.error("%s", e)
        emit_result({"plat": "qqt", "token": "expired", "error": str(e)[:200]})
        return 1
    except Exception as e:
        if args.debug:
            log.exception("执行失败")
        else:
            log.error("执行失败：%s", e)
        emit_result({"plat": "qqt", "token": "error", "error": str(e)[:200]})
        return 1

    summary = (f"签到：{'已签' if res.get('today_signed') else '未签'}；"
               f"补签 {res.get('resign_done', 0)} 天；剩余补签次数 {res.get('reSignNum', 0)}")
    if not args.dry_run and not os.environ.get("CMCC_NOTIFY_BATCH"):
        _common_notify("全球通签到", summary + f"\n手机尾号 {phone[-4:] if phone else '????'}",
                       bark_url=str(cfg.get("bark_url") or ""),
                       serverchan_sendkey=str(cfg.get("serverchan_sendkey") or ""),
                       pushplus_token=str(cfg.get("pushplus_token") or ""))
    emit_result(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
