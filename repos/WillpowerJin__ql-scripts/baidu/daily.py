#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
百度推荐官（优选推荐官）每日任务：做任务攒金币，金币兑换后提现

cron: 20 9 * * *
new Env('百度推荐官');

基于社区脚本「百度体验官 1.1」重写为仓库统一风格：
  账密登录（RSA 加密 + 短信二次验证）或 Cookie 登录
  → 面板任务（商品点击 / 随机搜索 / 京东券 / 穿搭助手）
  → 可选自动兑换 + 提现。已移除原脚本的邀请绑定与推广内容。

青龙环境变量（账号，二选一）：
  BAIDU_ACCOUNTS   备注#手机号#密码[#代理]      多账号用 & 或换行分隔
                   代理格式 host:port[:user:pass] 或 user:pass@host:port
  BAIDU_COOKIE     备注#BDUSS=xxx; STOKEN=xxx   多账号用 & 或换行分隔
                   （不带备注则整串视为一个账号的 Cookie）

可选环境变量：
  BAIDU_TASK_TYPES   做哪些任务，逗号分隔，默认 cardclk,randomsearch,jump,dress
  BAIDU_MAX_PER_TASK 每任务最多次数，默认 0 = 跑满
  BAIDU_CASH_OUT     1 = 任务做完自动兑换 + 提现，默认 0
  BAIDU_SMS_CODE     短信验证码（登录触发二验时，面板里改这个变量）
  BAIDU_SMS_WAIT     等验证码秒数，默认 60
  BAIDU_CUID/BAIDU_ZID  设备指纹，建议填自己真机抓包值（默认内置值）
  BAIDU_PROXY_POOL   全局代理池，多个换行分隔（账号自带代理优先）
  BAIDU_DELAY        任务间隔秒，格式 "5-10"
  BAIDU_TIMEOUT      请求超时秒，默认 25

通知（与仓库其它脚本共用）：
  BARK_URL 或 BARK_KEY [+ BARK_SERVER]；BARK_GROUP / BARK_SOUND / BARK_ICON / BARK_LEVEL
  PUSHPLUS_TOKEN / PUSHPLUS_TOPIC
  青龙环境自动调用 notify.py

依赖：requests（本地用 config.yaml 时再加 PyYAML）

说明：
  - 金币 14000 : 1 元（Lv.1），提现最低 0.5 元；
    提现前需先在百付宝 epay.baidu.com 绑定支付宝。
  - 密码只用于登录换 BDUSS，登录态缓存在本地 state/accounts.json（600 权限，不入仓库）。
  - 百度风控较常见（anti / 50052）：换 IP、降频可缓解，严重时账号当天跳过。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html as html_lib
import json
import logging
import os
import random
import re
import sqlite3
import sys
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import requests
except ImportError:
    print("❌ 缺少依赖：pip install requests")
    print("   青龙：【依赖管理】->【Python3】安装 requests")
    sys.exit(1)

SCRIPT_DIR = Path(__file__).resolve().parent
STATE_DIR = SCRIPT_DIR / "state"
STATE_FILE = STATE_DIR / "accounts.json"

_log = logging.getLogger("baidu")

# 日志级别 → emoji（替代 [INFO]/[WARNING] 文本标签）
_LEVEL_EMOJI = {"DEBUG": "🔍", "INFO": "ℹ️ ", "WARNING": "⚠️ ", "ERROR": "❌", "CRITICAL": "❌"}


class EmojiFormatter(logging.Formatter):
    """时间 + emoji 级别图标，不用 [INFO]/[WARNING] 文本标签"""

    def format(self, record: logging.LogRecord) -> str:
        record.emoji = _LEVEL_EMOJI.get(record.levelname, "")  # type: ignore[attr-defined]
        return super().format(record)

# 青龙面板统一通知
_ql_notify = None
try:
    from notify import send as _ql_notify  # type: ignore
except Exception:
    try:
        from utils.notify import send as _ql_notify  # type: ignore
    except Exception:
        _ql_notify = None

# ============================================================
# 常量（来自原脚本抓包值）
# ============================================================

TPL = "bs_andr"
APP_ID = "1"
APP_VERSION = "15.84.0.10"
SDK_VERSION = "9.16.2.3"
CAP_AK = "1e3f2dd1c81f2075171a547893391274"
CAP_SCENE = "login"
CAP_REFER = "https://wappass.baidu.com/static/activity/pass-machine.html"
CAP_SIG = "13cd337d8f0d0e83d2d391196d728583"
LOGIN_SIG = "e8f135c027eb40c6db666758de083f5b"
CV = "170601"

UA_LOGIN = "tpl:bs_andr;android_sapi_v9.16.2.3"
UA_DALVIK = "Dalvik/2.1.0 (Linux; U; Android 13; 23013RK75C Build/TKQ1.220905.001)"
UA_APP = (
    "Mozilla/5.0 (Linux; Android 13; 23013RK75C Build/TKQ1.220905.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/142.0.7444.58 "
    "Mobile Safari/537.36 T7/15.84 SP-engine/3.66.0 bd_dvt/0 "
    "baiduboxapp/15.84.0.10 (Baidu; P1 13) NABar/1.0"
)
UA_H5 = (
    "Mozilla/5.0 (Linux; Android 13; 23013RK75C Build/TKQ1.220905.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/104.0.5112.97 "
    "Mobile Safari/537.36 Sapi_9.16.2.3_Android"
)

# 百度登录裸 RSA 公钥（1024 位，无填充）
_E1024 = 65537
_N1024 = int(
    "B3C61EBBA4659C4CE3639287EE871F1F48F7930EA977991C7AFE3CC442FEA496"
    "43212E7D570C853F368065CC57A2014666DA8AE7D493FD47D171C0D894EEE3ED7"
    "F99F6798B7FFD7B5873227038AD23E3197631A8CB642213B9F27D4901AB0D92BF"
    "A27542AE890855396ED92775255C977F5C302F1E7ED4B1E369C12CB6B1822F", 16)

SHOP = "https://shopping.baidu.com"
KOC_ASYNC = SHOP + "/koc/v2/async"
CARDCLK_REGISTER = SHOP + "/api/task/cardclk/register"
FISSION = SHOP + "/api/fission/complete"
JUMP_TASK = SHOP + "/koc/v2/complete/jumpTask"
DRESS_BASE = "https://aishopping.baidu.com"
DRESS_TYPE = "dress_helper"
WIDGET_API = "https://wappass.baidu.com/v3/api/auth/widget"
WIDGET_OK = 110000
ERR_CODE_WRONG = 810003
ERR_SEND_MUCH = 500010

ALL_TASK_TYPES = ("cardclk", "randomsearch", "jump", "dress")

DEFAULT_BARK_SERVER = "https://api.day.app"
DEFAULT_BARK_GROUP = "百度推荐官"
DEFAULT_TIMEOUT = 25
DEFAULT_DELAY_MIN = 5.0
DEFAULT_DELAY_MAX = 10.0
DEFAULT_SMS_WAIT = 60

# 内置设备指纹（真机抓包值）。更稳的做法：BAIDU_CUID/BAIDU_ZID 填自己真机的
DEFAULT_ZID = ("ysK2zNmW0AWPuKSIGLo1XqeQhJ4Rb-CmqUcJzuNgqZHo-YfF6qGouiPf5MbqSObvhjB"
               "_K2V0059tafl9uxgwWtg")

# 青龙/面板环境变量数据库（运行中改 SMS_CODE 也能读到）
_PANEL_DBS = ("/ql/data/db/daidai.db", "/app/Dumb-Panel/daidai.db")


# ============================================================
# 配置
# ============================================================


@dataclass
class Account:
    name: str = ""
    phone: str = ""
    password: str = ""
    cookie: str = ""
    proxy: str = ""

    def tag(self) -> str:
        return self.name or mask_phone(self.phone) or "cookie账号"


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


@dataclass
class AppConfig:
    accounts: List[Account] = field(default_factory=list)
    task_types: List[str] = field(default_factory=lambda: list(ALL_TASK_TYPES))
    max_per_task: int = 0
    cash_out: bool = False
    sms_wait: int = DEFAULT_SMS_WAIT
    cuid: str = ""
    zid: str = ""
    proxy_pool: List[str] = field(default_factory=list)
    timeout: int = DEFAULT_TIMEOUT
    delay_min: float = DEFAULT_DELAY_MIN
    delay_max: float = DEFAULT_DELAY_MAX
    notify: NotifyConfig = field(default_factory=NotifyConfig)


