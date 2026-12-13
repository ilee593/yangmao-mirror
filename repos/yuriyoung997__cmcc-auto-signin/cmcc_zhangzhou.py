#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""漳州专属活动「山海漳州，感恩四季」——qwhdhub 翻卡抽奖。

来自 2026-11-29 与 2026-12-03 两次抓包，activityId=1026091528，到 2026-12-31 结束，
活动规则明确写「活动对象：漳州移动客户」。它和全国满意度2026
（cmcc_satisfaction.py，ch=jituan_*）是两套活动，不要混。
原先另有一份 cmcc_flipcard.py 做同一个活动，已合并到这里。

自动运行：run_all 的 all 平台里带上它（平台名 zhangzhou），只挑已识别为漳州（0596）
的号；地区按 region.ACTIVITIES 登记表匹配，过了结束日期整个平台自动不跑。

接口（wx.10086.cn，靠 QWHD_SESSION_TOKEN 会话 Cookie，不是 Bearer）：
  GET /qwhdhub/redeem/getUserChance     CAN_PLAY / CAN_DO_TASK / CANNOT_PLAY
  GET /qwhdhub/lottery/lotterySafely    抽奖：SUCCESS(带奖品) / NOT_WON；
                                        11-29 的包里结果放在 status：WON / GET_PRIZE / OPPORTUNITY
  GET /qwhdhub/activity/info            活动名、规则、奖品列表
  GET /qwhdhub/activity/components      页面组件
  GET /qwhdhub/agreement/haveAgreed     是否已同意协议

会话由 cmcc_sign.exchange_session 用 app_token / 缓存 jwt 换取，
与周三充值日同一套；活动入口不同，需要单独换票。

流程：查机会 → CAN_PLAY 就抽 → 中奖入账 → 回查机会，直到没机会或
到 --max-draws 上限。未中奖不记账。

用法：
  python cmcc_zhangzhou.py --config configs/6415.json --dry-run
  python cmcc_zhangzhou.py --config configs/6415.json
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from urllib.parse import urlsplit

import requests

import region
import strategy
from cmcc_extra import ActConfig
from cmcc_sign import Config, api_headers, exchange_session
from common import emit_result, record_award, setup_utf8

setup_utf8()

log = logging.getLogger("zhangzhou")

FLIPCARD_URL = (
    "https://wx.10086.cn/qwhdhub/flipcard/1026091528"
    "?A_C_CODE=SJU8qQs1Lm&channelId=P00000132584&yx=1611490001"
)
API = "https://wx.10086.cn/qwhdhub"
P_CHANCE = "/redeem/getUserChance"
P_DRAW = "/lottery/lotterySafely"
P_INFO = "/activity/info"
P_COMPONENTS = "/activity/components"
P_AGREED = "/agreement/haveAgreed"

AWARD_SOURCE = "漳州专属·山海漳州抽奖"


def flipcard_url() -> str:
    """活动页地址：默认是上面这期，换期时发策略包改（strategy.PARAMS 限定只能是
    wx.10086.cn/qwhdhub/flipcard/ 下的地址），不用重新发 exe。"""
    return strategy.param("zhangzhou", "url", FLIPCARD_URL)


def activity_id() -> str:
    """从活动页地址里取 activityId（路径最后一段）。"""
    return urlsplit(flipcard_url()).path.rstrip("/").rsplit("/", 1)[-1]


class SessionExpired(RuntimeError):
    """会话失效，需要重新用 app_token 换票。"""


def api(s: requests.Session, referer: str, path: str) -> dict:
    """调一个 qwhdhub GET 接口，返回整个 JSON（成功码不统一，交给调用方判）。"""
    try:
        r = s.get(API + path, headers=api_headers(referer), timeout=30)
        r.raise_for_status()
        j = r.json()
    except Exception as e:
        raise RuntimeError(f"{path} 请求失败：{e}") from None
    if not isinstance(j, dict):
        raise RuntimeError(f"{path} 响应不是对象")
    if any(k in str(j.get("msg") or "") for k in ("登录", "过期", "失效")):
        raise SessionExpired(f"{path} 会话失效：{j.get('msg')}")
    return j


def get_chance(s: requests.Session, referer: str) -> dict:
    return api(s, referer, P_CHANCE)


def draw(s: requests.Session, referer: str) -> dict:
    return api(s, referer, P_DRAW)


def activity_info(s: requests.Session, referer: str) -> dict:
    return api(s, referer, P_INFO)


