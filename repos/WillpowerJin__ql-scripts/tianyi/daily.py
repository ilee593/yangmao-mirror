#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
电信营业厅（天翼）签到 + 金豆任务 + 宠物喂养 + 金豆转盘

cron: 30 8 * * *
new Env('电信营业厅签到');

基于社区脚本「电信任务加转盘」重写为仓库统一风格：
  手机号 + 服务密码 + AndroidID 走 appgologin.189.cn 统一认证，
  换取 jt-sign Ticket 后依次执行签到、任务、喂食宠物、查询金豆、转盘抽奖。

青龙环境变量（账号，必填，多账号 & 或换行）：
  TIANYI_ACCOUNTS  JSON 数组（推荐，name 即备注）
    [{"name":"主号","phone":"138...","password":"...","android_id":"..."}]
  或 chinaTelecomAccount / TIANYI_ACCOUNT：
    手机号#服务密码#AndroidID
    手机号#服务密码#AndroidID#备注
    手机号#服务密码##备注          # 不带 AndroidID（已有缓存 Token 时可不填）

可选：
  TIANYI_TIMEOUT              请求超时秒（默认 15）
  TIANYI_LIVE_ROUNDS          每个直播任务观看轮数（默认 11；0 关闭）
  TIANYI_LIVE_INTERVAL        每轮观看间隔秒（默认 15）
  TIANYI_FEED_TIMES           宠物喂食次数上限（默认 10）
  TIANYI_INTER_ACCOUNT_DELAY  账号间隔秒（默认 3）
  TIANYI_STATE_DIR            状态目录（默认 /ql/data/tianyi 或脚本旁 state/）

通知（与 hifiti / huazhu 等共用）：
  BARK_URL 或 BARK_KEY [+ BARK_SERVER]
  BARK_GROUP / BARK_SOUND / BARK_ICON / BARK_LEVEL
  PUSHPLUS_TOKEN / PUSHPLUS_TOPIC
  青龙环境自动调用 notify.py

依赖：requests pycryptodome certifi（本地 yaml 再装 PyYAML）
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

try:
    import requests
except ImportError as exc:
    print(f"❌ 缺少依赖（{exc}）：pip install requests")
    sys.exit(1)

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from telecom_common.auth import (
        DEFAULT_TIMEOUT,
        DEFAULT_UA,
        SIGN_BASE,
        Account,
        TelecomClient,
        encrypt_aes,
        encrypt_rsa,
        response_message,
        result_code,
        shift_encode,
        timestamp_str,
    )
except ImportError as exc:
    print(f"❌ 缺少共享登录模块 telecom_common：{exc}")
    print("   请确保订阅白名单包含 telecom_common，或保留仓库完整目录结构")
    sys.exit(1)

try:
    from requests.packages.urllib3.exceptions import InsecureRequestWarning

    requests.packages.urllib3.disable_warnings(InsecureRequestWarning)
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# 常量（接口与密钥来自原脚本）
# ---------------------------------------------------------------------------

APP_NAME = "电信营业厅"
VERSION = "1.0.0"

SIGN_SUBMIT_URL = f"{SIGN_BASE}/webSign/sign"
SIGN_HOME_URL = f"{SIGN_BASE}/webSign/homepage"
SIGN_EXCHANGE_URL = f"{SIGN_BASE}/webSign/exchangePrize"
SIGN_STATUS_URL = f"{SIGN_BASE}/api/home/userStatusInfo"
SIGN_CONTINUE_URL = f"{SIGN_BASE}/webSign/continueSignDays"
SIGN_REWARD_URL = f"{SIGN_BASE}/paradise/receiveReward"
SIGN_OPEN_MSG_URL = f"{SIGN_BASE}/paradise/openMsg"
SIGN_POLYMERIZE_URL = f"{SIGN_BASE}/webSign/polymerize"
SIGN_FOOD_URL = f"{SIGN_BASE}/paradise/food"
SIGN_PET_URL = f"{SIGN_BASE}/paradise/getParadiseInfo"
SIGN_COIN_URL = f"{SIGN_BASE}/api/home/userCoinInfo"

SHARE_GOLD_URL = "https://appfuwu.189.cn:9021/query/sharingGetGold"
XBK_BASE = "https://xbk.189.cn/xbkapi"

TURNTABLE_QUERY_URL = "https://wapact.189.cn:9001/gateway/golden/api/queryTurnTable"
TURNTABLE_CHECK_URL = "https://wapact.189.cn:9001/gateway/standQuery/detail/check"
TURNTABLE_LOTTERY_URL = "https://wapact.189.cn:9001/gateway/golden/api/lottery"

