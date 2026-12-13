#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cmcc_coc.py —— COC「7日打卡分佣」自动签到（dev.coc.10086.cn）

依据 2026-12-03 的 ProxyPin 抓包与页面 JS 逆向实现，与 qqt 是两套独立活动：

  POST /coc/user/loginCheck                 登录，下发 Cookie ``User-Token``
  POST /coc/activities/prize/consecutiveClockInQuery
        明文体 {"activityId":"..."} → data.clockInDateList（YYYYMMDD 列表）
  POST /coc/activities/prize/clockIn        签到本体，体只有 {"cocEnContent": "<密文>"}

鉴权：dev.coc 侧只认 ``User-Token`` Cookie（单 Cookie 即可，其余抓包 Cookie
都是埋点）。app_token（JSESSIONID; UID; ...）在该域名下返回 ``40 无权限``，
无法直接复用。User-Token 由 App 内 SSO 链路签发，实测约 30 分钟过期。

签到加密（clockIn）：页面用 Rust wasm（wheel_bg.wasm + wheel.js）的 ``roto()``
生成 [coc-aurora, cocEnContent]，头 coc-en-version=1586234121417629696。wasm 会
采集浏览器指纹（canvas/WebGL/navigator）拼成约 7KB 明文，密钥随机生成后用
**JS 里硬编码的同一 RSA-2048 公钥**包进 coc-aurora，故本脚本下载 CDN 上公开的
wasm + 胶水代码，用 Node 加浏览器桩执行 roto()，不在仓库放二进制。

另有纯 Python 的 aurora 实现（AES-ECB/PKCS7 + 同一个 RSA 公钥，版本
1486234121417629696），供其他加密接口与离线测试使用；clockIn 必须走 wasm。

凭证优先级：--user-token > CMCC_COC_USER_TOKEN > 配置 coc_user_token > --har 提取。
活动 ID：--activity-id > CMCC_COC_ACTIVITY_ID > 配置 coc_activity_id > 默认值。

用法：
  python cmcc_coc.py --config configs/3239.json --dry-run
  python cmcc_coc.py --config configs/3239.json
  python cmcc_coc.py --har ProxyPin.har --dry-run

另支持「幸运三日签」（taskId 3157，cmpp-manage，phone 头鉴权，明文接口，
不抽奖）：
  python cmcc_coc.py --config configs/3239.json --lucky3 --dry-run
  python cmcc_coc.py --har ProxyPin12-3_17_38_30.har --lucky3

退出码：0 = 成功 / 今日已签 / 未配置凭证跳过；1 = 失败；2 = 凭证失效/无权限。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from coc_crypto import (RSA_PUBLIC_KEY_B64, WASM_BIN_URL, WASM_JS_URL,  # noqa: F401
                        _ensure_bridge, _rsa_encrypt, aurora_decrypt,
                        aurora_encrypt, wasm_roto)
from common import (_swallow, emit_result, load_json, mask_phone,
                    notify as _common_notify, setup_utf8)

setup_utf8()

log = logging.getLogger("coc")

API = "https://dev.coc.10086.cn/coc"
COC3 = "https://dev.coc.10086.cn"
P_QUERY = "/activities/prize/consecutiveClockInQuery"
P_CLOCKIN = "/activities/prize/clockIn"

# 幸运三日签走的是另一条链路：coc3/coc3-market-activity/cmpp-manage，鉴权靠
# ``phone`` 请求头（值就是 User-Token），不是 /coc 下的 User-Token Cookie。
P3_SIGN_INFO = "/coc3/coc3-market-activity/cmpp-manage/task/getTaskSignInfo"
P3_SIGN = "/coc3/coc3-market-activity/cmpp-manage/task/accumulateSign"
P3_LOTTERY = "/coc3/coc3-market-activity/cmpp-manage/lottery/currentLottery"
P3_GROWTH = "/coc3/coc3-market-activity/cmpp-manage/task/getGrowthTaskList"
LUCKY_TASK_ID = 3157
LUCKY_CHANNEL = "P00000050508"
LUCKY_LOTTERY_IDS = (17788, 17789, 17790)
LUCKY_REFERER = (COC3 + "/coc3/canvas/rightsmarket-h5-canvas/online/26xysrqtybld"
                 "?channelId=" + LUCKY_CHANNEL)
