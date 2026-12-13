#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国移动 App「签到领流量/话费」自动签到脚本（青龙版）
=====================================================
来源：yuriyoung997/cmcc-auto-signin cmcc_sign.py v1.6.2
改动（青龙适配）：
  - 推送通道改为通过 common.notify() 统一处理（Telegram/Bark/Server酱/PushPlus）
  - tg_bot_token / tg_user_id 移入 common.load_global_settings()，不再硬编码
  - 新增 voucher_uid、pushplus_token 配置字段
  - jwt 缓存路径统一通过 common.app_base() 管理
  - 新增 activity_session_file / save_activity_session（供 cmcc_seckill 复用会话）

青龙环境变量（优先级高于 config.json）：
  CMCC_APP_TOKEN            App 票据（JSESSIONID=...; UID=...; ticketID=...）
  CMCC_PHONE                手机号
  CMCC_PROVINCE_CODE        省编码，如 731
  CMCC_CITY_CODE            市编码，如 0731
  CMCC_ACTIVITY_ID          活动 ID，默认 1021122301
  CMCC_CHANNEL_ID           渠道 ID，默认 P00000109876
  CMCC_BARK_URL             Bark 推送地址
  CMCC_SERVERCHAN_SENDKEY   Server酱 SendKey
  CMCC_PUSHPLUS_TOKEN       PushPlus 令牌
  TG_BOT_TOKEN              Telegram Bot Token
  TG_USER_ID                Telegram 用户 ID

cron: 1 0 * * *
用法：
  python3 cmcc_sign.py --config config.json       # 签到+领奖（默认）
  python3 cmcc_sign.py --dry-run                  # 只查状态
  python3 cmcc_sign.py --tasks                    # 签到+AI豆任务
  python3 cmcc_sign.py --games                    # 签到+拓展活动
  python3 cmcc_sign.py --all                      # 全部功能
  python3 cmcc_sign.py --delay 600                # 随机延迟 0~600 秒
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import ssl
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter

from common import (
    _swallow,
    app_base,
    assert_safe_url,
    atomic_write_json,
    auto_refresh_token,
    load_global_settings,
    load_json,
    notify as _common_notify,
    record_award,
)

# ---------------------------------------------------------------- 常量

BASE        = "https://wx.10086.cn"
SSO_LOGIN   = BASE + "/qwhdsso/login"
API_MARK    = BASE + "/qwhdhub/api/mark"

USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview "
    "leadeon/12.5.2/CMCCIT"
)

log = logging.getLogger("cmcc_sign")

# 本轮登录死亡标记（防止多活动换票时反复触发失败登录，诱发风控）
_LOGIN_DEAD = ""


# ---------------------------------------------------------------- TLS 适配

class LegacyTLSAdapter(HTTPAdapter):
    """wx.10086.cn 只接受老式 TLS 套件（ECDHE-RSA-AES128-SHA），需降级。"""
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


# ---------------------------------------------------------------- 配置

