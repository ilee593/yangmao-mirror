#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中国移动「组团共签」：用同一账号体系下的多个号互组队，累签满次数领 5 元话费。

链路（wx.10086.cn/qwhdhub，全部来自 2026-11-29 抓包与页面 JS）：
  1. POST /qwhdhub/api/mark/groupmark/status   取 groupMarkCode（建团方）
  2. POST /qwhdhub/api/mark/groupmark/joingroup  {"token": groupMarkCode}（加入方）
  3. 各号每日正常签到，累计满 baseConfig.totalMarkTimes 次
  4. POST /qwhdhub/api/mark/groupmark/award     领奖

规则（页面 JS 实测）：2~5 人成团；每人每月只能入一个团；不能加入自己的团。
**规则原文禁止「恶意刷签、代签」，违规取消全团当月资格与奖励。**

用法：
  python cmcc_groupmark.py --config configs/4167.json --status     # 查状态
  python cmcc_groupmark.py --config configs/4167.json --create     # 建团并记录 code
  python cmcc_groupmark.py --config configs/9243.json --join       # 用记录的 code 入团
  python cmcc_groupmark.py --config configs/4167.json --claim      # 领奖
  python cmcc_groupmark.py --all --create                          # 首个号建团，其余入团
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from urllib.parse import parse_qs, unquote, urlsplit

import requests

from cmcc_extra import api_call
from cmcc_sign import Config, exchange_session, notify
from common import account_configs, app_base, load_json, update_json

log = logging.getLogger("cmcc_groupmark")

GROUP_STATUS = "/qwhdhub/api/mark/groupmark/status"
GROUP_JOIN = "/qwhdhub/api/mark/groupmark/joingroup"
GROUP_AWARD = "/qwhdhub/api/mark/groupmark/award"

STATE_FILE = app_base() / "gui_data" / "groupmark_state.json"

JOIN_STATUS = {
    "HAVE_GROUP": "已加入过团队，本月不可重复入团",
    "YOURSELF_GROUP": "不能加入自己的团队",
    "FULL_GROUP": "好友的团队已满员",
    "FINISH_GROUP": "好友的团队已完成本月签到目标",
    "TOKEN_ERROR": "邀请码无效",
    "NET_ERROR": "网络异常",
    "SERVICE_BUSI": "业务失败",
}


# ---------------------------------------------------------------- 状态文件

def _this_month() -> str:
    return datetime.now().strftime("%Y%m")


def load_state() -> dict:
    state = load_json(STATE_FILE, {})
    return state if state.get("month") == _this_month() else {}


def save_code(code: str, owner: str) -> None:
    """建团方把邀请码写到共享状态，供本月其它号入团。"""
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    update_json(STATE_FILE, lambda s: s.update({
        "month": _this_month(), "code": code, "owner": owner,
        "members": {owner: True},
    }), indent=2)


def mark_joined(owner: str) -> None:
    update_json(STATE_FILE,
                lambda s: s.setdefault("members", {}).__setitem__(owner, True), indent=2)


# ---------------------------------------------------------------- 接口

def extract_code(status_result: dict) -> str:
    """从 status 的 shareUrl 里取出 groupMarkCode（已 URL 解码）。"""
    data = status_result.get("data") or {}
    share_url = data.get("shareUrl") or ""
    if not share_url:
        return ""
    target = parse_qs(urlsplit(share_url).query).get("targetUrl", [""])[0]
    if not target:
        return share_url and parse_qs(urlsplit(share_url).query).get("groupMarkCode", [""])[0]
    codes = parse_qs(urlsplit(target).query).get("groupMarkCode", [])
    return unquote(codes[0]) if codes else ""


def group_status(s: requests.Session, referer: str) -> dict:
    return api_call(s, referer, "POST", GROUP_STATUS)


def join_group(s: requests.Session, referer: str, code: str) -> dict:
    if not code:
        raise ValueError("没有可用的 groupMarkCode，请先用 --create 建团")
    return api_call(s, referer, "POST", GROUP_JOIN, {"token": code})


def claim_award(s: requests.Session, referer: str) -> dict:
    return api_call(s, referer, "POST", GROUP_AWARD)


def _session(cfg: Config) -> tuple[requests.Session, str]:
    s, referer = exchange_session(cfg)
    return s, referer


# ---------------------------------------------------------------- 流程

