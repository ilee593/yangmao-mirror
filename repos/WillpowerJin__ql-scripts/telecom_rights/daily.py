#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
电信等级会员权益兑换

cron: 58 23 * * *
new Env('电信等级权益');

独立项目，不修改 tianyi 的签到/金豆/转盘流程：
  账密登录 → Ticket → jt-sign SSO → 查询等级权益 → 准点兑换 → 只读回查

默认领取标题包含“话费”的权益；也可用 TELECOM_RIGHTS_ID 精确指定。

青龙环境变量：
  TELECOM_RIGHTS_ACCOUNTS   手机号#服务密码#AndroidID[#备注]
  兼容 chinaTelecomAccount / TIANYI_ACCOUNT / TELECOM_ACCOUNTS

可选：
  TELECOM_RIGHTS_MODE=run|login-check|dry-run
  TELECOM_RIGHTS_HOUR / TELECOM_RIGHTS_MINUTE
  TELECOM_RIGHTS_WINDOW_SECONDS
  TELECOM_RIGHTS_KEYWORD / TELECOM_RIGHTS_ID
  TELECOM_RIGHTS_STATE_DIR

通知：BARK_URL / BARK_KEY / PUSHPLUS_TOKEN，青龙环境自动走 notify.py。
依赖：requests pycryptodome certifi（本地 yaml 再装 PyYAML）
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional, Sequence

try:
    import requests
    from urllib3.util import Timeout
except ImportError as exc:
    print(f"❌ 缺少依赖（{exc}）：pip install requests pycryptodome certifi")
    sys.exit(1)

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from telecom_common.auth import (
        DEFAULT_UA,
        SIGN_BASE,
        Account,
        TelecomClient,
        encrypt_rsa,
        mask_phone,
        result_code,
    )
except ImportError as exc:
    print(f"❌ 缺少共享登录模块 telecom_common：{exc}")
    print("   请确保订阅白名单包含 telecom_common，或保留仓库完整目录结构")
    sys.exit(1)

try:
    from notify import send as _ql_notify  # type: ignore
except Exception:
    try:
        from utils.notify import send as _ql_notify  # type: ignore
    except Exception:
        _ql_notify = None


APP_NAME = "电信等级权益"
VERSION = "1.0.0"
CST = timezone(timedelta(hours=8), name="UTC+8")

REFERER = "https://wappark.189.cn/resources/dist/signInActivity.html"
ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 13; 22081212C Build/TKQ1.220829.002) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/104.0.5112.97 "
    "Mobile Safari/537.36"
)

DEFAULT_BARK_SERVER = "https://api.day.app"
DEFAULT_BARK_GROUP = "电信等级权益"
DEFAULT_TIMEOUT = 15

MISSING_CONFIG_HINT = (
    "❌ 未找到账号配置。\n"
    "📝 青龙：TELECOM_RIGHTS_ACCOUNTS=手机号#服务密码#AndroidID[#备注]\n"
    "📝 本地：cp config.example.yaml config.yaml 并填写"
)

IS_DEBUG = False


def log(msg: str = "") -> None:
    print(msg, flush=True)


def debug(msg: str) -> None:
    if IS_DEBUG:
        print(f"🔍 [DEBUG] {msg}", flush=True)


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value.strip() if value is not None and value.strip() else default


def _env_any(suffix: str, default: str = "") -> str:
    return _env(f"TELECOM_RIGHTS_{suffix}") or _env(f"DXQY_{suffix}") or default


def _int_any(suffix: str, default: int) -> int:
    raw = _env_any(suffix)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass
class NotifyConfig:
    bark_url: str = ""
    bark_key: str = ""
    bark_server: str = DEFAULT_BARK_SERVER
    bark_group: str = DEFAULT_BARK_GROUP
    bark_sound: str = ""
    bark_icon: str = ""
    bark_level: str = ""
    pushplus_token: str = ""
    pushplus_topic: str = ""

    def bark_enabled(self) -> bool:
        return bool(self.bark_url or self.bark_key)


@dataclass
class RightsConfig:
    accounts: list[Account] = field(default_factory=list)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    mode: str = "run"
    timeout: int = DEFAULT_TIMEOUT
    hour: int = 0
    minute: int = 0
    window_seconds: int = 60
    advance_ms: int = -300
    login_lead_seconds: int = 120
    sign_lead_seconds: int = 15
    max_workers: int = 6
    max_attempts: int = 30
    connect_timeout_seconds: float = 2.0
    read_timeout_seconds: float = 20.0
    prepare_timeout_seconds: float = 6.0
    login_retry_base_seconds: float = 2.0
    login_stagger_min_seconds: float = 0.8
    login_stagger_max_seconds: float = 1.8
    retry_base_ms: int = 250
    retry_max_ms: int = 3000
    rate_limit_base_ms: int = 1500
    jitter_ms: int = 180
    fire_jitter_ms: int = 80
    gateway_backoff_base_ms: int = 800
    gateway_backoff_max_ms: int = 2500
    recheck_timeout_seconds: float = 4.0
    recheck_attempts: int = 3
    recheck_interval_seconds: float = 0.6
    recheck_budget_seconds: float = 10.0
    uncertain_recheck_rounds: int = 3
    uncertain_recheck_wait_seconds: float = 2.0
    not_claimed_confirmations: int = 2
    confirmed_retry_limit: int = 3
    postcheck_grace_seconds: float = 15.0
    max_wait_seconds: float = 600.0
    rights_keyword: str = "话费"
    rights_id: str = ""
    claim_state_key: str = ""
    state_dir: str = ""
    user_agent: str = ANDROID_UA
    source: str = ""


@dataclass
class PreparedAccount:
    account: Account
    client: TelecomClient
    user: dict[str, Any]


@dataclass
class RightSelection:
    rights_id: str
    title: str
    item: dict[str, Any]


@dataclass
class RedeemResult:
    status: str
    message: str
    latency_ms: int
    http_status: Optional[int] = None
    retry_after: Optional[float] = None


@dataclass
class RightsLookup:
    item: Optional[dict[str, Any]] = None
    message: str = ""
    http_status: Optional[int] = None
    retry_after: Optional[float] = None


class DeadlineExceeded(TimeoutError):
    pass


@dataclass(frozen=True)
class RunClock:
    epoch: float
    mono: float

    @classmethod
    def capture(cls) -> "RunClock":
        before = time.monotonic()
        wall = time.time()
        after = time.monotonic()
        return cls(wall, (before + after) / 2.0)

    def now(self) -> datetime:
        return datetime.fromtimestamp(
            self.epoch + (time.monotonic() - self.mono), CST
        )

    def deadline(self, target: datetime) -> float:
        return self.mono + target.timestamp() - self.epoch


@dataclass(frozen=True)
class RunSchedule:
    official: datetime
    clock: RunClock
    login_at: float
    sign_at: float
    fire_at: float
    end_at: float

    @property
    def month(self) -> str:
        return claim_month(self.official)

    @property
    def postcheck_end_at(self) -> float:
        return self.end_at + CFG.postcheck_grace_seconds


@dataclass
class RunState:
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    lock: Any = field(default_factory=threading.Lock, repr=False)
    stop: threading.Event = field(default_factory=threading.Event, repr=False)

    def finish(self, account: Account, status: str, message: str, **extra: Any) -> None:
        with self.lock:
            self.results[account.phone] = {
                "status": status,
                "message": message,
                **extra,
            }