class Config:
    def __init__(self, path: str | None):
        file_cfg: dict = {}
        self.config_path = str(Path(path).resolve()) if path else ""
        if path and Path(path).exists():
            file_cfg = json.loads(Path(path).read_text(encoding="utf-8"))
        env = os.environ
        gs = load_global_settings()

        self.app_token        = env.get("CMCC_APP_TOKEN",       file_cfg.get("app_token",       ""))
        self.phone            = env.get("CMCC_PHONE",           file_cfg.get("phone",           ""))
        self.province_code    = env.get("CMCC_PROVINCE_CODE",   file_cfg.get("province_code",   "731"))
        self.city_code        = env.get("CMCC_CITY_CODE",       file_cfg.get("city_code",       "0731"))
        self.carrier_operator = file_cfg.get("carrier_operator",  "002")
        self.app_version_code = file_cfg.get("app_version_code",  "12.5.2")
        # 领券中心 UID（HAR 导入时写入，优先于 app_token 里提取的 UID）
        self.voucher_uid      = env.get("CMCC_VOUCHER_UID",     file_cfg.get("voucher_uid",     ""))
        self.activity_id      = env.get("CMCC_ACTIVITY_ID",     file_cfg.get("activity_id",     "1021122301"))
        self.channel_id       = env.get("CMCC_CHANNEL_ID",      file_cfg.get("channel_id",      "P00000109876"))

        # 推送通道：账号配置 > 全局设置（global settings）
        self.serverchan_sendkey = (env.get("CMCC_SERVERCHAN_SENDKEY", file_cfg.get("serverchan_sendkey", ""))
                                   or gs.get("serverchan_sendkey", "")).strip()
        self.bark_url           = (env.get("CMCC_BARK_URL",           file_cfg.get("bark_url",           ""))
                                   or gs.get("bark_url", "")).strip()
        self.pushplus_token     = (env.get("CMCC_PUSHPLUS_TOKEN",     file_cfg.get("pushplus_token",     ""))
                                   or gs.get("pushplus_token", "")).strip()
        self.tg_bot_token       = (env.get("TG_BOT_TOKEN",            file_cfg.get("tg_bot_token",       ""))
                                   or gs.get("tg_bot_token", "")).strip()
        self.tg_user_id         = (env.get("TG_USER_ID",              file_cfg.get("tg_user_id",         ""))
                                   or gs.get("tg_user_id", "")).strip()

        # coc3 票据（供 cmcc_seed 使用）
        self.coc3_ticket = env.get("CMCC_COC3_TICKET", file_cfg.get("coc3_ticket", ""))

    @property
    def act_url(self) -> str:
        return f"{BASE}/qwhdhub/qwhdmark/{self.activity_id}?channelId={self.channel_id}"

    def validate(self) -> str | None:
        if not self.app_token:
            return "缺少 app_token（CMCC_APP_TOKEN 或 config.json）"
        if not self.phone or not re.fullmatch(r"1\d{10}", self.phone):
            return "缺少合法手机号（CMCC_PHONE 或 config.json）"
        return None


# ---------------------------------------------------------------- 通知

def notify(cfg: Config, title: str, detail: str):
    """调用 common.notify() 统一推送。"""
    _common_notify(cfg, title, detail)


# ---------------------------------------------------------------- 活动会话缓存（供 seckill 复用）

def activity_session_file(cfg: Config) -> Path:
    """活动会话文件路径，按手机尾号隔离。"""
    return app_base() / f".cmcc_activity_session_{cfg.phone[-4:]}.json"


def save_activity_session(s: requests.Session, referer: str, cfg: Config | None = None) -> None:
    """把活动会话 Cookie（QWHD_SESSION_TOKEN）+ referer 存盘，供 seckill 脱 app_token 复用。"""
    if cfg is None:
        return
    try:
        cookies = dict(s.cookies)
        atomic_write_json(activity_session_file(cfg), {
            "cookies": cookies,
            "referer": referer,
            "saved_at": time.time(),
        })
        log.debug("活动会话已保存 (%d cookies)", len(cookies))
    except Exception as e:
        _swallow("save_activity_session", e)


def load_activity_session(cfg: Config):
    """读取保存的活动会话，2小时内有效。返回 (session, referer) 或 None。"""
    path = activity_session_file(cfg)
    data = load_json(path)
    if not data:
        return None
    age = time.time() - data.get("saved_at", 0)
    if age > 7200:  # 2小时硬过期
        log.debug("活动会话已超过 2 小时，废弃")
        return None
    s = requests.Session()
    s.trust_env = False
    s.mount("https://", LegacyTLSAdapter())
    s.headers.update({"user-agent": USER_AGENT, "accept-language": "zh-CN,zh-Hans;q=0.9"})
    for k, v in (data.get("cookies") or {}).items():
        s.cookies.set(k, v)
    return s, data["referer"]


# ---------------------------------------------------------------- JWT 缓存

def jwt_cache_file(cfg: Config) -> Path:
    return app_base() / f".cmcc_jwt_cache_{cfg.phone[-4:]}.json"


def load_jwt_cache(cfg: Config) -> tuple[str, float] | None:
    try:
        data = load_json(jwt_cache_file(cfg))
        if not data or data.get("phone") != cfg.phone:
            return None
        if time.time() - data.get("saved_at", 0) < 30 * 86400:
            jwt = data.get("jwt")
            if jwt:
                return jwt, data.get("first_seen") or data.get("saved_at", time.time())
    except Exception as e:
        _swallow("jwt_read", e)
    return None


def save_jwt_cache(cfg: Config, jwt: str | None):
    if not jwt:
        return
    try:
        path = jwt_cache_file(cfg)
        first_seen = time.time()
        old = load_json(path)
        if old and old.get("phone") == cfg.phone and old.get("first_seen"):
            first_seen = old["first_seen"]
        atomic_write_json(path, {
            "jwt": jwt, "phone": cfg.phone,
            "first_seen": first_seen, "saved_at": time.time(),
        })
    except Exception as e:
        _swallow("jwt_write", e)