def status_line(result: dict) -> list[str]:
    if str(result.get("code")) != "SUCCESS":
        return [f"  查询失败：{result.get('code')} {result.get('msg') or ''}"]
    data = result.get("data") or {}
    cfg = data.get("baseConfig") or {}
    lines = [
        f"  团状态：{data.get('status')} · 目标 {cfg.get('totalMarkTimes', '?')} 次 · "
        f"{cfg.get('minMemberNum', '?')}~{cfg.get('maxMemberNum', '?')} 人 · "
        f"奖品 {cfg.get('expectPrizeName') or '?'}"
    ]
    members = data.get("memberInfo") or data.get("groupMemberInfo") or []
    if members:
        lines.append("  成员：" + "、".join(
            f"{m.get('num', '?')}({m.get('markTimes', 0)})" for m in members))
    if extract_code(result):
        lines.append("  有 groupMarkCode（可建团/入团）")
    return lines


def run_one(cfg: Config, action: str, dry: bool) -> list[str]:
    if not cfg.phone:
        raise ValueError("配置缺少手机号")
    s, referer = _session(cfg)
    tail = cfg.phone[-4:]
    result = group_status(s, referer)
    if action == "status":
        return status_line(result)

    lines = [f"账号 {tail}:"]
    if action == "create":
        code = extract_code(result)
        if not code:
            lines.append("  未能取得 groupMarkCode（可能已入团或活动未开放）")
            return lines
        lines.append(f"  邀请码：{code[:16]}...（共 {len(code)} 位）")
        if dry:
            lines.append("  [dry-run] 未写入状态文件")
        else:
            save_code(code, tail)
            lines.append("  已写入状态文件，其它号可用 --join 加入")
        return lines

    if action == "join":
        code = (load_state().get("code") or "").strip()
        if not code:
            raise ValueError("状态文件里没有本月邀请码，请先用 --create 建团")
        if dry:
            lines.append("  [dry-run] 未实际入团")
            return lines
        joined = join_group(s, referer, code)
        code_str = str(joined.get("code") or "")
        status = str(joined.get("status") or "")
        if code_str == "SUCCESS":
            lines.append("  入团成功")
            mark_joined(tail)
        else:
            lines.append(f"  入团失败：{JOIN_STATUS.get(status, status or code_str)}")
        return lines

    if action == "claim":
        if dry:
            lines.append("  [dry-run] 未实际领奖")
            return lines
        result = claim_award(s, referer)
        if str(result.get("code")) == "SUCCESS":
            prize = (result.get("data") or {}).get("myPrize") or {}
            lines.append(f"  领奖成功：{prize.get('name') or '奖品'}")
        else:
            lines.append(f"  领奖失败：{result.get('code')} {result.get('status') or ''}")
        return lines

    raise ValueError(f"未知操作：{action}")


def run_all(action: str, dry: bool) -> list[str]:
    configs = account_configs(app_base() / "configs")
    if not configs:
        raise ValueError("configs 下没有配置")
    lines = [f"组团共签 · {len(configs)} 个账号（{action}）"]
    created = False
    for path in configs:
        cfg = Config(str(path))
        if err := cfg.validate():
            lines.append(f"  {path.stem}: {err}")
            continue
        # --all --create：第一个号建团写码，其余号直接用这个码入团，
        # 不能每个号都 create，否则状态文件会被最后一个号覆盖。
        this_action = action
        if action == "create":
            # 第一个号建团，其余号入团；dry-run 下不写码，只能报告会做什么
            this_action = "create" if not created else ("join" if not dry else "status")
            created = True
        try:
            lines.extend(run_one(cfg, this_action, dry))
        except Exception as exc:
            lines.append(f"  {path.stem}: {type(exc).__name__} {exc}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description="中国移动组团共签（多号互组）")
    parser.add_argument("--config", default="", help="单账号配置；与 --all 互斥")
    parser.add_argument("--all", action="store_true", help="处理 configs 下全部账号")
    parser.add_argument("--status", action="store_true", help="查团状态（默认）")
    parser.add_argument("--create", action="store_true", help="建团并记录邀请码")
    parser.add_argument("--join", action="store_true", help="用记录的邀请码入团")
    parser.add_argument("--claim", action="store_true", help="领取团队奖励")
    parser.add_argument("--dry-run", action="store_true", help="只查询，不写入/不入团/不领奖")
    parser.add_argument("--no-notify", action="store_true")
    args = parser.parse_args()

    action = ("claim" if args.claim else "join" if args.join else
              "create" if args.create else "status")
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    try:
        if args.all:
            lines = run_all(action, args.dry_run)
        elif args.config:
            cfg = Config(args.config)
            if err := cfg.validate():
                raise ValueError(err)
            lines = run_one(cfg, action, args.dry_run)
        else:
            parser.error("请指定 --config 或 --all")
        for line in lines:
            print(line)
        return 0
    except Exception as exc:
        message = str(exc)
        log.error("组团共签失败: %s", message)
        if not args.no_notify:
            cfg = Config(args.config) if args.config else None
            if cfg:
                notify(cfg, "组团共签失败", message)
        return 1


if __name__ == "__main__":
    sys.exit(main())