CFG = RightsConfig()


# ---------------------------------------------------------------------------
# 配置与账号
# ---------------------------------------------------------------------------

def _normalize_bark(url: str, key: str) -> tuple[str, str]:
    url, key = (url or "").strip(), (key or "").strip()
    if url and not url.startswith("http"):
        key = key or url
        url = ""
    return url, key


def load_notify_from_env() -> NotifyConfig:
    bark_url, bark_key = _normalize_bark(
        _env("BARK_URL") or _env("BARK_PUSH"),
        _env("BARK_KEY") or _env("BARK_DEVICE_KEY"),
    )
    return NotifyConfig(
        bark_url=bark_url,
        bark_key=bark_key,
        bark_server=_env("BARK_SERVER", DEFAULT_BARK_SERVER).rstrip("/"),
        bark_group=_env("BARK_GROUP", DEFAULT_BARK_GROUP) or DEFAULT_BARK_GROUP,
        bark_sound=_env("BARK_SOUND"),
        bark_icon=_env("BARK_ICON"),
        bark_level=_env("BARK_LEVEL"),
        pushplus_token=_env("PUSHPLUS_TOKEN"),
        pushplus_topic=_env("PUSHPLUS_TOPIC"),
    )


def _parse_account_item(item: dict[str, Any], index: int) -> Optional[Account]:
    phone = str(item.get("phone") or item.get("mobile") or item.get("phoneNum") or "").strip()
    password = str(item.get("password") or item.get("pwd") or "").strip()
    if not re.fullmatch(r"1[3-9]\d{9}", phone) or not password:
        return None
    name = str(
        item.get("name") or item.get("note") or item.get("remark") or f"账号{index}"
    ).strip()
    android_id = str(
        item.get("android_id") or item.get("androidId") or item.get("device_id") or ""
    ).strip()
    return Account(name=name, phone=phone, password=password, android_id=android_id)


def _parse_accounts_json(raw: str, label: str) -> list[Account]:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError(f"{label} 必须是 JSON 数组")
    accounts: list[Account] = []
    for i, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise ValueError(f"{label}[{i - 1}] 必须是对象")
        account = _parse_account_item(item, i)
        if account:
            accounts.append(account)
    return accounts


def _parse_account_line(line: str, index: int) -> Optional[Account]:
    parts = line.split("#", 3)
    phone = parts[0].strip()
    password = parts[1].strip() if len(parts) > 1 else ""
    android_id = parts[2].strip() if len(parts) > 2 else ""
    name = parts[3].strip() if len(parts) > 3 else ""
    if not re.fullmatch(r"1[3-9]\d{9}", phone) or not password:
        return None
    return Account(
        name=name or f"账号{index}",
        phone=phone,
        password=password,
        android_id=android_id,
    )


def _parse_accounts(raw: str, label: str) -> list[Account]:
    raw = (raw or "").strip()
    if not raw:
        return []
    if raw.startswith("["):
        return _parse_accounts_json(raw, label)
    accounts: list[Account] = []
    for i, line in enumerate(re.split(r"[&\n]", raw), 1):
        line = line.strip()
        if not line:
            continue
        account = _parse_account_line(line, i)
        if account:
            accounts.append(account)
    return accounts


def _accounts_from_env() -> list[Account]:
    for name in (
        "TELECOM_RIGHTS_ACCOUNTS",
        "chinaTelecomAccount",
        "TIANYI_ACCOUNT",
        "TELECOM_ACCOUNTS",
        "TIANYI_ACCOUNTS",
    ):
        accounts = _parse_accounts(_env(name), name)
        if accounts:
            return accounts
    return []


def _merge_accounts(*groups: list[Account]) -> list[Account]:
    seen: set[str] = set()
    merged: list[Account] = []
    for group in groups:
        for account in group:
            if account.phone in seen:
                continue
            seen.add(account.phone)
            merged.append(account)
    return merged


def _default_state_dir() -> str:
    override = _env("TELECOM_RIGHTS_STATE_DIR")
    if override:
        return override
    if Path("/ql/data").is_dir():
        return "/ql/data/telecom_rights"
    return str(SCRIPT_DIR / "state")


def load_config_yaml(path: Path) -> RightsConfig:
    try:
        import yaml
    except ImportError as exc:
        raise ImportError("本地 yaml 配置需要 PyYAML：pip install PyYAML") from exc
    if not path.is_file():
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with path.open("r", encoding="utf-8") as handle:
        raw: dict[str, Any] = yaml.safe_load(handle) or {}

    accounts: list[Account] = []
    for i, item in enumerate(raw.get("accounts") or [], 1):
        if not isinstance(item, dict):
            raise ValueError(f"accounts[{i - 1}] 格式错误")
        account = _parse_account_item(item, i)
        if account:
            accounts.append(account)

    rights = raw.get("rights") if isinstance(raw.get("rights"), dict) else {}
    notify_raw = raw.get("notify") if isinstance(raw.get("notify"), dict) else {}
    bark = raw.get("bark") if isinstance(raw.get("bark"), dict) else {}
    pushplus = raw.get("pushplus") if isinstance(raw.get("pushplus"), dict) else {}
    env_notify = load_notify_from_env()
    bark_url, bark_key = _normalize_bark(
        str(bark.get("url") or bark.get("bark_url") or notify_raw.get("bark_url") or ""),
        str(bark.get("key") or bark.get("bark_key") or notify_raw.get("bark_key") or ""),
    )
    notify = NotifyConfig(
        bark_url=env_notify.bark_url or bark_url,
        bark_key=env_notify.bark_key or bark_key,
        bark_server=(
            env_notify.bark_server
            if env_notify.bark_enabled()
            else str(bark.get("server") or notify_raw.get("bark_server") or DEFAULT_BARK_SERVER)
        ).rstrip("/"),
        bark_group=_env("BARK_GROUP") or str(bark.get("group") or notify_raw.get("bark_group") or DEFAULT_BARK_GROUP),
        bark_sound=env_notify.bark_sound or str(bark.get("sound") or notify_raw.get("bark_sound") or ""),
        bark_icon=env_notify.bark_icon or str(bark.get("icon") or notify_raw.get("bark_icon") or ""),
        bark_level=env_notify.bark_level or str(bark.get("level") or notify_raw.get("bark_level") or ""),
        pushplus_token=env_notify.pushplus_token or str(pushplus.get("token") or ""),
        pushplus_topic=env_notify.pushplus_topic or str(pushplus.get("topic") or ""),
    )
    return RightsConfig(
        accounts=accounts,
        notify=notify,
        mode=str(raw.get("mode") or rights.get("mode") or "run"),
        hour=int(rights.get("hour", raw.get("hour", 0))),
        minute=int(rights.get("minute", raw.get("minute", 0))),
        window_seconds=int(rights.get("window_seconds", raw.get("window_seconds", 60))),
        advance_ms=int(rights.get("advance_ms", raw.get("advance_ms", -300))),
        login_lead_seconds=int(rights.get("login_lead_seconds", 120)),
        sign_lead_seconds=int(rights.get("sign_lead_seconds", 15)),
        max_workers=int(rights.get("max_workers", 6)),
        max_attempts=int(rights.get("max_attempts", 30)),
        connect_timeout_seconds=float(rights.get("connect_timeout_seconds", 2.0)),
        read_timeout_seconds=float(rights.get("read_timeout_seconds", 20.0)),
        prepare_timeout_seconds=float(rights.get("prepare_timeout_seconds", 6.0)),
        rights_keyword=str(rights.get("keyword") or raw.get("rights_keyword") or "话费"),
        rights_id=str(rights.get("id") or raw.get("rights_id") or ""),
        claim_state_key=str(rights.get("claim_state_key") or raw.get("claim_state_key") or ""),
        state_dir=str(raw.get("state_dir") or ""),
        user_agent=str(raw.get("user_agent") or ANDROID_UA),
        source=str(path),
    )