def mask_phone(phone: str) -> str:
    if len(phone) == 11 and phone.isdigit():
        return phone[:3] + "****" + phone[7:]
    return phone


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def _split_multi(raw: str) -> List[str]:
    return [x.strip() for x in re.split(r"[&\n]+", raw or "") if x.strip()]


# ------------------------------------------------------------ 代理解析

RE_HOST_PORT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9.\-]*\.[A-Za-z]{2,}|\d{1,3}(?:\.\d{1,3}){3})"
                          r"[|:](\d{2,5})(?:[|:]([^\s,:@<>\"'|]+)[|:]([^\s,@<>\"'|]+))?")


def parse_proxy(text: str) -> str:
    """支持 host:port / host:port:user:pass / user:pass@host:port（| 分隔同冒号，
    末尾可带到期日期字段，自动忽略），返回 http:// 代理 URL"""
    text = (text or "").strip()
    if not text:
        return ""
    core = re.sub(r"^[a-zA-Z]+://", "", text)
    if "@" in core:
        auth, _, hp = core.rpartition("@")
        m = RE_HOST_PORT.match(hp)
        if m:
            host, port = m.group(1), m.group(2)
            return "http://%s@%s:%s" % (auth, host, port)
        return ""
    m = RE_HOST_PORT.match(core)
    if m:
        host, port, user, pwd = m.groups()
        if user:
            # 末尾可能带代理到期日期（如 :2026-11-25），去掉
            pwd = re.sub(r":\d{4}-\d{2}-\d{2}$", "", pwd or "")
            return "http://%s:%s@%s:%s" % (user, pwd, host, port)
        return "http://%s:%s" % (host, port)
    return ""


# ------------------------------------------------------------ 环境变量加载


def load_accounts_from_env() -> List[Account]:
    accounts: List[Account] = []
    for part in _split_multi(os.getenv("BAIDU_ACCOUNTS") or ""):
        bits = [b.strip() for b in part.split("#")]
        if len(bits) >= 3:
            proxy = parse_proxy(bits[3]) if len(bits) >= 4 else ""
            accounts.append(Account(name=bits[0], phone=bits[1], password=bits[2], proxy=proxy))
        else:
            _log.warning("⚠️ 跳过格式错误的账号（需要 备注#手机号#密码）：%s", part[:30])
    for part in _split_multi(os.getenv("BAIDU_COOKIE") or ""):
        if "#" in part:
            name, _, ck = part.partition("#")
            accounts.append(Account(name=name.strip(), cookie=ck.strip()))
        else:
            accounts.append(Account(name="", cookie=part))
    return accounts


def load_notify_from_env() -> NotifyConfig:
    return NotifyConfig(
        bark_url=_env("BARK_URL") or _env("BARK_PUSH"),
        bark_key=_env("BARK_KEY") or _env("BARK_DEVICE_KEY"),
        bark_server=_env("BARK_SERVER", DEFAULT_BARK_SERVER).rstrip("/"),
        bark_group=_env("BARK_GROUP") or DEFAULT_BARK_GROUP,
        bark_sound=_env("BARK_SOUND"),
        bark_icon=_env("BARK_ICON"),
        bark_level=_env("BARK_LEVEL"),
        pushplus_token=_env("PUSHPLUS_TOKEN"),
        pushplus_topic=_env("PUSHPLUS_TOPIC"),
    )


def _parse_delay(raw: str) -> Tuple[float, float]:
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*$", raw or "")
    if not m:
        return DEFAULT_DELAY_MIN, DEFAULT_DELAY_MAX
    lo, hi = float(m.group(1)), float(m.group(2))
    return (min(lo, hi), max(lo, hi))


def load_config_from_env() -> Optional[AppConfig]:
    accounts = load_accounts_from_env()
    if not accounts:
        return None
    types_raw = _env("BAIDU_TASK_TYPES") or ",".join(ALL_TASK_TYPES)
    task_types = [t.strip() for t in types_raw.split(",") if t.strip() in ALL_TASK_TYPES]
    pool = [p for p in (parse_proxy(x) for x in re.split(r"[\r\n,;]+", _env("BAIDU_PROXY_POOL"))) if p]
    delay_min, delay_max = _parse_delay(_env("BAIDU_DELAY"))
    try:
        max_per = max(0, int(_env("BAIDU_MAX_PER_TASK", "0")))
    except ValueError:
        max_per = 0
    try:
        timeout = max(5, int(_env("BAIDU_TIMEOUT", str(DEFAULT_TIMEOUT))))
    except ValueError:
        timeout = DEFAULT_TIMEOUT
    try:
        sms_wait = max(10, int(_env("BAIDU_SMS_WAIT", str(DEFAULT_SMS_WAIT))))
    except ValueError:
        sms_wait = DEFAULT_SMS_WAIT
    return AppConfig(
        accounts=accounts,
        task_types=task_types or list(ALL_TASK_TYPES),
        max_per_task=max_per,
        cash_out=_env_bool("BAIDU_CASH_OUT"),
        sms_wait=sms_wait,
        cuid=_env("BAIDU_CUID"),
        zid=_env("BAIDU_ZID"),
        proxy_pool=pool,
        timeout=timeout,
        delay_min=delay_min,
        delay_max=delay_max,
        notify=load_notify_from_env(),
    )


def load_config_yaml(path: Path) -> AppConfig:
    try:
        import yaml
    except ImportError as e:
        raise ImportError("本地 yaml 配置需要 PyYAML：pip install PyYAML") from e
    if not path.is_file():
        raise FileNotFoundError(f"配置文件不存在: {path}")
    raw: Dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    accounts: List[Account] = []
    for i, item in enumerate(raw.get("accounts") or []):
        if not isinstance(item, dict):
            raise ValueError(f"accounts[{i}] 格式错误")
        acc = Account(
            name=str(item.get("name") or f"账号{i + 1}"),
            phone=str(item.get("phone") or ""),
            password=str(item.get("password") or ""),
            cookie=str(item.get("cookie") or ""),
            proxy=parse_proxy(str(item.get("proxy") or "")),
        )
        if not acc.cookie and not (acc.phone and acc.password):
            raise ValueError(f"账号 [{acc.name}] 需要 cookie 或 phone+password")
        accounts.append(acc)
    if not accounts:
        raise ValueError("配置中 accounts 为空")

    env_cfg = load_config_from_env()
    env_notify = load_notify_from_env()
    n = raw.get("notify") or {}
    notify = NotifyConfig(
        bark_url=env_notify.bark_url or str(n.get("bark_url") or ""),
        bark_key=env_notify.bark_key or str(n.get("bark_key") or ""),
        bark_server=str(n.get("bark_server") or env_notify.bark_server).rstrip("/"),
        bark_group=env_notify.bark_group if _env("BARK_GROUP") else str(n.get("bark_group") or DEFAULT_BARK_GROUP),
        bark_sound=env_notify.bark_sound or str(n.get("bark_sound") or ""),
        bark_icon=env_notify.bark_icon or str(n.get("bark_icon") or ""),
        bark_level=env_notify.bark_level or str(n.get("bark_level") or ""),
        pushplus_token=env_notify.pushplus_token or str(n.get("pushplus_token") or ""),
        pushplus_topic=env_notify.pushplus_topic or str(n.get("pushplus_topic") or ""),
    )

    # 环境变量优先于 yaml（临时调整不用改配置文件）
    raw_types = _env("BAIDU_TASK_TYPES") or raw.get("task_types")
    if isinstance(raw_types, str):
        raw_types = [t.strip() for t in raw_types.split(",")]
    task_types = [t for t in (raw_types or ALL_TASK_TYPES) if t in ALL_TASK_TYPES]
    pool_raw = _env("BAIDU_PROXY_POOL")
    if pool_raw:
        pool = [p for p in (parse_proxy(x) for x in re.split(r"[\r\n,;]+", pool_raw)) if p]
    else:
        pool = [p for p in (parse_proxy(str(x)) for x in (raw.get("proxy_pool") or [])) if p]
    delay_min, delay_max = _parse_delay(_env("BAIDU_DELAY") or str(raw.get("delay") or ""))

    return AppConfig(
        accounts=accounts,
        task_types=task_types or list(ALL_TASK_TYPES),
        max_per_task=int(_env("BAIDU_MAX_PER_TASK") or raw.get("max_per_task") or 0),
        cash_out=_env_bool("BAIDU_CASH_OUT") or bool(raw.get("cash_out", False)),
        sms_wait=int(_env("BAIDU_SMS_WAIT") or raw.get("sms_wait") or DEFAULT_SMS_WAIT),
        cuid=_env("BAIDU_CUID") or str(raw.get("cuid") or ""),
        zid=_env("BAIDU_ZID") or str(raw.get("zid") or ""),
        proxy_pool=pool,
        timeout=int(_env("BAIDU_TIMEOUT") or raw.get("timeout") or DEFAULT_TIMEOUT),
        delay_min=delay_min,
        delay_max=delay_max,
        notify=notify,
    )