# ---------------------------------------------------------------- 会话建立

def _app_token_login(s: requests.Session, login_url: str, base_body: dict, token: str) -> dict:
    try:
        r = s.post(login_url, json={**base_body, "jwtToken": None, "token": token}, timeout=30)
        return r.json()
    except (ValueError, requests.RequestException):
        return {}


def api_headers(referer: str) -> dict:
    return {
        "accept":           "*/*",
        "content-type":     "application/json;charset=UTF-8",
        "origin":           BASE,
        "referer":          referer,
        "login-check":      "1",
        "x-requested-with": "XMLHttpRequest",
    }


def exchange_session(cfg: Config, act_url: str | None = None) -> tuple[requests.Session, str]:
    """SSO 换活动会话（QWHD_SESSION_TOKEN）。

    凭证优先级：
    ① 缓存 jwt 续期（12-01 实测可用；12-04 再次失效，失败自动回落）
    ② app_token 直接登录
    ③ autoLogin 现签（需本地 profile）+ 重试

    返回 (session, referer)。
    """
    # 前置保障：确保 token 在换取活动会话前是新鲜的
    auto_refresh_token(cfg)

    global _LOGIN_DEAD
    if _LOGIN_DEAD:
        raise RuntimeError(f"本轮登录已死亡，跳过重试：{_LOGIN_DEAD}")

    s = requests.Session()
    s.trust_env = False
    s.mount("https://", LegacyTLSAdapter())
    s.headers.update({"user-agent": USER_AGENT, "accept-language": "zh-CN,zh-Hans;q=0.9"})

    r = s.get(SSO_LOGIN, params={"dlwmh": "true", "actUrl": act_url or cfg.act_url}, timeout=30)
    r.raise_for_status()
    m = re.search(r"loginPath\s*=\s*'([^']+)'", r.text)
    if not m:
        raise RuntimeError("登录页未返回 sid，SSO 入口可能已变更")
    login_url = BASE + "/qwhdsso" + m.group(1)

    base_body = {
        "provinceCode":    cfg.province_code,
        "cityCode":        cfg.city_code,
        "userCheckId":     format(int(cfg.phone), "x"),
        "carrierOperator": cfg.carrier_operator,
        "appVersionCode":  cfg.app_version_code,
        "took":            random.randint(120, 900),
    }

    # ① jwt 续期
    resp = None
    cached = load_jwt_cache(cfg)
    if cached:
        jwt_str, jwt_first_seen = cached
        try:
            cand = s.post(login_url, json={**base_body, "jwtToken": jwt_str, "token": ""},
                          timeout=30).json()
        except (ValueError, requests.RequestException):
            cand = {}
        if cand.get("code") == "SUCCESS":
            resp = cand
            log.info("jwt 续期成功（凭证链已 %.1f 天）", (time.time() - jwt_first_seen) / 86400)
        else:
            log.info("jwt 续期失败(%s)，回落 appTokenLogin", cand.get("msg"))

    # ② app_token 登录
    if resp is None:
        resp = _app_token_login(s, login_url, base_body, cfg.app_token)
        if resp.get("code") != "SUCCESS":
            # ③ 现签一张新 app_token 重试
            try:
                import cmcc_session  # type: ignore
                profile = None
                try:
                    profile = cmcc_session.load_profile(cfg.phone[-4:])
                except SystemExit:
                    pass
                if profile:
                    fresh = cmcc_session.mint_cookie(profile)
                    if fresh:
                        log.info("app_token 过期，用 autoLogin 现签新会话重试")
                        resp = _app_token_login(s, login_url, base_body, fresh)
                        if resp.get("code") == "SUCCESS":
                            cfg.app_token = fresh
                        else:
                            # 现签 cookie 也失效，清缓存重签
                            try:
                                cmcc_session.invalidate_minted(cfg.phone)
                                fresh2 = cmcc_session.mint_cookie(profile)
                                if fresh2:
                                    resp = _app_token_login(s, login_url, base_body, fresh2)
                                    if resp.get("code") == "SUCCESS":
                                        cfg.app_token = fresh2
                            except Exception as e:
                                _swallow("mint_retry", e)
            except ImportError:
                pass

        if resp.get("code") != "SUCCESS":
            _LOGIN_DEAD = f"{resp.get('code')} {resp.get('msg')}"
            raise RuntimeError(
                f"appTokenLogin 失败: {resp.get('code')} {resp.get('msg')} —— "
                "app_token 失效且自动续期未成功，请重新抓包更新凭证"
            )

    data = resp["data"]
    save_jwt_cache(cfg, data.get("jwt"))

    assert_safe_url(data["url"], allowed_hosts={"wx.10086.cn"})
    r = s.get(data["url"], timeout=30, allow_redirects=False)
    r.raise_for_status()
    if not any(n.endswith("SESSION_TOKEN") for n in s.cookies.keys()):
        raise RuntimeError("未取得活动会话令牌")
    token_name = next(n for n in s.cookies.keys() if n.endswith("SESSION_TOKEN"))
    log.info("活动会话建立成功（%s=%.12s...）", token_name, s.cookies[token_name])

    # 保存会话供 seckill 复用
    save_activity_session(s, data["url"], cfg)
    return s, data["url"]


