#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WorkBuddy 每日签到 + 成长中心

cron: 5 0 * * *
new Env('WorkBuddy 签到');

纯协议，接口取自 WorkBuddy 桌面端（copilot.tencent.com），只代替手指点按钮。

流程：
  签到      checkin-activity-status 查状态 → 未签才 daily-checkin 领取
  余额      get-user-resource 汇总 CycleCapacityRemainPrecise
  成长中心  领 Buddy 旅行礼物 → 派 Buddy 出发 → 开盲盒 → 领任务奖励
  预警      解析 JWT exp，剩余有效期 ≤ 预警天数时在通知里提醒更新

青龙环境变量（账号）：
  WORKBUDDY_ACCOUNTS  推荐。备注#token#uid[#enterprise_id#domain#endpoint]
                      多账号用 & 或换行分隔
  WORKBUDDY_TOKEN + WORKBUDDY_UID [+ WORKBUDDY_EXTRA]   兼容旧写法
                      多账号用 & 分隔，一一对应；EXTRA=enterpriseId#domain#endpoint

可选：
  WORKBUDDY_ENDPOINT          接口域名，默认 https://copilot.tencent.com
  WORKBUDDY_TOKEN_WARN_DAYS   Token 过期预警天数，默认 2
  WORKBUDDY_GROWTH            0 = 只签到，不跑成长中心（默认开）
  WORKBUDDY_TIMEOUT           单请求超时秒，默认 30
  WORKBUDDY_INTERVAL          多账号间隔秒，默认随机 2~5
  WORKBUDDY_DELAY             启动前随机延迟秒数上限

通知（与仓库其它脚本共用）：
  青龙自动走 notify.py；本地可用
  BARK_URL / BARK_KEY / BARK_SERVER / BARK_GROUP / BARK_SOUND / BARK_ICON / BARK_LEVEL
  SERVERCHAN_KEY / WEBHOOK_URL / PUSHPLUS_TOKEN

依赖：requests（本地用 config.yaml 时再加 PyYAML）

免责声明：非官方工具，接口随时可能变动，使用风险自负。
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import random
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import quote

try:
    import requests
except ImportError as exc:
    print(f"❌ 缺少依赖（{exc}）：pip install requests")
    sys.exit(1)

SCRIPT_DIR = Path(__file__).resolve().parent

try:
    from notify import send as _ql_notify  # type: ignore
except Exception:
    try:
        from utils.notify import send as _ql_notify  # type: ignore
    except Exception:
        _ql_notify = None


APP_NAME = "WorkBuddy 签到"
VERSION = "1.0.0"
CST = timezone(timedelta(hours=8), name="UTC+8")

DEFAULT_ENDPOINT = "https://copilot.tencent.com"
USER_AGENT = "WorkBuddy"
DEFAULT_BARK_SERVER = "https://api.day.app"
DEFAULT_BARK_GROUP = "WorkBuddy 签到"

REQUEST_TIMEOUT = 30
INTER_ACCOUNT_DELAY = (2, 5)
NOTIFY_TIMEOUT = 20
DEFAULT_WARN_DAYS = 2

log = logging.getLogger("workbuddy")


# ============================================================
# UI 打印辅助
# ============================================================

def ui_print(msg: str = "") -> None:
    print(msg, flush=True)


def mask_token(token: str) -> str:
    if not token:
        return "(空)"
    if len(token) <= 12:
        return f"{token[:3]}***"
    return f"{token[:6]}...{token[-4:]}（{len(token)} 位）"


def mask_uid(uid: str) -> str:
    if not uid:
        return "(空)"
    if len(uid) <= 6:
        return f"{uid[:2]}***"
    return f"{uid[:3]}***{uid[-3:]}"


# ============================================================
# 配置
# ============================================================

@dataclass
class Account:
    token: str
    uid: str
    name: str = ""
    enterprise_id: str = ""
    domain: str = ""
    endpoint: str = ""
    index: int = 0

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        if self.index:
            return f"账号{self.index}"
        return mask_uid(self.uid)


@dataclass
class NotifyConfig:
    bark_url: str = ""
    bark_key: str = ""
    bark_server: str = DEFAULT_BARK_SERVER
    bark_group: str = DEFAULT_BARK_GROUP
    bark_sound: str = ""
    bark_icon: str = ""
    bark_level: str = ""
    serverchan_key: str = ""
    webhook_url: str = ""
    pushplus_token: str = ""


@dataclass
class AppConfig:
    accounts: list[Account] = field(default_factory=list)
    endpoint: str = DEFAULT_ENDPOINT
    timeout: int = REQUEST_TIMEOUT
    inter_account_delay: float = 0.0
    warn_days: int = DEFAULT_WARN_DAYS
    growth: bool = True
    delay: int = 0
    mode: str = "run"
    notify: NotifyConfig = field(default_factory=NotifyConfig)


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() not in {"0", "false", "no", "off"}