DEFAULT_BARK_SERVER = "https://api.day.app"
DEFAULT_BARK_GROUP = "电信营业厅"
DEFAULT_LIVE_ROUNDS = 11
DEFAULT_LIVE_INTERVAL = 15
DEFAULT_FEED_TIMES = 10
DEFAULT_INTER_ACCOUNT_DELAY = 3

MISSING_CONFIG_HINT = (
    "❌ 未找到账号配置。\n"
    "📝 青龙：设置 chinaTelecomAccount = 手机号#服务密码#AndroidID（多账号 & 或换行）\n"
    "📝 本地：cp config.example.yaml config.yaml 并填写"
)

IS_DEBUG = False

# 青龙面板统一通知
_ql_notify = None
try:
    from notify import send as _ql_notify  # type: ignore
except Exception:
    try:
        from utils.notify import send as _ql_notify  # type: ignore
    except Exception:
        _ql_notify = None


# ---------------------------------------------------------------------------
# 日志与小工具
# ---------------------------------------------------------------------------

def log(msg: str = "") -> None:
    print(msg, flush=True)


def debug(msg: str) -> None:
    if IS_DEBUG:
        print(f"🔍 [DEBUG] {msg}", flush=True)


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value.strip() if value is not None and value.strip() else default


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def mask_phone(phone: str) -> str:
    phone = (phone or "").strip()
    if len(phone) >= 7:
        return f"{phone[:3]}****{phone[-4:]}"
    return phone or "未知"


BASE36_CHARS = "0123456789abcdefghijklmnopqrstuvwxyz"


def base36_encode(value: int) -> str:
    if value <= 0:
        return "0"
    out = ""
    while value:
        value, remainder = divmod(value, 36)
        out = BASE36_CHARS[remainder] + out
    return out


def generate_device_id() -> str:
    """与星播客 H5 的 x_device_id 格式一致：d_<base36 毫秒>_<10 位随机>。"""
    stamp = base36_encode(int(time.time() * 1000))
    suffix = "".join(random.choice(BASE36_CHARS) for _ in range(10))
    return f"d_{stamp}_{suffix}"


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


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
class AppConfig:
    accounts: list[Account] = field(default_factory=list)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    timeout: int = DEFAULT_TIMEOUT
    live_rounds: int = DEFAULT_LIVE_ROUNDS
    live_interval: int = DEFAULT_LIVE_INTERVAL
    feed_times: int = DEFAULT_FEED_TIMES
    inter_account_delay: int = DEFAULT_INTER_ACCOUNT_DELAY
    state_dir: str = ""
    user_agent: str = DEFAULT_UA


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
    if not phone or not password:
        return None
    name = str(
        item.get("name") or item.get("note") or item.get("remark") or f"账号{index}"
    ).strip()
    android_id = str(
        item.get("android_id") or item.get("androidId") or item.get("device_id") or ""
    ).strip()
    return Account(name=name, phone=phone, password=password, android_id=android_id)


def _parse_accounts_json(raw: str) -> list[Account]:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("TIANYI_ACCOUNTS 必须是 JSON 数组")
    accounts: list[Account] = []
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"TIANYI_ACCOUNTS[{i}] 必须是对象")
        acc = _parse_account_item(item, i + 1)
        if acc:
            accounts.append(acc)
    return accounts


def _parse_account_line(line: str, index: int) -> Optional[Account]:
    parts = line.split("#", 3)
    phone = parts[0].strip()
    password = parts[1].strip() if len(parts) > 1 else ""
    android_id = parts[2].strip() if len(parts) > 2 else ""
    name = parts[3].strip() if len(parts) > 3 else ""
    if not phone or not password:
        return None
    return Account(
        name=name or f"账号{index}",
        phone=phone,
        password=password,
        android_id=android_id,
    )


def _parse_accounts_from_env() -> list[Account]:
    raw_json = _env("TIANYI_ACCOUNTS")
    if raw_json:
        try:
            accounts = _parse_accounts_json(raw_json)
            if accounts:
                return accounts
        except Exception as exc:
            log(f"⚠️ TIANYI_ACCOUNTS 解析失败，回退到分隔字符串：{exc}")

    raw = (
        _env("chinaTelecomAccount")
        or _env("TIANYI_ACCOUNT")
        or _env("TELECOM_ACCOUNTS")
    )
    accounts = []
    for i, line in enumerate(re.split(r"[&\n]", raw), 1):
        line = line.strip()
        if not line:
            continue
        acc = _parse_account_line(line, i)
        if acc:
            accounts.append(acc)
    return accounts