# ---------------------------------------------------------------- 业务接口

def query_markstatus(s: requests.Session, referer: str) -> dict:
    r = s.post(f"{API_MARK}/mark31/markstatus", json={}, headers=api_headers(referer), timeout=30)
    r.raise_for_status()
    resp = r.json()
    if resp.get("code") != "SUCCESS":
        raise PermissionError(f"markstatus 失败: {resp.get('code')} {resp.get('msg')}")
    return resp["data"]


def do_mark(s: requests.Session, referer: str, date: str) -> dict:
    r = s.post(f"{API_MARK}/mark31/domark", json={"date": date}, headers=api_headers(referer), timeout=30)
    r.raise_for_status()
    return r.json()


def claim_task_awards(s: requests.Session, referer: str, status_data: dict,
                      phone: str = "") -> list[str]:
    """领取 taskAwardChance 里的累计/连签奖励并记入流水。"""
    names: dict = {}
    for pool in [status_data.get("taskAwardChance") or [],
                 status_data.get("accumulateTaskInfo") or [],
                 status_data.get("myTaskInfo") or []]:
        for t in pool:
            tid = t.get("id")
            if not tid or names.get(tid):
                continue
            name = ((t.get("prize") or {}).get("name")
                    or t.get("lotteryText") or t.get("prizeAlertText") or "")
            if name:
                names[tid] = name

    def label(task: dict) -> str:
        tid = task.get("id") or "?"
        bits = []
        if task.get("taskType") == "accumulate" and task.get("num"):
            bits.append(f"累计{task['num']}签")
        if names.get(tid):
            bits.append(names[tid])
        return f"任务{tid}" + (f"（{'·'.join(bits)}）" if bits else "")

    results = []
    for task in status_data.get("taskAwardChance") or []:
        tid = task.get("id")
        if not tid:
            continue
        r = s.post(f"{API_MARK}/mark31/taskAward/{tid}", json={},
                   headers=api_headers(referer), timeout=30)
        resp = r.json()
        data = resp.get("data") or {}
        if isinstance(data, dict) and data.get("prizeName"):
            value = data.get("prizeValue")
            unit = {"FLOW": "MB", "FEE": "元"}.get(data.get("prizeCategory"), "")
            amount = f"{value}{unit}" if value else ""
            prize_name = data["prizeName"]
            results.append(f"{label(task)} 领到: {prize_name}" + (f"（{amount}）" if amount else ""))
            record_award(phone, "签到领奖", prize_name)
        else:
            results.append(f"{label(task)}: {resp.get('status') or resp.get('code')} {resp.get('msg')}")
        time.sleep(random.uniform(1, 2))
    return results


def parse_prize(mark_result: dict) -> str:
    prize = (mark_result.get("data") or {}).get("markPrize")
    if not prize:
        return ""
    parts = [prize.get("name") or ""]
    if prize.get("prizeValue"):
        parts.append(f"{prize['prizeValue']}{'MB' if prize.get('prizeCategory') == 'FLOW' else '元'}")
    return " ".join(p for p in parts if p)


# ---------------------------------------------------------------- 推送摘要

