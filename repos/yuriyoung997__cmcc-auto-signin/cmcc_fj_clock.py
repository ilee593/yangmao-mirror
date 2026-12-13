#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cmcc_fj_clock.py —— 福建移动「天天打卡」（bass-additionalServicesH5）

抓包与前端脚本证据（2026-12-03 16:01，ProxyPin12-3_16_02_34.har + 页面 bundle
`bass-additionalServicesH5/assets/pages-index-index.DLqI_F14.js`）：

  POST /bass-commonAreaServer/H5Api/clockIn/openRecord/checkOpen
       {"appId":0,"timestamp":<13位毫秒>}
       → data.activated / dailyCheckInStatus / key / clockedDays / totalDays /
         remainingDays / endDate / prizeTypeName / dailyRecords
  GET  /bass-commonAreaServer/H5Api/clockIn/common/getActivityStatus?appId=0&timestamp=…
       → data 是数字（1 = 活动进行中）
  POST .../clockIn/record/doClockIn        {"appId":0,"timestamp":…,"key":<checkOpen 里的 key>}
  POST .../clockIn/card/receiveUnclaimed   {"appId":0,"timestamp":…}
  POST .../clockIn/openRecord/checkNextRound {"appId":0,"timestamp":…}

状态机（bundle 里的 W(t)）：
  dailyCheckInStatus=1 → doClockIn{key}（打卡）；成功返回 2/3/5
  3 → 只刷页面；4 → checkNextRound（data.canOpenNextRound=1 才继续）；
  5 → receiveUnclaimed（领未领取的卡券）

**不自动化**：`clockIn/common/order`（办业务/订购，需短信验证码，属真实消费）、
`card/reSend*`（补发短信）、`common/sendSmsCode`（发验证码）。

鉴权：与砍价同一个 BASS H5 Bearer（`Authorization: Bearer <36位 UUID>`），
一个票能调 commonAreaServer 全套；票过期时可用 sso 票走 cmcc_cut.refresh_bearer。

用法：
  python cmcc_fj_clock.py --config configs_fj/3239.json --dry-run   # 只查状态
  python cmcc_fj_clock.py --config configs_fj/3239.json             # 未打卡才打一次
  python cmcc_fj_clock.py --har x.har --dry-run                     # 从抓包取 Bearer
  python run_all.py --fj-clock                                      # 批量
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from common import (api_get, api_post, emit_result, load_json, make_session,
                    mask_phone, now_ms, setup_utf8)
from cmcc_cut import CredentialExpired, har_credentials

setup_utf8()

log = logging.getLogger("fjclock")

HOST = "https://wap.fj.10086.cn"
BASE = HOST + "/bass-commonAreaServer/H5Api/clockIn"
DEFAULT_REFERER = HOST + "/bass-additionalServicesH5/?ch=jituan_02"

# dailyCheckInStatus 的取值（来自 bundle 的分支判断）
ST_CAN_CLOCK = 1      # 今天可打卡
ST_NEXT_ROUND = 4     # 本轮结束，可开启下一轮
ST_UNCLAIMED = 5      # 有待领取的卡券


def _cfg(account) -> dict:
    if isinstance(account, dict):
        return account
    cfg = load_json(str(account or ""), {}) or {}
    return cfg if isinstance(cfg, dict) else {}


def bearer_of(account, har: dict | None = None, cli_token: str = "") -> str:
    """命令行 > 环境变量 > 打卡专用 > 砍价（同一套 BASS 票）> 通用 > HAR。"""
    cfg = _cfg(account)
    for v in (cli_token, os.environ.get("CMCC_FJ_CLOCK_BEARER"),
              cfg.get("fj_clock_bearer_token"), cfg.get("cut_bearer_token"),
              cfg.get("bearer_token"), (har or {}).get("bearer")):
        s = str(v or "").strip()
        if s and len(s) >= 16 and "xxxx" not in s.lower():
            return s
    return ""


def make_clock_session(bearer: str, referer: str = ""):
    return make_session(token=bearer, referer=referer or DEFAULT_REFERER)


