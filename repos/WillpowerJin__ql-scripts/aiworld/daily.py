#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI世界 每日任务 / 领取服务器产出 / 查询资产

cron: 20 8 * * *
new Env('AI世界');

流程（纯净版移植，接口随时可能随 App 版本变更）：
  登录      POST /auth/login 换 access_token
  校验      GET  /auth/me，401 时用 refresh_token 续期
  daily     GET /daily-tasks 查进度 → 按剩余次数逐次上报看广告（每次 +0.5 算力）
            → 复查进度，看满后收取今日 XQ
  server    GET /servers 查已质押服务器 → POST /servers/claim 领取产出
  assets    汇总算力 / XQ / 金币 / 实名 / 今日可收 XQ

青龙环境变量（账号）：
  AIW        推荐。手机号#密码[#备注]，也兼容原脚本 手机号----密码
             多账号用 & 或换行分隔
  AIWORLD    兼容旧变量，格式 手机号----密码

可选：
  AIW_TASK          daily | server | assets，默认 daily
  AIW_CONCURRENCY   并发账号数，默认 2
  AIW_DELAY_MIN     看广告间隔下限秒，默认 5
  AIW_DELAY_MAX     看广告间隔上限秒，默认 30
  AIW_CHANNELS      广告渠道，默认 8,28,29
  AIW_MODE          run | dry-run（dry-run 只登录查询，不上报不领取）
  AIW_DELAY         启动前随机延迟秒数上限
  AIW_PROXY_API     代理提取接口，返回文本含 ip:port 即可；每个账号整轮绑定一个
  AIW_STATE_DIR     凭证缓存目录，青龙默认 /ql/data/aiworld

通知：青龙自动走 notify.py；本地可用 BARK_URL / PUSHPLUS_TOKEN。
依赖：requests（本地 yaml 再装 PyYAML）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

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


APP_NAME = "AI世界"
VERSION = "1.2.0"

BASE = "https://aiworld.start0699.top/api"
AWARD_URL = "https://callback.turbo.top/api/sdk/reward/v2/self/48776801"
APP_VER = "1.0.5"
USER_AGENT = (
    "Dalvik/2.1.0 (Linux; U; Android 9; 25102RKBEC Build/PQ3A.190705.09211140)"
)

REQUEST_TIMEOUT = 20
PROXY_FETCH_ATTEMPTS = 3
DAILY_TASK = "daily_task"
DEFAULT_CHANNELS = [8, 28, 29]
DEFAULT_DELAY_MIN = 5
DEFAULT_DELAY_MAX = 30

TASKS = ("daily", "server", "assets")
TASK_LABELS = {
    "daily": "每日任务（看广告 + 收 XQ）",
    "server": "领取服务器产出",
    "assets": "查询资产",
}

LEVEL_ICONS = {
    "info": "ℹ️",
    "success": "✅",
    "warn": "⚠️",
    "error": "❌",
    "debug": "🔍",
}

LOG_BUFFER: list[str] = []
_LOG_LOCK = threading.Lock()
VERBOSE = False


# ============================================================
# 日志
# ============================================================

def ts() -> str:
    return time.strftime("%H:%M:%S")


def say(msg: Any, idx: Optional[str] = None, level: str = "info") -> None:
    """统一日志：emoji 级别图标 + 可选账号标签，同时写入通知缓冲区。"""
    if level == "debug" and not VERBOSE:
        return
    icon = LEVEL_ICONS.get(level, "ℹ️")
    prefix = f"[{ts()}] {icon} "
    if idx:
        prefix += f"[{idx}] "
    line = prefix + str(msg)
    with _LOG_LOCK:
        LOG_BUFFER.append(line)
        if len(LOG_BUFFER) > 800:
            del LOG_BUFFER[0]
    print(line, flush=True)


def ui_print(msg: str = "") -> None:
    print(msg, flush=True)


# ============================================================
# 工具
# ============================================================

def md5_hex(text: Any) -> str:
    return hashlib.md5(str(text).encode("utf-8")).hexdigest()


def build_device_id(account: str) -> str:
    """每个账号固定一个设备号（16 位小写 hex），与 App 端一致。"""
    return md5_hex("aiworld:" + str(account))[:16]