DEFAULT_ACTIVITY_ID = "2125475757811294208"
DEFAULT_TOUCH_CODE = "P00000001090"
EN_VERSION = "1586234121417629696"
AURORA_VERSION = "1486234121417629696"
COOKIE_NAME = "User-Token"


UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview "
      "leadeon/12.5.8/CMCCIT")
REFERER = ("https://dev.coc.10086.cn/coc/web6/dailyLoginEvent/index?"
           "pageId=2090341662452445184&channelId=P00000005743")


class CredentialExpired(RuntimeError):
    """User-Token 失效（40 无权限 / 未登录）。"""


# ---------------------------------------------------------------- 时间

def today_str(tz_offset_hours: int = 8) -> str:
    """活动按北京时间计日，返回 YYYYMMDD。"""
    tz = timezone(timedelta(hours=tz_offset_hours))
    return datetime.now(tz).strftime("%Y%m%d")




# ---------------------------------------------------------------- HTTP

def make_session(user_token: str) -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.headers.update({
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://dev.coc.10086.cn",
        "Referer": REFERER,
        # coc3/cmpp-manage（幸运三日签等）认的是 phone 头，值即 User-Token；
        # /coc 下的 7日打卡仍靠 User-Token Cookie，两者并存互不干扰。
        "phone": user_token,
    })
    s.cookies.set(COOKIE_NAME, user_token, domain="dev.coc.10086.cn", path="/")
    return s


def _code(resp: dict) -> str:
    return str(resp.get("code") if resp.get("code") is not None else resp.get("status") or "")


def _is_ok(resp: dict) -> bool:
    return _code(resp) == "0" or resp.get("success") is True


def _no_auth(resp: dict) -> bool:
    return _code(resp) in ("40", "401") or any(
        k in str(resp.get("message") or "") for k in ("无权限", "未登录", "登录失效"))


def _call(s: requests.Session, path: str, body: dict | None = None,
          headers: dict | None = None) -> dict:
    url = API + path
    try:
        r = s.post(url, json=body, headers=headers or None, timeout=30)
        r.raise_for_status()
        j = r.json()
    except Exception as e:
        return {"code": "-1", "message": f"请求异常: {e}", "data": None, "success": False}
    return j if isinstance(j, dict) else {"code": "-1", "message": "响应非对象", "success": False}


# ---------------------------------------------------------------- 对外接口

def query_status(s: requests.Session, activity_id: str = DEFAULT_ACTIVITY_ID) -> dict:
    """查询连续签到状态。无权限抛 CredentialExpired，网络错误抛 RuntimeError。"""
    resp = _call(s, P_QUERY, {"activityId": str(activity_id)})
    if _no_auth(resp):
        raise CredentialExpired("User-Token 失效或无权限（code=40），需重新抓包登录")
    if not _is_ok(resp):
        raise RuntimeError(f"consecutiveClockInQuery 失败：{_code(resp)} {resp.get('message') or ''}".strip())
    data = resp.get("data")
    if not isinstance(data, dict):
        data = {}
    days = [str(x) for x in (data.get("clockInDateList") or [])]
    return {"days": days, "taskCompleted": str(data.get("taskCompleted") or "")}


def clock_in(s: requests.Session, activity_id: str = DEFAULT_ACTIVITY_ID,
             *, touch_code: str = DEFAULT_TOUCH_CODE) -> dict:
    """执行一次签到。是否今日已签由调用方用 query_status 判断，本函数不重复查询。"""
    plain = {
        "lotteryId": str(activity_id),
        "mobile": "",
        "provinceCode": "",
        "jsonExtParam": json.dumps({"touchCode": touch_code}, ensure_ascii=False, separators=(",", ":")),
    }
    aurora, content = wasm_roto(plain)
    resp = _call(s, P_CLOCKIN, {"cocEnContent": content}, {
        "coc-en-version": EN_VERSION,
        "coc-aurora": aurora,
        "coc-aurora-v": "2",
    })
    if _no_auth(resp):
        raise CredentialExpired("User-Token 失效或无权限（code=40），需重新抓包登录")
    if not _is_ok(resp):
        raise RuntimeError(f"clockIn 失败：{_code(resp)} {resp.get('message') or ''}".strip())
    return {"success": True, "message": str(resp.get("message") or "成功")}