def resolve_config(args: argparse.Namespace) -> AppConfig:
    if args.config:
        return load_config_yaml(Path(args.config))
    env_cfg = load_config_from_env()
    if env_cfg:
        return env_cfg
    local = SCRIPT_DIR / "config.yaml"
    if local.is_file():
        return load_config_yaml(local)
    raise SystemExit(
        "未配置账号。\n"
        "  青龙：环境变量 BAIDU_ACCOUNTS=备注#手机号#密码（多账号 & 分隔）\n"
        "        或 BAIDU_COOKIE=备注#BDUSS=xxx; ...\n"
        "  本地：cp config.example.yaml config.yaml 并填写"
    )


# ============================================================
# 登录态缓存
# ============================================================


def state_read() -> Dict[str, Any]:
    try:
        if STATE_FILE.is_file():
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def state_write(data: Dict[str, Any]) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(STATE_FILE, 0o600)
    except Exception as e:
        _log.warning("保存登录态失败：%s", e)


def load_device(cfg: AppConfig, state: Dict[str, Any]) -> Dict[str, str]:
    """固定设备指纹：环境变量 > 缓存 > 生成一次并保存（登录/做任务共用，避免被当新设备）"""
    if cfg.cuid and cfg.zid:
        return {"cuid": cfg.cuid, "zid": cfg.zid}
    d = state.get("__device__")
    if isinstance(d, dict) and d.get("cuid") and d.get("zid"):
        return d
    d = {"cuid": "%032X" % random.getrandbits(128),
         "zid": "".join(random.choices("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-", k=84))}
    state["__device__"] = d
    state_write(state)
    _log.info("已生成固定设备指纹 cuid=%s…（建议 BAIDU_CUID/BAIDU_ZID 换真机抓包值）", d["cuid"][:10])
    return d


# ============================================================
# 百度登录（RSA + 短信二次验证）
# ============================================================


def _rsa_encrypt(raw: bytes, block: int = 128) -> str:
    """百度裸 RSA（无填充）：每 128 字节一块，块内小端拼整数，输出大写 HEX"""
    b = bytearray(raw)
    while len(b) % block:
        b.append(0)
    out: List[str] = []
    for i in range(0, len(b), block):
        m = 0
        for k in range(block):
            if i + k < len(b):
                m |= b[i + k] << (k * 8)
        h = format(pow(m, _E1024, _N1024), "x").upper()
        out.append(h if len(h) % 2 == 0 else "0" + h)
    return " ".join(out)


def rsa_username(phone: str) -> str:
    return _rsa_encrypt(base64.b64encode(phone.encode("utf-8")))


def rsa_password(pwd: str) -> str:
    return _rsa_encrypt(pwd.encode("utf-8"))