def _split_multi(raw: str) -> list[str]:
    """多账号字符串（& 或换行分隔）拆成列表。"""
    return [p.strip() for p in re.split(r"[&\n]", raw or "") if p.strip()]


def _clean_token(raw: str) -> str:
    token = raw.strip().strip('"').strip("'")
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    return token


def parse_accounts(raw: str) -> list[Account]:
    """解析 备注#token#uid[#enterprise_id#domain#endpoint]，多账号 & 或换行分隔。"""
    accounts: list[Account] = []
    for chunk in _split_multi(raw):
        if chunk.startswith("#"):
            continue
        parts = [p.strip() for p in chunk.split("#")]
        if len(parts) < 3:
            log.warning("跳过格式不正确的账号（需要 备注#token#uid）：%s", chunk[:40])
            continue
        name, token, uid = parts[0], _clean_token(parts[1]), parts[2]
        rest = parts[3:]
        if not token or not uid:
            log.warning("跳过缺少 token 或 uid 的账号：%s", name or chunk[:40])
            continue
        accounts.append(
            Account(
                token=token,
                uid=uid,
                name=name,
                enterprise_id=rest[0] if len(rest) > 0 else "",
                domain=rest[1] if len(rest) > 1 else "",
                endpoint=rest[2].rstrip("/") if len(rest) > 2 else "",
            )
        )
    return accounts


def parse_legacy_accounts() -> tuple[list[Account], Optional[str]]:
    """兼容旧写法：WORKBUDDY_TOKEN / WORKBUDDY_UID / WORKBUDDY_EXTRA 按 & 一一对应。"""
    tokens = _split_multi(_env("WORKBUDDY_TOKEN"))
    uids = _split_multi(_env("WORKBUDDY_UID"))
    extras = _split_multi(_env("WORKBUDDY_EXTRA"))
    if not tokens or not uids:
        return [], None
    if len(tokens) != len(uids):
        return [], (
            f"WORKBUDDY_TOKEN（{len(tokens)} 个）与 WORKBUDDY_UID（{len(uids)} 个）数量不一致"
        )
    accounts: list[Account] = []
    for i, (token, uid) in enumerate(zip(tokens, uids)):
        fields = extras[i].split("#") if i < len(extras) else []
        accounts.append(
            Account(
                token=_clean_token(token),
                uid=uid,
                enterprise_id=fields[0].strip() if len(fields) > 0 else "",
                domain=fields[1].strip() if len(fields) > 1 else "",
                endpoint=fields[2].strip().rstrip("/") if len(fields) > 2 else "",
            )
        )
    return accounts, None


def load_config_yaml(path: Path) -> Optional[AppConfig]:
    if not path.is_file():
        return None
    try:
        import yaml
    except ImportError as exc:
        raise ImportError("本地 yaml 配置需要 PyYAML：pip install PyYAML") from exc
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = AppConfig()
    for item in raw.get("accounts") or []:
        if not isinstance(item, dict):
            continue
        token = _clean_token(str(item.get("token", "")))
        uid = str(item.get("uid", "")).strip()
        if not token or not uid:
            log.warning("跳过 yaml 中缺少 token 或 uid 的账号：%s", item.get("name", ""))
            continue
        cfg.accounts.append(
            Account(
                token=token,
                uid=uid,
                name=str(item.get("name", "")).strip(),
                enterprise_id=str(item.get("enterprise_id", "")).strip(),
                domain=str(item.get("domain", "")).strip(),
                endpoint=str(item.get("endpoint", "")).strip().rstrip("/"),
            )
        )
    api = raw.get("api") or {}
    cfg.endpoint = str(api.get("endpoint", cfg.endpoint)).strip().rstrip("/") or DEFAULT_ENDPOINT
    cfg.timeout = int(api.get("timeout", cfg.timeout) or REQUEST_TIMEOUT)
    run_cfg = raw.get("run") or {}
    cfg.growth = bool(run_cfg.get("growth", cfg.growth))
    cfg.warn_days = int(run_cfg.get("warn_days", cfg.warn_days) or DEFAULT_WARN_DAYS)
    cfg.delay = int(run_cfg.get("delay", cfg.delay) or 0)
    cfg.inter_account_delay = float(run_cfg.get("inter_account_delay", 0) or 0)
    cfg.mode = str(run_cfg.get("mode", cfg.mode))
    notify_cfg = raw.get("notify") or {}
    cfg.notify = NotifyConfig(
        bark_url=str(notify_cfg.get("bark_url", "")),
        bark_key=str(notify_cfg.get("bark_key", "")),
        bark_server=str(notify_cfg.get("bark_server", DEFAULT_BARK_SERVER)),
        bark_group=str(notify_cfg.get("bark_group", DEFAULT_BARK_GROUP)),
        bark_sound=str(notify_cfg.get("bark_sound", "")),
        bark_icon=str(notify_cfg.get("bark_icon", "")),
        bark_level=str(notify_cfg.get("bark_level", "")),
        serverchan_key=str(notify_cfg.get("serverchan_key", "")),
        webhook_url=str(notify_cfg.get("webhook_url", "")),
        pushplus_token=str(notify_cfg.get("pushplus_token", "")),
    )
    return cfg