# ---------------------------------------------------------------- 幸运三日签（cmpp-manage）

P3_LOGIN = "/coc3/gr/login/ssoRights/userLoginV2"


def login_from_app_token(app_token: str, channel: str = "") -> str:
    """用 App 登录态（configs 里的 app_token：JSESSIONID=…; UID=…）现换 coc3 token。

    抓包（17:38）里 userLoginV2 的 ticket/jsid 就是这串 JSESSIONID，返回的
    ``data.token`` 即幸运三日签 phone 头里的值。失败返回空串（调用方回落到手配）。
    """
    ticket = re.sub(r";\s*Secure\s*$", "", (app_token or "").strip())
    if "JSESSIONID=" not in ticket:
        return ""
    channel = channel or LUCKY_CHANNEL
    body = {"ticket": ticket, "ticketType": 11, "businessType": "RIGHTS_MARKET",
            "wxoaType": "", "m1": "", "m2": "", "s1": "", "s2": "", "from": "",
            "jsid": ticket}
    try:
        r = requests.post(COC3 + P3_LOGIN, json=body, timeout=30,
                          headers={"User-Agent": UA, "Origin": COC3,
                                   "Content-Type": "application/json;charset=utf-8",
                                   "Referer": LUCKY_REFERER.replace(LUCKY_CHANNEL, channel)})
        j = r.json()
    except Exception as e:
        _swallow("coc.login_from_app_token", e)
        return ""
    d = j.get("data") if isinstance(j, dict) else None
    tok = d.get("token") if isinstance(d, dict) else ""
    return str(tok or "")


def lucky_call(s: requests.Session, path: str, body: dict | None = None) -> dict:
    """调用 coc3/cmpp-manage 系列接口；成功码是 ``resultCode=0``。"""
    try:
        r = s.post(COC3 + path, json=body, timeout=30)
        r.raise_for_status()
        j = r.json()
    except Exception as e:
        return {"resultCode": -1, "msg": f"请求异常: {e}", "data": None}
    return j if isinstance(j, dict) else {"resultCode": -1, "msg": "响应非对象", "data": None}


def _lucky_no_auth(resp: dict) -> bool:
    return str(resp.get("resultCode")) in ("40", "401") or any(
        k in str(resp.get("msg") or "") for k in ("未登录", "登录失效", "登录已过期"))


def lucky_status(s: requests.Session, *, task_list_id: int = 0) -> dict:
    """只读查询幸运三日签状态：今日是否已签、累签天数、各档抽奖资格。

    ``getGrowthTaskList`` 在 17:38 抓包里没出现，按可选查询处理：配置了
    ``coc_lucky3_task_list_id`` 才查，且失败不影响签到主流程。
    """
    r = lucky_call(s, P3_SIGN_INFO, {"taskId": LUCKY_TASK_ID, "needLimit": 0})
    if _lucky_no_auth(r):
        raise CredentialExpired("User-Token 失效或未登录（幸运三日签），需重新抓包登录")
    if str(r.get("resultCode")) != "0":
        raise RuntimeError(f"getTaskSignInfo 失败：{r.get('resultCode')} {r.get('msg') or ''}".strip())
    d = r.get("data") if isinstance(r.get("data"), dict) else {}
    out = {
        "sign_today": bool(d.get("signToday")),
        "accumulate_count": int(d.get("accumulateCount") or 0),
        "limit_count": bool(d.get("limitCount")),
        "lotteries": [],
        "growth_tasks": [],
    }
    for aid in LUCKY_LOTTERY_IDS:
        lr = lucky_call(s, P3_LOTTERY, {"activityId": aid, "scene": 1})
        ld = lr.get("data") if isinstance(lr.get("data"), dict) else {}
        activity = ld.get("activity") if isinstance(ld.get("activity"), dict) else {}
        out["lotteries"].append({
            "activity_id": aid,
            "name": str(ld.get("name") or activity.get("name") or ""),
            "result_code": ld.get("resultCode"),
            "result_msg": str(ld.get("resultMsg") or ""),
        })
    if task_list_id:
        gr = lucky_call(s, P3_GROWTH, {"taskListId": task_list_id})
        tasks = gr.get("data")
        if isinstance(tasks, list):
            out["growth_tasks"] = [t for t in tasks if isinstance(t, dict) and not t.get("isFinish")]
    return out