def resolve_config(config_path: Optional[str] = None) -> RightsConfig:
    yaml_path = Path(config_path).expanduser() if config_path else SCRIPT_DIR / "config.yaml"
    yaml_cfg = load_config_yaml(yaml_path) if yaml_path.is_file() else None
    env_accounts = _accounts_from_env()
    yaml_accounts = list(yaml_cfg.accounts) if yaml_cfg else []
    accounts = _merge_accounts(env_accounts, yaml_accounts)
    if not accounts:
        raise FileNotFoundError(MISSING_CONFIG_HINT)

    cfg = yaml_cfg or RightsConfig()
    cfg.accounts = accounts
    if yaml_cfg is None:
        cfg.notify = load_notify_from_env()

    cfg.mode = _env_any("MODE", cfg.mode).lower()
    if cfg.mode not in {"run", "login-check", "dry-run"}:
        raise ValueError("TELECOM_RIGHTS_MODE 只能为 run、login-check 或 dry-run")
    cfg.timeout = _int_any("TIMEOUT", cfg.timeout)
    cfg.hour = _int_any("HOUR", cfg.hour)
    cfg.minute = _int_any("MINUTE", cfg.minute)
    cfg.window_seconds = _int_any("WINDOW_SECONDS", cfg.window_seconds)
    cfg.advance_ms = _int_any("ADVANCE_MS", cfg.advance_ms)
    cfg.login_lead_seconds = _int_any("LOGIN_LEAD_SECONDS", cfg.login_lead_seconds)
    cfg.sign_lead_seconds = _int_any("SIGN_LEAD_SECONDS", cfg.sign_lead_seconds)
    cfg.max_workers = _int_any("MAX_WORKERS", cfg.max_workers)
    cfg.max_attempts = _int_any("MAX_ATTEMPTS", cfg.max_attempts)
    cfg.rights_keyword = (
        _env("TELECOM_RIGHTS_KEYWORD")
        or _env("TELECOM_RIGHTS_RIGHTS_KEYWORD")
        or _env("DXQY_RIGHTS_KEYWORD")
        or cfg.rights_keyword
    )
    cfg.rights_id = (
        _env("TELECOM_RIGHTS_ID")
        or _env("TELECOM_RIGHTS_RIGHTS_ID")
        or _env("DXQY_RIGHTS_ID")
        or cfg.rights_id
    )
    cfg.claim_state_key = (
        _env("TELECOM_RIGHTS_CLAIM_STATE_KEY")
        or _env("DXQY_CLAIM_STATE_KEY")
        or cfg.claim_state_key
    )
    cfg.state_dir = _env("TELECOM_RIGHTS_STATE_DIR") or cfg.state_dir or _default_state_dir()
    cfg.user_agent = _env("TELECOM_RIGHTS_UA") or cfg.user_agent or ANDROID_UA

    if not 0 <= cfg.hour <= 23 or not 0 <= cfg.minute <= 59:
        raise ValueError("开抢时间必须在 00:00 至 23:59 之间")
    if cfg.window_seconds <= 0 or cfg.max_attempts <= 0 or cfg.max_workers <= 0:
        raise ValueError("窗口、重试次数和并发数必须大于 0")
    if cfg.login_lead_seconds < cfg.sign_lead_seconds:
        raise ValueError("登录提前量不能小于 Sign 提前量")
    if cfg.not_claimed_confirmations < 2:
        raise ValueError("未领取确认次数至少为 2")
    return cfg


# ---------------------------------------------------------------------------
# 状态与文件
# ---------------------------------------------------------------------------

def _state_file(name: str) -> Path:
    return Path(CFG.state_dir).expanduser() / name


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def load_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        debug(f"读取 {path.name} 失败: {exc}")
    return default


def load_claims() -> dict[str, str]:
    data = load_json(_state_file("claimed_accounts.json"), {})
    if not isinstance(data, dict):
        return {}
    return {
        str(phone): str(month)
        for phone, month in data.items()
        if isinstance(phone, str) and isinstance(month, str)
    }


def save_claim(phone: str, month: str) -> None:
    path = _state_file("claimed_accounts.json")
    data = load_claims()
    data[phone] = month
    atomic_write_json(path, data)


class RunLock:
    def __init__(self, path: Path):
        self.path = path
        self.handle: Any = None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0, os.SEEK_END)
                if not self.handle.tell():
                    self.handle.write(b"0")
                    self.handle.flush()
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise RuntimeError("已有权益任务在运行，本次不重复执行") from exc
        return self

    def __exit__(self, *_: Any) -> None:
        if self.handle is not None:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()


# ---------------------------------------------------------------------------
# 时间与请求
# ---------------------------------------------------------------------------

def claim_month(target: datetime) -> str:
    if target.tzinfo is None:
        target = target.replace(tzinfo=CST)
    return target.astimezone(CST).strftime("%Y-%m")


def compute_target_time(now: Optional[datetime] = None) -> datetime:
    current = now or datetime.now(CST)
    current = current.replace(tzinfo=CST) if current.tzinfo is None else current.astimezone(CST)
    target = current.replace(hour=CFG.hour, minute=CFG.minute, second=0, microsecond=0)
    if current >= target + timedelta(seconds=CFG.window_seconds):
        target += timedelta(days=1)
    return target


def build_schedule(target: datetime, clock: RunClock) -> RunSchedule:
    official = clock.deadline(target)
    return RunSchedule(
        target,
        clock,
        official - CFG.login_lead_seconds,
        official - CFG.sign_lead_seconds,
        official + CFG.advance_ms / 1000.0,
        official + CFG.window_seconds,
    )


def precise_sleep_until(target_mono: float, stop: Optional[threading.Event] = None) -> bool:
    while True:
        if stop is not None and stop.is_set():
            return False
        remaining = target_mono - time.monotonic()
        if remaining <= 0:
            return True
        delay = min(remaining, 0.25 if remaining < 1.0 else 1.0)
        if stop is None:
            time.sleep(delay)
        elif stop.wait(delay):
            return False


def request_timeout(deadline: Optional[float], connect_seconds: float, read_seconds: float) -> Timeout:
    remaining = connect_seconds + read_seconds if deadline is None else deadline - time.monotonic()
    if remaining <= 0.01:
        raise DeadlineExceeded("时间预算已耗尽")
    total = min(connect_seconds + read_seconds, remaining)
    return Timeout(total=total, connect=min(connect_seconds, total), read=min(read_seconds, total))


def pause_until(target: float, deadline: float, stop: Optional[threading.Event] = None) -> None:
    if target >= deadline:
        raise DeadlineExceeded("等待已超出本阶段截止时间")
    if not precise_sleep_until(target, stop):
        raise DeadlineExceeded("任务已停止")