class LoginClient:
    def __init__(self, device: Dict[str, str], proxy: str = "", timeout: int = DEFAULT_TIMEOUT):
        self.session = requests.Session()
        self.session.trust_env = False
        self.timeout = timeout
        self.cuid = device.get("cuid", "")
        self.zid = device.get("zid", "")
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})

    def _antireplay(self) -> None:
        now = int(time.time() * 1000)
        try:
            self.session.get(
                "https://wappass.baidu.com/wp/api/security/antireplaytoken",
                params={"appid": APP_ID, "clientfrom": "native", "tpl": TPL,
                        "time": str(now // 1000), "tt": str(now)},
                headers={"User-Agent": UA_DALVIK}, timeout=self.timeout)
        except Exception:
            pass

    def _cap_init(self) -> Dict[str, str]:
        now = int(time.time() * 1000)
        refer = ("%s?clientfrom=native&client=android&ak=%s&type=null&scene=%s&timestamp=%d"
                 % (CAP_REFER, CAP_AK, CAP_SCENE, now))
        r = self.session.post(
            "https://passport.baidu.com/cap/init", timeout=self.timeout,
            headers={"Referer": refer, "User-Agent": UA_DALVIK},
            data={"ver": "2", "cuid": self.cuid, "clientid": self.cuid,
                  "app_version": APP_VERSION, "ak": CAP_AK, "clientfrom": "native",
                  "scene": CAP_SCENE, "sig": CAP_SIG, "tpl": TPL,
                  "sdkversion": SDK_VERSION, "zid": self.zid, "refer": refer,
                  "appid": APP_ID, "sdk_version": SDK_VERSION, "client": "android",
                  "_": str(now)})
        d = (r.json() or {}).get("data") or {}
        return {"ds": d.get("ds", ""), "tk": d.get("tk", "")}

    def do_login(self, phone: str, password: str) -> Tuple[bool, Dict[str, Any]]:
        self._antireplay()
        cap = self._cap_init()
        now_s = str(int(time.time()))
        now_ms = int(time.time() * 1000)
        form = {
            "logLoginType": "sdk_login", "isphone": "0", "clientid": self.cuid,
            "app_version": APP_VERSION, "clientfrom": "native",
            "enableExternalWeb": "0", "nalogin": "1", "sig": LOGIN_SIG,
            "sdkversion": SDK_VERSION,
            "password": rsa_password(password + now_s), "zid": self.zid,
            "isEncrypted": "1", "sdk_version": SDK_VERSION, "client": "android",
            "needNaNextUrl": "1", "supFaceLogin": "1", "alg": "v3", "cuid": self.cuid,
            "adapter": "3",
            "session_id": hashlib.md5((str(uuid.uuid4()) + str(now_ms)).encode()).hexdigest(),
            "k": cap["tk"], "scanface": "1", "tpl": TPL, "s": cap["ds"], "cv": CV,
            "t": str(now_ms), "appid": APP_ID, "liveAbility": "1",
            "support_photo": "1", "time": now_s, "loginmerge": "1",
            "username": rsa_username(phone),
        }
        r = self.session.post("https://wappass.baidu.com/wp/api/login", data=form,
                              timeout=self.timeout, headers={"User-Agent": UA_LOGIN})
        j = r.json()
        err = j.get("errInfo") or {}
        no = str(err.get("no"))
        d = j.get("data") or {}
        if no == "0" and d.get("bduss"):
            return True, {"bduss": d["bduss"], "cuid": self.cuid, "zid": self.zid}
        msg = err.get("msg") or {"400011": "账号或密码错误",
                                 "400023": "需要短信二次验证",
                                 "230051": "手机号格式有误"}.get(no, "未知错误 " + no)
        return False, {"no": no, "msg": msg, "goto": d.get("gotoUrl", "")}

    # ---------- 短信二次验证 ----------

    def _widget(self, action: str, authid: str, auth_params: Dict[str, Any],
                auth_field: str = "", auth_type: str = "", auth_scene: str = "",
                extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {"tpl": TPL, "client": "android", "clientfrom": "native",
                                "authid": authid, "action": action, "lang": "zh_CN",
                                "authParams": auth_params}
        if auth_field:
            body["authField"] = auth_field
        if auth_type:
            body["authType"] = auth_type
        if auth_scene:
            body["authScene"] = auth_scene
        if extra:
            body.update(extra)
        url = WIDGET_API + ("?bankcheck=1" if action == "get" else "")
        r = self.session.post(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                              headers={"Content-Type": "application/json",
                                       "User-Agent": UA_H5,
                                       "X-Requested-With": "com.baiduboxapp",
                                       "Referer": "https://wappass.baidu.com/v6/authwidget"},
                              timeout=self.timeout)
        try:
            return r.json()
        except Exception:
            return {"code": -1, "message": r.text[:200]}

    def begin_verify(self, goto_url: str) -> Optional[Dict[str, Any]]:
        """触发短信下发，返回验证上下文"""
        if not goto_url:
            return None
        gq = urllib.parse.parse_qs(urllib.parse.urlparse(goto_url).query)
        authid = gq.get("authid", [""])[0]
        u1 = gq.get("u", [""])[0]
        proxy_url = urllib.parse.parse_qs(urllib.parse.urlparse(u1).query).get("u", [""])[0] or u1
        if not authid:
            _log.warning("  二次验证：缺少 authid")
            return None
        j = self._widget("get", authid,
                         {"supportThirdList": [], "upsms_tel": "", "dxmAuth": 0,
                          "clientPasskeysEnable": 0, "nfczid": self.zid})
        if j.get("code") != WIDGET_OK:
            _log.warning("  取验证方式失败 code=%s", j.get("code"))
            return None
        d = j.get("data") or {}
        scene = d.get("scene", "")
        dmi = d.get("defaultMethodInfo") or {}
        field_name, mtype = dmi.get("field", ""), dmi.get("type", "")
        if not field_name:
            for m in d.get("methodsInfo") or []:
                if "mobile" in (m.get("fields") or []):
                    field_name, mtype = "mobile", "check"
                    break
        if not field_name:
            _log.warning("  服务端没给可用验证方式")
            return None
        j = self._widget("send", authid, {"banktype": "", "type": "vcode", "secret": ""},
                         auth_field=field_name, auth_type=mtype, auth_scene=scene,
                         extra={"sup624": 1})
        c = j.get("code")
        if c == ERR_SEND_MUCH:
            _log.warning("  短信发送过于频繁（500010），等 1 分钟再试")
            return None
        if c != WIDGET_OK:
            _log.warning("  发码失败 code=%s %s", c, j.get("message"))
            return None
        return {"authid": authid, "field": field_name, "mtype": mtype,
                "scene": scene, "proxy_url": proxy_url}

    def finish_verify(self, ctx: Dict[str, Any], code: str) -> str:
        """提交验证码，成功返回 BDUSS"""
        j = self._widget("check", ctx["authid"],
                         {"vcode": str(code).strip(), "bankCardType": "",
                          "type": "vcode", "secret": ""},
                         auth_field=ctx["field"], auth_type=ctx["mtype"],
                         auth_scene=ctx["scene"])
        c = j.get("code")
        if c == ERR_CODE_WRONG:
            _log.warning("  验证码错误")
            return ""
        if c != WIDGET_OK:
            _log.warning("  校验失败 code=%s", c)
            return ""
        try:
            r = self.session.get(ctx["proxy_url"], timeout=self.timeout,
                                 headers={"User-Agent": UA_H5})
        except Exception:
            return ""
        bduss = r.cookies.get("BDUSS") or ""
        if not bduss:
            for ck in self.session.cookies:
                if ck.name == "BDUSS":
                    bduss = ck.value
                    break
        if not bduss:
            m = re.search(r"BDUSS=([A-Za-z0-9+/=_\-]{20,})", r.text or "")
            if m:
                bduss = m.group(1)
        return bduss


def build_cookie(bduss: str, cuid: str = "", timeout: int = DEFAULT_TIMEOUT) -> str:
    """用 BDUSS 换取完整 cookie 串"""
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA_APP, "X-Requested-With": "com.baidu.searchbox"})
    s.cookies.set("BDUSS", bduss, domain=".baidu.com")
    s.cookies.set("BDUSS_BFESS", bduss, domain=".baidu.com")
    try:
        s.get("https://www.baidu.com/", timeout=timeout)
    except Exception:
        pass
    jar = {c.name: c.value for c in s.cookies}
    jar["BDUSS"] = bduss
    jar["BDUSS_BFESS"] = bduss
    if cuid:
        jar["BAIDUCUID"] = cuid
        jar["BAIDUCUID_BFESS"] = cuid
    order = ["BAIDUID", "BAIDUID_BFESS", "BAIDUCUID", "BAIDUCUID_BFESS",
             "BDUSS", "BDUSS_BFESS", "ST", "BDORZ"]
    parts, seen = [], set()
    for k in order:
        if jar.get(k):
            parts.append("%s=%s" % (k, jar[k]))
            seen.add(k)
    for k, v in jar.items():
        if k not in seen and v:
            parts.append("%s=%s" % (k, v))
    return "; ".join(parts)


# ------------------------------------------------------------ 短信验证码读取

def _read_panel_env(name: str) -> str:
    """实时读面板环境变量（脚本运行中改的也生效），读不到回退进程环境变量"""
    for db in _PANEL_DBS:
        if not os.path.exists(db):
            continue
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=3)
            rows = conn.execute(
                "select value from env_vars where name=? and enabled=1 "
                "order by id desc", (name,)).fetchall()
            conn.close()
            for row in rows:
                v = (row[0] or "").strip().strip("&").strip()
                if v:
                    return v
        except Exception:
            continue
    return _env(name)


def _clear_panel_env(name: str) -> None:
    for db in _PANEL_DBS:
        if not os.path.exists(db):
            continue
        try:
            conn = sqlite3.connect(db, timeout=5)
            conn.execute("update env_vars set value='' where name=?", (name,))
            conn.commit()
            conn.close()
            return
        except Exception:
            continue


def wait_sms_code(wait_sec: int, tag: str) -> str:
    """本地交互直接输入；青龙环境轮询面板变量 SMS_CODE"""
    if sys.stdin.isatty():
        try:
            code = input("  请输入收到的短信验证码（%d 秒内有效）：" % wait_sec).strip()
            return code
        except (EOFError, KeyboardInterrupt):
            return ""
    old = _read_panel_env("SMS_CODE") or _env("BAIDU_SMS_CODE")
    if old:
        _log.info("[%s] 发现旧的 SMS_CODE，先清空等待新验证码", tag)
        _clear_panel_env("SMS_CODE")
    t0 = time.time()
    while time.time() - t0 < wait_sec:
        code = _read_panel_env("SMS_CODE") or _env("BAIDU_SMS_CODE")
        if code and code != old:
            m = re.search(r"\d{4,8}", code)
            if m:
                _clear_panel_env("SMS_CODE")
                _log.info("[%s] 已读到验证码（用时 %d 秒）", tag, time.time() - t0)
                return m.group(0)
        time.sleep(1)
    return ""


# ============================================================
# 任务引擎
# ============================================================


def jsonp(text: str) -> Dict[str, Any]:
    text = (text or "").strip()
    if not text:
        raise ValueError("empty")
    if text[0] in "{[":
        return json.loads(text)
    a, b = text.find("("), text.rfind(")")
    if a < 0 or b < 0:
        raise ValueError("bad jsonp")
    return json.loads(text[a + 1:b])


def ftask_of(url: str) -> Tuple[str, Any]:
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url or "").query)
    raw = q.get("ftask_info", [None])[0]
    return (raw or ""), (json.loads(raw) if raw else None)


# 搜索结果里的任务落地页：
#   询价=spu/item，知识=spu/params，攻略=rank/self 或 m.baidu.com/sf 二楼页
RE_TASK_PAGE = re.compile(
    r"https://(?:shopping\.baidu\.com/(?:spu/[a-z]+|rank/self)|m\.baidu\.com/sf[/?])[^\"\\ ]*")