def _merge_accounts(*groups: list[Account]) -> list[Account]:
    seen: set[str] = set()
    merged: list[Account] = []
    for group in groups:
        for acc in group:
            if not acc.phone or not acc.password or acc.phone in seen:
                continue
            seen.add(acc.phone)
            merged.append(acc)
    return merged


def _default_state_dir() -> str:
    override = _env("TIANYI_STATE_DIR")
    if override:
        return override
    if Path("/ql/data").is_dir():
        return "/ql/data/tianyi"
    return str(SCRIPT_DIR / "state")


def load_config_yaml(path: Path) -> AppConfig:
    try:
        import yaml
    except ImportError as exc:
        raise ImportError("本地 yaml 配置需要 PyYAML：pip install PyYAML") from exc
    if not path.is_file():
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with path.open("r", encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}

    accounts: list[Account] = []
    for i, item in enumerate(raw.get("accounts") or [], 1):
        if not isinstance(item, dict):
            raise ValueError(f"accounts[{i - 1}] 格式错误")
        acc = _parse_account_item(item, i)
        if acc:
            accounts.append(acc)

    # 兼容 bark: 与 notify:（bark_url / bark_key）两种写法
    bark = raw.get("bark") or raw.get("notify") or {}
    pushplus = raw.get("pushplus") or {}
    env_notify = load_notify_from_env()
    bark_url, bark_key = _normalize_bark(
        str(bark.get("url") or bark.get("bark_url") or ""),
        str(bark.get("key") or bark.get("bark_key") or ""),
    )
    notify = NotifyConfig(
        bark_url=env_notify.bark_url or bark_url,
        bark_key=env_notify.bark_key or bark_key,
        bark_server=(env_notify.bark_server if env_notify.bark_enabled() else str(bark.get("server") or DEFAULT_BARK_SERVER)).rstrip("/"),
        bark_group=_env("BARK_GROUP") or str(bark.get("group") or DEFAULT_BARK_GROUP),
        bark_sound=env_notify.bark_sound or str(bark.get("sound") or ""),
        bark_icon=env_notify.bark_icon or str(bark.get("icon") or ""),
        bark_level=env_notify.bark_level or str(bark.get("level") or ""),
        pushplus_token=env_notify.pushplus_token or str(pushplus.get("token") or ""),
        pushplus_topic=env_notify.pushplus_topic or str(pushplus.get("topic") or ""),
    )
    return AppConfig(
        accounts=accounts,
        notify=notify,
        timeout=int(raw.get("timeout") or DEFAULT_TIMEOUT),
        live_rounds=(
            int(raw["live_rounds"])
            if raw.get("live_rounds") is not None
            else DEFAULT_LIVE_ROUNDS
        ),
        live_interval=int(raw.get("live_interval") or DEFAULT_LIVE_INTERVAL),
        feed_times=int(raw.get("feed_times") or DEFAULT_FEED_TIMES),
        inter_account_delay=int(raw.get("inter_account_delay") or DEFAULT_INTER_ACCOUNT_DELAY),
        state_dir=str(raw.get("state_dir") or ""),
        user_agent=str(raw.get("user_agent") or DEFAULT_UA),
    )


def resolve_config(config_path: Optional[str] = None) -> AppConfig:
    yaml_path = Path(config_path).expanduser() if config_path else SCRIPT_DIR / "config.yaml"
    yaml_cfg = load_config_yaml(yaml_path) if yaml_path.is_file() else None

    env_accounts = _parse_accounts_from_env()
    yaml_accounts = list(yaml_cfg.accounts) if yaml_cfg else []
    accounts = _merge_accounts(env_accounts, yaml_accounts)
    if not accounts:
        raise FileNotFoundError(MISSING_CONFIG_HINT)

    cfg = yaml_cfg or AppConfig()
    cfg.accounts = accounts
    if yaml_cfg is None:
        cfg.notify = load_notify_from_env()

    cfg.timeout = _env_int("TIANYI_TIMEOUT", cfg.timeout)
    cfg.live_rounds = _env_int("TIANYI_LIVE_ROUNDS", cfg.live_rounds)
    cfg.live_interval = _env_int("TIANYI_LIVE_INTERVAL", cfg.live_interval)
    cfg.feed_times = _env_int("TIANYI_FEED_TIMES", cfg.feed_times)
    cfg.inter_account_delay = _env_int("TIANYI_INTER_ACCOUNT_DELAY", cfg.inter_account_delay)
    cfg.state_dir = _env("TIANYI_STATE_DIR") or cfg.state_dir or _default_state_dir()
    cfg.user_agent = _env("TIANYI_UA") or cfg.user_agent or DEFAULT_UA
    return cfg