def decode_json_response(response: requests.Response) -> tuple[Optional[Any], str]:
    raw = response.content or b""
    if not raw:
        return None, ""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding, errors="strict")
        except (LookupError, UnicodeDecodeError):
            continue
        try:
            return json.loads(text.lstrip("\ufeff")), text
        except (ValueError, TypeError):
            continue
    return None, raw.decode("gb18030", errors="replace")


def parse_retry_after(response: requests.Response) -> Optional[float]:
    raw = response.headers.get("Retry-After", "").strip()
    if not raw:
        return None
    try:
        delay = float(raw)
    except ValueError:
        try:
            target = parsedate_to_datetime(raw)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            delay = target.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, delay) if math.isfinite(delay) else None


def _signed_post(
    client: TelecomClient,
    path: str,
    payload: dict[str, Any],
    sign_key: str,
    timeout: Timeout,
) -> tuple[requests.Response, Optional[Any], str]:
    response = client.session.post(
        f"{SIGN_BASE}/{path}",
        json={"para": encrypt_rsa(payload, chunk_size=0)},
        headers={"sign": sign_key, "Referer": REFERER, "User-Agent": ANDROID_UA},
        timeout=timeout,
        allow_redirects=False,
    )
    data, text = decode_json_response(response)
    return response, data, text


# ---------------------------------------------------------------------------
# 权益查询、结果判断与回查
# ---------------------------------------------------------------------------

CLAIM_STATE_TRUE = {"1", "true", "yes", "y", "已领取", "已兑换", "已抢", "已领"}
CLAIM_STATE_FALSE = {"0", "false", "no", "n", "未领取", "未兑换", "待领取", "未领"}
CLAIM_STATE_KEYS = (
    "received", "isReceive", "isReceived", "receiveStatus", "rightsStatus",
    "status", "state", "receiveFlag", "isGet", "hasReceived",
)
CLAIM_TIME_KEYS = ("receiveTime", "receivedTime", "getTime", "exchangeTime")


def received_month(value: Any) -> Optional[str]:
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        try:
            text = str(value)
            if len(text) == 6 and text.startswith("20"):
                return f"{text[:4]}-{text[4:]}"
            if len(text) == 8 and text.startswith("20"):
                return datetime.strptime(text, "%Y%m%d").strftime("%Y-%m")
            if len(text) == 14 and text.startswith("20"):
                return datetime.strptime(text, "%Y%m%d%H%M%S").strftime("%Y-%m")
            if len(text) not in {10, 13}:
                return None
            timestamp = float(value) / (1000 if len(text) == 13 else 1)
            return datetime.fromtimestamp(timestamp, CST).strftime("%Y-%m")
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("/", "-").replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(CST)
            return parsed.strftime("%Y-%m")
        except ValueError:
            return None
    return None


def claim_state_from_item(item: Optional[dict[str, Any]], month: Optional[str] = None) -> Optional[bool]:
    if not item:
        return None
    evidence: list[bool] = []
    for key in CLAIM_TIME_KEYS:
        value = item.get(key)
        if value not in (None, "", 0, "0"):
            actual = received_month(value)
            if actual is None or (month is not None and actual != month):
                return None
            evidence.append(True)

    boolean_keys = {"received", "isReceive", "isReceived", "receiveFlag", "isGet", "hasReceived"}
    keys = tuple(dict.fromkeys(CLAIM_STATE_KEYS + ((CFG.claim_state_key,) if CFG.claim_state_key else ())))
    for key in keys:
        if key not in item:
            continue
        value = str(item[key]).strip().lower()
        allow_numeric = key in boolean_keys or key == CFG.claim_state_key
        true_values = CLAIM_STATE_TRUE if allow_numeric else {"已领取", "已兑换", "已抢", "已领"}
        false_values = CLAIM_STATE_FALSE if allow_numeric else {"未领取", "未兑换", "待领取", "未领"}
        if value in true_values:
            evidence.append(True)
        elif value in false_values:
            evidence.append(False)
    values = set(evidence)
    return next(iter(values)) if len(values) == 1 else None


def describe_item(item: Optional[dict[str, Any]]) -> str:
    if not item:
        return "无条目"
    seen: dict[str, str] = {}
    keys = tuple(dict.fromkeys(CLAIM_STATE_KEYS + ((CFG.claim_state_key,) if CFG.claim_state_key else ())))
    for key in keys:
        if key in item:
            seen[key] = str(item[key])
    for key in CLAIM_TIME_KEYS:
        if item.get(key):
            seen[key] = str(item[key])
    return "、".join(f"{key}={value}" for key, value in seen.items()) or "条目无已知领取字段"


def _result_codes(data: Any) -> set[str]:
    if not isinstance(data, dict):
        return set()
    values = {data.get(key) for key in ("resoultCode", "resultCode", "code")}
    for key in ("data", "responseData"):
        child = data.get(key)
        if isinstance(child, dict):
            values.update(child.get(name) for name in ("resoultCode", "resultCode", "code"))
    return {str(value) for value in values if value is not None and str(value) != ""}


def scalar_messages(value: Any) -> list[str]:
    messages: list[str] = []
    keys = {
        "msg", "message", "resultmsg", "resoultmsg", "resultdesc",
        "errmsg", "errormsg", "description", "reason", "tips",
    }

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                normalized = str(key).replace("_", "").lower()
                if normalized in keys and not isinstance(child, (dict, list, tuple)):
                    text = str(child).strip()
                    if text and text not in messages:
                        messages.append(text)
                walk(child)
        elif isinstance(node, (list, tuple)):
            for child in node[:10]:
                walk(child)

    walk(value)
    return messages


