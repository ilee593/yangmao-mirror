#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国移动「签到有礼」每周秒杀抢券脚本（青龙版）
===============================================
来源：yuriyoung997/cmcc-auto-signin cmcc_seckill.py v1.6.2
相比本地旧版的改进：
  1. [新增] 优先复用 cmcc_sign 保存的活动会话（QWHD_SESSION_TOKEN），
     会话有效期 2 小时，无需 app_token 即可参与秒杀
  2. [新增] acquire_session_with_retry：等待期间每轮重读 config.json，
     中途导入新 HAR 后会话自动生效，无需重启脚本
  3. [新增] 秒杀成功后通过 common.record_award 记录奖品流水
  4. [新增] 推送通道整合进 common.notify（支持 PushPlus）

cron: 50 11 * * *
用法：
  python3 cmcc_seckill.py --dry-run          只查场次/资格，不抢
  python3 cmcc_seckill.py --once             立刻打一次 redeem 看响应
  python3 cmcc_seckill.py                   等下一场自动抢
  python3 cmcc_seckill.py --at 11:59:50     手动指定开抢时刻
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timedelta, timezone

from cmcc_sign import (
    API_MARK,
    Config,
    api_headers,
    do_mark,
    exchange_session,
    load_activity_session,
    notify,
    save_activity_session,
)
from common import record_award

log = logging.getLogger("cmcc_seckill")

TZ_CN = timezone(timedelta(hours=8))

SYSTIME_URL   = f"{API_MARK}/markSeckill/sysTime"
SECCONFIG_URL = f"{API_MARK}/markSeckill/secConfig"
TODAY_MARK_URL = f"{API_MARK}/markSeckill/todayMarkStatus"
REDEEM_URL    = f"{API_MARK}/markSeckill/redeem"

STOP_STATUSES = {
    "PRIZE_NO_STOCK":           "券已抢完",
    "ZONE_TODAY_COMPLETE":      "今日已完成中奖，无需再抢",
    "PRIZE_LIMIT_DAY":          "当日中奖次数已用完",
    "PRIZE_LIMIT_MONTH":        "当月中奖次数已用完",
    "PRIZE_RESTRIC_LIMIT":      "活动期间中奖次数已达上限",
    "WORK_ORDER_RESTRIC_LIMIT": "工单限流（风控）",
    "PARAM_ERROR":              "参数异常",
    "NET_ERROR":                "场次或奖品参数无效",
}

KEEPALIVE_INTERVAL   = 480
SESSION_RETRY_INTERVAL  = 15
SESSION_GRACE_AFTER_FIRE = 60
DEFAULT_SESSION_WAIT     = 300


# ---------------------------------------------------------------- 会话管理

def session_alive(s, referer: str) -> bool:
    """快速探活：发一个轻量请求，看会话是否还有效。"""
    try:
        r = s.post(TODAY_MARK_URL, json={}, headers=api_headers(referer), timeout=10)
        return r.json().get("code") != "GOTO_LOGIN"
    except Exception:
        return False


def obtain_session(cfg: Config):
    """优先复用保存的活动会话，否则用 app_token 重新建立。"""
    cached = load_activity_session(cfg)
    if cached:
        s, referer = cached
        if session_alive(s, referer):
            log.info("复用已保存的活动会话（无需 app_token）")
            return s, referer
        log.info("已保存会话已失效，尝试用 app_token 重新登录")
    s, referer = exchange_session(cfg)
    save_activity_session(s, referer, cfg)
    return s, referer


def reload_config(cfg: Config) -> Config:
    """重读 config.json，等待期间导入的新 HAR 才能被当前进程看到。"""
    path = getattr(cfg, "config_path", "")
    return Config(path) if path else cfg