def resolve_config(config_path: Optional[str] = None) -> AppConfig:
    yaml_path = Path(config_path).expanduser() if config_path else SCRIPT_DIR / "config.yaml"
    cfg = load_config_yaml(yaml_path) or AppConfig()

    legacy_err: Optional[str] = None
    env_accounts = parse_accounts(_env("WORKBUDDY_ACCOUNTS"))
    if not env_accounts:
        env_accounts, legacy_err = parse_legacy_accounts()
    if legacy_err:
        raise ValueError(legacy_err)
    if env_accounts:
        known = {(a.token, a.uid) for a in env_accounts}
        cfg.accounts = env_accounts + [a for a in cfg.accounts if (a.token, a.uid) not in known]

    for i, acc in enumerate(cfg.accounts, start=1):
        acc.index = i

    cfg.endpoint = (_env("WORKBUDDY_ENDPOINT", cfg.endpoint) or DEFAULT_ENDPOINT).rstrip("/")
    cfg.growth = _env_bool("WORKBUDDY_GROWTH", cfg.growth)
    cfg.mode = _env("WORKBUDDY_MODE", cfg.mode).lower()
    if _env("WORKBUDDY_TIMEOUT"):
        try:
            cfg.timeout = max(5, int(_env("WORKBUDDY_TIMEOUT")))
        except ValueError:
            log.warning("WORKBUDDY_TIMEOUT 不是整数，已忽略：%s", _env("WORKBUDDY_TIMEOUT"))
    if _env("WORKBUDDY_INTERVAL"):
        try:
            cfg.inter_account_delay = max(0.0, float(_env("WORKBUDDY_INTERVAL")))
        except ValueError:
            log.warning("WORKBUDDY_INTERVAL 不是数字，已忽略：%s", _env("WORKBUDDY_INTERVAL"))
    if _env("WORKBUDDY_TOKEN_WARN_DAYS"):
        try:
            cfg.warn_days = max(0, int(_env("WORKBUDDY_TOKEN_WARN_DAYS")))
        except ValueError:
            log.warning("WORKBUDDY_TOKEN_WARN_DAYS 不是整数，已忽略：%s", _env("WORKBUDDY_TOKEN_WARN_DAYS"))
    if _env("WORKBUDDY_DELAY"):
        try:
            cfg.delay = max(0, int(_env("WORKBUDDY_DELAY")))
        except ValueError:
            log.warning("WORKBUDDY_DELAY 不是整数，已忽略：%s", _env("WORKBUDDY_DELAY"))

    n = cfg.notify
    n.bark_url = _env("BARK_URL", n.bark_url)
    n.bark_key = _env("BARK_KEY", n.bark_key)
    n.bark_server = _env("BARK_SERVER", n.bark_server)
    n.bark_group = _env("BARK_GROUP", n.bark_group)
    n.bark_sound = _env("BARK_SOUND", n.bark_sound)
    n.bark_icon = _env("BARK_ICON", n.bark_icon)
    n.bark_level = _env("BARK_LEVEL", n.bark_level)
    n.serverchan_key = _env("SERVERCHAN_KEY", n.serverchan_key)
    n.webhook_url = _env("WEBHOOK_URL", n.webhook_url)
    n.pushplus_token = _env("PUSHPLUS_TOKEN", n.pushplus_token)
    return cfg


def validate(cfg: AppConfig) -> Optional[str]:
    if not cfg.accounts:
        return (
            "未找到账号配置。\n"
            "青龙：设置 WORKBUDDY_ACCOUNTS=备注#token#uid（多账号用 & 或换行）\n"
            "      或 WORKBUDDY_TOKEN + WORKBUDDY_UID\n"
            "本地：cp config.example.yaml config.yaml 并填写"
        )
    for acc in cfg.accounts:
        if not acc.token or not acc.uid:
            return f"账号 {acc.label} 缺少 token 或 uid"
    return None