def classify_result(data: Any, raw_text: str, http_status: int) -> tuple[str, str]:
    message = "；".join(scalar_messages(data))
    if http_status == 429:
        return "RATE_LIMITED", message or "HTTP 429 请求过于频繁"
    if http_status == 401:
        return "AUTH_FAIL", message or "HTTP 401 登录态失效"
    if http_status == 403:
        lowered = message.lower()
        return ("AUTH_FAIL" if any(word in lowered for word in ("重新登录", "登录失效", "未登录", "token")) else "FORBIDDEN",
                message or "HTTP 403 请求被拒绝")
    if http_status in (502, 503, 504):
        return "GATEWAY", message or f"HTTP {http_status} 网关不可用"
    if http_status >= 500:
        return "BUSY", message or f"HTTP {http_status} 服务繁忙"
    if http_status == 408:
        return "UNCERTAIN", "HTTP 408，无法确认兑换是否生效"
    if not 200 <= http_status < 300:
        return "CLIENT_ERROR", message or f"HTTP {http_status}，停止重复请求"
    if not isinstance(data, dict) or not data:
        return "UNCERTAIN", f"HTTP {http_status} 返回空响应或非业务 JSON"

    lowered = message.lower()
    negative = any(word in lowered for word in ("失败", "错误", "未成功", "fail", "error"))
    denied_receipt = re.search(
        r"(?:尚未|还未|暂未|并未|从未|未曾|没有|没|未|不曾)(?:成功)?(?:领取|兑换)"
        r"|(?:领取|兑换)(?:尚未|仍未|没有|未)(?:成功|完成)"
        r"|(?:未|没有)查询到(?:领取|兑换)记录|无(?:领取|兑换)记录",
        lowered,
    )
    uncertain_receipt = re.search(
        r"(?:是否|如果|如若|假如|若|可能|也许|未必|不确定|无法确认|无法确定|未能确认|未确认)"
        r"[^，。；;!?！？\n]{0,12}(?:已经?(?:成功)?(?:领取|兑换)|(?:领取|兑换)过)",
        lowered,
    )
    confirmed_receipt = re.search(
        r"已经?(?:成功)?(?:领取|兑换)"
        r"|(?:您|你)(?:本月|本期)?(?:领取|兑换)过(?:该|此)权益",
        lowered,
    )
    if denied_receipt or uncertain_receipt or (confirmed_receipt and negative):
        return "UNCERTAIN", message or "领取状态存在否定或矛盾"

    sold_out_words = ("已领完", "已领取完", "已兑完", "已兑换完", "售罄", "已抢光", "库存不足", "名额已满")
    if any(word in lowered for word in sold_out_words):
        return "SOLD_OUT", message

    codes = _result_codes(data)
    conflict = any(value != "0" for value in codes)
    if confirmed_receipt:
        if "0" in codes and conflict:
            return "UNCERTAIN", message or "领取消息与业务状态码矛盾"
        return "ALREADY_CLAIMED", message

    categories: Sequence[tuple[str, Sequence[str]]] = (
        ("NOT_STARTED", (
            "未开始", "未到领取时间", "活动尚未开始", "请稍后参与",
            "活动参与时间", "不在活动时间", "活动时间未到", "未到活动时间",
            "活动未开始", "尚未开始", "还未开始",
        )),
        ("AUTH_FAIL", ("重新登录", "登录已过期", "登录失效", "未登录", "token失效", "sign失效")),
        ("NOT_ELIGIBLE", ("不符合", "无资格", "等级不足", "仅限", "不在活动范围", "号码异常", "活动已结束")),
        ("RATE_LIMITED", ("操作频繁", "请求频繁", "过于频繁", "频率过高", "访问频繁")),
        ("BUSY", ("人数过多", "系统繁忙", "系统忙", "拥挤", "排队", "网络开小差", "稍后再试")),
    )
    for status, words in categories:
        if any(word in lowered for word in words):
            return status, message

    code = result_code(data)
    if codes & {"401", "403"}:
        return "AUTH_FAIL", message or f"业务 code={sorted(codes & {'401', '403'})[0]} 登录态失效"
    if "0" in codes and not conflict and not negative:
        return "SUCCESS", message or "领取成功"
    fallback = code or (sorted(codes)[0] if codes else "")
    return "UNCERTAIN", message or f"无法识别业务结果(code={fallback or '-'})"


def choose_right(
    client: TelecomClient,
    sign_key: str,
    acc_id: str,
    deadline: Optional[float],
) -> Optional[RightSelection]:
    payload = {"type": "hg_qd_djqydh", "accId": acc_id, "shopId": "20001"}
    try:
        response, data, text = _signed_post(
            client,
            "paradise/queryLevelRightInfo",
            payload,
            sign_key,
            request_timeout(deadline, CFG.connect_timeout_seconds, CFG.prepare_timeout_seconds),
        )
    except (requests.RequestException, DeadlineExceeded) as exc:
        log(f"❌ 权益列表请求异常: {exc.__class__.__name__}: {exc}")
        return None
    finally:
        if "response" in locals():
            response.close()

    if response.status_code != 200 or not isinstance(data, dict):
        log(f"❌ 权益列表请求失败 HTTP={response.status_code}: {text[:180] or '空响应'}")
        return None
    if _result_codes(data) & {"401", "403"}:
        log(f"❌ 权益列表登录态失效: {data.get('message') or data.get('msg') or ''}")
        return None

    level = data.get("currentLevel")
    items = data.get(f"V{level}") if level else None
    if not isinstance(items, list):
        log(f"❌ 权益列表缺少有效等级数据: currentLevel={level!r}")
        return None

    candidates: list[RightSelection] = []
    for item in items:
        if not isinstance(item, dict) or item.get("activityId") is None:
            continue
        title = str(item.get("title") or "未命名权益")
        activity_id = str(item["activityId"])
        if not CFG.rights_id and CFG.rights_keyword and CFG.rights_keyword not in title:
            continue
        candidates.append(RightSelection(activity_id, title, item))

    if CFG.rights_id:
        for selected in candidates:
            if selected.rights_id == CFG.rights_id:
                log(f"🎯 选中指定权益: {selected.title}")
                return selected
        log(f"❌ 未找到 TELECOM_RIGHTS_ID={CFG.rights_id} 指定的权益")
        return None
    if len(candidates) == 1:
        selected = candidates[0]
        log(f"✅ 选中权益: {selected.title}")
        return selected
    if len(candidates) > 1:
        titles = "、".join(item.title for item in candidates[:6])
        log(f"❌ 匹配到 {len(candidates)} 个权益，请用 TELECOM_RIGHTS_ID 指定: {titles}")
        return None
    log(f"❌ V{level} 未找到标题包含“{CFG.rights_keyword}”的权益")
    return None


def query_rights_item(
    client: TelecomClient,
    sign_key: str,
    acc_id: str,
    rights_id: str,
    deadline: Optional[float],
) -> RightsLookup:
    payload = {"type": "hg_qd_djqydh", "accId": acc_id, "shopId": "20001"}
    try:
        response, data, text = _signed_post(
            client,
            "paradise/queryLevelRightInfo",
            payload,
            sign_key,
            request_timeout(deadline, CFG.connect_timeout_seconds, CFG.recheck_timeout_seconds),
        )
    except (requests.RequestException, DeadlineExceeded) as exc:
        return RightsLookup(message=f"回查异常 {exc.__class__.__name__}: {exc}")
    finally:
        if "response" in locals():
            response.close()

    wait = parse_retry_after(response)
    if response.status_code == 429:
        wait = max(wait or 0.0, CFG.rate_limit_base_ms / 1000.0)
    if response.status_code != 200 or not isinstance(data, dict):
        return RightsLookup(
            message=f"HTTP={response.status_code}，{text[:160] or '空响应'}",
            http_status=response.status_code,
            retry_after=wait,
        )
    level = data.get("currentLevel")
    items = data.get(f"V{level}") if level else None
    if not isinstance(items, list):
        return RightsLookup(message="回查缺少等级权益列表", http_status=response.status_code, retry_after=wait)
    for item in items:
        if isinstance(item, dict) and str(item.get("activityId")) == rights_id:
            return RightsLookup(item, describe_item(item), response.status_code, wait)
    return RightsLookup(message="回查未找到目标权益", http_status=response.status_code, retry_after=wait)