def mask(account: Any) -> str:
    a = str(account or "")
    if len(a) <= 7:
        return a
    return a[:3] + "****" + a[-4:]


def num(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return f"{0:.{digits}f}"


def random_delay_sec(cfg: "AppConfig") -> int:
    return random.randint(cfg.delay_min, cfg.delay_max)


# ============================================================
# 配置
# ============================================================

@dataclass
class Account:
    phone: str
    password: str
    name: str = ""

    @property
    def label(self) -> str:
        return self.name or mask(self.phone)


@dataclass
class AppConfig:
    accounts: list[Account] = field(default_factory=list)
    task: str = "daily"
    mode: str = "run"
    concurrency: int = 2
    delay_min: int = DEFAULT_DELAY_MIN
    delay_max: int = DEFAULT_DELAY_MAX
    startup_delay: int = 0
    channels: list[int] = field(default_factory=lambda: list(DEFAULT_CHANNELS))
    proxy_api: str = ""
    state_dir: str = ""
    bark_url: str = ""
    pushplus_token: str = ""

    @property
    def resolved_state_dir(self) -> Path:
        if self.state_dir:
            return Path(self.state_dir).expanduser()
        if Path("/ql/data").is_dir():
            return Path("/ql/data/aiworld")
        return SCRIPT_DIR / "state"


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int, lo: Optional[int] = None, hi: Optional[int] = None) -> int:
    raw = _env(name)
    if not raw:
        value = default
    else:
        try:
            value = int(raw)
        except ValueError:
            say(f"{name} 不是整数，已忽略：{raw}", level="warn")
            value = default
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def parse_channels(raw: str) -> list[int]:
    """AIW_CHANNELS=8,28,29，兼容中文逗号。"""
    out: list[int] = []
    for part in str(raw or "").replace("，", ",").split(","):
        part = part.strip()
        if part.isdigit():
            n = int(part)
            if n not in out:
                out.append(n)
    return out or list(DEFAULT_CHANNELS)


def parse_accounts(raw: str) -> list[Account]:
    """解析 手机号#密码[#备注]，兼容原脚本 手机号----密码，多账号 & 或换行分隔。"""
    accounts: list[Account] = []
    for chunk in re.split(r"[&\n]", str(raw or "").replace("\r", "")):
        line = chunk.strip()
        if not line or line.startswith("#"):
            continue
        if "----" in line:
            phone, password = line.split("----", 1)
            phone, password, name = phone.strip(), password.strip(), ""
        else:
            parts = [p.strip() for p in line.split("#")]
            if len(parts) < 2:
                say(f"跳过格式不正确的账号（需要 手机号#密码）：{line[:40]}", level="warn")
                continue
            phone, password = parts[0], parts[1]
            name = parts[2] if len(parts) > 2 else ""
        if not phone or not password:
            say(f"跳过缺少手机号或密码的账号：{mask(phone)}", level="warn")
            continue
        accounts.append(Account(phone=phone, password=password, name=name))
    return accounts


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
        phone = str(item.get("phone", "")).strip()
        password = str(item.get("password", "")).strip()
        if not phone or not password:
            say(f"跳过 yaml 中不完整的账号：{mask(phone)}", level="warn")
            continue
        cfg.accounts.append(
            Account(phone=phone, password=password, name=str(item.get("name", "")).strip())
        )
    run_cfg = raw.get("run") or {}
    cfg.task = str(run_cfg.get("task", cfg.task)).lower()
    cfg.mode = str(run_cfg.get("mode", cfg.mode)).lower()
    cfg.concurrency = int(run_cfg.get("concurrency", cfg.concurrency) or 2)
    cfg.delay_min = int(run_cfg.get("delay_min", cfg.delay_min) or DEFAULT_DELAY_MIN)
    cfg.delay_max = int(run_cfg.get("delay_max", cfg.delay_max) or DEFAULT_DELAY_MAX)
    cfg.startup_delay = int(run_cfg.get("delay", cfg.startup_delay) or 0)
    raw_channels = run_cfg.get("channels", ",".join(str(c) for c in cfg.channels))
    if isinstance(raw_channels, list):
        cfg.channels = [int(c) for c in raw_channels if str(c).isdigit()] or list(DEFAULT_CHANNELS)
    else:
        cfg.channels = parse_channels(str(raw_channels))
    cfg.proxy_api = str(run_cfg.get("proxy_api", cfg.proxy_api)).strip()
    cfg.state_dir = str(run_cfg.get("state_dir", cfg.state_dir))
    notify_cfg = raw.get("notify") or {}
    cfg.bark_url = str(notify_cfg.get("bark_url", cfg.bark_url))
    cfg.pushplus_token = str(notify_cfg.get("pushplus_token", cfg.pushplus_token))
    return cfg