def lucky_sign(s: requests.Session, wt_ac_id: str = "", channel: str = "") -> dict:
    """上报一次幸运三日签（accumulateSign）。是否今日已签由调用方先查。"""
    channel = channel or LUCKY_CHANNEL
    body = {
        "taskId": LUCKY_TASK_ID,
        "channelCode": channel,
        "needLimit": 0,
        "wtAc": channel + "_",
        "wtAcId": wt_ac_id or str(uuid.uuid4()),
    }
    r = lucky_call(s, P3_SIGN, body)
    if _lucky_no_auth(r):
        raise CredentialExpired("User-Token 失效或未登录（accumulateSign），需重新抓包登录")
    rc = str(r.get("resultCode"))
    if rc != "0":
        d = r.get("data")
        hint = d if isinstance(d, str) else ""
        raise RuntimeError(f"accumulateSign 失败：{rc} {r.get('msg') or hint or ''}".strip())
    d = r.get("data")
    awards = []
    if isinstance(d, list):
        awards = [str(x.get("awardName") or x.get("skuName") or "")
                  for x in d if isinstance(x, dict)]
    return {"success": True, "awards": awards}


def run_lucky(cfg: dict, *, user_token: str, phone: str = "", wt_ac_id: str = "",
              task_list_id: int = 0, dry_run: bool = False, channel: str = "") -> dict:
    """幸运三日签：先查 → 仅在今日未签时签一次 → 回读确认。不抽奖、不领奖。"""
    task_list_id = int(task_list_id or 0)
    s = make_session(user_token)
    channel = channel or LUCKY_CHANNEL
    s.headers.update({"Referer": LUCKY_REFERER.replace(LUCKY_CHANNEL, channel)})
    before = lucky_status(s, task_list_id=task_list_id)
    result = {
        "plat": "coc_lucky3", "token": "ok", "task_id": LUCKY_TASK_ID,
        "today_signed": before["sign_today"],
        "accumulate_before": before["accumulate_count"],
        "accumulate_after": before["accumulate_count"],
        "signed_now": False, "dry_run": bool(dry_run),
        "lotteries": before["lotteries"],
        "growth_tasks_pending": len(before["growth_tasks"]),
    }
    log.info("%s  幸运三日签 signToday=%s 累签=%d 待做任务=%d",
             mask_phone(phone) or "(未提供号码)", before["sign_today"],
             before["accumulate_count"], result["growth_tasks_pending"])
    if before["sign_today"]:
        log.info("今日已签，跳过（不重复签到）")
        return result
    if before["limit_count"]:
        log.warning("服务端提示已达签到上限，跳过")
        return result
    if dry_run:
        log.info("[dry-run] 今日未签，本应签到一次（未执行）")
        return result

    lucky_sign(s, wt_ac_id, channel)
    result["signed_now"] = True
    log.info("accumulateSign 已调用一次")
    time.sleep(0.8)
    try:
        after = lucky_status(s, task_list_id=task_list_id)
        result["accumulate_after"] = after["accumulate_count"]
        result["today_signed"] = after["sign_today"]
        log.info("回读确认：signToday=%s 累签 %d→%d", after["sign_today"],
                 before["accumulate_count"], after["accumulate_count"])
        if not after["sign_today"]:
            log.warning("签到接口成功但回读 signToday 仍为 false，请人工核查")
    except Exception as exc:
        log.warning("签到后回读失败（%s）；签到已调用一次，不重试", exc)
        _swallow("coc.lucky_after_query", exc)
    return result