def redeem_once(
    client: TelecomClient,
    sign_key: str,
    acc_id: str,
    rights_id: str,
    deadline: float,
) -> RedeemResult:
    if time.monotonic() >= deadline:
        raise DeadlineExceeded("兑换窗口已结束")
    payload = {
        "id": rights_id,
        "accId": acc_id,
        "showType": "9003",
        "showEffect": "8",
        "czValue": "0",
    }
    started = time.monotonic()
    response: Optional[requests.Response] = None
    try:
        response, data, text = _signed_post(
            client,
            "paradise/receiverRights",
            payload,
            sign_key,
            request_timeout(deadline, CFG.connect_timeout_seconds, CFG.read_timeout_seconds),
        )
        status, message = classify_result(data, text, response.status_code)
        return RedeemResult(
            status,
            message,
            int((time.monotonic() - started) * 1000),
            response.status_code,
            parse_retry_after(response),
        )
    except requests.ConnectTimeout:
        return RedeemResult("CONNECT_TIMEOUT", "建立连接超时", int((time.monotonic() - started) * 1000))
    except requests.ReadTimeout:
        return RedeemResult("READ_TIMEOUT", "读取响应超时，服务端可能已处理", int((time.monotonic() - started) * 1000))
    except requests.ConnectionError:
        return RedeemResult("UNCERTAIN", "连接中断，无法确定服务端处理结果", int((time.monotonic() - started) * 1000))
    except requests.RequestException as exc:
        return RedeemResult("UNCERTAIN", f"请求异常 {exc.__class__.__name__}", int((time.monotonic() - started) * 1000))
    finally:
        if response is not None:
            response.close()


def retry_delay(streak: int, status: str, retry_after: Optional[float], latency_ms: int = 0) -> float:
    count = max(0, min(streak - 1, 8))
    if status == "RATE_LIMITED":
        base = max(CFG.rate_limit_base_ms, min(CFG.rate_limit_base_ms * 1.7 ** count, 15000))
    elif status == "GATEWAY":
        base = min(CFG.gateway_backoff_max_ms, CFG.gateway_backoff_base_ms * 1.6 ** count)
    elif status == "NOT_STARTED":
        base = min(200.0, 120.0 * 1.15 ** count)
    else:
        base = min(CFG.retry_max_ms, CFG.retry_base_ms * 1.55 ** count)
    jitter = min(CFG.jitter_ms, 60.0) if status == "NOT_STARTED" else CFG.jitter_ms
    delay = (base + random.uniform(0, jitter)) / 1000.0
    if status in {"BUSY", "NOT_STARTED", "GATEWAY"}:
        delay = max(0.08, delay - latency_ms / 1000.0)
    return max(delay, retry_after or 0.0)


# ---------------------------------------------------------------------------
# 单账号执行
# ---------------------------------------------------------------------------

class RightsRunner:
    def __init__(
        self,
        prepared: PreparedAccount,
        schedule: RunSchedule,
        mode: str,
        state: RunState,
    ):
        self.prepared = prepared
        self.account = prepared.account
        self.client = prepared.client
        self.schedule = schedule
        self.mode = mode
        self.state = state
        self.sign = ""
        self.acc_id = ""
        self.selection: Optional[RightSelection] = None
        self.attempt = 0
        self.not_before = 0.0
        self.pending_uncertain = False
        self.confirmed_retries = 0
        self.last_message = "未发起兑换"

    def finish(self, status: str, message: str, **extra: Any) -> None:
        self.state.finish(
            self.account,
            status,
            message,
            attempts=self.attempt,
            **extra,
        )
        icon = "✅" if status in {"SUCCESS", "ALREADY_CLAIMED", "DRY_RUN_OK", "LOGIN_OK"} else "⚠️"
        log(f"{icon} [{self.account.label}] {status}: {message}")

    def save_receipt(self, status: str, message: str) -> None:
        saved = False
        try:
            with self.state.lock:
                save_claim(self.account.phone, self.schedule.month)
            saved = True
        except OSError as exc:
            message += f"；领取已确认，但本地记录保存失败({exc.__class__.__name__})"
        self.pending_uncertain = False
        self.finish(status, message, record_saved=saved)

    def wait_allowed(self, when: float, deadline: float) -> None:
        pause_until(max(when, self.not_before), deadline, self.state.stop)

    def recheck(self) -> Optional[bool]:
        deadline = min(
            time.monotonic() + CFG.recheck_budget_seconds,
            self.schedule.postcheck_end_at,
        )
        consecutive_false = 0
        for index in range(1, CFG.recheck_attempts + 1):
            try:
                self.wait_allowed(time.monotonic() + CFG.recheck_interval_seconds, deadline)
                lookup = query_rights_item(
                    self.client,
                    self.sign,
                    self.acc_id,
                    self.selection.rights_id if self.selection else "",
                    deadline,
                )
            except DeadlineExceeded:
                break
            if lookup.retry_after:
                self.not_before = max(self.not_before, time.monotonic() + lookup.retry_after)
            known = claim_state_from_item(lookup.item, self.schedule.month)
            consecutive_false = consecutive_false + 1 if known is False else 0
            text = "已领取" if known is True else "未领取" if known is False else "无法确认"
            log(f"🧾 [{self.account.label}] 回查 {index}/{CFG.recheck_attempts}: {text}；{lookup.message}")
            if known is True:
                return True
            if consecutive_false >= CFG.not_claimed_confirmations:
                return False
        return None

    def verify_pending(self) -> Optional[bool]:
        for round_index in range(CFG.uncertain_recheck_rounds):
            if round_index:
                wait = min(8.0, CFG.uncertain_recheck_wait_seconds * 2 ** (round_index - 1))
                try:
                    self.wait_allowed(time.monotonic() + wait, self.schedule.end_at)
                except DeadlineExceeded:
                    break
            known = self.recheck()
            if known is not None or self.state.stop.is_set():
                return known
            if time.monotonic() >= self.schedule.end_at:
                return None
        if time.monotonic() < self.schedule.end_at < self.schedule.postcheck_end_at:
            try:
                self.wait_allowed(self.schedule.end_at, self.schedule.postcheck_end_at)
                return self.recheck()
            except DeadlineExceeded:
                pass
        return None

    def resolve_uncertain(self, message: str) -> bool:
        self.pending_uncertain = True
        known = self.verify_pending()
        if known is True:
            self.save_receipt("ALREADY_CLAIMED", message + "；回查确认已领取")
            return False
        if known is None:
            self.finish("UNCERTAIN", message + "；多次回查仍无法确认")
            return False
        self.pending_uncertain = False
        if (
            self.confirmed_retries >= CFG.confirmed_retry_limit
            or self.attempt >= CFG.max_attempts
            or max(time.monotonic(), self.not_before) + 0.1 >= self.schedule.end_at
        ):
            self.finish("NOT_CLAIMED", message + "；连续回查未领取，本轮不再兑换")
            return False
        self.confirmed_retries += 1
        log(f"↪️ [{self.account.label}] 连续回查未领取，继续兑换 {self.confirmed_retries}/{CFG.confirmed_retry_limit}")
        return True

    def stop_exchange(self, status: str, message: str) -> None:
        if self.attempt and (self.pending_uncertain or status in {"BUSY", "GATEWAY", "WINDOW_ENDED"}):
            known = self.recheck()
            if known is True:
                self.save_receipt("ALREADY_CLAIMED", message + "；收尾回查确认已领取")
                return
            if known is False and self.pending_uncertain:
                status = "NOT_CLAIMED"
            elif known is None and self.pending_uncertain:
                status = "UNCERTAIN"
        self.finish(status, message)

    def exchange(self, fire_at: float) -> None:
        last_status, streak, auth_refreshes = "", 0, 0
        scheduled_at = fire_at
        while self.attempt < CFG.max_attempts:
            self.wait_allowed(scheduled_at, self.schedule.end_at)
            outcome = redeem_once(
                self.client,
                self.sign,
                self.acc_id,
                self.selection.rights_id if self.selection else "",
                self.schedule.end_at,
            )
            self.attempt += 1
            self.last_message = outcome.message
            if outcome.retry_after:
                self.not_before = max(self.not_before, time.monotonic() + outcome.retry_after)
            if outcome.status in {"UNCERTAIN", "READ_TIMEOUT"}:
                self.pending_uncertain = True
            log(
                f"📨 [{self.account.label}] 第 {self.attempt}/{CFG.max_attempts} 次 "
                f"{outcome.status}，HTTP={outcome.http_status or '-'}，{outcome.latency_ms}ms：{outcome.message}"
            )

            status = outcome.status
            if status in {"SUCCESS", "ALREADY_CLAIMED"}:
                self.save_receipt(status, outcome.message)
                return
            if status in {"UNCERTAIN", "READ_TIMEOUT"}:
                if not self.resolve_uncertain(outcome.message):
                    return
                scheduled_at = time.monotonic()
                last_status, streak = "", 0
                continue
            if status in {"SOLD_OUT", "NOT_ELIGIBLE", "FORBIDDEN", "CLIENT_ERROR"}:
                self.stop_exchange(status, outcome.message)
                return
            if status == "AUTH_FAIL":
                if auth_refreshes:
                    self.stop_exchange("AUTH_FAIL", "刷新 Sign 后仍鉴权失败")
                    return
                auth_refreshes += 1
                self.wait_allowed(time.monotonic() + retry_delay(1, "BUSY", outcome.retry_after), self.schedule.end_at)
                sign, acc_id = self.client.sso_sign(str(self.prepared.user["uid"]))
                if not sign or not acc_id:
                    self.stop_exchange("AUTH_FAIL", "刷新 Sign/accId 失败")
                    return
                self.sign, self.acc_id = sign, acc_id
                scheduled_at = time.monotonic()
                last_status, streak = "", 0
                continue
            if status not in {"BUSY", "RATE_LIMITED", "CONNECT_TIMEOUT", "NOT_STARTED", "GATEWAY"}:
                if not self.resolve_uncertain(outcome.message):
                    return
                scheduled_at = time.monotonic()
                last_status, streak = "", 0
                continue
            streak = streak + 1 if status == last_status else 1
            last_status = status
            delay = retry_delay(streak, status, outcome.retry_after, outcome.latency_ms)
            scheduled_at = max(time.monotonic() + delay, self.not_before)
            if status == "NOT_STARTED":
                scheduled_at = max(scheduled_at, self.schedule.clock.deadline(self.schedule.official))
            if scheduled_at >= self.schedule.end_at:
                self.stop_exchange("WINDOW_ENDED", f"窗口不足，最后状态：{outcome.message}")
                return
            log(f"⏳ [{self.account.label}] {delay:.2f}s 后重试")
        self.stop_exchange("ATTEMPTS_EXHAUSTED", f"已达 {self.attempt} 次上限")

    def run(self) -> None:
        try:
            budget = self.schedule.end_at if self.mode == "run" else None
            if self.mode == "run":
                self.wait_allowed(self.schedule.sign_at + random.uniform(0, 0.15), self.schedule.end_at)
            self.sign, self.acc_id = self.client.sso_sign(str(self.prepared.user["uid"]))
            if not self.sign or not self.acc_id:
                self.finish("PREPARE_FAIL", "jt-sign SSO 未返回完整 sign/accId")
                return
            selection = choose_right(self.client, self.sign, self.acc_id, budget)
            if selection is None:
                self.finish("PREPARE_FAIL", "未找到唯一目标权益")
                return
            self.selection = selection
            fields = describe_item(selection.item)
            if self.mode == "dry-run":
                self.finish("DRY_RUN_OK", f"{selection.title}；未兑换；字段: {fields}")
                return
            if claim_state_from_item(selection.item, self.schedule.month) is True:
                self.save_receipt("ALREADY_CLAIMED", "准备阶段确认本月已领取")
                return
            fire_at = self.schedule.fire_at + random.uniform(0, CFG.fire_jitter_ms) / 1000.0
            log(f"🎯 [{self.account.label}] 已准备 {selection.title}；领取字段: {fields}")
            self.exchange(fire_at)
        except DeadlineExceeded as exc:
            if self.state.stop.is_set():
                self.finish("CANCELLED", "任务已停止")
            else:
                self.stop_exchange("WINDOW_ENDED", f"{exc}；{self.last_message}")
        except Exception as exc:
            self.finish(
                "UNCERTAIN" if self.pending_uncertain else "ERROR",
                f"执行异常 {exc.__class__.__name__}: {exc}",
            )
        finally:
            self.client.close()