def _post(s, path: str, extra: dict | None = None) -> dict:
    body = {"appId": 0, "timestamp": int(now_ms())}
    body.update(extra or {})
    return api_post(s, BASE + path, body=body)


def _get(s, path: str) -> dict:
    return api_get(s, BASE + path, params={"appId": 0, "timestamp": now_ms()})


def _expired(res: dict) -> bool:
    code = str(res.get("code"))
    msg = str(res.get("msg") or "")
    return code == "401" or "未登陆" in msg or "未登录" in msg


def _public(payload: dict) -> dict:
    """去掉 _key 这类只在内存里用的字段，避免把打卡 key 打进日志/结果。"""
    return {k: v for k, v in payload.items() if not str(k).startswith("_")}


def query_status(account, *, har: dict | None = None, cli_token: str = "",
                 bearer: str = "") -> dict:
    """只读：checkOpen + getActivityStatus。不改任何活动状态。"""
    cfg = _cfg(account)
    token = bearer or bearer_of(cfg, har, cli_token)
    if not token:
        return {"plat": "fjclock", "token": "missing", "ok": False,
                "skipped": True, "reason": "缺少 Bearer token"}
    s = make_clock_session(token, str(cfg.get("fj_clock_referer") or DEFAULT_REFERER))
    res = _post(s, "/openRecord/checkOpen")
    if _expired(res):
        raise CredentialExpired("Bearer token 失效（401 未登陆），请重新抓包更新")
    if not res.get("ok"):
        return {"plat": "fjclock", "token": "ok", "ok": False,
                "code": res.get("code"), "msg": res.get("msg")}
    d = res.get("data") or {}
    act = _get(s, "/common/getActivityStatus")
    act_data = act.get("data") if act.get("ok") else None
    out = {
        "plat": "fjclock", "token": "ok", "ok": True, "code": res.get("code"),
        "activated": bool(d.get("activated")),
        "status": d.get("dailyCheckInStatus"),
        "clocked_days": d.get("clockedDays"),
        "total_days": d.get("totalDays"),
        "remaining_days": d.get("remainingDays"),
        "end_date": d.get("endDate"),
        "prize": d.get("prizeTypeName"),
        "activity_status": act_data,
        "phone_tail": str(cfg.get("phone") or "")[-4:],
        "_key": str(d.get("key") or ""),
    }
    log.info("%s  天天打卡 status=%s 已打 %s/%s 天 活动状态=%s",
             mask_phone(out["phone_tail"]) or "(未提供号码)", out["status"],
             out["clocked_days"], out["total_days"], act_data)
    return out


def _clock_once(s, st: dict, reload, lines: list[str],
                dry_run: bool) -> dict | None:
    """status=1 时上报打卡一次，成功后回读并返回新状态；没写就返回 None。"""
    key = str(st.get("_key") or "")
    if not key:
        lines.append("[打卡] 可打卡但 checkOpen 没返回 key，跳过（不重试）")
        return None
    if dry_run:
        lines.append("[打卡] [dry-run] 未上报打卡")
        return None
    res = _post(s, "/record/doClockIn", {"key": key})
    if _expired(res):
        raise CredentialExpired("Bearer token 失效（401 未登陆）")
    if not res.get("ok"):
        lines.append(f"[打卡] 上报失败：{res.get('code')} {res.get('msg') or ''}".strip())
        return None
    nd = res.get("data") or {}
    lines.append(f"[打卡] 上报成功（status={nd.get('dailyCheckInStatus')}）")
    return reload()


def _claim_once(s, st: dict, reload, lines: list[str],
                dry_run: bool) -> dict | None:
    """status=5 时领一次未领取的卡券，成功后回读。"""
    if dry_run:
        lines.append("[领奖] [dry-run] 未领取")
        return None
    res = _post(s, "/card/receiveUnclaimed")
    if _expired(res):
        raise CredentialExpired("Bearer token 失效（401 未登陆）")
    if not res.get("ok"):
        lines.append(f"[领奖] 领取失败：{res.get('code')} {res.get('msg') or ''}".strip())
        return None
    lines.append("[领奖] 已领取未领取的卡券")
    return reload()