# ---------------------------------------------------------------- HAR 提取

def har_credentials(path) -> dict:
    """从 HAR 只读提取 dev.coc 的 User-Token 与对应脱敏手机号；不写盘、不打印。"""
    p = Path(path)
    try:
        d = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception as e:
        log.warning("HAR 解析失败：%s", e)
        return {}
    found = {}
    for e in ((d.get("log") or {}).get("entries") or []):
        url = str((e.get("request") or {}).get("url") or "")
        if "dev.coc.10086.cn" not in url:
            continue
        for h in (e.get("request") or {}).get("headers") or []:
            name = str(h.get("name") or "").lower()
            value = str(h.get("value") or "")
            if name == "cookie":
                m = re.search(rf"(?:^|;\s*){re.escape(COOKIE_NAME)}=([^;]+)", value)
                if m and not found.get("user_token"):
                    found["user_token"] = m.group(1).strip()
            # 新抓包（coc3/cmpp-manage）不带 User-Token Cookie，凭证在 phone 头里
            elif name == "phone" and value.strip() and not found.get("user_token"):
                found["user_token"] = value.strip()
        text = ((e.get("response") or {}).get("content") or {}).get("text") or ""
        if ("loginCheck" in url or "userLoginV2" in url) and text:
            try:
                j = json.loads(text)
                d = j.get("data") or {}
                mm = str(d.get("maskedMobile") or d.get("mobileMask") or "")
                if mm:
                    found.setdefault("masked_mobile", mm)
            except ValueError as exc:
                _swallow("coc.har_login_check", exc)
    return found


# ---------------------------------------------------------------- 主流程

def run(cfg: dict, *, user_token: str, activity_id: str = DEFAULT_ACTIVITY_ID,
        phone: str = "", dry_run: bool = False) -> dict:
    """跑一个账号：查询 → 仅在今日未签时签到一次 → 回读确认。"""
    s = make_session(user_token)
    before = query_status(s, activity_id)
    today = today_str()
    signed_before = today in before["days"]
    result = {
        "plat": "coc", "token": "ok", "activity_id": activity_id,
        "today": today, "today_signed": signed_before,
        "clockin_done": False, "dry_run": bool(dry_run),
        "days_before": before["days"], "days_after": [],
    }
    log.info("%s  今日=%s 已签=%s 已签日期数=%d",
             mask_phone(phone) or "(未提供号码)", today, signed_before, len(before["days"]))

    if signed_before:
        log.info("今日已打卡，跳过（不重复签到）")
        result["days_after"] = before["days"]
        return result
    if dry_run:
        log.info("[dry-run] 今日未签，本应签到一次（未执行）")
        return result

    clock_in(s, activity_id)
    result["clockin_done"] = True
    log.info("clockIn 已调用一次")
    time.sleep(0.8)
    try:
        after = query_status(s, activity_id)
        result["days_after"] = after["days"]
        result["today_signed"] = today in after["days"]
        log.info("回读确认：今日已签=%s（日期列表 %d 项）", result["today_signed"], len(after["days"]))
        if not result["today_signed"]:
            log.warning("签到接口成功但回读未含今日，请人工核查")
    except Exception as exc:
        log.warning("签到后回读失败（%s）；签到已调用一次，不重试", exc)
        _swallow("coc.after_query", exc)
    return result