def prepare_account(account: Account, state: dict[str, Any], deadline: Optional[float] = None) -> Optional[PreparedAccount]:
    client = TelecomClient(
        timeout=CFG.timeout,
        user_agent=CFG.user_agent,
        state_saver=lambda current: atomic_write_json(_state_file("token_cache.json"), current),
        logger=log,
        debugger=debug,
        enable_unified_login=False,
    )
    try:
        user = client.login(account, state, retry=True)
        if not user:
            client.close()
            return None
        return PreparedAccount(account, client, user)
    except Exception:
        client.close()
        raise


# ---------------------------------------------------------------------------
# 汇总与通知
# ---------------------------------------------------------------------------

def format_summary(results: list[dict[str, Any]], mode: str) -> str:
    lines = [f"📅 {datetime.now(CST).strftime('%Y-%m-%d %H:%M')}", f"🎛️ 模式：{mode}", ""]
    ok_statuses = {"SUCCESS", "ALREADY_CLAIMED", "DRY_RUN_OK", "LOGIN_OK"}
    ok_count = 0
    for result in results:
        ok = result.get("status") in ok_statuses
        ok_count += int(ok)
        lines.append(f"{'✅' if ok else '❌'} {result.get('name') or '账号'}")
        lines.append(f"   👤 {result.get('phone') or '未知'}")
        lines.append(f"   📌 {result.get('status')}: {result.get('message') or '-'}")
        if result.get("attempts"):
            lines.append(f"   🔁 兑换请求：{result['attempts']} 次")
    lines.extend(["", "────────", f"📊 合计：成功 {ok_count} · 失败 {len(results) - ok_count}"])
    return "\n".join(lines)


def notify_title(results: list[dict[str, Any]], mode: str) -> str:
    ok_statuses = {"SUCCESS", "ALREADY_CLAIMED", "DRY_RUN_OK", "LOGIN_OK"}
    ok_count = sum(1 for result in results if result.get("status") in ok_statuses)
    action = {"dry-run": "检查", "login-check": "登录"}.get(mode, "兑换")
    return f"{APP_NAME} {action} ✅ {ok_count}/{len(results)}"