def summarize(lines: list[str]) -> str:
    """只保留签到结果、到账奖品和异常行，避免推送超长。"""
    if not lines:
        return "（无输出）"
    keep = [lines[0]]
    keep += [l for l in lines[1:] if any(w in l for w in ("领到", "领取成功", "兑换成功", "签到成功"))]
    keep += [l for l in lines[1:] if any(w in l for w in ("失败", "异常", "过期"))]
    if len(keep) < len(lines):
        keep.append("（完整清单见日志）")
    return "\n".join(keep)


# ---------------------------------------------------------------- 主流程

def run(cfg: Config, dry_run: bool, claim: bool = True, tasks: bool = False,
        games: bool = False, wed: bool = False, seed: bool = False,
        gold: bool = False, rate: bool = False, seckill: bool = False) -> int:
    today = datetime.now().strftime("%Y%m%d")

    for attempt in (1, 2):
        try:
            s, referer = exchange_session(cfg)
            status_data = query_markstatus(s, referer)
            break
        except PermissionError as e:
            if attempt == 2:
                raise
            log.warning("会话异常(%s)，重建后重试", e)

    userinfo = status_data.get("userinfo") or {}
    acc = userinfo.get("accumulateTimes", "?")
    signed_today = any(
        d.get("date") == today and d.get("status") == "1"
        for d in status_data.get("markstatus") or []
    )
    log.info("当前累计签到 %s 天，今日%s", acc, "已签" if signed_today else "未签")

    lines = []
    if signed_today:
        lines.append(f"今日已签到（累计 {acc} 天）")
    elif dry_run:
        lines.append(f"[dry-run] 今日未签，累计 {acc} 天")
    else:
        result = do_mark(s, referer, today)
        code, msg, status = result.get("code"), result.get("msg", ""), result.get("status", "")
        log.info("domark: code=%s status=%s msg=%s", code, status, msg)
        if code == "SUCCESS" or "已签" in msg or status == "HAVE_MARKED":
            prize = parse_prize(result)
            try:
                new_data = query_markstatus(s, referer)
                acc = (new_data.get("userinfo") or {}).get("accumulateTimes", acc)
            except Exception:
                pass
            if status == "HAVE_MARKED":
                lines.append(f"今日已签到（服务端幂等），累计 {acc} 天")
            else:
                lines.append(f"签到成功！累计 {acc} 天")
                if prize:
                    lines.append(f"获得奖品: {prize}")
                    record_award(cfg.phone, "每日签到", prize)
        else:
            detail = f"签到失败: {code} / {status} / {msg}"
            notify(cfg, "移动签到失败 ❌", f"{detail}\n手机尾号 {cfg.phone[-4:]}")
            log.error(detail)
            return 1

    if claim:
        try:
            latest = query_markstatus(s, referer)
            chances = latest.get("taskAwardChance") or []
            if dry_run:
                for t in chances:
                    lines.append(f"[dry-run] 可领奖: 任务{t.get('id')}（累计{t.get('num')}签）")
                if not chances:
                    lines.append("[领奖] 当前无可领取的累计/连签奖励")
            elif not chances:
                log.info("[领奖] 当前无可领取的奖励")
            else:
                for line in claim_task_awards(s, referer, latest, phone=cfg.phone):
                    log.info("[领奖] %s", line)
                    lines.append(f"[领奖] {line}")
        except Exception as e:
            lines.append(f"[领奖] 失败: {e}")

    if tasks or games:
        try:
            import cmcc_extra  # type: ignore
        except ImportError:
            lines.append("[拓展] 未找到 cmcc_extra.py，已跳过")
        else:
            if tasks:
                try:
                    line = cmcc_extra.run_mark_tasks(s, referer, cfg, dry_run)
                    lines.append(f"[AI豆任务] {line}")
                except Exception as e:
                    lines.append(f"[AI豆任务] 失败: {e}")
            if games:
                try:
                    for line in cmcc_extra.run_games(cfg, dry_run):
                        lines.append(f"[拓展] {line}")
                except Exception as e:
                    lines.append(f"[拓展活动] 失败: {e}")

    if wed:
        try:
            import cmcc_wed  # type: ignore
        except ImportError:
            lines.append("[拼图] 未找到 cmcc_wed.py，已跳过")
        else:
            try:
                for line in cmcc_wed.run(cfg, dry_run):
                    lines.append(f"[拼图] {line}")
            except Exception as e:
                lines.append(f"[拼图] 失败: {e}")

    seed_failed = False
    if seed:
        try:
            import cmcc_seed  # type: ignore
        except ImportError:
            lines.append("[AI豆苗] 未找到 cmcc_seed.py，已跳过")
        else:
            try:
                rc, detail = cmcc_seed.run(cfg.config_path or "config.json",
                                           dry_run=dry_run, notify_result=False)
                for line in detail.splitlines():
                    lines.append(f"[AI豆苗] {line}")
                if rc != 0:
                    seed_failed = True
            except Exception as e:
                seed_failed = True
                lines.append(f"[AI豆苗] 失败: {e}")

    if gold:
        try:
            import cmcc_gold  # type: ignore
        except ImportError:
            lines.append("[AI豆兑换] 未找到 cmcc_gold.py，已跳过")
        else:
            try:
                _, detail = cmcc_gold.run(cfg.config_path or "config.json",
                                          dry_run=dry_run, notify_result=False)
                for line in detail.splitlines():
                    lines.append(f"[AI豆兑换] {line}")
            except Exception as e:
                lines.append(f"[AI豆兑换] 失败: {e}")

    # 评价有礼（每周一次）
    if rate:
        try:
            import cmcc_rate  # type: ignore
        except ImportError:
            lines.append("[评价有礼] 未找到 cmcc_rate.py，已跳过")
        else:
            try:
                rc = cmcc_rate.run(cfg, dry_run=dry_run, exchange_id=None)
                lines.append(f"[评价有礼] {'完成' if rc == 0 else '跳过/失败'}")
            except Exception as e:
                lines.append(f"[评价有礼] 失败: {e}")

    # 秒杀（单独定时，--all 不含）
    if seckill:
        try:
            import cmcc_seckill  # type: ignore
        except ImportError:
            lines.append("[秒杀] 未找到 cmcc_seckill.py，已跳过")
        else:
            try:
                rc = cmcc_seckill.run(cfg, dry_run=dry_run, once=False, at=None,
                                      interval=0.35, lead=0.4, max_attempts=6)
                lines.append(f"[秒杀] {'成功' if rc == 0 else '未中/已过场次'}")
            except Exception as e:
                lines.append(f"[秒杀] 失败: {e}")

    summary = "\n".join(lines)
    log.info("\n%s", summary)
    notify(cfg, "移动签到通知", f"{summarize(lines)}\n手机尾号 {cfg.phone[-4:]}")
    return 1 if seed_failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="中国移动 App 签到自动脚本（青龙版）")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--claim", dest="claim", action="store_true", default=True)
    parser.add_argument("--no-claim", dest="claim", action="store_false")
    parser.add_argument("--tasks",   action="store_true", help="AI豆任务")
    parser.add_argument("--games",   action="store_true", help="拓展活动（游戏中心/追剧/掼蛋）")
    parser.add_argument("--wed",     action="store_true", help="周三充值日")
    parser.add_argument("--seed",    action="store_true", help="AI豆苗养成记")
    parser.add_argument("--gold",    action="store_true", help="AI豆兑换话费券")
    parser.add_argument("--rate",    action="store_true", help="评价有礼（每周一次）")
    parser.add_argument("--seckill", action="store_true", help="秒杀抢券（12:00场次）")
    parser.add_argument("--all",     action="store_true", help="全部功能（不含秒杀）")
    parser.add_argument("--delay",   type=int, default=0, metavar="N", help="随机延迟 0~N 秒")
    args = parser.parse_args()

    if args.all:
        args.tasks = args.games = args.wed = args.seed = args.gold = args.rate = True

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")

    if args.delay > 0:
        wait = random.uniform(0, args.delay)
        log.info("随机延迟 %.0f 秒...", wait)
        time.sleep(wait)

    cfg = Config(args.config)
    if err := cfg.validate():
        log.error("%s\n参考 config.example.json 填写，或设置对应环境变量", err)
        notify(cfg, "移动签到异常 ❌", f"{err}\n手机尾号 {cfg.phone[-4:] if cfg.phone else '????'}")
        return 1

    try:
        return run(cfg, dry_run=args.dry_run, claim=args.claim,
                   tasks=args.tasks, games=args.games, wed=args.wed,
                   seed=args.seed, gold=args.gold,
                   rate=args.rate, seckill=args.seckill)
    except Exception as e:
        log.exception("执行失败: %s", e)
        notify(cfg, "移动签到异常", f"{e}\n手机尾号 {cfg.phone[-4:] if cfg.phone else '????'}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