# ---------------------------------------------------------------------------
# 本地状态（Token 缓存）
# ---------------------------------------------------------------------------

def _state_file(cfg: AppConfig) -> Path:
    return Path(cfg.state_dir).expanduser() / "token_cache.json"


def load_state(cfg: AppConfig) -> dict[str, Any]:
    path = _state_file(cfg)
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as exc:
        debug(f"读取状态缓存失败: {exc}")
    return {}


def save_state(cfg: AppConfig, state: dict[str, Any]) -> None:
    path = _state_file(cfg)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        log(f"⚠️ 写入状态缓存失败: {exc}")


# ---------------------------------------------------------------------------
# 单账号任务流程
# ---------------------------------------------------------------------------

class AccountRunner:
    def __init__(
        self,
        client: TelecomClient,
        account: Account,
        cfg: AppConfig,
        state: dict[str, Any],
    ):
        self.client = client
        self.account = account
        self.cfg = cfg
        self.state = state
        self.user: dict[str, Any] = {}
        self._xtoken = ""
        self._device_id = ""

    @property
    def masked(self) -> str:
        return mask_phone(self.account.phone)

    def _signed(self, path: str, payload: dict[str, Any], sign_key: str) -> Any:
        return self.client.signed(path, payload, sign_key)

    def run(self, check_only: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "name": self.account.name,
            "phone": self.masked,
            "ok": False,
            "sign": "",
            "awards": [],
            "tasks": [],
            "feed": "",
            "pet": "",
            "coin": "",
            "coin_note": "",
            "draws": 0,
            "prizes": [],
            "message": "",
        }

        log(f"🔐 [{self.account.name}] 登录 {self.masked}")
        user = self.client.login(self.account, self.state, retry=True)
        if not user:
            result["message"] = "登录失败（检查手机号 / 服务密码 / AndroidID）"
            log(f"❌ [{self.account.name}] {result['message']}")
            return result
        self.user = user
        log(f"👤 [{self.account.name}] {self.masked} 登录成功")

        sign_key, _ = self.client.sso_sign(str(self.user["uid"]))
        if not sign_key:
            result["message"] = "jt-sign SSO 失败，无法签到"
            log(f"❌ [{self.account.name}] {result['message']}")
            return result

        if check_only:
            self._query_pet(result, sign_key)
            self._query_coin(result, sign_key)
            result["ok"] = True
            result["message"] = "账号正常"
            return result

        sign_ok = self._sign(result, sign_key)
        self._awards(result, sign_key)
        self._tasks(result, sign_key)
        self._feed(result, sign_key)
        self._query_pet(result, sign_key)
        self._query_coin(result, sign_key)
        self._lottery(result)

        result["ok"] = sign_ok
        result["message"] = "签到完成" if sign_ok else "签到未成功"
        log(f"{'✅' if sign_ok else '⚠️'} [{self.account.name}] {result['message']}")
        return result

    # --- 签到与奖励 ---

    def _sign(self, result: dict[str, Any], sign_key: str) -> bool:
        res = self.client.api(
            SIGN_SUBMIT_URL,
            json={"encode": encrypt_aes({"phone": self.account.phone, "date": int(time.time() * 1000)})},
            headers={"sign": sign_key},
        )
        if not isinstance(res, dict) or not res:
            result["sign"] = "无响应"
            log(f"❌ [签到] {self.masked} 无响应")
            return False
        message = response_message(res) or "成功"
        result["sign"] = message
        failed = any(word in message for word in ("失败", "错误", "异常", "过期", "无效", "未登录"))
        log(f"{'✅' if not failed else '⚠️'} [签到] {self.masked}: {message}")
        return not failed

    def _awards(self, result: dict[str, Any], sign_key: str) -> None:
        checks = (
            ("api/home/userStatusInfo", "signDay", ["7"], "连签"),
            ("webSign/continueSignDays", "continueSignDays", ["15", "28"], "累签"),
        )
        for path, key, days_list, label in checks:
            res = self._signed(path, {"phone": self.account.phone}, sign_key)
            if not isinstance(res, dict):
                continue
            data = res.get("data")
            days = data.get(key) if isinstance(data, dict) and key in data else res.get(key, 0)
            days = str(days)
            log(f"📅 [{label}] {self.masked}: {days} 天")
            if days in days_list:
                exchange = self._signed(
                    "webSign/exchangePrize",
                    {"phone": self.account.phone, "type": days},
                    sign_key,
                )
                message = response_message(exchange) or "已领取"
                result["awards"].append(f"{label} {days} 天：{message}")
                log(f"🎁 [领奖] {self.masked} {label} {days} 天: {message}")

    # --- 任务列表 ---

    def _tasks(self, result: dict[str, Any], sign_key: str) -> None:
        tasks = self._signed(
            "webSign/homepage",
            {"phone": self.account.phone, "shopId": "20001", "type": "hg_qd_zrwzjd"},
            sign_key,
        )
        if not isinstance(tasks, dict):
            log(f"❌ [任务] {self.masked} 任务列表获取失败")
            return
        items = ((tasks.get("data") or {}).get("biz") or {}).get("adItems") or []
        for task in items:
            if str(task.get("taskState")) not in ("0", "1"):
                continue
            title = self._task_title(task)
            content = str(task.get("contentOne") or "")

            message = ""
            if content == "3":
                if not task.get("rewardId"):
                    continue
                res = self._signed(
                    "paradise/receiveReward",
                    {"phone": self.account.phone, "rewardId": task["rewardId"]},
                    sign_key,
                )
                message = response_message(res) or "已领取"
            elif content == "5":
                res = self._signed(
                    "paradise/openMsg",
                    {"phone": self.account.phone},
                    sign_key,
                )
                message = response_message(res) or "已打开"
            elif content == "6":
                res = self.client.api(
                    SHARE_GOLD_URL,
                    json={
                        "headerInfos": {
                            "code": "sharingGetGold",
                            "timestamp": timestamp_str(),
                            "broadAccount": "",
                            "broadToken": "",
                            "clientType": "#9.6.1#channel50#iPhone 14 Pro Max#",
                            "shopId": "20002",
                            "source": "110003",
                            "sourcePassword": "Sid98s",
                            "token": self.user.get("token", ""),
                            "userLoginName": self.user.get("phoneNbr", ""),
                        },
                        "content": {
                            "attach": "test",
                            "fieldData": {
                                "shareSource": "3",
                                "userId": self.user.get("userId", ""),
                                "account": shift_encode(self.user.get("phoneNbr", "")),
                            },
                        },
                    },
                )
                message = response_message(res) or "已分享"
            elif content in ("10", "13"):
                message = self._watch_live()
            elif content == "18":
                res = self._signed(
                    "webSign/polymerize",
                    {"phone": self.account.phone, "jobId": task.get("taskId")},
                    sign_key,
                )
                message = response_message(res) or "已完成"
            else:
                continue

            if message:
                result["tasks"].append(f"{title}：{message}")
                log(f"📝 [任务] {self.masked} {title}: {message}")
            time.sleep(2)

    @staticmethod
    def _task_title(task: dict[str, Any]) -> str:
        text = str(task.get("title") or "").strip()
        return text.split()[0] if text else "任务"

    def _x_device_id(self) -> str:
        if self._device_id:
            return self._device_id
        cached = self.state.get("_x_device_id")
        if isinstance(cached, str) and cached:
            self._device_id = cached
            return cached
        self._device_id = generate_device_id()
        self.state["_x_device_id"] = self._device_id
        save_state(self.cfg, self.state)
        return self._device_id

    def _fetch_xtoken(self) -> str:
        device_id = self._x_device_id()
        try:
            resp = self.client.session.get(
                f"{XBK_BASE}/api/auth/jump",
                params={
                    "userID": self.user.get("uid", ""),
                    "version": "9.3.3",
                    "type": "room",
                    "l": "renwu",
                },
                headers={"X-Device-Id": device_id},
                allow_redirects=False,
                timeout=self.cfg.timeout,
            )
        except Exception as exc:
            log(f"⚠️ [直播] 获取跳转失败: {exc}")
            return ""
        match = re.search(r"usercode=([A-Za-z0-9_\-]+)", resp.headers.get("location") or "")
        if not match:
            return ""
        token_res = self.client.api(
            f"{XBK_BASE}/api/auth/userinfo/codeToken",
            json={"usercode": match.group(1)},
            headers={"X-Device-Id": device_id},
        )
        if isinstance(token_res, dict) and str(token_res.get("code")) == "0":
            return str((token_res.get("data") or {}).get("token") or "")
        debug(f"[直播] codeToken 失败: {response_message(token_res) or result_code(token_res)}")
        return ""

    def _watch_live(self) -> str:
        if self.cfg.live_rounds <= 0:
            return "已关闭直播观看"
        if not self._xtoken:
            self._xtoken = self._fetch_xtoken()
        if not self._xtoken:
            return "未获取直播 Token，跳过"

        device_id = self._x_device_id()
        headers = {
            "Authorization": f"Bearer {encrypt_rsa(self._xtoken, 'mall', 'b64')}",
            "X-Device-Id": device_id,
        }
        done = 0
        for _ in range(self.cfg.live_rounds):
            live_id = random.randint(1000, 1999)
            init = self.client.api(
                f"{XBK_BASE}/lteration/liveTask/index/watchLiveInit",
                json={"period": 1, "liveId": live_id},
                headers=headers,
            )
            if not isinstance(init, dict) or str(init.get("code")) != "0":
                break
            time.sleep(self.cfg.live_interval)
            watched = self.client.api(
                f"{XBK_BASE}/lteration/liveTask/index/watchLive",
                json={"period": 1, "liveId": live_id, "key": init.get("data")},
                headers=headers,
            )
            if not isinstance(watched, dict) or str(watched.get("code")) != "0":
                break
            done += 1
            log(f"📺 [直播] {self.masked} 观看直播[{live_id}]成功")
        return f"观看直播 {done} 次" if done else "观看直播未成功"

    # --- 宠物 / 金豆 / 抽奖 ---

    def _feed(self, result: dict[str, Any], sign_key: str) -> None:
        count = 0
        for i in range(self.cfg.feed_times):
            res = self._signed("paradise/food", {"phone": self.account.phone}, sign_key)
            message = response_message(res)
            if not message or "最大" in message:
                break
            count += 1
            log(f"🍖 [喂食] {self.masked} 第{i + 1}次: {message}")
            time.sleep(1)
        result["feed"] = f"{count} 次" if count else "无需喂食 / 已达上限"

    def _query_pet(self, result: dict[str, Any], sign_key: str) -> None:
        res = self._signed("paradise/getParadiseInfo", {"phone": self.account.phone}, sign_key)
        if isinstance(res, dict) and result_code(res) == "0":
            level_info = (res.get("userInfo") or {}).get("levelInfoMap") or {}
            if level_info:
                result["pet"] = (
                    f"Lv.{level_info.get('level', 0)}"
                    f"（成长 {level_info.get('growthValue', 0)}"
                    f"/{level_info.get('fullGrowthCoinValue', 0)}）"
                )
            else:
                result["pet"] = "未返回等级数据"
        else:
            result["pet"] = f"查询失败：{response_message(res) or result_code(res) or '无响应'}"
        log(f"🐾 [宠物] {self.masked} {result['pet']}")

    def _query_coin(self, result: dict[str, Any], sign_key: str) -> None:
        res = self._signed("api/home/userCoinInfo", {"phone": self.account.phone}, sign_key)
        if isinstance(res, dict) and result_code(res) == "0":
            result["coin"] = str(res.get("totalCoin") or 0)
            amount_ex = res.get("amountEx")
            if amount_ex:
                expire = ""
                try:
                    if res.get("expireDate"):
                        expire = datetime.fromtimestamp(int(res["expireDate"]) / 1000).strftime("%Y-%m")
                except Exception:
                    expire = ""
                result["coin_note"] = f"{expire}月底将过期 {amount_ex} 金豆"
            log(f"🪙 [金豆] {self.masked} 余额: {result['coin']}")
            if result["coin_note"]:
                log(f"⏳ [金豆] {self.masked} {result['coin_note']}")
        else:
            result["coin"] = f"查询失败：{response_message(res) or result_code(res) or '无响应'}"
            log(f"🪙 [金豆] {self.masked} {result['coin']}")

    def _lottery(self, result: dict[str, Any]) -> None:
        authorization = self.user.get("Authorization")
        if not authorization:
            return

        headers = {"Authorization": authorization}
        table = self.client.api(
            TURNTABLE_QUERY_URL,
            method="GET",
            params={"userType": 1, "_": int(time.time() * 1000)},
            headers=headers,
        )
        if not isinstance(table, dict) or str(table.get("code")) != "0":
            log(f"⚠️ [抽奖] {self.masked} 转盘查询失败: {response_message(table) or '无响应'}")
            return
        activity_id = ((table.get("biz") or {}).get("wzTurntable") or {}).get("code")
        if not activity_id:
            log(f"⚠️ [抽奖] {self.masked} 未获取活动 ID")
            return

        check = self.client.api(
            TURNTABLE_CHECK_URL,
            method="GET",
            params={"activityId": activity_id},
            headers=headers,
        )
        info = ((check.get("biz") or {}).get("resultInfo") or {}) if isinstance(check, dict) else {}
        try:
            remaining = int(info.get("userMaximum") or 0) - int(info.get("userCount") or 0)
        except (TypeError, ValueError):
            remaining = 0
        remaining = max(0, remaining)
        result["draws"] = remaining
        log(f"🎰 [抽奖] {self.masked} 可抽 {remaining} 次")

        for _ in range(remaining):
            lottery = self.client.api(
                TURNTABLE_LOTTERY_URL,
                json={"activityId": activity_id},
                headers=headers,
            )
            prize = ""
            if isinstance(lottery, dict):
                prize = str(
                    ((lottery.get("biz") or {}).get("resultInfo") or {}).get("title") or ""
                )
            if prize:
                result["prizes"].append(prize)
                log(f"🎁 [抽奖] {self.masked} 抽奖结果: {prize}")
            else:
                log(f"🎁 [抽奖] {self.masked} 未中奖 / 次数已用完")
            time.sleep(2)


