#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国移动「2026年度通信人设」活动自动抽奖（hlwyxhdhub / bill26）

活动页: https://wx.10086.cn/hlwyxhdhub/act-bill26/1026120226?channelId=P00000050508
凭证：hlwyxhdhub 的 HLWHD_SESSION_TOKEN，由 cmcc_sign.exchange_session() 用
账号的 app_token / 缓存 jwt 换得（与拓展活动同一套，无需额外抓包）。

抓包（2026-12-22）确认的接口，全部 POST JSON，带 login-check: 1：
  /hlwyxhdhub/api/bill26/entry       抽奖券数 ticketCount / canDraw / reportReady / dailyTicket
  /hlwyxhdhub/api/bill26/prepare     {"agree":1} 同意协议并生成年度报告
  /hlwyxhdhub/api/bill26/draw        {} + Idempotency-Key 头 → 消耗 1 张券抽奖
  /hlwyxhdhub/api/bill26/matchList   匹配玩法状态（每日匹配对象另算）
  /hlwyxhdhub/api/bill26/rewardList  中奖动态
  /hlwyxhdhub/api/bill26/userInfo    授权 / 开通状态

拿不到会话、券为 0、接口失败都只记一行，不影响主签到。
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
import uuid

import requests

import region
from cmcc_extra import ActConfig
from cmcc_sign import Config, api_headers, exchange_session
from common import emit_result, record_award, setup_utf8

log = logging.getLogger("cmcc_bill26")

BILL26_URL = ("https://wx.10086.cn/hlwyxhdhub/act-bill26/1026120226"
              "?channelId=P00000050508")
API = "https://wx.10086.cn/hlwyxhdhub/api/bill26"
P_ENTRY = "/entry"
P_PREPARE = "/prepare"
P_DRAW = "/draw"
P_USERINFO = "/userInfo"
P_MATCH_LIST = "/matchList"
AWARD_SOURCE = "2026年度通信人设"


def _ok(resp: dict) -> bool:
    return isinstance(resp, dict) and str(resp.get("code")) in ("0", "0000")


def _post(s: requests.Session, referer: str, path: str, body: dict | None = None,
          *, idem: str = "") -> dict:
    """调一个 bill26 接口，返回整个 JSON（失败也按 dict 返回，不抛业务异常）。"""
    headers = api_headers(referer)
    if idem:
        headers["Idempotency-Key"] = idem
    try:
        r = s.post(API + path, json=body or {}, headers=headers, timeout=30)
        data = r.json()
    except ValueError:
        return {"code": f"HTTP_{getattr(r, 'status_code', 0)}", "msg": "响应非 JSON"}
    except requests.RequestException as e:
        return {"code": "NETWORK_ERROR", "msg": str(e)}
    return data if isinstance(data, dict) else {"code": "BAD_RESPONSE", "msg": "响应不是对象"}


def _prize_of(draw: dict) -> tuple[str, str]:
    """从 draw 响应里取中奖奖品名和跳转地址；没中奖返回空串。"""
    data = draw.get("data") if isinstance(draw.get("data"), dict) else {}
    prize = data.get("prize") if isinstance(data.get("prize"), dict) else {}
    name = str(prize.get("name") or "").strip()
    if not name or "谢谢" in name:
        return "", ""
    if str(data.get("resultStatus") or "").upper() not in ("WIN", "GET_PRIZE", ""):
        return "", ""
    return name, str(prize.get("jumpUrl") or "")


def run(cfg, dry_run: bool = False, max_draws: int = 0) -> list[str]:
    """跑一次年度人设抽奖，返回结果行（不抛业务异常）。"""
    why = region.offline("bill26")
    if why:
        return [f"2026年度通信人设: {why}"]

    s, referer = exchange_session(ActConfig(cfg, BILL26_URL))
    lines: list[str] = []
    entry = _post(s, referer, P_ENTRY)
    if not _ok(entry):
        return [f"拉取活动状态失败：{entry.get('code')} {entry.get('msg') or ''}".strip()]
    info = entry.get("data") if isinstance(entry.get("data"), dict) else {}
    state = str(info.get("activityState") or "NORMAL")
    if state != "NORMAL":
        return [f"活动当前状态 {state}，暂不抽奖"]
    tickets = int(info.get("ticketCount") or 0)
    can_draw = info.get("canDraw")
    can_draw = True if can_draw is None else bool(can_draw)

    prepared = _post(s, referer, P_PREPARE, {"agree": 1})
    report = ""
    if _ok(prepared):
        pdata = prepared.get("data") if isinstance(prepared.get("data"), dict) else {}
        if pdata.get("ticketCount") is not None:
            tickets = int(pdata.get("ticketCount") or 0)
        rep = pdata.get("report") if isinstance(pdata.get("report"), dict) else {}
        report = str(rep.get("identityTag") or "")
        if report:
            lines.append(f"年度人设：{report}")
    else:
        lines.append(f"生成年度报告失败：{prepared.get('code')} {prepared.get('msg') or ''}".strip())

    lines.append(f"抽奖券 {tickets} 张，{'可抽' if (can_draw and tickets > 0) else '暂无可抽'}")
    if dry_run:
        lines.append("[dry-run] 不执行抽奖")
        return lines
    if not can_draw or tickets <= 0:
        return lines

    limit = max_draws if max_draws and max_draws > 0 else min(tickets, 50)
    phone = str(getattr(cfg, "phone", "") or "")
    for i in range(limit):
        if tickets <= 0:
            break
        if i:
            time.sleep(random.uniform(0.8, 1.8))
        drew = _post(s, referer, P_DRAW, {}, idem=uuid.uuid4().hex)
        if not _ok(drew):
            lines.append(f"第 {i + 1} 次抽奖失败：{drew.get('code')} {drew.get('msg') or ''}".strip())
            break
        data = drew.get("data") if isinstance(drew.get("data"), dict) else {}
        if data.get("ticketCount") is not None:
            tickets = int(data.get("ticketCount") or 0)
        else:
            tickets = max(tickets - 1, 0)
        name, url = _prize_of(drew)
        if name:
            record_award(phone, AWARD_SOURCE, name, url=url, allow_dup=True)
            lines.append(f"抽中 {name}（剩余 {tickets} 张券）")
        else:
            lines.append(f"未中奖（剩余 {tickets} 张券）")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="中国移动 2026年度通信人设自动抽奖")
    ap.add_argument("--config", default="config.json", help="账号配置路径（默认 config.json）")
    ap.add_argument("--dry-run", action="store_true", help="只查券数和报告，不抽奖")
    ap.add_argument("--max-draws", type=int, default=0, help="最多抽几次，默认用完所有券")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)

    setup_utf8()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")
    cfg = Config(args.config)
    if err := cfg.validate():
        log.error("%s", err)
        return 1
    try:
        lines = run(cfg, args.dry_run, args.max_draws)
    except Exception as e:  # noqa: BLE001
        if args.debug:
            log.exception("年度人设执行失败")
        else:
            log.error("年度人设执行失败：%s", e)
        return 1
    for line in lines:
        print(line)
    ok = any(("抽中" in line or "dry-run" in line or "未中奖" in line
              or "暂无可抽" in line) for line in lines)
    if not ok:
        emit_result({"plat": "bill26", "token": "ok", "dry_run": bool(args.dry_run),
                     "last_reward": ""})
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