def send_notifications(results: list[dict[str, Any]], mode: str) -> None:
    title = notify_title(results, mode)
    content = format_summary(results, mode)
    if _ql_notify:
        try:
            _ql_notify(title, content)
            return
        except Exception as exc:
            debug(f"青龙通知失败: {exc}")

    if CFG.notify.bark_enabled():
        endpoint = (
            CFG.notify.bark_url.rstrip("/")
            if CFG.notify.bark_url
            else f"{CFG.notify.bark_server.rstrip('/')}/{CFG.notify.bark_key}"
        )
        payload: dict[str, Any] = {
            "title": title,
            "body": content,
            "group": CFG.notify.bark_group,
        }
        for option in ("bark_sound", "bark_icon", "bark_level"):
            value = getattr(CFG.notify, option)
            if value:
                payload[option.replace("bark_", "")] = value
        try:
            requests.post(endpoint, json=payload, timeout=15)
            log("📣 Bark 通知已发送")
        except requests.RequestException as exc:
            log(f"⚠️ Bark 推送失败: {exc}")

    if CFG.notify.pushplus_token:
        try:
            requests.post(
                "https://www.pushplus.plus/send",
                json={
                    "token": CFG.notify.pushplus_token,
                    "title": title,
                    "content": content.replace("\n", "<br>"),
                    "template": "html",
                    "topic": CFG.notify.pushplus_topic,
                },
                timeout=15,
            )
            log("📣 PushPlus 通知已发送")
        except requests.RequestException as exc:
            log(f"⚠️ PushPlus 推送失败: {exc}")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def execute_accounts(
    accounts: Sequence[Account],
    state: RunState,
    schedule: RunSchedule,
    mode: str,
) -> None:
    token_state = load_json(_state_file("token_cache.json"), {})
    if not isinstance(token_state, dict):
        token_state = {}

    prepared_accounts: list[PreparedAccount] = []
    for index, account in enumerate(accounts):
        if state.stop.is_set():
            state.finish(account, "CANCELLED", "任务已停止")
            continue
        if mode == "run":
            try:
                pause_until(schedule.login_at, schedule.end_at, state.stop)
            except DeadlineExceeded as exc:
                state.finish(account, "WINDOW_ENDED", str(exc))
                continue
        try:
            prepared = prepare_account(
                account,
                token_state,
                schedule.end_at if mode == "run" else None,
            )
        except Exception as exc:
            prepared = None
            log(f"❌ [{account.label}] 登录准备异常: {exc.__class__.__name__}: {exc}")
        if prepared is None:
            state.finish(account, "LOGIN_FAIL", "登录或 Ticket 验证失败")
        elif mode == "login-check":
            prepared.client.close()
            state.finish(account, "LOGIN_OK", "登录及 Ticket 验证成功")
        else:
            prepared_accounts.append(prepared)
        if mode == "run" and index < len(accounts) - 1:
            delay = random.uniform(CFG.login_stagger_min_seconds, CFG.login_stagger_max_seconds)
            try:
                pause_until(time.monotonic() + delay, schedule.end_at, state.stop)
            except DeadlineExceeded:
                break

    if mode == "login-check" or not prepared_accounts:
        return

    with ThreadPoolExecutor(max_workers=max(1, min(CFG.max_workers, len(prepared_accounts)))) as executor:
        futures = [
            executor.submit(RightsRunner(prepared, schedule, mode, state).run)
            for prepared in prepared_accounts
        ]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                log(f"❌ 账号任务异常: {exc.__class__.__name__}: {exc}")


def run_main(accounts: Sequence[Account], started: float) -> int:
    mode = CFG.mode
    clock = RunClock.capture()
    if mode == "run":
        target = compute_target_time(clock.now())
        if CFG.max_wait_seconds and (target - clock.now()).total_seconds() > CFG.max_wait_seconds:
            log(f"ℹ️ 距下一场 {target:%m-%d %H:%M} 超过 {CFG.max_wait_seconds:g}s，请临近时间再启动")
            return 2
    else:
        target = clock.now()

    schedule = build_schedule(target, clock)
    month = schedule.month
    claims = load_claims()
    state = RunState()
    pending: list[Account] = []
    for account in accounts:
        if mode == "run" and claims.get(account.phone) == month:
            state.finish(account, "ALREADY_CLAIMED", f"{month} 已有领取记录，跳过")
        else:
            pending.append(account)

    log("=" * 58)
    log(f"{APP_NAME} v{VERSION}")
    log(f"模式：{mode} | 账号：{len(accounts)} | 本次执行：{len(pending)}")
    if mode == "run":
        log(f"目标：{target:%Y-%m-%d %H:%M:%S %z} | 窗口：{CFG.window_seconds}s | 首发：{CFG.advance_ms}ms")
        log(f"登录提前：{CFG.login_lead_seconds}s | Sign 提前：{CFG.sign_lead_seconds}s")
    log(f"权益：{CFG.rights_id or ('标题含“' + CFG.rights_keyword + '”')}")
    log("=" * 58)

    if pending:
        execute_accounts(pending, state, schedule, mode)

    ordered_results: list[dict[str, Any]] = []
    for account in accounts:
        result = state.results.get(account.phone, {"status": "ERROR", "message": "无执行结果"})
        ordered_results.append({
            "name": account.label,
            "phone": mask_phone(account.phone),
            **result,
        })
    summary = format_summary(ordered_results, mode)
    log("\n" + summary)
    try:
        atomic_write_json(
            _state_file("last_report.json"),
            {
                "version": VERSION,
                "mode": mode,
                "generated_at": clock.now().isoformat(),
                "target": target.isoformat(),
                "results": ordered_results,
            },
        )
    except OSError as exc:
        log(f"⚠️ 运行记录保存失败: {exc}")
    send_notifications(ordered_results, mode)

    statuses = [result.get("status") for result in ordered_results]
    if any(status in {"UNCERTAIN", "ERROR"} for status in statuses):
        return 3
    if any(result.get("record_saved") is False for result in ordered_results):
        return 1
    ok = {"SUCCESS", "ALREADY_CLAIMED", "DRY_RUN_OK", "LOGIN_OK"}
    return 0 if all(status in ok for status in statuses) else 1


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="电信等级会员权益兑换")
    parser.add_argument("-c", "--config", default="", help="本地 config.yaml 路径")
    parser.add_argument("--check-config", action="store_true", help="只检查配置，不请求网络")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--login-check", action="store_true", help="只验证登录和 Ticket")
    group.add_argument("--dry-run", action="store_true", help="查询权益列表，不兑换")
    group.add_argument("--run", action="store_true", help="正式准点兑换")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    global CFG, IS_DEBUG
    args = parse_args(argv)
    IS_DEBUG = args.debug or _env("DEBUG") in {"1", "true", "yes"}
    started = time.monotonic()
    try:
        CFG = resolve_config(args.config)
        if args.login_check:
            CFG.mode = "login-check"
        elif args.dry_run:
            CFG.mode = "dry-run"
        elif args.run:
            CFG.mode = "run"
        if args.check_config:
            log("=" * 58)
            log(f"{APP_NAME} v{VERSION}")
            log(f"账号：{len(CFG.accounts)} | 模式：{CFG.mode}")
            log(f"时间：{CFG.hour:02d}:{CFG.minute:02d} | 窗口：{CFG.window_seconds}s")
            log(f"权益：{CFG.rights_id or ('标题含“' + CFG.rights_keyword + '”')}")
            log(f"状态目录：{CFG.state_dir}")
            for account in CFG.accounts:
                log(f"✅ {account.label} {mask_phone(account.phone)} AndroidID={'有' if account.android_id else '无'}")
            return 0
        with RunLock(_state_file("run.lock")):
            return run_main(CFG.accounts, started)
    except FileNotFoundError as exc:
        log(str(exc) or MISSING_CONFIG_HINT)
        return 2
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        log(f"❌ {exc.__class__.__name__}: {exc}")
        return 2
    except KeyboardInterrupt:
        log("⏹️ 用户中止")
        return 130
    except Exception as exc:
        log(f"❌ 执行异常 {exc.__class__.__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