def _next_round(s, st: dict, reload, lines: list[str],
                dry_run: bool) -> dict | None:
    """status=4 且显式开启时开下一轮；canOpenNextRound!=1 就不动。"""
    if dry_run:
        lines.append("[轮次] [dry-run] 未开启下一轮")
        return None
    res = _post(s, "/openRecord/checkNextRound")
    if _expired(res):
        raise CredentialExpired("Bearer token 失效（401 未登陆）")
    if not res.get("ok"):
        lines.append(f"[轮次] 开启失败：{res.get('code')} {res.get('msg') or ''}".strip())
        return None
    d = res.get("data") or {}
    if str(d.get("canOpenNextRound")) not in ("1", "True", "true"):
        lines.append(f"[轮次] 服务端未允许开启下一轮（{res.get('msg') or '无提示'}）")
        return None
    lines.append("[轮次] 已开启下一轮")
    return reload()


def run(account, *, har: dict | None = None, cli_token: str = "",
        dry_run: bool = False, next_round: bool = False) -> tuple[list[str], dict]:
    """查状态 → 未完成才执行一次 → 回读确认。返回 (日志行, 结果 dict)。"""
    cfg = _cfg(account)
    st = query_status(account, har=har, cli_token=cli_token)
    if not st.get("ok"):
        return [str(st.get("reason") or st.get("msg") or "查询失败")], _public(st)
    who = mask_phone(st.get("phone_tail")) or "(未提供号码)"
    if not st.get("activated"):
        lines = [f"{who} 天天打卡：活动未开通（activated=false），跳过"]
        return lines, {**_public(st), "skipped": True, "reason": "活动未开通"}

    lines = [f"{who} 天天打卡：已打卡 {st.get('clocked_days')}/{st.get('total_days')} 天"
             f"（剩余 {st.get('remaining_days')} 天，status={st.get('status')}）"]

    token = bearer_of(cfg, har, cli_token)
    s = make_clock_session(token, str(cfg.get("fj_clock_referer") or DEFAULT_REFERER))

    def reload() -> dict:
        return query_status(account, har=har, cli_token=cli_token)

    if st.get("status") == ST_CAN_CLOCK:
        new = _clock_once(s, st, reload, lines, dry_run)
        if new:
            st = new
            lines.append(f"[打卡] 回读：status={st.get('status')}")
    if st.get("ok") and st.get("status") == ST_UNCLAIMED:
        st = _claim_once(s, st, reload, lines, dry_run) or st
    if st.get("ok") and st.get("status") == ST_NEXT_ROUND and next_round:
        new = _next_round(s, st, reload, lines, dry_run)
        if new:
            st = new

    payload = _public(st)
    return lines, payload


def main() -> int:
    from features import blocked
    if blocked("fjclock"):
        return 0
    ap = argparse.ArgumentParser(description="福建移动「天天打卡」（wap.fj.10086.cn）")
    ap.add_argument("--config", default="config.json", help="账号配置文件")
    ap.add_argument("--bearer", default="", help="Bearer token（也可放配置/环境变量）")
    ap.add_argument("--har", default="", help="从 HAR 只读提取 Bearer")
    ap.add_argument("--dry-run", action="store_true", help="只查状态，不打卡/不领奖")
    ap.add_argument("--next-round", action="store_true", help="本轮结束且允许时开启下一轮")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")
    har = har_credentials(args.har) if args.har else {}
    try:
        lines, payload = run(args.config, har=har, cli_token=args.bearer,
                             dry_run=args.dry_run, next_round=args.next_round)
    except CredentialExpired as e:
        log.error("%s", e)
        emit_result({"plat": "fjclock", "token": "expired", "error": str(e)[:200]})
        return 1
    except Exception as e:
        if args.debug:
            log.exception("执行失败")
        else:
            log.error("执行失败：%s", e)
        emit_result({"plat": "fjclock", "token": "error", "error": str(e)[:200]})
        return 1
    for line in lines:
        print(line)
    emit_result(payload)
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