def acquire_session_with_retry(cfg: Config, deadline: float,
                               retry_interval: float = SESSION_RETRY_INTERVAL):
    """在 deadline 前反复尝试建立会话，每轮重读配置。
    返回 (session, referer, latest_cfg)，超时抛 RuntimeError。
    """
    last_error = "未知错误"
    attempt = 0
    while True:
        attempt += 1
        cfg = reload_config(cfg)
        try:
            s, referer = obtain_session(cfg)
            if attempt > 1:
                log.info("第 %d 次尝试后会话就绪", attempt)
            return s, referer, cfg
        except Exception as e:
            last_error = str(e).split("——")[0].strip()
            remain = deadline - time.time()
            if remain <= 0:
                raise RuntimeError(f"直到开抢仍未取得可用会话；最后错误：{last_error}")
            pause = min(retry_interval, remain)
            log.info("会话未就绪：%s；%.0f 秒后重试（会重读 config.json）",
                     last_error, pause)
            time.sleep(pause)


# ---------------------------------------------------------------- 接口

def api_post(s, referer: str, url: str, payload: dict | None = None) -> dict:
    r = s.post(url, json=payload if payload is not None else {},
               headers=api_headers(referer), timeout=10)
    r.raise_for_status()
    return r.json()


def server_now_ms(s, referer: str) -> int:
    try:
        resp = api_post(s, referer, SYSTIME_URL)
        ms = (resp.get("data") or {}).get("sysTime")
        if isinstance(ms, int):
            return ms
    except Exception as e:
        log.warning("sysTime 请求失败: %s", e)
    from email.utils import parsedate_to_datetime
    try:
        r = s.post(SYSTIME_URL, json={}, headers=api_headers(referer), timeout=10)
        date = r.headers.get("Date")
        if date:
            return int(parsedate_to_datetime(date).timestamp() * 1000)
    except Exception as e:
        log.warning("Date 响应头兜底失败: %s", e)
    raise RuntimeError("无法获取服务器时间")


def sec_config_zones(s, referer: str) -> tuple[list | None, dict]:
    resp = api_post(s, referer, SECCONFIG_URL)
    data = resp.get("data")
    skd = data.get("secKillData") if isinstance(data, dict) else None
    zones = skd.get("secKillZones") if isinstance(skd, dict) else None
    return (zones if isinstance(zones, list) else None), resp


def query_stock(s, referer: str, sec_id: str) -> float | None:
    try:
        zones, _ = sec_config_zones(s, referer)
    except Exception:
        return None
    for z in zones or []:
        if str(z.get("id")) == str(sec_id):
            try:
                return float((z.get("prize") or {}).get("leaveStock"))
            except (TypeError, ValueError):
                return None
    return None


def pick_zone(zones: list, now_ms: int) -> tuple[dict | None, bool]:
    for z in zones:
        if int(z["startTime"]) <= now_ms <= int(z["endTime"]):
            return z, True
    upcoming = sorted((z for z in zones if int(z["startTime"]) > now_ms),
                      key=lambda z: int(z["startTime"]))
    return (upcoming[0] if upcoming else None), False


def ensure_eligible(s, referer: str, cfg: Config) -> bool:
    resp = api_post(s, referer, TODAY_MARK_URL)
    data = resp.get("data")
    if isinstance(data, dict) and data.get("markStatus") == "marked":
        return True
    log.info("今日未签到，补签获取资格...")
    try:
        result = do_mark(s, referer, datetime.now(TZ_CN).strftime("%Y%m%d"))
        log.info("补签: code=%s status=%s msg=%s",
                 result.get("code"), result.get("status"), result.get("msg", ""))
    except Exception as e:
        log.warning("补签失败: %s", e)
    resp = api_post(s, referer, TODAY_MARK_URL)
    data = resp.get("data")
    return isinstance(data, dict) and data.get("markStatus") == "marked"


def wait_until(target: float, s, referer: str):
    while True:
        remain = target - time.time()
        if remain <= 0:
            return
        time.sleep(min(remain, KEEPALIVE_INTERVAL))
        if target - time.time() > 60:
            try:
                api_post(s, referer, TODAY_MARK_URL)
                log.info("会话心跳 ok，距开抢还有 %.1f 分钟", (target - time.time()) / 60)
            except Exception as e:
                log.warning("会话心跳失败: %s", e)