def have_agreed(s: requests.Session, referer: str) -> dict:
    return api(s, referer, P_AGREED)


def can_play(resp: dict) -> bool:
    return str(resp.get("code") or resp.get("status") or "") == "CAN_PLAY"


def _prize_name(resp: dict) -> str:
    data = resp.get("data")
    if not isinstance(data, dict):
        return ""
    # 中奖记录：prizeName；活动信息里的奖品列表走的另一套结构，这里只认抽奖结果
    return str(data.get("prizeName") or "").strip()


WIN_STATUSES = ("WON", "GET_PRIZE")


def _is_win(resp: dict) -> bool:
    return (str(resp.get("code") or "") == "SUCCESS"
            or str(resp.get("status") or "") in WIN_STATUSES)


def _outcome(resp: dict) -> str:
    """把抽奖响应归成 win / again / lose / error（两次抓包的两种写法都认）。"""
    if _is_win(resp):
        return "win"
    tag = {str(resp.get("code") or ""), str(resp.get("status") or "")}
    if "OPPORTUNITY" in tag:
        return "again"          # 抽中一次「再抽一次」的机会
    if "NOT_WON" in tag:
        return "lose"
    return "error"


def _record_prize(account: str, resp: dict) -> str:
    name = _prize_name(resp)
    if not name or not _is_win(resp):
        return ""
    record_award(account, AWARD_SOURCE, name, allow_dup=True)
    return name


def open_session(cfg: Config) -> tuple:
    """用账号凭证换 qwhdhub 会话（与周三充值日同一套）。"""
    return exchange_session(ActConfig(cfg, flipcard_url()))


def run(cfg: Config, *, dry_run: bool = False, max_draws: int = 5) -> dict:
    # 活动限漳州移动：已识别为别的地市就不换票了，没识别交给服务端判
    ok, why = region.gate("zhangzhou", cfg)
    if not ok:
        log.info("%s", why)
        return {"plat": "zhangzhou_flipcard", "token": "skip", "activity_id": activity_id(),
                "dry_run": bool(dry_run), "can_play": False, "draws": 0, "prizes": [],
                "skipped": why}
    if "未识别" in why:
        log.warning("%s", why)
    s, referer = open_session(cfg)
    first = get_chance(s, referer)
    out = {
        "plat": "zhangzhou_flipcard", "token": "ok",
        "activity_id": activity_id(), "dry_run": bool(dry_run),
        "can_play": can_play(first), "draws": 0, "prizes": [],
    }
    log.info("机会状态：%s %s", first.get("code"), first.get("msg") or "")
    if str(first.get("code") or first.get("status") or "") == "CAN_DO_TASK":
        # 任务栏抓包里是空的，做任务要真人操作，脚本不代办
        log.info("要先做任务才有机会，脚本不代为操作")
    if dry_run or not out["can_play"]:
        return out

    account = str(getattr(cfg, "phone", "") or "")
    for _ in range(max(0, max_draws)):
        got = draw(s, referer)
        out["draws"] += 1
        kind = _outcome(got)
        if kind == "win":
            prize = _record_prize(account, got)
            if prize:
                out["prizes"].append(prize)
                log.info("中奖：%s", prize)
            else:
                log.info("抽中但没解析到奖品名")
        elif kind == "again":
            log.info("抽中一次参与机会，继续")
        elif kind == "lose":
            log.info("未中奖")
        else:
            log.warning("抽奖返回异常：%s %s", got.get("code"), got.get("msg") or "")
            break
        time.sleep(0.8)
        nxt = get_chance(s, referer)
        if not can_play(nxt):
            break
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="漳州专属·山海漳州翻卡抽奖")
    ap.add_argument("--config", default="config.json", help="配置文件（需 app_token / 手机号）")
    ap.add_argument("--dry-run", action="store_true", help="只查是否有机会")
    ap.add_argument("--max-draws", type=int, default=5, help="最多抽几次，默认 5")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")
    cfg = Config(args.config)
    if err := cfg.validate():
        log.error("%s", err)
        return 1
    try:
        res = run(cfg, dry_run=args.dry_run, max_draws=max(0, args.max_draws))
    except Exception as e:
        if args.debug:
            log.exception("执行失败")
        else:
            log.error("执行失败：%s", e)
        emit_result({"plat": "zhangzhou_flipcard", "token": "error",
                     "error": str(e)[:200]})
        return 1
    emit_result(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