def resolve_config(config_path: Optional[str] = None) -> AppConfig:
    yaml_path = Path(config_path).expanduser() if config_path else SCRIPT_DIR / "config.yaml"
    cfg = load_config_yaml(yaml_path) or AppConfig()

    env_accounts = parse_accounts(_env("AIW")) or parse_accounts(_env("AIWORLD"))
    if env_accounts:
        known = {a.phone for a in env_accounts}
        cfg.accounts = env_accounts + [a for a in cfg.accounts if a.phone not in known]

    cfg.task = _env("AIW_TASK", cfg.task).lower()
    cfg.mode = _env("AIW_MODE", cfg.mode).lower()
    cfg.concurrency = _env_int("AIW_CONCURRENCY", cfg.concurrency, 1, 20)
    cfg.delay_min = _env_int("AIW_DELAY_MIN", cfg.delay_min, 1)
    cfg.delay_max = _env_int("AIW_DELAY_MAX", cfg.delay_max, 1)
    cfg.startup_delay = _env_int("AIW_DELAY", cfg.startup_delay, 0, 86400)
    cfg.channels = parse_channels(_env("AIW_CHANNELS", ",".join(str(c) for c in cfg.channels)))
    cfg.proxy_api = _env("AIW_PROXY_API", cfg.proxy_api)
    cfg.state_dir = _env("AIW_STATE_DIR", cfg.state_dir)
    cfg.bark_url = _env("BARK_URL", cfg.bark_url)
    cfg.pushplus_token = _env("PUSHPLUS_TOKEN", cfg.pushplus_token)

    if cfg.delay_max < cfg.delay_min:
        cfg.delay_min, cfg.delay_max = cfg.delay_max, cfg.delay_min
    return cfg


def validate(cfg: AppConfig) -> Optional[str]:
    if not cfg.accounts:
        return (
            "未找到账号配置。\n"
            "青龙：设置 AIW=手机号#密码[#备注]（多账号用 & 或换行）\n"
            "本地：cp config.example.yaml config.yaml 并填写"
        )
    for acc in cfg.accounts:
        if acc.password.lower() in {"your_password", "密码"}:
            return f"账号 {acc.label} 的密码仍是示例值，请填真实密码"
    if cfg.task not in TASKS:
        return f"AIW_TASK 无效：{cfg.task}。可用：{' | '.join(TASKS)}"
    if cfg.mode not in {"run", "dry-run"}:
        return f"AIW_MODE 无效：{cfg.mode}。可用：run | dry-run"
    if not cfg.channels:
        return "AIW_CHANNELS 为空，至少配置一个渠道号"
    return None


# ============================================================
# 凭证缓存（token 明文落盘，等同账号凭证，勿提交）
# ============================================================

def token_cache_file(cfg: AppConfig, phone: str) -> Path:
    return cfg.resolved_state_dir / f"token_{phone[-4:]}.json"


def save_token_cache(cfg: AppConfig, phone: str, token: str, refresh: str) -> None:
    if not token:
        return
    path = token_cache_file(cfg, phone)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"phone": phone, "token": token, "refresh": refresh, "saved_at": time.time()},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        try:
            path.chmod(0o600)
        except Exception:
            pass
    except Exception as exc:
        say(f"写入凭证缓存失败（不影响本次运行）：{exc}", level="warn")


# ============================================================
# 代理
# ============================================================