def _pick(cfg: dict, args, har: dict, env_name: str, key: str, arg_val, har_key: str | None = None) -> str:
    return str(arg_val or os.environ.get(env_name) or cfg.get(key) or har.get(har_key or key) or "").strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="COC 7日打卡分佣自动签到（dev.coc.10086.cn）")
    ap.add_argument("--config", default="config.json", help="配置文件（复用 configs/*.json）")
    ap.add_argument("--user-token", default=None, help="User-Token Cookie（也可用环境变量/配置）")
    ap.add_argument("--activity-id", default=None, help="活动 ID")
    ap.add_argument("--har", default=None, help="从 HAR 只读提取 User-Token")
    ap.add_argument("--lucky3", action="store_true",
                    help="改跑幸运三日签（cmpp-manage/task/accumulateSign，不抽奖）")
    ap.add_argument("--wt-ac-id", default=None,
                    help="幸运三日签的 wtAcId（默认随机 UUID，可用配置 coc_lucky3_wt_ac_id）")
    ap.add_argument("--dry-run", action="store_true", help="只查询状态，不签到")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    from features import blocked
    if blocked("coclucky" if args.lucky3 else "coc"):
        return 0

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    cfg = load_json(args.config, {}) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    har = har_credentials(args.har) if args.har else {}

    token = _pick(cfg, args, har, "CMCC_COC_USER_TOKEN", "coc_user_token", args.user_token, "user_token")
    activity_id = _pick(cfg, args, har, "CMCC_COC_ACTIVITY_ID", "coc_activity_id",
                        args.activity_id) or DEFAULT_ACTIVITY_ID
    phone = str(cfg.get("phone") or "")

    plat = "coc_lucky3" if args.lucky3 else "coc"
    if not token and args.lucky3 and cfg.get("app_token"):
        # 幸运三日签只认 phone 头；没配 coc_user_token 就用 app_token 现换一个
        token = login_from_app_token(str(cfg["app_token"]),
                                     str(cfg.get("coc_lucky3_channel") or ""))
        if token:
            log.info("已用 app_token 换得 coc3 token")
    if not token:
        print(f"未配置 coc_user_token，跳过{'幸运三日签' if args.lucky3 else 'COC 7日打卡'}。"
              "该凭证来自中国移动 App 内 COC 活动页登录（约 30 分钟过期），"
              "需在 App 内重新抓包；app_token 不可用。")
        emit_result({"plat": plat, "token": "missing", "skipped": True})
        return 0

    try:
        if args.lucky3:
            wt_ac_id = _pick(cfg, args, har, "CMCC_COC_WT_AC_ID", "coc_lucky3_wt_ac_id",
                             args.wt_ac_id)
            try:
                task_list_id = int(cfg.get("coc_lucky3_task_list_id") or 0)
            except (TypeError, ValueError):
                task_list_id = 0
            res = run_lucky(cfg, user_token=token, phone=phone, wt_ac_id=wt_ac_id,
                            task_list_id=task_list_id, dry_run=args.dry_run,
                            channel=str(cfg.get("coc_lucky3_channel") or ""))
        else:
            res = run(cfg, user_token=token, activity_id=activity_id,
                      phone=phone, dry_run=args.dry_run)
    except CredentialExpired as e:
        log.error("%s", e)
        emit_result({"plat": plat, "token": "expired", "error": str(e)[:200]})
        return 2
    except Exception as e:
        if args.debug:
            log.exception("执行失败")
        else:
            log.error("执行失败：%s", e)
        emit_result({"plat": plat, "token": "error", "error": str(e)[:200]})
        return 1

    if not args.dry_run and not os.environ.get("CMCC_NOTIFY_BATCH"):
        if args.lucky3:
            title = "COC 幸运三日签"
            summary = (f"{title}：{'今日已签' if res.get('today_signed') else '未完成'}；"
                       f"本次签到 {'是' if res.get('signed_now') else '否'}；"
                       f"累签 {res.get('accumulate_before')}→{res.get('accumulate_after')}")
        else:
            title = "COC 7日打卡"
            summary = (f"{title}：{'今日已签' if res.get('today_signed') else '未完成'}；"
                       f"本次签到 {'是' if res.get('clockin_done') else '否'}")
        _common_notify(title, summary + f"\n手机尾号 {phone[-4:] if phone else '????'}",
                       bark_url=str(cfg.get("bark_url") or ""),
                       serverchan_sendkey=str(cfg.get("serverchan_sendkey") or ""),
                       pushplus_token=str(cfg.get("pushplus_token") or ""))
    emit_result(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