# ---------------------------------------------------------------------------
# 汇总与通知
# ---------------------------------------------------------------------------

def _join_items(items: list[str], limit: int = 6) -> str:
    if not items:
        return ""
    if len(items) <= limit:
        return "；".join(items)
    return "；".join(items[:limit]) + f"；等 {len(items)} 项"


def format_summary(results: list[dict[str, Any]], check_only: bool = False) -> str:
    lines = [f"📅 {datetime.now().strftime('%m-%d %H:%M')}", ""]
    ok_count = sum(1 for item in results if item.get("ok"))
    for i, res in enumerate(results):
        lines.append(f"{'✅' if res.get('ok') else '❌'} {res.get('name') or '账号'}")
        lines.append(f"   👤 账号：{res.get('phone') or '未知'}")
        if check_only:
            if res.get("ok"):
                if res.get("pet"):
                    lines.append(f"   🐾 宠物：{res['pet']}")
                if res.get("coin"):
                    lines.append(f"   🪙 金豆：{res['coin']}")
            elif res.get("message"):
                lines.append(f"   ⚠️ {res['message']}")
        else:
            lines.append(f"   ✍️ 签到：{res.get('sign') or '未执行'}")
            if res.get("awards"):
                lines.append(f"   🎁 奖励：{_join_items(res['awards'], 4)}")
            if res.get("tasks"):
                lines.append(f"   📋 任务：{_join_items(res['tasks'])}")
            if res.get("feed"):
                lines.append(f"   🍖 喂食：{res['feed']}")
            if res.get("pet"):
                lines.append(f"   🐾 宠物：{res['pet']}")
            if res.get("coin"):
                coin = res["coin"]
                if res.get("coin_note"):
                    coin += f"（{res['coin_note']}）"
                lines.append(f"   🪙 金豆：{coin}")
            if res.get("draws"):
                prize_text = _join_items(res.get("prizes") or [], 6) or "未中奖"
                lines.append(f"   🎰 抽奖：{res['draws']} 次 · {prize_text}")
            if not res.get("ok") and res.get("message"):
                lines.append(f"   ⚠️ {res['message']}")
        if i < len(results) - 1:
            lines.append("")
    lines.append("")
    lines.append("────────")
    if ok_count == len(results):
        lines.append(f"📊 合计：{ok_count}/{len(results)} 全部成功 🎉")
    elif ok_count == 0:
        lines.append(f"📊 合计：0/{len(results)} 全部失败")
    else:
        lines.append(f"📊 合计：成功 {ok_count} · 失败 {len(results) - ok_count}")
    return "\n".join(lines)