def fire_redeem(s, referer: str, zone: dict, interval: float,
                max_attempts: int, deadline_srv_ms: int,
                offset_ms: float) -> tuple[dict | None, str]:
    payload = {"secId": str(zone["id"]), "prizeId": str(zone["prize"]["id"])}
    log.info("开始抢购: %s (secId=%s prizeId=%s)",
             zone["prize"]["name"], payload["secId"], payload["prizeId"])
    last_stock_check = time.time()
    for attempt in range(1, max_attempts + 1):
        if (time.time() + offset_ms / 1000) * 1000 > deadline_srv_ms:
            return None, "场次窗口已结束"
        try:
            resp = api_post(s, referer, REDEEM_URL, payload)
        except Exception as e:
            log.warning("第%d发请求异常: %s", attempt, e)
            time.sleep(interval)
            continue
        code, status, msg = resp.get("code"), resp.get("status"), resp.get("msg", "")
        log.info("第%d发: code=%s status=%s msg=%s", attempt, code, status, msg)
        if code == "SUCCESS":
            return resp, "SUCCESS"
        if status in STOP_STATUSES:
            return resp, status
        now = time.time()
        if now - last_stock_check >= 2.0:
            last_stock_check = now
            stock = query_stock(s, referer, payload["secId"])
            log.info("库存: %s", "未知" if stock is None else f"剩 {stock:g}")
            if stock == 0:
                return None, "库存已抢完（leaveStock=0）"
        time.sleep(0.05 if status == "NOT_TIME_IN" else interval)
    stock = query_stock(s, referer, payload["secId"])
    if stock == 0:
        return None, "库存已抢完"
    return None, f"连续 {max_attempts} 发未中（剩余库存 {stock:g if stock else '未知'}）"


# ---------------------------------------------------------------- 主流程

