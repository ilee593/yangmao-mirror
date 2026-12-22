#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2026年度通信人设 · 多号互填暗号（hlwyxhdhub bill26）

暗号就是年度报告的 reportId（8 位字母数字，prepare 响应 data.report.reportId）。
接口：
  POST /hlwyxhdhub/api/bill26/match    {"reportId": "<对方暗号>"}
       → data.result = "MATCHED"（双方已完成互填）或其它（已提交，待对方填）
       → 返回 eventId 时补 POST /hlwyxhdhub/api/bill26/ackEvent {"eventId": ...}
  POST /hlwyxhdhub/api/bill26/matchList
       → quota.matchedToday / inputUsed / inputLimit，pendItems / successItems

规则：双方各填一次对方暗号才匹配成功，成功后双方各得 1 张抽奖券；
每人每天最多成功匹配 1 次（输入上限 10 次）。账号少于 2 个直接跳过。
"""
from __future__ import annotations

import argparse
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import cmcc_bill26
from cmcc_bill26 import BILL26_URL
from cmcc_extra import ActConfig
from cmcc_sign import Config
from common import account_configs, app_base, known_dead, mask_phone, setup_utf8

log = logging.getLogger("cmcc_bill26_match")

P_MATCH = "/match"
P_MATCH_LIST = "/matchList"
P_ACK = "/ackEvent"


def _int_or(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _probe(conf: Path) -> dict:
    """读一个账号的暗号与匹配配额；失败写进 info['error']，不抛异常。"""
    info = {"conf": conf, "key": conf.stem, "phone": "", "ok": False, "error": "",
            "reportId": "", "identityTag": "", "myTag": "", "seekingTag": "",
            "seekingTagName": "", "tickets": 0, "matchedToday": False,
            "inputUsed": 0, "inputLimit": 10, "pending": [], "success": [],
            "s": None, "referer": ""}
    try:
        cfg = Config(str(conf))
        info["phone"] = str(getattr(cfg, "phone", "") or "")
        if not info["phone"] or not getattr(cfg, "app_token", ""):
            info["error"] = "缺少手机号或 app_token"
            return info
        if known_dead(conf):
            info["error"] = "凭证今天已过期，跳过"
            return info
        s, referer = cmcc_bill26.exchange_session(ActConfig(cfg, BILL26_URL))
        prep = cmcc_bill26._post(s, referer, cmcc_bill26.P_PREPARE, {"agree": 1})
        if not cmcc_bill26._ok(prep):
            info["error"] = f"prepare 失败：{prep.get('code')} {prep.get('msg') or ''}".strip()
            return info
        data = prep.get("data") if isinstance(prep.get("data"), dict) else {}
        rep = data.get("report") if isinstance(data.get("report"), dict) else {}
        info["reportId"] = str(rep.get("reportId") or "")
        info["identityTag"] = str(rep.get("identityTag") or "")
        if data.get("ticketCount") is not None:
            info["tickets"] = int(data.get("ticketCount") or 0)
        ml = cmcc_bill26._post(s, referer, P_MATCH_LIST)
        if cmcc_bill26._ok(ml):
            d = ml.get("data") if isinstance(ml.get("data"), dict) else {}
            quota = d.get("quota") if isinstance(d.get("quota"), dict) else {}
            me = d.get("me") if isinstance(d.get("me"), dict) else {}
            rnd = d.get("round") if isinstance(d.get("round"), dict) else {}
            if not info["reportId"]:
                info["reportId"] = str(me.get("reportId") or "")
            info["myTag"] = str(rnd.get("myTag") or "")
            info["seekingTag"] = str(rnd.get("seekingTag") or "")
            info["seekingTagName"] = str(rnd.get("seekingTagName") or "")
            info["matchedToday"] = bool(quota.get("matchedToday"))
            info["inputUsed"] = _int_or(quota.get("inputUsed"), 0)
            info["inputLimit"] = _int_or(quota.get("inputLimit"), 10)
            info["pending"] = [str(x.get("reportId") or "")
                               for x in (d.get("pendItems") or [])
                               if isinstance(x, dict)]
            info["success"] = [str(x.get("reportId") or "")
                               for x in (d.get("successItems") or [])
                               if isinstance(x, dict)]
            if d.get("ticketCount") is not None:
                info["tickets"] = int(d.get("ticketCount") or 0)
        info["s"], info["referer"] = s, referer
        if not info["reportId"]:
            info["error"] = "报告里没有暗号（reportId）"
            return info
        info["ok"] = True
    except Exception as e:  # noqa: BLE001
        info["error"] = f"{type(e).__name__}: {str(e)[:120]}"
    return info


def _refresh_match(info: dict) -> bool:
    """刷新 matchList 状态到 info；失败返回 False。"""
    resp = cmcc_bill26._post(info["s"], info["referer"], P_MATCH_LIST)
    if not cmcc_bill26._ok(resp):
        return False
    d = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    quota = d.get("quota") if isinstance(d.get("quota"), dict) else {}
    info["matchedToday"] = bool(quota.get("matchedToday"))
    info["inputUsed"] = _int_or(quota.get("inputUsed"), _int_or(info.get("inputUsed"), 0))
    if d.get("ticketCount") is not None:
        info["tickets"] = int(d.get("ticketCount") or 0)
    info["pending"] = [str(x.get("reportId") or "")
                       for x in (d.get("pendItems") or []) if isinstance(x, dict)]
    info["success"] = [str(x.get("reportId") or "")
                       for x in (d.get("successItems") or []) if isinstance(x, dict)]
    return True


def _submit_match(info: dict, target: str) -> tuple[bool, bool, str]:
    """把 target 的暗号提交给 info 对应账号。返回 (是否匹配成功, 请求是否成功, 说明)。"""
    resp = cmcc_bill26._post(info["s"], info["referer"], P_MATCH, {"reportId": target})
    if not cmcc_bill26._ok(resp):
        return False, False, f"{resp.get('code')} {resp.get('msg') or ''}".strip()
    d = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    matched = str(d.get("result") or "").upper() == "MATCHED"
    if matched and d.get("eventId"):
        cmcc_bill26._post(info["s"], info["referer"], P_ACK, {"eventId": d["eventId"]})
    return matched, True, ("匹配成功" if matched else "已提交，待对方互填")


def _pair_names(a: dict, b: dict) -> str:
    return f"{mask_phone(a.get('phone', '')) or a.get('key')} ↔ " \
           f"{mask_phone(b.get('phone', '')) or b.get('key')}"


def _compatible(a: dict, b: dict) -> bool:
    """本轮匹配要求双方人设互补：A 的目标是 B 的人设，B 的目标是 A 的人设。"""
    if a.get("myTag") and b.get("seekingTag") and a["myTag"] != b["seekingTag"]:
        return False
    if b.get("myTag") and a.get("seekingTag") and b["myTag"] != a["seekingTag"]:
        return False
    return True


def _pair_one(a: dict, b: dict, dry_run: bool) -> list[str]:
    """两个账号互填暗号。返回结果行。"""
    names = _pair_names(a, b)
    if dry_run:
        return [f"可互填：{names}（暗号 {a['reportId']} / {b['reportId']}）"]
    lines = []
    a_pending = b["reportId"] in (a.get("pending") or [])
    b_pending = a["reportId"] in (b.get("pending") or [])
    any_matched = False
    if not a_pending:
        m, ok, msg = _submit_match(a, b["reportId"])
        lines.append(f"  {mask_phone(a.get('phone', '')) or a['key']} 填 "
                     f"{mask_phone(b.get('phone', '')) or b['key']} 的暗号：{msg}")
        any_matched = any_matched or m
        if not ok:
            lines.append(f"  ↑ 提交失败：{msg}")
    if not b_pending:
        m, ok, msg = _submit_match(b, a["reportId"])
        lines.append(f"  {mask_phone(b.get('phone', '')) or b['key']} 填 "
                     f"{mask_phone(a.get('phone', '')) or a['key']} 的暗号：{msg}")
        any_matched = any_matched or m
        if not ok:
            lines.append(f"  ↑ 提交失败：{msg}")
    _refresh_match(a)
    _refresh_match(b)
    confirmed = (any_matched or a.get("matchedToday") or b.get("matchedToday")
                 or b["reportId"] in (a.get("success") or [])
                 or a["reportId"] in (b.get("success") or []))
    if confirmed:
        lines.append(f"✓ 互填成功：{names}（今日已匹配，各得 1 张抽奖券；"
                     f"券数 {a.get('tickets', '?')}/{b.get('tickets', '?')}）")
    else:
        lines.append(f"✗ 互填未确认：{names}（可稍后再跑一次补填）")
    return lines


def run(dry_run: bool = False, confs=None) -> list[str]:
    """扫描 configs/ 下全部账号并两两互填；返回日志行。"""
    lines: list[str] = []
    if confs is None:
        confs = account_configs(app_base() / "configs")
    confs = list(confs)
    if len(confs) < 2:
        return ["账号少于 2 个，跳过年度人设互填"]
    infos: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(4, len(confs))) as ex:
        futs = [ex.submit(_probe, c) for c in confs]
        for fut in as_completed(futs):
            infos.append(fut.result())
    infos.sort(key=lambda x: str(x.get("conf")))
    for info in infos:
        who = mask_phone(info.get("phone", "")) or info.get("key")
        if not info.get("ok"):
            lines.append(f"{who}：跳过（{info.get('error') or '未知错误'}）")
            continue
        if info.get("matchedToday"):
            state = "今日已匹配"
        else:
            state = (f"可互填（已输入 {info.get('inputUsed', 0)}/"
                     f"{info.get('inputLimit', 10)}，券 {info.get('tickets', 0)} 张）")
        lines.append(f"{who}：暗号 {info['reportId']}（{info.get('identityTag') or '?'}）"
                     f"，{state}")
    eligible = [i for i in infos if i.get("ok") and i.get("reportId")
                and not i.get("matchedToday")
                and int(i.get("inputUsed") or 0) < int(i.get("inputLimit") or 10)]
    if len(eligible) < 2:
        lines.append("没有可互填的账号对（需至少 2 个未匹配账号）")
        return lines
    # 优先完成已有 pending 的配对（对方已填过我 -> 我填对方即可）
    by_rid = {i["reportId"]: i for i in eligible}
    used: set[int] = set()
    pairs: list[tuple[dict, dict]] = []
    for i in eligible:
        for target in (i.get("pending") or []):
            j = by_rid.get(target)
            if j is not None and j is not i and id(i) not in used and id(j) not in used:
                pairs.append((i, j))
                used.add(id(i))
                used.add(id(j))
                break
    rest = [i for i in eligible if id(i) not in used]
    for k in range(0, len(rest) - 1, 2):
        a, b = rest[k], rest[k + 1]
        if _compatible(a, b):
            pairs.append((a, b))
            used.add(id(a))
            used.add(id(b))
    if not pairs:
        # 剩下的人设不互补（比如全部是同一个 identityTag）：不盲提交，避免 41102
        tags = ", ".join(f"{i.get('key')}:{i.get('identityTag') or i.get('myTag') or '?'}"
                         f"→{i.get('seekingTagName') or i.get('seekingTag') or '?'}"
                         for i in rest)
        lines.append(f"没有符合本轮匹配条件的人设互补账号对（{tags}）")
        return lines
    for a, b in pairs:
        lines.extend(_pair_one(a, b, dry_run))
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="2026年度通信人设：多号互填暗号")
    ap.add_argument("--dry-run", action="store_true", help="只查各账号暗号与匹配状态，不提交")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)

    setup_utf8()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")
    try:
        lines = run(args.dry_run)
    except Exception as e:  # noqa: BLE001
        if args.debug:
            log.exception("年度人设互填失败")
        else:
            log.error("年度人设互填失败：%s", e)
        return 1
    for line in lines:
        print(line)
    failed = any(line.startswith("✗") for line in lines)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