def format_notify_title(results: list[dict[str, Any]], check_only: bool = False) -> str:
    action = "查询" if check_only else "签到"
    ok_count = sum(1 for item in results if item.get("ok"))
    total = len(results)
    if total == 0:
        return f"{APP_NAME} 每日{action}"
    if ok_count == total:
        return f"{APP_NAME} {action} ✅ {ok_count}/{total}"
    if ok_count == 0:
        return f"{APP_NAME} {action} ❌ 0/{total}"
    return f"{APP_NAME} {action} ⚠️ {ok_count}/{total}"


def send_notifications(cfg: AppConfig, results: list[dict[str, Any]], check_only: bool = False) -> None:
    title = format_notify_title(results, check_only)
    content = format_summary(results, check_only)

    # 1. 青龙面板统一通知
    if _ql_notify:
        try:
            log("📣 通知状态: 正在调用青龙面板统一通知发送推送 🚀")
            _ql_notify(title, content)
            return
        except Exception as exc:
            debug(f"青龙通知发送失败: {exc}")

    # 2. Bark
    if cfg.notify.bark_enabled():
        endpoint = (
            cfg.notify.bark_url.rstrip("/")
            if cfg.notify.bark_url
            else f"{cfg.notify.bark_server.rstrip('/')}/{cfg.notify.bark_key}"
        )
        payload: dict[str, Any] = {
            "title": title,
            "body": content,
            "group": cfg.notify.bark_group or DEFAULT_BARK_GROUP,
        }
        for option in ("bark_sound", "bark_icon", "bark_level"):
            value = getattr(cfg.notify, option)
            if value:
                payload[option.replace("bark_", "")] = value
        try:
            resp = requests.post(endpoint, json=payload, timeout=15)
            if resp.status_code >= 400:
                requests.get(
                    f"{endpoint}/{quote(title, safe='')}/{quote(content, safe='')}",
                    timeout=15,
                )
            log("📣 通知状态: 已发送至 iOS Bark 推送 📱")
        except Exception as exc:
            log(f"⚠️ Bark 推送失败: {exc}")
    else:
        log("📣 未配置 BARK_URL / BARK_KEY，跳过 Bark 推送")

    # 3. PushPlus
    if cfg.notify.pushplus_token:
        try:
            requests.post(
                "https://www.pushplus.plus/send",
                json={
                    "token": cfg.notify.pushplus_token,
                    "title": title,
                    "content": content.replace("\n", "<br>"),
                    "template": "html",
                    "topic": cfg.notify.pushplus_topic or "",
                },
                timeout=15,
            )
            log("📣 通知状态: 已发送至 PushPlus 微信推送 💬")
        except Exception as exc:
            log(f"⚠️ PushPlus 推送失败: {exc}")


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="电信营业厅签到 + 金豆任务 + 转盘")
    parser.add_argument("--config", help="本地 yaml 配置路径")
    parser.add_argument("--check", action="store_true", help="仅登录并查询宠物/金豆，不签到、不做任务、不抽奖")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")
    args = parser.parse_args(argv)

    global IS_DEBUG
    IS_DEBUG = args.debug or _env("DEBUG") in ("1", "true", "yes")

    log("=" * 50)
    log(f"📱 {APP_NAME} v{VERSION} " + ("（仅查询）" if args.check else ""))
    log(f"⏰ 执行时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    log("=" * 50)

    try:
        cfg = resolve_config(args.config)
    except FileNotFoundError as exc:
        log(str(exc) or MISSING_CONFIG_HINT)
        return 1
    except Exception as exc:
        log(f"❌ 读取配置失败: {exc}")
        return 1

    log(f"👥 共 {len(cfg.accounts)} 个账号")
    state = load_state(cfg)
    results: list[dict[str, Any]] = []

    for i, account in enumerate(cfg.accounts):
        log("=" * 50)
        log(f"🚀 开始执行 {account.name}（{mask_phone(account.phone)}）")
        client = TelecomClient(
            cfg,
            state_saver=lambda current: save_state(cfg, current),
            logger=log,
            debugger=debug,
        )
        try:
            runner = AccountRunner(client, account, cfg, state)
            results.append(runner.run(check_only=args.check))
        finally:
            client.close()
        if i < len(cfg.accounts) - 1 and cfg.inter_account_delay > 0:
            log(f"⏳ 等待 {cfg.inter_account_delay} 秒后执行下一个账号…")
            time.sleep(cfg.inter_account_delay)

    summary = format_summary(results, check_only=args.check)
    log("\n" + summary)
    log("\n🎊 所有账号任务执行完成!")

    send_notifications(cfg, results, check_only=args.check)
    return 0 if any(item.get("ok") for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