def run(cfg: Config, dry_run: bool, once: bool, at: str | None,
        interval: float, lead: float, max_attempts: int) -> int:

    fire_at_ts = None
    if at:
        hh, mm, *ss = at.split(":")
        target = datetime.now(TZ_CN).replace(
            hour=int(hh), minute=int(mm),
            second=int(ss[0]) if ss else 0, microsecond=0)
        fire_at_ts = target.timestamp()

    deadline = (fire_at_ts + SESSION_GRACE_AFTER_FIRE) if fire_at_ts \
        else (time.time() + DEFAULT_SESSION_WAIT)

    s, referer, cfg = acquire_session_with_retry(cfg, deadline)

    srv_ms = server_now_ms(s, referer)
    offset_ms = srv_ms - time.time() * 1000
    log.info("服务器时间 %s，本机偏移 %+.0f ms",
             datetime.fromtimestamp(srv_ms / 1000, TZ_CN).strftime("%m-%d %H:%M:%S.%f")[:-3],
             offset_ms)

    zones, cfg_resp = sec_config_zones(s, referer)
    if not zones:
        raise RuntimeError("secConfig 未返回场次: " +
                           json.dumps(cfg_resp, ensure_ascii=False)[:200])
    log.info("共 %d 个场次:", len(zones))
    for z in zones:
        st = datetime.fromtimestamp(int(z["startTime"]) / 1000, TZ_CN)
        et = datetime.fromtimestamp(int(z["endTime"]) / 1000, TZ_CN)
        prize = z.get("prize") or {}
        stock = prize.get("leaveStock")
        log.info("  场次%s %s~%s  %s 库存:%s",
                 z["id"], st.strftime("%m-%d %H:%M:%S"), et.strftime("%H:%M:%S"),
                 prize.get("name"), "未知" if stock is None else stock)

    zone, active = pick_zone(zones, srv_ms)
    if zone is None:
        raise RuntimeError("没有可参与的场次（全部已结束）")

    start_srv_ms = int(zone["startTime"])
    end_srv_ms   = int(zone["endTime"])
    st = datetime.fromtimestamp(start_srv_ms / 1000, TZ_CN)
    log.info("选定场次%s：%s 开抢（%s）", zone["id"], st.strftime("%m-%d %H:%M:%S"),
             "进行中" if active else f"距开始 {(start_srv_ms - srv_ms)/1000:.0f}s")

    # 本场已中奖
    if str((zone.get("prize") or {}).get("status")) == "1":
        log.info("本场已抢到（prize.status=1），无需再抢")
        notify(cfg, "移动秒杀：今日已抢到",
               f"{zone['prize']['name']}\n手机尾号 {cfg.phone[-4:]}")
        return 0

    # 库存为 0
    if (zone.get("prize") or {}).get("leaveStock") == 0:
        log.warning("选定场次库存为 0，不发起抢购")
        notify(cfg, "移动秒杀未成功",
               f"库存为 0\n场次 {st.strftime('%m-%d %H:%M')} {zone['prize']['name']}\n"
               f"手机尾号 {cfg.phone[-4:]}")
        return 1

    eligible = ensure_eligible(s, referer, cfg)
    log.info("秒杀资格: %s", "已具备" if eligible else "未获取！")

    if dry_run:
        log.info("[dry-run] 不执行抢购")
        return 0 if eligible else 1

    if fire_at_ts:
        start_srv_ms = int(fire_at_ts * 1000)
        active = False
        log.info("开抢时刻被 --at 覆盖为 %s", at)

    if once:
        resp = api_post(s, referer, REDEEM_URL,
                        {"secId": str(zone["id"]), "prizeId": str(zone["prize"]["id"])})
        log.info("单发响应: %s", json.dumps(resp, ensure_ascii=False))
        ok = resp.get("code") == "SUCCESS"
        if ok:
            notify(cfg, "移动秒杀成功 🎉",
                   f"{zone['prize']['name']}\n手机尾号 {cfg.phone[-4:]}")
        return 0 if ok else 1

    if not eligible:
        notify(cfg, "移动秒杀资格缺失",
               f"当日未签到且补签失败\n手机尾号 {cfg.phone[-4:]}")
        return 1

    if not active:
        wait_until(start_srv_ms / 1000 - offset_ms / 1000 - lead, s, referer)

    resp, reason = fire_redeem(s, referer, zone, interval, max_attempts,
                               end_srv_ms, offset_ms)

    if reason == "SUCCESS":
        prize_name = zone["prize"]["name"]
        detail = (f"{prize_name}\n场次 {st.strftime('%m-%d %H:%M')}，"
                  f"请去 App「我的奖品」核销\n手机尾号 {cfg.phone[-4:]}")
        log.info("秒杀成功！%s", prize_name)
        notify(cfg, "移动秒杀成功 🎉", detail)
        record_award(cfg.phone, "每周秒杀", prize_name)
        return 0

    if resp is not None and resp.get("status") == "ZONE_TODAY_COMPLETE":
        log.info("今日已完成中奖")
        notify(cfg, "移动秒杀：今日已抢到",
               f"{zone['prize']['name']}\n手机尾号 {cfg.phone[-4:]}")
        return 0

    detail = (f"{reason}\n场次 {st.strftime('%m-%d %H:%M')} "
              f"{zone['prize']['name']}\n手机尾号 {cfg.phone[-4:]}")
    log.warning("秒杀未成功: %s", reason)
    notify(cfg, "移动秒杀未成功", detail)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="中国移动秒杀抢券（青龙版）")
    parser.add_argument("--config",       default="config.json")
    parser.add_argument("--dry-run",      action="store_true")
    parser.add_argument("--once",         action="store_true")
    parser.add_argument("--at",           metavar="HH:MM[:SS]")
    parser.add_argument("--interval",     type=float, default=0.35)
    parser.add_argument("--lead",         type=float, default=0.4)
    parser.add_argument("--max-attempts", type=int,   default=6)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")

    cfg = Config(args.config)
    if err := cfg.validate():
        log.error("%s", err)
        return 1

    try:
        return run(cfg, dry_run=args.dry_run, once=args.once, at=args.at,
                   interval=args.interval, lead=args.lead,
                   max_attempts=args.max_attempts)
    except KeyboardInterrupt:
        log.info("手动中断")
        return 1
    except Exception as e:
        log.exception("执行失败: %s", e)
        notify(cfg, "移动秒杀异常",
               f"{e}\n手机尾号 {cfg.phone[-4:] if cfg.phone else '????'}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