# ============================================================
# Token 过期检测（JWT 解码，零依赖）
# ============================================================

def _b64url_decode(s: str) -> bytes:
    """Base64url 解码（JWT 用 url-safe base64，需补 padding）。"""
    s = s.strip().replace("-", "+").replace("_", "/")
    s += "=" * ((4 - len(s) % 4) % 4)
    return base64.b64decode(s)


def decode_jwt_exp(token: str) -> Optional[int]:
    """从 JWT 中解码 exp（Unix 秒）；非 JWT 或无 exp 返回 None。"""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        data = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        exp = data.get("exp")
        if exp is not None:
            return int(exp)
    except Exception:
        pass
    return None


def check_token_expiry(token: str, warn_days: int = DEFAULT_WARN_DAYS) -> tuple[Optional[int], Optional[str]]:
    """返回 (剩余天数, 预警文案)；安全或无法解析时预警为 None。"""
    exp_ts = decode_jwt_exp(token)
    if exp_ts is None:
        return None, None
    remaining = exp_ts - time.time()
    days_remaining = int(remaining // 86400)
    if remaining <= 0:
        return 0, "Token 已过期，请重新登录 WorkBuddy 桌面端并更新环境变量"
    if days_remaining <= 0:
        return 0, "Token 不足 1 天即将过期，请尽快更新"
    if days_remaining <= warn_days:
        return days_remaining, f"Token 仅剩 {days_remaining} 天即将过期，请尽快更新"
    return days_remaining, None


# ============================================================
# HTTP
# ============================================================

class WorkBuddyClient:
    def __init__(self, acc: Account, cfg: AppConfig) -> None:
        self.acc = acc
        self.timeout = cfg.timeout
        self.base = (acc.endpoint or cfg.endpoint or DEFAULT_ENDPOINT).rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json",
                "Authorization": f"Bearer {acc.token}",
                "Content-Type": "application/json",
                "X-User-Id": acc.uid,
                "User-Agent": USER_AGENT,
            }
        )
        if acc.enterprise_id:
            self.session.headers["X-Enterprise-Id"] = acc.enterprise_id
            self.session.headers["X-Tenant-Id"] = acc.enterprise_id
        if acc.domain:
            self.session.headers["X-Domain"] = acc.domain

    def request(self, method: str, path: str, payload: Any = None) -> tuple[int, Any]:
        url = f"{self.base}{path}"
        try:
            if method == "GET":
                resp = self.session.get(url, timeout=self.timeout)
            else:
                resp = self.session.post(url, json=payload or {}, timeout=self.timeout)
        except requests.RequestException as exc:
            return -1, {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        try:
            body = resp.json()
        except ValueError:
            body = {"raw": resp.text[:500]}
        return resp.status_code, body

    def post(self, path: str, payload: Any = None) -> tuple[int, Any]:
        return self.request("POST", path, payload)

    def get(self, path: str) -> tuple[int, Any]:
        return self.request("GET", path)


# ============================================================
# 响应解析
# ============================================================

def dig(obj: Any, key: str) -> Any:
    """在可能被 data/result 包裹的响应里找字段。"""
    if isinstance(obj, dict):
        if key in obj and obj[key] is not None:
            return obj[key]
        for k in ("data", "result", "resp", "response"):
            inner = obj.get(k)
            if isinstance(inner, dict):
                found = dig(inner, key)
                if found is not None:
                    return found
    return None


def _iter_dicts(obj: Any) -> Iterator[dict[str, Any]]:
    """递归遍历响应里所有 dict（含嵌套列表）。"""
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _iter_dicts(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _iter_dicts(value)


def _to_num(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def fmt_credit(value: Any) -> Any:
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _is_already_checked_in(body: Any) -> bool:
    """领取接口返回是否表示「今日已签」（兼容 null 与 400+code10001）。"""
    if body is None:
        return True
    if isinstance(body, dict):
        msg = body.get("msg") or ""
        if body.get("code") == 10001 or "已签" in msg:
            return True
    return False


def fetch_balance(client: WorkBuddyClient) -> Optional[int]:
    """查询积分余额：与桌面端口径一致，取所有资源包 CycleCapacityRemainPrecise 之和。"""
    code, body = client.post("/v2/billing/meter/get-user-resource")
    if not (200 <= code < 300) or not isinstance(body, dict):
        return None
    total = 0
    for item in _iter_dicts(body):
        if "CycleCapacityRemainPrecise" in item:
            total += _to_num(item.get("CycleCapacityRemainPrecise"))
    return total


def _already_line(status: Any, balance: Optional[int] = None, via: str = "今日已签过") -> str:
    today_credit = dig(status, "today_credit") or dig(status, "daily_credit")
    streak_days = dig(status, "streak_days")
    inner: list[str] = []
    if today_credit is not None:
        inner.append(f"今日 +{fmt_credit(today_credit)}")
    if streak_days is not None:
        inner.append(f"连续 {streak_days} 天")
    if balance is not None:
        inner.append(f"余额 {fmt_credit(balance)} 积分")
    return f"{via}（{'，'.join(inner)}）" if inner else via


# ============================================================
# 签到
# ============================================================

def run_checkin(client: WorkBuddyClient, dry_run: bool = False) -> tuple[bool, list[str], str]:
    """查状态 → 未签才领 → 返回 (是否成功, 汇报行, 结果码)。"""
    scode, sbody = client.post("/v2/billing/meter/checkin-activity-status")
    if scode in (401, 403):
        return False, [
            f"登录态已失效（HTTP {scode}），请重新登录 WorkBuddy 桌面端后更新环境变量"
        ], "NO_SESSION"
    if scode == -1:
        return False, [f"签到接口网络异常：{(sbody or {}).get('error')}"], "NETWORK"
    if not (200 <= scode < 300):
        return False, [f"签到状态接口返回异常（HTTP {scode}），可能登录态失效"], "ERROR"

    status = sbody if isinstance(sbody, dict) else {}
    activity_name = dig(status, "activity_name")
    if dig(status, "active") is False:
        suffix = f"（{activity_name}）" if activity_name else ""
        return True, [f"签到活动未开启{suffix}"], "INACTIVE"

    if dig(status, "today_checked_in") is True:
        balance = fetch_balance(client)
        return True, [_already_line(status, balance=balance)], "ALREADY"

    if dry_run:
        balance = fetch_balance(client)
        line = _already_line(status, balance=balance, via="[dry-run] 今日未签到，未领取")
        return True, [line], "DRY"

    ccode, cbody = client.post("/v2/billing/meter/daily-checkin")
    if _is_already_checked_in(cbody):
        scode2, sbody2 = client.post("/v2/billing/meter/checkin-activity-status")
        fresh = sbody2 if (200 <= scode2 < 300 and isinstance(sbody2, dict)) else status
        balance = fetch_balance(client)
        return True, [_already_line(fresh, balance=balance, via="今日已签过（服务端判定已领取）")], "ALREADY"
    if ccode in (401, 403):
        return False, [
            f"登录态已失效（HTTP {ccode}），请重新登录 WorkBuddy 桌面端后更新环境变量"
        ], "NO_SESSION"

    credit = dig(cbody, "credit")
    if credit is not None:
        scode2, sbody2 = client.post("/v2/billing/meter/checkin-activity-status")
        fresh = sbody2 if (200 <= scode2 < 300 and isinstance(sbody2, dict)) else status
        streak_days = dig(fresh, "streak_days") or dig(status, "streak_days")
        is_streak_day = dig(fresh, "is_streak_day")
        balance = fetch_balance(client)
        bonus = "，且为连签奖励日" if is_streak_day else ""
        bal = f"，余额 {fmt_credit(balance)} 积分" if balance is not None else ""
        return True, [
            f"成功领取 {fmt_credit(credit)} 积分{bonus}（连续 {streak_days} 天{bal}）"
        ], "CLAIMED"

    if isinstance(cbody, dict) and ("code" in cbody or "msg" in cbody):
        msg = cbody.get("msg") or f"code {cbody.get('code')}"
        return False, [f"领取失败：{msg}（HTTP {ccode}）"], "ERROR"

    dump = json.dumps(cbody, ensure_ascii=False)[:200]
    return False, [f"未识别的领取返回，请检查接口：{dump}"], "UNKNOWN"


# ============================================================
# 成长中心（领旅行礼物 / 派 Buddy / 开盲盒 / 领任务奖）
# ============================================================

def run_growth(client: WorkBuddyClient, dry_run: bool = False) -> tuple[bool, list[str]]:
    base = "/v2/activity/growth"
    parts: list[str] = []
    credits_gained: float = 0

    ecode, ebody = client.get(f"{base}/energy")
    energy = dig(ebody, "balance") if (200 <= ecode < 300) else None

    # --- 1. Buddy 旅行：领礼物 + 派出发 ---
    scode, sbody = client.get(f"{base}/buddy/travel/status")
    if scode in (401, 403):
        return False, ["登录态已失效，请重新登录 WorkBuddy 桌面端"]
    travel = dig(sbody, "state") if (200 <= scode < 300) else None
    if travel == "arrived":
        record_id = dig(sbody, "record_id")
        if dry_run:
            parts.append("[dry-run] 有可领的 Buddy 旅行礼物，未领取")
        else:
            ccode, cbody = client.post(f"{base}/buddy/travel/claim", {"record_id": record_id})
            got = dig(cbody, "reward_credit")
            if 200 <= ccode < 300 and got is not None:
                credits_gained += _to_num(got)
                parts.append(f"领旅行礼物 +{fmt_credit(got)} 积分")
            else:
                parts.append(f"领旅行礼物失败（HTTP {ccode}）")
        travel = "idle"
    if travel == "idle":
        ccode, cbody = client.get(f"{base}/buddy/travel/config")
        locs = dig(cbody, "locations") if (200 <= ccode < 300) else None
        if locs:
            loc = locs[0] if isinstance(locs[0], dict) else {}
            loc_name = loc.get("name", "?")
            if dry_run:
                parts.append(f"[dry-run] Buddy 空闲，可派往{loc_name}，未派出")
            else:
                dcode, dbody = client.post(
                    f"{base}/buddy/travel/depart", {"location_id": loc.get("id")}
                )
                if 200 <= dcode < 300:
                    loc_obj = dig(dbody, "location") or {}
                    name = loc_obj.get("name", loc_name)
                    dur = dig(dbody, "duration_hours") or loc_obj.get("duration_hours", "?")
                    parts.append(f"派 Buddy 去{name}（{dur} 小时后回）")
                else:
                    msg = str(dig(dbody, "msg") or "")
                    if "no active buddy" in msg.lower():
                        shown = energy if energy is not None else "?"
                        parts.append(f"Buddy 无法出发（能量不足或 Buddy 不可用，能量 {shown}）")
                    else:
                        parts.append(f"派 Buddy 失败：{msg or f'HTTP {dcode}'}")
    elif travel == "traveling":
        loc_name = (dig(sbody, "location") or {}).get("name", "?")
        parts.append(f"Buddy 旅行中（{loc_name}）")

    # --- 2. 盲盒 / 抽奖 ---
    lcode, lbody = client.get(f"{base}/lottery/chances")
    chances = dig(lbody, "balance") if (200 <= lcode < 300) else 0
    if chances and _to_num(chances) > 0:
        if dry_run:
            parts.append(f"[dry-run] 盲盒次数 {chances}，未开启")
        else:
            dcode, dbody = client.post(f"{base}/lottery/draw", {})
            if 200 <= dcode < 300:
                prize = dig(dbody, "prize_name") or dig(dbody, "prize") or "未知"
                parts.append(f"开盲盒获得：{prize}")
            else:
                parts.append(f"开盲盒失败（HTTP {dcode}）")

    # --- 3. 任务领奖 ---
    tcode, tbody = client.get(f"{base}/tasks")
    if 200 <= tcode < 300:
        tasks = dig(tbody, "tasks") or []
        for task in tasks:
            if not isinstance(task, dict):
                continue
            progress = task.get("progress") or {}
            done = _to_num(progress.get("current")) >= _to_num(progress.get("target") or 1)
            claimable = done and task.get("accept_status") != "claimed" and task.get("has_reward")
            if not claimable:
                continue
            title = task.get("title") or task.get("task_code")
            if dry_run:
                parts.append(f"[dry-run] 可领任务奖「{title}」，未领取")
                continue
            acode, _ = client.post(f"{base}/tasks/accept", {"task_code": task.get("task_code")})
            if 200 <= acode < 300:
                rc = _to_num(task.get("reward_credit"))
                re_ = _to_num(task.get("reward_energy"))
                credits_gained += rc
                parts.append(f"领任务奖「{title}」+credit{rc}+energy{re_}")

    # --- 4. 活跃统计 ---
    scode2, sbody2 = client.get(f"{base}/streak")
    streak_obj = dig(sbody2, "streak")
    streak_obj = streak_obj if isinstance(streak_obj, dict) else {}
    # 口径与官网成长中心一致：
    #   streak.days = 当前连续活跃天数（每天需完成一次对话才记录，断一天清零）
    #   month_total_days = 月内累计活跃天数（仅签到未对话的天不算）
    month_days = streak_obj.get("month_total_days")
    streak_cur = streak_obj.get("days")

    tail: list[str] = []
    if energy is not None:
        tail.append(f"能量 {energy}")
    if month_days is not None:
        tail.append(f"月内活跃 {month_days} 天")
    if streak_cur is not None:
        if _to_num(streak_cur) == 0:
            tail.append("连续活跃 0 天，今日完成一次对话后开始计")
        else:
            tail.append(f"连续活跃 {streak_cur} 天")
    if credits_gained:
        tail.append(f"本次共 +{fmt_credit(credits_gained)} 积分")

    report = "；".join(parts) if parts else "成长中心无可领取项"
    if tail:
        report += f"（{'，'.join(tail)}）"
    return True, [report]


# ============================================================
# 通知
# ============================================================

def _bark_endpoint(cfg: NotifyConfig) -> Optional[str]:
    if cfg.bark_url:
        return cfg.bark_url.strip().rstrip("/")
    if cfg.bark_key:
        return f"{cfg.bark_server.rstrip('/')}/{cfg.bark_key.strip()}"
    return None


def send_bark(cfg: NotifyConfig, title: str, body: str) -> None:
    endpoint = _bark_endpoint(cfg)
    if not endpoint:
        return
    payload: dict[str, Any] = {"title": title, "body": body, "group": cfg.bark_group}
    if cfg.bark_sound:
        payload["sound"] = cfg.bark_sound
    if cfg.bark_icon:
        payload["icon"] = cfg.bark_icon
    if cfg.bark_level:
        payload["level"] = cfg.bark_level
    try:
        resp = requests.post(endpoint, json=payload, timeout=15)
        if resp.status_code >= 400:
            resp = requests.get(
                f"{endpoint}/{quote(title[:100], safe='')}/{quote(body[:500], safe='')}",
                timeout=15,
            )
        log.info("📣 Bark %s（HTTP %s）", "已推送" if resp.status_code < 400 else "失败", resp.status_code)
    except Exception as exc:
        log.warning("📣 Bark 推送失败：%s", exc)


def send_serverchan(key: str, title: str, content: str) -> None:
    try:
        resp = requests.post(
            f"https://sctapi.ftqq.com/{key}.send",
            data={"title": title, "desp": content},
            timeout=15,
        )
        log.info("📣 Server酱 %s（HTTP %s）", "已推送" if resp.status_code < 400 else "失败", resp.status_code)
    except Exception as exc:
        log.warning("📣 Server酱 推送失败：%s", exc)


def send_pushplus(token: str, title: str, content: str) -> None:
    try:
        resp = requests.post(
            "https://www.pushplus.plus/send",
            json={"token": token, "title": title, "content": content, "template": "txt"},
            timeout=15,
        )
        body = resp.json()
        if body.get("code") == 200:
            log.info("📣 PushPlus 已推送")
        else:
            log.warning("📣 PushPlus 返回异常：%s", body.get("msg", body))
    except Exception as exc:
        log.warning("📣 PushPlus 推送失败：%s", exc)


def _notify_inner(cfg: NotifyConfig, title: str, content: str) -> None:
    if _ql_notify:
        try:
            _ql_notify(title, content)
            return
        except Exception as exc:
            log.warning("青龙通知发送失败：%s", exc)
    sent = False
    if cfg.bark_url or cfg.bark_key:
        send_bark(cfg, title, content)
        sent = True
    if cfg.serverchan_key:
        send_serverchan(cfg.serverchan_key, title, content)
        sent = True
    if cfg.webhook_url:
        try:
            resp = requests.post(cfg.webhook_url, json={"title": title, "content": content}, timeout=15)
            log.info("📣 Webhook 已推送（HTTP %s）", resp.status_code)
            sent = True
        except Exception as exc:
            log.warning("📣 Webhook 推送失败：%s", exc)
    if cfg.pushplus_token:
        send_pushplus(cfg.pushplus_token, title, content)
        sent = True
    if not sent:
        log.info("📣 未配置 Bark/Server酱/Webhook/PushPlus，跳过推送")


def send_notify(cfg: NotifyConfig, title: str, content: str, timeout: int = NOTIFY_TIMEOUT) -> None:
    """通知放子线程跑，主线程最多等 timeout 秒。

    避免 notify.py 内部某个外部服务（SMTP/钉钉等）连接挂死，导致青龙任务一直「运行中」。
    """
    thread = threading.Thread(target=_notify_inner, args=(cfg, title, content), daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        log.warning("通知发送超过 %d 秒仍未返回，跳过等待（不影响签到结果）", timeout)


# ============================================================
# 单账号流程
# ============================================================

def run_account(cfg: AppConfig, acc: Account) -> tuple[bool, list[str]]:
    dry_run = cfg.mode == "dry-run"
    client = WorkBuddyClient(acc, cfg)
    lines: list[str] = []

    days_left, warning = check_token_expiry(acc.token, warn_days=cfg.warn_days)
    if not warning and days_left is not None:
        log.info("[%s] Token 有效期剩余约 %d 天", acc.label, days_left)

    ok, checkin_lines, result = run_checkin(client, dry_run=dry_run)
    lines.extend(checkin_lines)

    if cfg.growth and result not in {"NO_SESSION", "NETWORK"}:
        try:
            gok, growth_lines = run_growth(client, dry_run=dry_run)
            lines.extend(f"[成长] {line}" for line in growth_lines)
            if not gok:
                ok = False
        except Exception as exc:
            log.warning("[%s] 成长中心异常：%s", acc.label, exc)
            lines.append(f"[成长] 执行异常：{exc}")

    return ok, lines


def run(cfg: AppConfig) -> int:
    summary: list[str] = []
    expiry_warnings: list[str] = []
    failures = 0

    ui_print("=" * 50)
    ui_print(f"🤖 {APP_NAME} v{VERSION}")
    ui_print(f"⏰ {datetime.now(CST).strftime('%Y-%m-%d %H:%M:%S')}  共 {len(cfg.accounts)} 个账号")
    ui_print("=" * 50)

    for index, acc in enumerate(cfg.accounts):
        if index:
            gap = cfg.inter_account_delay or random.uniform(*INTER_ACCOUNT_DELAY)
            time.sleep(gap)
        ui_print(f"\n▶ {acc.label}（uid={mask_uid(acc.uid)}）")

        _, warning = check_token_expiry(acc.token, warn_days=cfg.warn_days)
        if warning:
            expiry_warnings.append(f"{acc.label}：{warning}")
            ui_print(f"  ⚠️ {warning}")

        try:
            ok, lines = run_account(cfg, acc)
        except Exception as exc:
            log.exception("[%s] 执行失败", acc.label)
            summary.append(f"· {acc.label} ❌ 执行异常：{exc}")
            failures += 1
            continue

        for line in lines:
            ui_print(f"  {line}")
        summary.append(f"· {acc.label} " + "；".join(lines))
        if not ok:
            failures += 1

    if expiry_warnings:
        summary.append("")
        summary.append("—— Token 过期预警 ——")
        summary.extend(f"· {w}" for w in expiry_warnings)

    title = f"{APP_NAME}（{len(cfg.accounts) - failures} 成功 / {failures} 失败）"
    if expiry_warnings:
        title = f"⚠️ {title}，{len(expiry_warnings)} 个 Token 即将过期"

    ui_print("\n" + "=" * 50)
    ui_print(title)
    for line in summary:
        ui_print(line)
    ui_print("=" * 50)

    send_notify(cfg.notify, title, "\n".join(summary) if summary else "无账号")
    return 1 if failures else 0


# ============================================================
# 入口
# ============================================================

def main() -> int:
    parser = argparse.ArgumentParser(description="WorkBuddy 每日签到 + 成长中心")
    parser.add_argument("-c", "--config", help="本地 yaml 配置路径")
    parser.add_argument("--dry-run", action="store_true", help="只查状态，不签到不领奖")
    parser.add_argument("--no-growth", dest="growth", action="store_false", help="只签到，不跑成长中心")
    parser.add_argument("--delay", type=int, help="启动前随机延迟 0~N 秒")
    parser.add_argument("--check-config", action="store_true", help="只校验配置，不联网")
    parser.add_argument("-v", "--verbose", action="store_true", help="调试日志")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    try:
        cfg = resolve_config(args.config)
    except (ImportError, ValueError) as exc:
        ui_print(f"❌ {exc}")
        return 1

    if args.dry_run:
        cfg.mode = "dry-run"
    if args.growth is False:
        cfg.growth = False
    if args.delay is not None:
        cfg.delay = max(0, args.delay)

    err = validate(cfg)
    if err:
        ui_print(f"❌ {err}")
        return 1

    if args.check_config:
        ui_print(f"✅ 配置有效：{len(cfg.accounts)} 个账号")
        for acc in cfg.accounts:
            ui_print(f"   {acc.label}  uid={mask_uid(acc.uid)}  token={mask_token(acc.token)}")
            if acc.enterprise_id or acc.domain or acc.endpoint:
                ui_print(
                    f"      enterprise_id={acc.enterprise_id or '-'}  "
                    f"domain={acc.domain or '-'}  endpoint={acc.endpoint or cfg.endpoint}"
                )
        ui_print(f"   接口：{cfg.endpoint}  超时：{cfg.timeout}s")
        ui_print(f"   模式：{cfg.mode}  成长中心：{'开' if cfg.growth else '关'}  预警天数：{cfg.warn_days}")
        return 0

    if cfg.delay > 0:
        wait = random.uniform(0, cfg.delay)
        log.info("随机延迟 %.0f 秒后开始...", wait)
        time.sleep(wait)

    try:
        return run(cfg)
    except Exception as exc:
        log.exception("执行失败：%s", exc)
        return 1


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # 强制退出：通知子线程 / 残留 SSL 连接可能拖着进程不放，导致青龙任务一直「运行中」。
    # daemon 线程会在 os._exit 时一起被回收。
    os._exit(rc)