class Engine:
    def __init__(self, acc: Account, cfg: AppConfig, zid: str):
        self.acc = acc
        self.cfg = cfg
        self.tag = acc.tag()
        self.zid = zid or DEFAULT_ZID
        self.stop = False
        self._tried: Dict[str, set] = {}
        self._anti_hits = 0
        self.cur_proxy = acc.proxy
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({
            "User-Agent": UA_APP,
            "Accept-Language": "zh-CN,zh;q=0.9",
            "X-Requested-With": "com.baidu.searchbox",
            "X-From-H3-TRNet": "true",
            "Cookie": acc.cookie,
        })
        if self.cur_proxy:
            self.session.proxies.update({"http": self.cur_proxy, "https": self.cur_proxy})
            _log.info("[%s] 使用固定 IP %s", self.tag, self.cur_proxy.split("@")[-1])

    # ---------- 代理 ----------

    def rotate_proxy(self) -> bool:
        if self.cur_proxy and self.cur_proxy in self.cfg.proxy_pool:
            self.cfg.proxy_pool.remove(self.cur_proxy)
        if not self.cfg.proxy_pool:
            _log.info("[%s] 无可用代理，保持当前出口", self.tag)
            return False
        self.cur_proxy = random.choice(self.cfg.proxy_pool)
        self.session.proxies.update({"http": self.cur_proxy, "https": self.cur_proxy})
        _log.info("[%s] 切换代理 %s", self.tag, self.cur_proxy.split("@")[-1])
        return True

    # ---------- 请求 ----------

    def _get(self, url: str, **kw) -> requests.Response:
        kw.setdefault("timeout", self.cfg.timeout)
        last_exc: Optional[Exception] = None
        for i in range(3):
            try:
                return self.session.get(url, **kw)
            except requests.RequestException as e:
                last_exc = e
                if i < 2:
                    time.sleep(2)
        raise last_exc  # type: ignore[misc]

    def _sleep(self) -> None:
        time.sleep(random.uniform(self.cfg.delay_min, self.cfg.delay_max))

    # ---------- 面板 ----------

    def panel(self) -> Dict[str, Any]:
        r = self._get(KOC_ASYNC, params={"word": "优选推荐官", "srcid": "60482", "uid": "0"},
                      headers={"Referer": "https://m.baidu.com/"})
        j = jsonp(r.text)
        if j.get("status") != 0:
            raise RuntimeError("面板失败 %s（Cookie 可能失效）" % j.get("msg"))
        return j.get("data") or {}

    def tasks(self) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        panel = self.panel()
        out = []
        for blk in panel.get("blocks", []):
            if blk.get("component") != "sp-referrals-task":
                continue
            for t in (blk.get("data") or {}).get("taskList", []):
                pool = []
                for h in t.get("hintConfig") or []:
                    for tu in h.get("tutorial") or []:
                        v = (tu.get("hintText") or "").strip()
                        if v and v not in pool:
                            pool.append(v)
                total = t.get("totalNum") or 0
                done = t.get("finishesNum") or 0
                out.append({
                    "title": t.get("title") or "", "type": t.get("type") or "",
                    "gold": t.get("gold") or 0, "total": total, "done": done,
                    "left": max(0, total - done),
                    "register_url": t.get("registerUrl") or "",
                    "complete_url": t.get("completeUrl") or "",
                    "task_id": t.get("taskId") or (t.get("logData") or {}).get("taskid"),
                    "hint_pool": pool,
                })
        return panel, out

    def summary(self) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        panel, ts = self.tasks()
        info: Dict[str, Any] = {}
        for blk in panel.get("blocks", []):
            c, d = blk.get("component"), blk.get("data") or {}
            if c == "sp-referrals-task":
                info["今日已用"] = d.get("todayUsage")
                info["每日上限"] = d.get("todayUsageCount")
                info["任务完成"] = d.get("taskCompleteCount")
                info["任务总数"] = d.get("taskTotalCount")
            elif c == "sp-referrals-info":
                info["用户名"] = d.get("username")
                info["金币"] = (d.get("goldInfo") or {}).get("value")
                info["可提现"] = (d.get("depositInfo") or {}).get("value")
                info["等级"] = d.get("userLevel")
        return info, ts

    def _fresh_task(self, task_id: Any, title: str) -> Optional[Dict[str, Any]]:
        try:
            _p, ts = self.tasks()
        except Exception:
            time.sleep(2)
            return None
        for x in ts:
            if task_id and str(x.get("task_id")) == str(task_id):
                return x
        for x in ts:
            if title and title in (x.get("title") or ""):
                return x
        return None

    # ---------- 领奖链路 ----------

    def spu_ftask(self, search_html: str, referer: str,
                  task_id: Any = None, max_pages: int = 6) -> Tuple[str, str]:
        """从搜索结果页挑出商品页，访问后取出「运营球」挂载的 ftask_info。

        服务端只认 spu 商品页里 floatBarConfig.yun-ying-ball 的 ftask_info
        （query 字段与搜索页 URL 里的不同），直接拿搜索页的会被软拒
        （status=0 但 errText=网络开小差了）。
        task_id 不为空时校验运营球属于当前任务（不同任务的球不能混领）。
        返回 (ftask_info, spu_url)。
        """
        links = list(dict.fromkeys(RE_TASK_PAGE.findall(search_html or "")))
        for link in links[:max_pages]:
            spu = html_lib.unescape(link)
            try:
                r = self._get(spu, headers={"Referer": referer})
            except Exception:
                continue
            frag = r.text.split('yun-ying-ball","data":{"ftask_info":"', 1)
            if len(frag) < 2:
                continue
            val = frag[1].split('"}}', 1)[0]
            try:
                ft = json.loads('"' + val + '"')
            except ValueError:
                continue
            if task_id:
                try:
                    if str(json.loads(ft).get("task_id")) != str(task_id):
                        continue
                except ValueError:
                    continue
            return ft, spu
        return "", ""

    def claim_fission(self, ft: str, referer: str) -> Tuple[int, str]:
        """调用 fission/complete 领奖；bonus 形如 '264金币'，errText 非空 = 软拒"""
        cb = "jsonpCallback%d" % int(time.time() * 1000)
        try:
            cj = jsonp(self._get(FISSION, params={"ftask_info": ft, "callback": cb},
                                 headers={"Referer": referer}).text)
        except Exception:
            return 0, "领奖请求异常"
        if cj.get("status") != 0:
            return 0, "领奖失败 status=%s" % cj.get("status")
        d = cj.get("data") or {}
        if d.get("errText"):
            return 0, "领奖被拒：%s" % d["errText"]
        bonus = str(d.get("bonus") or "")
        m = re.search(r"(\d+)", bonus)
        if not m:
            return 0, "领奖成功但无 bonus"
        return int(m.group(1)), bonus

    # ---------- 商品点击任务 ----------

    def do_cardclk(self, t: Dict[str, Any], max_refresh: int = 8, max_try: int = 80) -> Tuple[int, str]:
        tid = str(t.get("task_id") or t.get("title"))
        tried = self._tried.setdefault(tid, set())
        dead = self._tried.setdefault(tid + "#dead", set())  # 服务端判 invalid 的词，永久拉黑
        pool = [w for w in (t.get("hint_pool") or []) if w and w not in tried and w not in dead]
        random.shuffle(pool)
        refresh = 0
        while True:
            if self.stop:
                return 0, "已停止"
            if len(tried) >= max_try:
                return 0, "试了 %d 个词都没成功" % len(tried)
            if not pool:
                if refresh >= max_refresh:
                    return 0, "刷新多次仍全部失败"
                refresh += 1
                nt = self._fresh_task(t.get("task_id"), t.get("title"))
                if nt and nt.get("register_url"):
                    t = nt
                pool = [w for w in ((nt or {}).get("hint_pool") or [])
                        if w and w not in tried and w not in dead]
                if not pool:
                    # 提示词可复用（重复 register 仍会下发新搜索 URL），
                    # 重置已试集合再来一轮（invalid 死词除外），别急着放弃整项
                    tried.clear()
                    pool = [w for w in ((nt or t).get("hint_pool") or []) if w not in dead]
                    time.sleep(random.uniform(2, 4))
                    if not pool:
                        continue
                random.shuffle(pool)
            q = pool.pop()
            if q in tried:
                continue
            tried.add(q)

            ft_raw, _o = ftask_of(t.get("register_url") or "")
            if not ft_raw:
                return 0, "register_url 无 ftask_info"
            cb0 = "jsonp_%d_%d" % (int(time.time() * 1000), random.randint(1000, 9999))
            params = {"ftask_info": ft_raw, "query": q, "activeTab": "tabTask",
                      "ip": "127.0.0.1", "zid": self.zid, "oncetoken": "",
                      "brand": "Xiaomi", "model": "23013RK75C",
                      "cua": "411_730_android_15.84.0.10_2.625", "app": "android",
                      "callback": cb0}
            try:
                j = jsonp(self._get(CARDCLK_REGISTER, params=params,
                                    headers={"Referer": "https://m.baidu.com/"}).text)
            except Exception:
                continue
            if j.get("status") != 0:
                msg = str(j.get("msg") or "")
                if "anti" in msg.lower():
                    self._anti_hits += 1
                    if self.cfg.proxy_pool and self._anti_hits < 4:
                        self.rotate_proxy()
                        time.sleep(random.uniform(2, 4))
                        continue
                    return 0, "风控：%s" % msg
                if "duplicate" in msg or "invalid" in msg:
                    dead.add(q)  # 这个词服务端不收，拉黑别再试
                    continue
                return 0, "register 失败 %s" % msg[:40]
            url = (j.get("data") or {}).get("url", "")
            if not url:
                return 0, "无搜索链接"
            try:
                r1 = self._get(url, headers={"Referer": "https://shopping.baidu.com/"})
                search_html = r1.text
            except Exception:
                continue
            # 关键：ftask_info 必须取 spu 商品页里运营球的，搜索页 URL 里的会被软拒；
            # 该词结果页没有可用的球就换下一个词（知识/攻略类部分词没有商品卡片）
            ft2, spu_url = self.spu_ftask(search_html, url, task_id=t.get("task_id"))
            if not ft2:
                continue
            time.sleep(random.uniform(1.0, 2.0))
            g, note = self.claim_fission(ft2, spu_url)
            if g > 0:
                return g, "词=%s" % q
            if "被拒" in note:
                self._anti_hits += 1
                if self.cfg.proxy_pool and self._anti_hits < 4:
                    self.rotate_proxy()
                    time.sleep(random.uniform(2, 4))
                    continue
                if self._anti_hits >= 4:
                    return 0, "风控：领奖持续被拒（%s）" % note
            return 0, "%s（词=%s）" % (note, q)

    # ---------- 随机搜索 ----------

    def do_randomsearch(self, t: Dict[str, Any], max_attempt: int = 3) -> Tuple[int, str]:
        nt = self._fresh_task(t.get("task_id"), t.get("title"))
        if nt and "ftask_info" in (nt.get("register_url") or ""):
            t = nt
        ft_raw, obj = ftask_of(t.get("register_url") or "")
        if not ft_raw:
            return 0, "无 ftask_info"
        ext = json.dumps({"ftask_info": obj}, ensure_ascii=False, separators=(",", ":"))
        # 搜索结果有无商品球是看运气的，多换几个词试
        words = random.sample(["苹果手机价格", "华为手机价格", "小米手机价格", "洗衣机价格"],
                              k=min(max_attempt, 4))
        last = ""
        for word in words:
            url = ("https://m.baidu.com/s?ext=%s&sa=re_activity_input_reco&word=%s"
                   % (urllib.parse.quote(ext), urllib.parse.quote(word)))
            try:
                r1 = self._get(url, headers={"Referer": "https://shopping.baidu.com/"})
                search_html = r1.text
            except Exception:
                last = "搜索页请求异常"
                continue
            # 同 cardclk：ftask_info 要取任务落地页运营球的
            ft2, spu_url = self.spu_ftask(search_html, url, task_id=t.get("task_id"))
            if not ft2:
                last = "搜索页无可用商品球"
                continue
            time.sleep(random.uniform(1.2, 2.2))
            g, note = self.claim_fission(ft2, spu_url)
            if g > 0:
                return g, word
            last = note
        return 0, last

    # ---------- 京东券 ----------

    def do_jump(self, t: Dict[str, Any]) -> Tuple[int, str]:
        cu = t.get("complete_url") or ""
        if not cu or "ftask_info" not in cu:
            return 0, "无 completeUrl"
        ft_raw, _o = ftask_of(cu)
        ru = t.get("register_url") or ""
        if ru.startswith("http"):
            try:
                self._get(ru)
            except Exception:
                pass
        cb = "jsonpCallback%d" % int(time.time() * 1000)
        try:
            cj = jsonp(self._get(JUMP_TASK, params={"ftask_info": ft_raw, "callback": cb},
                                 headers={"Referer": SHOP + "/"}).text)
        except Exception:
            return 0, "异常"
        if cj.get("status") == 0:
            return 0, "已领取（券不发金币）"
        return 0, "失败 %s" % cj.get("status")

    # ---------- 穿搭助手 ----------

    def dress_progress(self, task_id: Any) -> Dict[str, Any]:
        try:
            r = self._get(DRESS_BASE + "/api/v1/task/progress",
                          params={"taskId": task_id, "taskType": DRESS_TYPE},
                          headers={"Referer": DRESS_BASE + "/", "Origin": DRESS_BASE})
            return r.json() or {}
        except Exception:
            return {}

    def do_dress(self, t: Dict[str, Any]) -> Tuple[int, str]:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(t.get("register_url") or "").query)
        task_id = q.get("task_id", [""])[0]
        if not task_id:
            return 0, "无 task_id"
        try:
            self._get(t.get("register_url"))
        except Exception:
            pass
        p = self.dress_progress(task_id)
        if not p:
            return 0, "查不到进度"
        if p.get("allCompleted"):
            return 0, "已全部完成"
        total = t.get("total") or 0
        done = p.get("completedRounds") or 0
        in_round = p.get("currentRoundDone") or 0
        per = 3
        need = max(0, total - done)
        if need <= 0:
            return 0, "已达总轮数"
        _log.info("[%s] 穿搭进度 %s/%s 轮，本轮 %s/%s", self.tag, done, total, in_round, per)

        pool = p.get("presetQueries") or ["今天穿什么合适", "上班穿搭推荐", "约会怎么搭配",
                                        "显高显瘦技巧", "冬季保暖穿搭", "面试着装建议"]
        max_submit = per - in_round + (need - 1) * per + 6
        won, sub = 0, 0
        while sub < max_submit:
            if self.stop:
                break
            cur = self.dress_progress(task_id)
            if cur.get("allCompleted") or (cur.get("completedRounds") or 0) >= total:
                break
            sub += 1
            try:
                j = self.session.post(
                    DRESS_BASE + "/api/v1/task/record-dialogue",
                    data=json.dumps({"taskId": task_id, "taskType": DRESS_TYPE,
                                     "query": random.choice(pool)},
                                    ensure_ascii=False).encode("utf-8"),
                    timeout=self.cfg.timeout,
                    headers={"Content-Type": "application/json",
                             "Referer": DRESS_BASE + "/", "Origin": DRESS_BASE}).json() or {}
            except Exception:
                time.sleep(2)
                continue
            if j.get("justCompleted"):
                won += 1
                _log.info("[%s] ★ 穿搭完成第 %s 轮 +%s 金币",
                          self.tag, j.get("completedRounds"), j.get("coinsAwarded") or 0)
                if j.get("allCompleted"):
                    break
            time.sleep(random.randint(3, 7))
        return won * (t.get("gold") or 0), "完成 %d 轮 / 提交 %d 次" % (won, sub)

    # ---------- 兑换 / 提现 ----------

    def revenue(self) -> Dict[str, Any]:
        r = self._get(SHOP + "/koc/revenue_center", params={"pn": "1", "rn": "10", "type": "0"},
                      headers={"Referer": SHOP + "/"})
        key = '"component":"sp-income-overview","data":'
        i = r.text.find(key)
        if i < 0:
            raise RuntimeError("收益页找不到数据（Cookie 可能失效）")
        out, _ = json.JSONDecoder().raw_decode(r.text[i + len(key):])
        out = dict(out)
        try:
            panel, _t = self.tasks()
            for b in panel.get("blocks", []):
                if b.get("component") == "sp-referrals-info":
                    d = b.get("data") or {}
                    out["gold"] = (d.get("goldInfo") or {}).get("value")
                    out["deposit"] = (d.get("depositInfo") or {}).get("value")
        except Exception:
            pass
        rate = 14000
        try:
            rm = json.loads(out.get("convertRateMap") or "{}")
            rate = int(rm.get(str(out.get("userlevel") or 1), 14000))
        except Exception:
            pass
        out["rate"] = rate
        return out

    def _anti_params(self, rev: Dict[str, Any]) -> str:
        items = [("ip", rev.get("cip", "") or ""), ("zid", self.zid),
                 ("oncetoken", ""), ("brand", "Xiaomi"), ("model", "23013RK75C"),
                 ("cua", "411_730_android_142.0.7444.58_2.625"), ("app", "android")]
        return "".join("&%s=%s" % (k, v) for k, v in items)

    def convert_all(self) -> Tuple[bool, str]:
        rev = self.revenue()
        gold = int(float(rev.get("gold") or 0))
        rate = int(rev.get("rate") or 14000)
        min_coin = rate // 100
        _log.info("[%s] 金币 %s 汇率 %s:1 最低兑换 %s 可提现 %s",
                  self.tag, gold, rate, min_coin, rev.get("cashableIncom"))
        if gold < min_coin:
            return False, "金币 %s 不足最低兑换 %s" % (gold, min_coin)
        commission = "%.2f" % (int(gold * 100 // rate) / 100.0)
        url = "%s/koc/v2/convert?coin=%s&commission=%s%s" % (
            SHOP, gold, commission, self._anti_params(rev))
        try:
            j = self._get(url, headers={"Referer": SHOP + "/koc/revenue_center"}).json()
        except Exception:
            return False, "兑换返回异常"
        d = j.get("data") or {}
        if d.get("errText"):
            return False, str(d["errText"])
        if d.get("finalCommission"):
            return True, "兑换 %s 金币 → %s 元" % (gold, d.get("finalCommission"))
        return False, "兑换未成功"

    def withdraw_max(self) -> Tuple[bool, str]:
        rev = self.revenue()
        cash = float(rev.get("cashableIncom") or 0)
        tiers = []
        for it in rev.get("topCashItems") or []:
            try:
                tiers.append(float(it.get("topCashAmount")))
            except (TypeError, ValueError):
                pass
        if not tiers:
            tiers = [float(x) for x in (rev.get("topCashs") or []) if x]
        tiers.sort()
        usable = [t for t in tiers if t <= cash + 1e-9]
        if not usable:
            return False, "可提现 %s 元不足最低档 %s" % (cash, tiers[0] if tiers else "?")
        amt = max(usable)
        url = "%s/koc/v2/withdraw?changeValue=%s%s" % (SHOP, "%g" % amt, self._anti_params(rev))
        try:
            j = self._get(url, headers={"Referer": SHOP + "/koc/revenue_center"}).json()
        except Exception:
            return False, "提现返回异常"
        d = j.get("data") or {}
        if d.get("errText"):
            return False, str(d["errText"])
        if d.get("finalCommission"):
            return True, "提现 %g 元成功" % amt
        return False, "提现 %g 元失败（可能未在百付宝绑定支付宝）" % amt

    def cash_out(self) -> str:
        ok1, m1 = self.convert_all()
        _log.info("[%s] 兑换：%s", self.tag, m1)
        ok2, m2 = self.withdraw_max()
        _log.info("[%s] 提现：%s", self.tag, m2)
        return "%s；%s" % (m1, m2)

    # ---------- 跑任务 ----------

    def run(self) -> Dict[str, int]:
        which = self.cfg.task_types
        max_per = self.cfg.max_per_task
        _panel, ts = self.tasks()
        gold, ok, fail = 0, 0, 0
        todo = [x for x in ts if x["left"] > 0]
        if not todo:
            _log.info("[%s] 没有可做的任务（今天可能已做满）", self.tag)
            return {"gold": 0, "ok": 0, "fail": 0}
        _log.info("[%s] 任务清单：%s", self.tag,
                  "、".join("%s %d次" % (x["title"], x["left"]) for x in todo))

        # cardclk 风控最严放最后，避免拖慢整轮
        order = {"randomSearch": 0, "jump": 1, "callback": 2, "cardClk": 9}
        ts = sorted(ts, key=lambda x: (order.get(x.get("type"), 5),
                                       "dress" not in (x.get("title") or "") and
                                       x.get("type") == "callback"))
        for t in ts:
            if self.stop:
                break
            if t["left"] <= 0:
                continue
            ty, title = t["type"], t["title"]
            if ty == "cardClk" and "cardclk" in which and t["hint_pool"]:
                n = min(t["left"], max_per) if max_per else t["left"]
                _log.info("[%s] ▶ %s 待做 %d 次", self.tag, title, n)
                done = miss = 0
                while done < n and miss < 4:
                    if self.stop:
                        break
                    g, note = self.do_cardclk(t)
                    if g > 0:
                        gold += g
                        ok += 1
                        done += 1
                        miss = 0
                        _log.info("[%s] %s %s +%s（累计 %s）", self.tag, title, note, g, gold)
                    elif "风控" in (note or ""):
                        _log.warning("[%s]「%s」被风控，跳过该项", self.tag, title)
                        fail += 1
                        break
                    else:
                        miss += 1
                        fail += 1
                        _log.warning("[%s] %s %s（连续失败 %d/4）", self.tag, title, note, miss)
                    self._sleep()

            elif ty == "randomSearch" and "randomsearch" in which:
                n = min(t["left"], max_per) if max_per else t["left"]
                _log.info("[%s] ▶ %s 待做 %d 次", self.tag, title, n)
                done = miss = 0
                while done < n and miss < 4:
                    if self.stop:
                        break
                    g, note = self.do_randomsearch(t)
                    if g > 0:
                        gold += g
                        ok += 1
                        done += 1
                        miss = 0
                        _log.info("[%s] %s +%s（累计 %s）", self.tag, title, g, gold)
                    else:
                        miss += 1
                        fail += 1
                        _log.warning("[%s] %s %s（%d/4）", self.tag, title, note, miss)
                    self._sleep()

            elif ty == "jump" and "jump" in which:
                _g, note = self.do_jump(t)
                ok += 1
                _log.info("[%s] %s %s", self.tag, title, note)

            elif ty == "callback" and "dress" in which and "穿搭" in title:
                g, note = self.do_dress(t)
                if g > 0 or "完成" in note:
                    ok += 1
                    gold += g
                    _log.info("[%s] %s %s +%s", self.tag, title, note, g)
                else:
                    fail += 1
                    _log.warning("[%s] %s %s", self.tag, title, note)

            elif ty == "callback":
                _log.info("[%s] %s 需 App 内完成，跳过", self.tag, title)
        return {"gold": gold, "ok": ok, "fail": fail}


# ============================================================
# 账号登录态
# ============================================================


def ensure_cookie(acc: Account, cfg: AppConfig, state: Dict[str, Any],
                  device: Dict[str, str]) -> str:
    """确保账号有可用 cookie：配置直填 > 缓存 > BDUSS 重建 > 账密登录"""
    if acc.cookie:
        return acc.cookie
    key = acc.phone
    if not key:
        _log.warning("[%s] 未配置手机号也没有 Cookie，跳过", acc.tag())
        return ""
    saved = state.get(key) or {}
    if saved.get("cookie"):
        acc.cookie = saved["cookie"]
        _log.info("[%s] 使用已缓存的登录态", acc.tag())
        return acc.cookie
    if saved.get("bduss"):
        _log.info("[%s] Cookie 丢失，用缓存的 BDUSS 重建", acc.tag())
        ck = build_cookie(saved["bduss"], saved.get("cuid", ""), cfg.timeout)
        if ck:
            acc.cookie = ck
            saved["cookie"] = ck
            saved["ts"] = int(time.time())
            state[key] = saved
            state_write(state)
            return ck

    if not acc.password:
        _log.warning("[%s] 没有可用登录态也没有密码，跳过", acc.tag())
        return ""

    _log.info("[%s] 用账号密码登录 %s…", acc.tag(), mask_phone(key))
    lg: Optional[LoginClient] = None
    ok, res = False, {}
    for attempt in range(3):
        lg = LoginClient(device=device, proxy=acc.proxy, timeout=cfg.timeout)
        try:
            ok, res = lg.do_login(key, acc.password)
            if not ok and str(res.get("no")) == "50052" and attempt < 2:
                wait = 15 * (attempt + 1)
                _log.warning("[%s] 百度风控拦截（50052），%d 秒后重试（%d/3）",
                             acc.tag(), wait, attempt + 1)
                time.sleep(wait)
                continue
            break
        except Exception as ex:
            _log.warning("[%s] 登录异常 %s", acc.tag(), type(ex).__name__)
            if attempt == 2:
                return ""
            time.sleep(10)

    if not ok and str(res.get("no")) == "400023" and lg is not None:
        _log.info("[%s] 需要短信验证，正在发送验证码…", acc.tag())
        ctx = lg.begin_verify(res.get("goto", ""))
        if ctx:
            _log.info("[%s] ★ 验证码已发送到手机，请在 %d 秒内：", acc.tag(), cfg.sms_wait)
            _log.info("[%s] ★   本地：直接在终端输入；青龙：环境变量 SMS_CODE 填入验证码", acc.tag())
            code = wait_sms_code(cfg.sms_wait, acc.tag())
            if code:
                bduss = lg.finish_verify(ctx, code)
                if bduss:
                    ok = True
                    res = {"bduss": bduss, "cuid": lg.cuid, "zid": lg.zid}
                    _log.info("[%s] ★ 短信验证通过", acc.tag())
            else:
                _log.warning("[%s] 等待 %d 秒未拿到验证码，本次跳过", acc.tag(), cfg.sms_wait)
        if not ok:
            return ""

    if not ok:
        if str(res.get("no")) == "50052":
            _log.warning("[%s] 登录被风控（50052）：换网络/等 10-30 分钟/确认密码", acc.tag())
        else:
            _log.warning("[%s] 登录失败：%s", acc.tag(), res.get("msg"))
        return ""

    bduss = res["bduss"]
    cookie = build_cookie(bduss, res.get("cuid", ""), cfg.timeout)
    acc.cookie = cookie
    state[key] = {"name": acc.name, "bduss": bduss,
                  "cuid": res.get("cuid", ""), "zid": res.get("zid", ""),
                  "cookie": cookie, "ts": int(time.time())}
    state_write(state)
    _log.info("[%s] ★ 登录成功，BDUSS 已缓存", acc.tag())
    return cookie


# ============================================================
# 通知
# ============================================================


def send_bark(cfg: NotifyConfig, title: str, body: str) -> None:
    endpoint = (cfg.bark_url.rstrip("/")
                or (f"{cfg.bark_server.rstrip('/')}/{cfg.bark_key.strip()}" if cfg.bark_key else ""))
    if not endpoint:
        return
    payload: Dict[str, Any] = {"title": title, "body": body, "group": cfg.bark_group}
    if cfg.bark_sound:
        payload["sound"] = cfg.bark_sound
    if cfg.bark_icon:
        payload["icon"] = cfg.bark_icon
    if cfg.bark_level:
        payload["level"] = cfg.bark_level
    try:
        resp = requests.post(endpoint, json=payload, timeout=15)
        _log.info("📣 Bark %s（HTTP %s）", "已推送" if resp.status_code < 400 else "失败", resp.status_code)
    except Exception as e:  # noqa: BLE001 - 通知失败不影响任务结果
        _log.warning("📣 Bark 推送失败：%s", e)


def send_pushplus(cfg: NotifyConfig, title: str, content: str) -> None:
    try:
        resp = requests.post("https://www.pushplus.plus/send", timeout=15, json={
            "token": cfg.pushplus_token, "title": title,
            "content": content.replace("\n", "<br>"), "template": "html",
            "topic": cfg.pushplus_topic or "",
        })
        _log.info("📣 PushPlus %s（HTTP %s）", "已推送" if resp.status_code < 400 else "失败", resp.status_code)
    except Exception as e:  # noqa: BLE001
        _log.warning("📣 PushPlus 推送失败：%s", e)


def send_notify(cfg: NotifyConfig, title: str, content: str) -> None:
    sent = False
    if _ql_notify:
        try:
            _ql_notify(title, content)
            _log.info("📣 青龙 notify 已推送")
            sent = True
        except Exception as e:  # noqa: BLE001
            _log.warning("📣 青龙 notify 推送失败：%s", e)
    if cfg.bark_url or cfg.bark_key:
        send_bark(cfg, title, content)
        sent = True
    if cfg.pushplus_token:
        send_pushplus(cfg, title, content)
        sent = True
    if not sent:
        _log.info("📣 未配置通知渠道，跳过推送")


# ============================================================
# 入口
# ============================================================


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="百度推荐官（优选推荐官）每日任务")
    parser.add_argument("-c", "--config", help="本地 yaml 配置路径")
    parser.add_argument("--info", action="store_true", help="仅查询账号金币/任务进度，不做任务")
    parser.add_argument("--cash-out", action="store_true", help="任务做完后强制兑换 + 提现")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")
    return parser.parse_args()


def run_account(acc: Account, cfg: AppConfig, state: Dict[str, Any],
                device: Dict[str, str], info_only: bool) -> Dict[str, Any]:
    tag = acc.tag()
    cookie = ensure_cookie(acc, cfg, state, device)
    if not cookie:
        return {"ok": False, "tag": tag, "error": "无可用登录态"}

    saved = state.get(acc.phone) or {}
    zid = cfg.zid or saved.get("zid", "") or device.get("zid", "")
    engine = Engine(acc, cfg, zid)

    info, tasks = engine.summary()
    _log.info("[%s] 用户 %s 等级 Lv.%s 金币 %s 可提现 %s",
              tag, info.get("用户名"), info.get("等级"), info.get("金币"), info.get("可提现"))
    _log.info("[%s] 今日已用 %s/%s 任务 %s/%s",
              tag, info.get("今日已用"), info.get("每日上限"),
              info.get("任务完成"), info.get("任务总数"))
    for t in tasks:
        _log.info("[%s]   [%-12s] %s  %s/%s  +%s",
                  tag, t["type"], t["title"], t["done"], t["total"], t["gold"])

    if info_only:
        return {"ok": True, "tag": tag, "info_only": True,
                "gold_now": info.get("金币"), "cash": info.get("可提现")}

    r = engine.run()
    _log.info("[%s] 本账号 +%s 金币（成功 %s 次 / 失败 %s 次）", tag, r["gold"], r["ok"], r["fail"])

    cash_msg = ""
    if cfg.cash_out:
        cash_msg = engine.cash_out()
        _log.info("[%s] 兑换提现：%s", tag, cash_msg)

    info2, _ = engine.summary()
    _log.info("[%s] 结束金币 %s（开始 %s）", tag, info2.get("金币"), info.get("金币"))
    return {"ok": True, "tag": tag, "gold_gain": r["gold"],
            "gold_before": info.get("金币"), "gold_after": info2.get("金币"),
            "cash_msg": cash_msg, "fail": r["fail"]}


def main() -> int:
    args = parse_args()
    handler = logging.StreamHandler()
    handler.setFormatter(EmojiFormatter("%(asctime)s %(emoji)s%(message)s", datefmt="%H:%M:%S"))
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO, handlers=[handler])

    cfg = resolve_config(args)
    if args.cash_out:
        cfg.cash_out = True

    _log.info("共 %d 个账号 | 任务 %s | 每任务上限 %s | 自动提现 %s",
              len(cfg.accounts), ",".join(cfg.task_types),
              cfg.max_per_task or "跑满", "开" if cfg.cash_out else "关")
    if cfg.proxy_pool:
        _log.info("全局代理池 %d 个", len(cfg.proxy_pool))

    state = state_read()
    device = load_device(cfg, state)

    results: List[Dict[str, Any]] = []
    for acc in cfg.accounts:
        _log.info("=" * 56)
        try:
            results.append(run_account(acc, cfg, state, device, args.info))
        except Exception as e:  # noqa: BLE001 - 单账号失败不影响其它账号
            _log.error("[%s] 失败：%s", acc.tag(), e)
            results.append({"ok": False, "tag": acc.tag(), "error": str(e)})

    ok = [r for r in results if r.get("ok")]
    fail = [r for r in results if not r.get("ok")]
    total_gold = sum(int(r.get("gold_gain") or 0) for r in ok)
    _log.info("全部账号完成：成功 %d / 失败 %d，共 +%s 金币", len(ok), len(fail), total_gold)

    lines: List[str] = []
    for r in results:
        if not r.get("ok"):
            lines.append("- %s 失败：%s" % (r["tag"], r.get("error")))
        elif r.get("info_only"):
            lines.append("- %s 金币 %s，可提现 %s" % (r["tag"], r.get("gold_now"), r.get("cash")))
        else:
            line = "- %s 金币 %s → %s（+%s）" % (
                r["tag"], r.get("gold_before"), r.get("gold_after"), r.get("gold_gain"))
            if r.get("cash_msg"):
                line += "；" + r["cash_msg"]
            lines.append(line)

    title = "百度推荐官 +%s 金币" % total_gold if not fail else "百度推荐官（%d 个失败）" % len(fail)
    if args.info:
        title = "百度推荐官 账户查询"
    send_notify(cfg.notify, title, "\n".join(lines) if lines else "无账号")
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(main())