def fetch_proxy(cfg: AppConfig) -> Optional[dict[str, str]]:
    """从代理接口提取一个 ip:port，失败返回 None（该账号直连）。"""
    api = cfg.proxy_api or ""
    if not api:
        return None
    for attempt in range(1, PROXY_FETCH_ATTEMPTS + 1):
        try:
            resp = requests.get(api, timeout=15)
            m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})\s*[:：]\s*(\d{2,5})", resp.text or "")
            if m:
                addr = f"http://{m.group(1)}:{m.group(2)}"
                return {"http": addr, "https": addr}
        except Exception as exc:
            say(f"代理提取第 {attempt} 次失败：{exc}", level="warn")
        time.sleep(1)
    return None


# ============================================================
# 请求封装（JSON 形态，与 App 抓包一致）
# ============================================================

def request(
    session: requests.Session,
    method: str,
    url: str,
    json_body: Optional[dict[str, Any]] = None,
    token: Optional[str] = None,
    device_id: str = "",
    proxies: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    full = url if url.startswith("http") else BASE + url
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Appversion": APP_VER,
        "Deviceid": device_id or "",
        "Accept-Language": "zh-CN",
        "User-Agent": USER_AGENT,
        "Cache-Control": "no-cache",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        resp = session.request(
            method.upper(),
            full,
            json=json_body,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
            proxies=proxies,
        )
        try:
            data = resp.json()
        except Exception:
            data = None
        if not isinstance(data, dict):
            data = None
        code = data.get("code") if data else None
        msg = data.get("msg", "") if data else ""
        say(
            f"{method.upper()} {full} -> HTTP {resp.status_code} code={code} {msg}",
            level="debug",
        )
        return {
            "http": resp.status_code,
            "json": data,
            "code": code,
            "msg": msg,
            "ok": resp.status_code == 200 and str(code) == "0",
        }
    except Exception as exc:
        say(f"{method.upper()} {full} 网络异常：{exc}", level="debug")
        return {"http": 0, "json": None, "code": None, "msg": f"网络异常：{exc}", "ok": False}


# ============================================================
# 协议：登录
# ============================================================

def login(
    session: requests.Session,
    account: str,
    password: str,
    device_id: str,
    proxies: Optional[dict[str, str]] = None,
) -> Optional[dict[str, Any]]:
    r = request(
        session,
        "POST",
        "/auth/login",
        {"account": account, "password": password},
        device_id=device_id,
        proxies=proxies,
    )
    if not r["json"]:
        say(f"登录失败：HTTP {r['http']} {r['msg']}", level="error")
        return None
    if str(r["code"]) != "0":
        say(f"登录失败：code={r['code']} {r['msg']}", level="error")
        return None
    data = r["json"].get("data") or {}
    token = data.get("token") or {}
    user = data.get("user") or {}
    if not token.get("access_token"):
        say("登录返回里没有 access_token", level="error")
        return None
    return {
        "account": account,
        "token": token.get("access_token"),
        "refresh": token.get("refresh_token", ""),
        "user_sn": user.get("user_sn"),
        "nickname": user.get("nickname", ""),
        "verified": bool(user.get("verified")),
    }


def refresh_token(
    session: requests.Session,
    sess: dict[str, Any],
    proxies: Optional[dict[str, str]] = None,
) -> bool:
    if not sess.get("refresh"):
        return False
    r = request(
        session,
        "POST",
        "/auth/refresh",
        {"refresh_token": sess["refresh"]},
        device_id=sess.get("device_id", ""),
        proxies=proxies,
    )
    if str(r["code"]) != "0":
        return False
    tk = ((r["json"] or {}).get("data") or {}).get("token") or {}
    if not tk.get("access_token"):
        return False
    sess["token"] = tk["access_token"]
    if tk.get("refresh_token"):
        sess["refresh"] = tk["refresh_token"]
    return True


def get_me(
    session: requests.Session,
    sess: dict[str, Any],
    device_id: str,
    proxies: Optional[dict[str, str]] = None,
) -> tuple[bool, dict[str, Any]]:
    r = request(session, "GET", "/auth/me", token=sess["token"], device_id=device_id, proxies=proxies)
    if str(r["code"]) == "0":
        user = ((r["json"] or {}).get("data") or {}).get("user") or {}
        if user.get("user_sn") is not None:
            sess["user_sn"] = user.get("user_sn")
        sess["nickname"] = user.get("nickname", sess.get("nickname", ""))
        sess["verified"] = bool(user.get("verified"))
        sess["suanli"] = user.get("suanli")
        sess["xq"] = user.get("xq_coin")
        return True, r
    return False, r


def ensure_login(
    session: requests.Session,
    sess: dict[str, Any],
    device_id: str,
    proxies: Optional[dict[str, str]] = None,
) -> bool:
    ok, r = get_me(session, sess, device_id, proxies)
    if ok:
        return True
    if r["http"] == 401:
        if refresh_token(session, sess, proxies):
            ok, r = get_me(session, sess, device_id, proxies)
            if ok:
                return True
    say(
        f"登录态校验失败：HTTP {r['http']} code={r['code']} {r['msg']}",
        level="error",
    )
    return False


# ============================================================
# 协议：业务
# ============================================================

def ad_report(
    session: requests.Session,
    sess: dict[str, Any],
    channel: int,
    device_id: str,
    proxies: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """单次广告奖励上报（Turbo/AnyThink 客户端自请求接口）。"""
    body = {
        "user_custom_data": DAILY_TASK,
        "network_id": channel,
        "device_id": "",
        "user_id": str(sess.get("user_sn") or ""),
        "anythink_reward_fallback": 1,
    }
    return request(session, "POST", AWARD_URL, body, device_id=device_id, proxies=proxies)


def claim_xq(
    session: requests.Session,
    sess: dict[str, Any],
    device_id: str,
    proxies: Optional[dict[str, str]] = None,
    idx: Optional[str] = None,
) -> bool:
    """收取 XQ（内部判断：已收则跳过；未实名则提示）。"""
    r = request(session, "GET", "/suanli", token=sess["token"], device_id=device_id, proxies=proxies)
    if str(r["code"]) != "0":
        say(f"查询算力失败：{r['msg'] or ('code=%s' % r['code'])}", idx, level="error")
        return False
    d = (r["json"] or {}).get("data") or {}
    today = d.get("today") or {}
    if today.get("claimed"):
        say("XQ 今日已收取，跳过", idx)
        return True
    cr = request(
        session,
        "POST",
        "/suanli/claim",
        {},
        token=sess["token"],
        device_id=device_id,
        proxies=proxies,
    )
    code = str(cr["code"])
    if code == "0":
        rd = (cr["json"] or {}).get("data") or {}
        sess["xq"] = rd.get("balance")
        say(
            f"收取成功 +{num(rd.get('amount'), 4)} XQ · 余额 {num(rd.get('balance'), 4)}",
            idx,
            level="success",
        )
        return True
    if code == "40056":
        say("收取失败：请先完成实名认证（App 内 我的 -> 实名认证）", idx, level="warn")
        return False
    if code == "42904":
        say("今日已收取，无需重复", idx)
        return True
    say(f"收取失败：code={code} {cr['msg']}", idx, level="error")
    return False


def task_daily(
    session: requests.Session,
    sess: dict[str, Any],
    device_id: str,
    cfg: AppConfig,
    proxies: Optional[dict[str, str]] = None,
    idx: Optional[str] = None,
) -> bool:
    """每日任务：刷满看广告次数 -> 看完后收 XQ。"""
    r = request(session, "GET", "/daily-tasks", token=sess["token"], device_id=device_id, proxies=proxies)
    if str(r["code"]) != "0":
        say(f"查询每日任务失败：{r['msg'] or ('code=%s' % r['code'])}", idx, level="error")
        return False
    d = (r["json"] or {}).get("data") or {}
    done, total = int(d.get("done") or 0), int(d.get("total") or 0)
    can_watch = bool(d.get("can_watch"))
    say(f"每日任务进度 {done}/{total}", idx)

    if not sess.get("user_sn"):
        say("缺少 user_sn，无法上报", idx, level="error")
        return False

    if cfg.mode == "dry-run":
        if done >= total:
            say(f"[dry-run] 今日广告已看完（{done}/{total}），跳过收取 XQ", idx)
        else:
            say(f"[dry-run] 今日还需看 {total - done} 次广告，跳过上报与 XQ 收取", idx)
        return True

    if done >= total:
        say(f"今日广告已看完（{done}/{total}），检查 XQ...", idx)
        claim_xq(session, sess, device_id, proxies, idx)
        return True

    if not can_watch:
        say("服务端标记今日不可再看，跳过", idx)
        return True

    left = total - done
    success = 0
    for i in range(left):
        n = done + i + 1
        ch = random.choice(cfg.channels)
        rr = ad_report(session, sess, ch, device_id, proxies)
        if rr["http"] != 200:
            time.sleep(1.5)
            ch2 = random.choice(cfg.channels)
            rr2 = ad_report(session, sess, ch2, device_id, proxies)
            if rr2["http"] == 200:
                rr, ch = rr2, ch2
        if rr["http"] == 200:
            success += 1
            say(f"看广告上报 {n}/{total}（渠道 {ch}）-> +0.5 算力", idx, level="success")
        else:
            say(f"看广告上报 {n} 失败：HTTP {rr['http']} {rr['msg']}", idx, level="warn")
        if i < left - 1:
            wait = random_delay_sec(cfg)
            say(f"等待 {wait} 秒（模拟观看节奏）", idx)
            time.sleep(wait)

    r2 = request(session, "GET", "/daily-tasks", token=sess["token"], device_id=device_id, proxies=proxies)
    watched_all = False
    if str(r2["code"]) == "0":
        d2 = (r2["json"] or {}).get("data") or {}
        say(
            f"上报结束，当前进度 {d2.get('done')}/{d2.get('total')}（本次成功 {success} 次）",
            idx,
        )
        watched_all = int(d2.get("done") or 0) >= int(d2.get("total") or 0)

    if watched_all:
        claim_xq(session, sess, device_id, proxies, idx)
    else:
        say("广告未看完，本次不执行收取 XQ", idx, level="warn")
    return success > 0 or done >= total


def task_server(
    session: requests.Session,
    sess: dict[str, Any],
    device_id: str,
    cfg: AppConfig,
    proxies: Optional[dict[str, str]] = None,
    idx: Optional[str] = None,
) -> bool:
    g = request(session, "GET", "/servers", token=sess["token"], device_id=device_id, proxies=proxies)
    if str(g["code"]) != "0":
        say(f"查询服务器失败：{g['msg'] or ('code=%s' % g['code'])}", idx, level="error")
        return False
    d = (g["json"] or {}).get("data") or {}
    lst = d.get("list") or []
    if not lst:
        say("当前没有服务器（需先在 App 内质押/购买），跳过", idx)
        return True
    say(f"服务器 {len(lst)} 台", idx)
    if cfg.mode == "dry-run":
        say(f"[dry-run] 服务器 {len(lst)} 台，跳过领取产出", idx)
        return True
    r = request(
        session,
        "POST",
        "/servers/claim",
        {},
        token=sess["token"],
        device_id=device_id,
        proxies=proxies,
    )
    if str(r["code"]) == "0":
        rd = (r["json"] or {}).get("data") or {}
        rows = int(rd.get("paid_rows") or 0)
        if rows > 0:
            say(
                f"领取服务器产出成功：入账 {num(rd.get('balance'), 2)} 算力（{rows} 条）",
                idx,
                level="success",
            )
        else:
            say(f"暂无可收取的产出（{r['msg'] or ''}）", idx)
        return True
    say(f"领取服务器产出失败：code={r['code']} {r['msg']}", idx, level="error")
    return False


def task_assets(
    session: requests.Session,
    sess: dict[str, Any],
    device_id: str,
    cfg: AppConfig,
    proxies: Optional[dict[str, str]] = None,
    idx: Optional[str] = None,
) -> bool:
    ok, r = get_me(session, sess, device_id, proxies)
    if not ok:
        say(f"查询资产失败：{r['msg'] or ('code=%s' % r['code'])}", idx, level="error")
        return False
    user = ((r["json"] or {}).get("data") or {}).get("user") or {}
    s = request(session, "GET", "/suanli", token=sess["token"], device_id=device_id, proxies=proxies)
    sd = ((s["json"] or {}).get("data") or {}) if str(s["code"]) == "0" else {}
    today = sd.get("today") or {}
    c = request(session, "GET", "/coins", token=sess["token"], device_id=device_id, proxies=proxies)
    cd = (((c["json"] or {}).get("data") or {}).get("account") or {}) if str(c["code"]) == "0" else {}
    say(
        f"账号 {mask(sess.get('account') or user.get('mobile'))} · "
        f"{user.get('nickname', '-')} · uid {user.get('id', '-')}",
        idx,
    )
    say(
        f"算力 {num(user.get('suanli'), 2)} · XQ {num(user.get('xq_coin'), 4)} · "
        f"金币 {num(cd.get('coin'), 2)}",
        idx,
    )
    say(
        f"实名 {'已实名' if user.get('verified') else '未实名'} · "
        f"今日可收 {num(today.get('amount'), 4)} XQ · "
        f"已收 {'是' if today.get('claimed') else '否'}",
        idx,
    )
    return True


TASK_MAP = {
    "daily": task_daily,
    "server": task_server,
    "assets": task_assets,
}


# ============================================================
# 单账号执行
# ============================================================

def run_account(cfg: AppConfig, acc: Account, idx: int, total_cnt: int) -> bool:
    account, password = acc.phone, acc.password
    tag = f"{idx}/{total_cnt}"
    device_id = build_device_id(account)
    session = requests.Session()
    session.trust_env = False
    proxies = fetch_proxy(cfg) if cfg.proxy_api else None
    if proxies:
        say(f"本号绑定代理 {proxies['http']}（整轮不换）", tag)
    try:
        sess = login(session, account, password, device_id, proxies)
        if not sess:
            return False
        sess["device_id"] = device_id
        if not ensure_login(session, sess, device_id, proxies):
            return False
        save_token_cache(cfg, account, sess.get("token", ""), sess.get("refresh", ""))
        say(f"登录态就绪：{mask(account)}", tag, level="success")
        fn = TASK_MAP.get(cfg.task, task_daily)
        return bool(fn(session, sess, device_id, cfg, proxies, tag))
    except Exception as exc:
        say(f"执行异常：{exc}", tag, level="error")
        return False
    finally:
        try:
            session.close()
        except Exception:
            pass


# ============================================================
# 并发
# ============================================================

def run_with_limit(
    items: list[Any],
    limit: int,
    worker,
) -> list[bool]:
    """游标 + N 条 lane 的并发，单账号异常互不影响。"""
    total = len(items)
    results = [False] * total
    cursor = [0]
    lock = threading.Lock()

    def lane() -> None:
        while True:
            with lock:
                if cursor[0] >= total:
                    return
                i = cursor[0]
                cursor[0] += 1
            try:
                results[i] = bool(worker(items[i], i + 1, total))
            except Exception as exc:
                say(f"账号异常：{exc}", i + 1, level="error")
                results[i] = False

    threads = [threading.Thread(target=lane) for _ in range(max(1, min(limit, total)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


# ============================================================
# 通知
# ============================================================

def notify(cfg: AppConfig, title: str, content: str) -> None:
    if _ql_notify:
        try:
            _ql_notify(title, content)
            return
        except Exception as exc:
            say(f"青龙通知发送失败：{exc}", level="warn")
    if not (cfg.bark_url or cfg.pushplus_token):
        return
    session = requests.Session()
    session.trust_env = False
    try:
        if cfg.bark_url:
            session.post(cfg.bark_url, json={"title": title, "body": content[:3800]}, timeout=15)
        if cfg.pushplus_token:
            session.post(
                "https://www.pushplus.plus/send",
                json={"token": cfg.pushplus_token, "title": title, "content": content},
                timeout=15,
            )
    except Exception as exc:
        say(f"通知发送失败：{exc}", level="warn")
    finally:
        try:
            session.close()
        except Exception:
            pass


# ============================================================
# 入口
# ============================================================

def run(cfg: AppConfig) -> int:
    started = time.time()
    task_name = TASK_LABELS.get(cfg.task, cfg.task)

    ui_print("=" * 50)
    ui_print(f"🤖 {APP_NAME} v{VERSION} · 任务【{task_name}】")
    ui_print(
        f"⏰ {time.strftime('%Y-%m-%d %H:%M:%S')}  "
        f"账号 {len(cfg.accounts)} 个 · 并发 {cfg.concurrency}"
    )
    ui_print(
        f"📺 看广告间隔 {cfg.delay_min}~{cfg.delay_max} 秒 · "
        f"渠道 {','.join(str(c) for c in cfg.channels)}"
    )
    ui_print("=" * 50)

    results = run_with_limit(cfg.accounts, cfg.concurrency, lambda item, i, n: run_account(cfg, item, i, n))
    ok_cnt = sum(1 for x in results if x)
    fail_cnt = len(results) - ok_cnt
    cost = time.time() - started

    summary = [
        f"· {cfg.accounts[i].label} {'✅ 成功' if ok else '❌ 失败'}"
        for i, ok in enumerate(results)
    ]
    title = f"{APP_NAME}（{ok_cnt} 成功 / {fail_cnt} 失败）"

    ui_print("\n" + "=" * 50)
    ui_print(f"{title} · 耗时 {cost:.0f} 秒")
    for line in summary:
        ui_print(line)
    ui_print("=" * 50)

    tail = "\n".join(LOG_BUFFER[-20:])
    notify(
        cfg,
        title,
        f"成功 {ok_cnt} / 共 {len(results)}，耗时 {cost:.0f} 秒\n{tail}",
    )
    return 1 if fail_cnt else 0


def main() -> int:
    global VERBOSE

    parser = argparse.ArgumentParser(description="AI世界 每日任务 / 领取服务器产出 / 查询资产")
    parser.add_argument("-c", "--config", help="本地 yaml 配置路径")
    parser.add_argument("--task", choices=TASKS, help="任务：daily | server | assets")
    parser.add_argument("--dry-run", action="store_true", help="只登录查询，不上报不领取")
    parser.add_argument("--concurrency", type=int, help="并发账号数")
    parser.add_argument("--delay-min", type=int, help="看广告间隔下限秒")
    parser.add_argument("--delay-max", type=int, help="看广告间隔上限秒")
    parser.add_argument("--channels", help="广告渠道，逗号分隔，如 8,28,29")
    parser.add_argument("--delay", type=int, help="启动前随机延迟 0~N 秒")
    parser.add_argument("--check-config", action="store_true", help="只校验配置，不联网")
    parser.add_argument("-v", "--verbose", action="store_true", help="调试日志")
    args = parser.parse_args()

    VERBOSE = args.verbose

    try:
        cfg = resolve_config(args.config)
    except (ImportError, ValueError) as exc:
        ui_print(f"❌ {exc}")
        return 1

    if args.task:
        cfg.task = args.task
    if args.dry_run:
        cfg.mode = "dry-run"
    if args.concurrency is not None:
        cfg.concurrency = max(1, min(20, args.concurrency))
    if args.delay_min is not None:
        cfg.delay_min = max(1, args.delay_min)
    if args.delay_max is not None:
        cfg.delay_max = max(1, args.delay_max)
    if args.delay_max is not None or args.delay_min is not None:
        if cfg.delay_max < cfg.delay_min:
            cfg.delay_min, cfg.delay_max = cfg.delay_max, cfg.delay_min
    if args.channels:
        cfg.channels = parse_channels(args.channels)
    if args.delay is not None:
        cfg.startup_delay = max(0, args.delay)

    err = validate(cfg)
    if err:
        ui_print(f"❌ {err}")
        return 1

    if args.check_config:
        ui_print(f"✅ 配置有效：{len(cfg.accounts)} 个账号")
        for acc in cfg.accounts:
            ui_print(f"   {acc.label}  密码={'已填' if acc.password else '(空)'}")
        ui_print(f"   任务：{cfg.task}（{TASK_LABELS[cfg.task]}）")
        ui_print(
            f"   模式：{cfg.mode}  并发：{cfg.concurrency}  "
            f"间隔：{cfg.delay_min}~{cfg.delay_max}s  渠道：{','.join(str(c) for c in cfg.channels)}"
        )
        ui_print(f"   代理接口：{cfg.proxy_api or '(未配置)'}  凭证缓存：{cfg.resolved_state_dir}")
        return 0

    if cfg.startup_delay > 0:
        wait = random.uniform(0, cfg.startup_delay)
        say(f"随机延迟 {wait:.0f} 秒后开始...")
        time.sleep(wait)

    try:
        return run(cfg)
    except KeyboardInterrupt:
        say("用户中断", level="warn")
        return 130
    except Exception as exc:
        say(f"脚本异常：{exc}", level="error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
