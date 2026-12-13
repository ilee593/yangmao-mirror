#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
宜家家居 (IKEA) 每日自动签到（支持 refreshToken 自动续期）

cron: 20 8 * * *
new Env('宜家签到');

================================================================
使用提示
================================================================
青龙面板直接添加定时任务即可，无需附加任何参数：
  task ikea/daily.py
脚本默认即为单次签到执行模式。

配置方式（优先级：环境变量 > config.yaml > 默认值）：
  1. 青龙面板「环境变量」（推荐配 refreshToken 实现长期免抓包自动续期）：
       IKEA_REFRESH_TOKEN = 备注#refreshToken（或纯 refreshToken，多账号用 & 或换行分隔）
       IKEA_TOKEN         = 备注#token[#refreshToken[#party_uid]]（兼容旧配置，仅填 refreshToken 也能自动识别）
       IKEA_ACCOUNTS      = JSON 数组 [{"name":"主号","token":"...","refresh_token":"..."}]
  2. 本地配置文件：
       cp ikea/config.example.yaml ikea/config.yaml
  3. 已 root 安卓手机一键提取：
       python3 ikea/pull_token.py --write-config

自动续期说明：
  - 宜家 access/idToken 有效期 7 天，refreshToken 有效期 30 天且每次刷新会轮换。
  - 当 idToken 缺失、过期或剩余不足 48 小时（可用 IKEA_REFRESH_AHEAD_HOURS 调整），
    或业务接口返回 401 时，脚本自动调用官方 /v1.0/customer/account/refresh-token
    换取新的 7 天 idToken + 30 天 refreshToken，并持久化至状态目录（本地 ikea/state/，
    青龙 /ql/data/ikea/，权限 600）。
================================================================
"""

from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import requests

SCRIPT_DIR = Path(__file__).resolve().parent

# ============================================================
# 常量定义
# ============================================================

DEFAULT_UA = (
    "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Mobile Safari/537.36"
)
DEFAULT_ORIGIN = "https://res.app.ikea.cn"
DEFAULT_REFERER = "https://res.app.ikea.cn/"

BFF_BASE = "https://bff.app.ikea.cn"
REFRESH_ENDPOINT = f"{BFF_BASE}/customer-bff/v1.0/customer/account/refresh-token"

ACTIVITY_NAME = "FAMILY_MEMBER_DAILY_SIGN_IN"
DEFAULT_ZIP_CODE = "100012"

DEFAULT_RUN_AT = "08:35"
DEFAULT_RANDOM_DELAY = 0
DEFAULT_RETRY_TIMES = 3
DEFAULT_RETRY_DELAY = 15
DEFAULT_TIMEOUT = 20
DEFAULT_INTER_ACCOUNT_DELAY = 3
DEFAULT_REFRESH_AHEAD_HOURS = 48
DEFAULT_BARK_SERVER = "https://api.day.app"
DEFAULT_BARK_GROUP = "宜家签到"

RETRY_STATUS_CODES = (429, 500, 502, 503, 504)

IS_DEBUG = False


# ============================================================
# 控制台 UI 输出与美化
# ============================================================

def set_debug(val: bool) -> None:
    global IS_DEBUG
    IS_DEBUG = val


def ui_print(msg: str = "") -> None:
    print(msg, flush=True)


def ui_debug(msg: str) -> None:
    if IS_DEBUG:
        print(f"  🔍 [DEBUG] {msg}", flush=True)


def ui_banner(title: str = "每日自动签到") -> None:
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ui_print("=" * 60)
    ui_print(f"🛋️ 宜家 (IKEA) {title}")
    ui_print(f"⏰ 执行时间: {now_str}")
    ui_print("=" * 60)
    ui_print()


# ============================================================
# 青龙统一通知导入
# ============================================================

_ql_notify = None
try:
    from notify import send as _ql_notify  # type: ignore
except Exception:
    try:
        from utils.notify import send as _ql_notify  # type: ignore
    except Exception:
        _ql_notify = None


# ============================================================
# JWT 工具与状态持久化
# ============================================================

def clean_jwt(raw: str) -> str:
    t = (raw or "").strip()
    if (t.startswith('"') and t.endswith('"')) or (t.startswith("'") and t.endswith("'")):
        t = t[1:-1].strip()
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    return t


def is_jwt(s: str) -> bool:
    t = clean_jwt(s)
    return t.startswith("eyJ") and t.count(".") >= 2


APP_TOKEN_KID = "3384ead695302a228ab14e5251251dde"
WEB_TOKEN_KID = "f69204cf6d4cda842df32f779f94b818"


def decode_jwt_header(jwt_str: str) -> dict[str, Any]:
    clean = clean_jwt(jwt_str)
    if clean.count(".") < 2:
        return {}
    try:
        header_b64 = clean.split(".")[0]
        rem = len(header_b64) % 4
        if rem:
            header_b64 += "=" * (4 - rem)
        decoded = json.loads(base64.urlsafe_b64decode(header_b64))
        return decoded if isinstance(decoded, dict) else {}
    except Exception:
        return {}


def jwt_kid(jwt_str: str) -> str:
    return str(decode_jwt_header(jwt_str).get("kid") or "").strip()


def jwt_channel_label(jwt_str: str) -> str:
    kid = jwt_kid(jwt_str)
    if kid == APP_TOKEN_KID:
        return "App"
    if kid == WEB_TOKEN_KID:
        return "Web⚠️"
    return kid[:8] if kid else "未知"


def decode_jwt_payload(jwt_str: str) -> dict[str, Any]:
    clean = clean_jwt(jwt_str)
    if clean.count(".") < 2:
        return {}
    try:
        payload_b64 = clean.split(".")[1]
        rem = len(payload_b64) % 4
        if rem:
            payload_b64 += "=" * (4 - rem)
        decoded = json.loads(base64.urlsafe_b64decode(payload_b64))
        return decoded if isinstance(decoded, dict) else {}
    except Exception as e:
        ui_debug(f"解析 JWT 载荷失败: {e}")
        return {}


def jwt_times(jwt_str: str) -> tuple[float, float]:
    """返回 (iat, exp)，解析失败返回 (0.0, 0.0)。"""
    p = decode_jwt_payload(jwt_str)
    iat = float(p.get("iat") or 0)
    exp = float(p.get("exp") or 0)
    return iat, exp


def jwt_remaining_seconds(jwt_str: str) -> Optional[float]:
    _, exp = jwt_times(jwt_str)
    if exp <= 0:
        return None
    return exp - time.time()


def jwt_ttl_days(jwt_str: str) -> float:
    iat, exp = jwt_times(jwt_str)
    if iat > 0 and exp > iat:
        return (exp - iat) / 86400.0
    return 0.0


def extract_party_uid(jwt_str: str) -> str:
    p = decode_jwt_payload(jwt_str)
    for k in ("partyUId", "partyUID", "party_uid", "partyUid", "user_id", "sub"):
        val = p.get(k)
        if val:
            return str(val).strip()
    return ""


def state_dir() -> Path:
    """凭证缓存目录：青龙用 /ql/data/ikea，本地用 ikea/state。"""
    ql_root = Path("/ql/data")
    d = (ql_root / "ikea") if ql_root.is_dir() else (SCRIPT_DIR / "state")
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def token_cache_path() -> Path:
    return state_dir() / "tokens.json"


def load_token_cache() -> dict[str, dict[str, Any]]:
    path = token_cache_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        ui_debug(f"读取凭证缓存失败: {e}")
        return {}


def save_token_cache(cache: dict[str, dict[str, Any]]) -> None:
    path = token_cache_path()
    tmp = path.with_suffix(".json.tmp")
    fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(cache, ensure_ascii=False, indent=2).encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def mask_token(tok: str) -> str:
    t = clean_jwt(tok)
    if len(t) > 12:
        return f"{t[:6]}***{t[-6:]}"
    return "***" if t else "(空)"


def mask_uid(uid: str) -> str:
    s = (uid or "").strip()
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}****{s[-4:]}"


# ============================================================
# 数据结构与配置类
# ============================================================

@dataclass
class Account:
    name: str
    token: str = ""
    refresh_token: str = ""
    party_uid: str = ""

    def clean_token(self) -> str:
        return clean_jwt(self.token)

    def clean_refresh_token(self) -> str:
        return clean_jwt(self.refresh_token)

    def get_party_uid(self) -> str:
        """若未单独配置 party_uid，自动从 access/refresh JWT 的 partyUId 提取。"""
        if self.party_uid:
            return self.party_uid.strip()
        for jwt_str in (self.token, self.refresh_token):
            uid = extract_party_uid(jwt_str)
            if uid:
                return uid
        return "default-key"

    def cache_key(self) -> str:
        uid = self.get_party_uid()
        if uid and uid != "default-key":
            return f"uid:{uid}"
        return f"name:{self.name}"


@dataclass
class BarkConfig:
    url: str = ""
    key: str = ""
    server: str = DEFAULT_BARK_SERVER
    group: str = DEFAULT_BARK_GROUP
    sound: str = ""
    icon: str = ""
    level: str = ""

    def enabled(self) -> bool:
        return bool(self.url or self.key)


@dataclass
class PushPlusConfig:
    token: str = ""
    topic: str = ""

    def enabled(self) -> bool:
        return bool(self.token)


@dataclass
class AppConfig:
    accounts: list[Account] = field(default_factory=list)
    run_at: str = DEFAULT_RUN_AT
    random_delay: int = DEFAULT_RANDOM_DELAY
    retry_times: int = DEFAULT_RETRY_TIMES
    retry_delay: int = DEFAULT_RETRY_DELAY
    timeout: int = DEFAULT_TIMEOUT
    inter_account_delay: int = DEFAULT_INTER_ACCOUNT_DELAY
    refresh_ahead_hours: int = DEFAULT_REFRESH_AHEAD_HOURS
    notify_on: str = "all"  # all | fail | success
    bark: BarkConfig = field(default_factory=BarkConfig)
    pushplus: PushPlusConfig = field(default_factory=PushPlusConfig)


# ============================================================
# 加密与辅助函数
# ============================================================

def _env(name: str, default: str = "") -> str:
    val = os.getenv(name)
    return val.strip() if val is not None and val.strip() != "" else default


def _env_int(name: str, default: int) -> int:
    v = _env(name)
    if not v:
        return default
    try:
        return int(v)
    except ValueError:
        return default


def _split_multiline(val: str) -> list[str]:
    if not val:
        return []
    return [x.strip() for x in re.split(r"[&\n\r]+", val) if x.strip()]


def format_point(val: Any) -> str:
    try:
        return f"{int(val):,}"
    except (ValueError, TypeError):
        return str(val or "0")


def ikea_encrypt(payload: dict[str, Any], key: str) -> str:
    """
    宜家前端专属 XOR 混淆加密算法：
    将 JSON 序列化字符串与 partyUId 进行逐字节循环异或运算，再进行 Base64 编码。
    """
    data_str = json.dumps(payload, separators=(",", ":"))
    data_bytes = data_str.encode("utf-8")
    key_bytes = key.encode("utf-8")
    encrypted = bytes(b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(data_bytes))
    return base64.b64encode(encrypted).decode("utf-8")


def ikea_decrypt(b64_str: str, key: str) -> str:
    """宜家前端异或解密"""
    encrypted = base64.b64decode(b64_str)
    key_bytes = key.encode("utf-8")
    decrypted = bytes(b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(encrypted))
    return decrypted.decode("utf-8", "ignore")


# ============================================================
# 配置加载
# ============================================================

def load_bark_config(raw_bark: Optional[dict[str, Any]] = None) -> BarkConfig:
    raw = raw_bark or {}
    url = _env("BARK_URL") or _env("BARK_PUSH") or str(raw.get("url") or "")
    key = _env("BARK_KEY") or _env("BARK_DEVICE_KEY") or str(raw.get("key") or "")
    if url and not url.startswith("http"):
        key = key or url
        url = ""
    group = _env("BARK_GROUP") or str(raw.get("group") or "") or DEFAULT_BARK_GROUP
    server = (_env("BARK_SERVER") or str(raw.get("server") or "") or DEFAULT_BARK_SERVER).rstrip("/")
    return BarkConfig(
        url=url.strip(),
        key=key.strip(),
        server=server,
        group=group,
        sound=_env("BARK_SOUND") or str(raw.get("sound") or ""),
        icon=_env("BARK_ICON") or str(raw.get("icon") or ""),
        level=_env("BARK_LEVEL") or str(raw.get("level") or ""),
    )


def load_pushplus_config(raw_pushplus: Optional[dict[str, Any]] = None) -> PushPlusConfig:
    raw = raw_pushplus or {}
    token = _env("PUSHPLUS_TOKEN") or str(raw.get("token") or "")
    topic = _env("PUSHPLUS_TOPIC") or str(raw.get("topic") or "")
    return PushPlusConfig(token=token.strip(), topic=topic.strip())


def _assign_tokens(tokens: list[str]) -> tuple[str, str]:
    """根据 JWT TTL 自动区分 access/idToken（~7天）与 refreshToken（~30天）。"""
    acc_tok, ref_tok = "", ""
    for raw in tokens:
        t = clean_jwt(raw)
        if not t:
            continue
        ttl = jwt_ttl_days(t)
        if ttl >= 14.0 and not ref_tok:
            ref_tok = t
        elif not acc_tok:
            acc_tok = t
        elif not ref_tok:
            ref_tok = t
    return acc_tok, ref_tok


def _parse_account_lines(raw_str: str, default_is_refresh: bool = False) -> list[Account]:
    accounts: list[Account] = []
    for i, item in enumerate(_split_multiline(raw_str)):
        if item.startswith("#"):
            continue
        acc_name = f"账号_{i + 1}"
        jwts: list[str] = []
        acc_uid = ""
        if "#" in item:
            parts = [p.strip() for p in item.split("#")]
            if parts[0] and not is_jwt(parts[0]):
                acc_name = parts[0]
                rest = parts[1:]
            else:
                rest = parts
            for p in rest:
                if not p:
                    continue
                if is_jwt(p):
                    jwts.append(p)
                elif not acc_uid:
                    acc_uid = p
        else:
            jwts.append(item)

        if default_is_refresh and len(jwts) == 1:
            acc_tok, ref_tok = "", clean_jwt(jwts[0])
        else:
            acc_tok, ref_tok = _assign_tokens(jwts)

        if acc_tok or ref_tok:
            accounts.append(Account(name=acc_name, token=acc_tok, refresh_token=ref_tok, party_uid=acc_uid))
    return accounts


def parse_accounts_from_env() -> list[Account]:
    # 1. 优先 IKEA_ACCOUNTS（支持 JSON 数组或 备注#token#refresh_token 多行）
    raw_accounts = _env("IKEA_ACCOUNTS")
    if raw_accounts:
        if raw_accounts.startswith("["):
            try:
                arr = json.loads(raw_accounts)
                if isinstance(arr, list):
                    res: list[Account] = []
                    for i, item in enumerate(arr):
                        if isinstance(item, dict):
                            token = clean_jwt(str(item.get("token") or item.get("accessToken") or item.get("idToken") or ""))
                            rt = clean_jwt(str(item.get("refresh_token") or item.get("refreshToken") or ""))
                            name = str(item.get("name") or f"账号_{i + 1}")
                            p_uid = str(item.get("party_uid") or item.get("partyUid") or item.get("partyUId") or "")
                            if token or rt:
                                res.append(Account(name=name, token=token, refresh_token=rt, party_uid=p_uid))
                    if res:
                        return res
            except json.JSONDecodeError as e:
                ui_debug(f"解析 IKEA_ACCOUNTS JSON 失败: {e}")
        else:
            parsed = _parse_account_lines(raw_accounts)
            if parsed:
                return parsed

    # 2. 专用刷新令牌变量 IKEA_REFRESH_TOKEN
    refresh_str = _env("IKEA_REFRESH_TOKEN")
    if refresh_str:
        parsed = _parse_account_lines(refresh_str, default_is_refresh=True)
        if parsed:
            return parsed

    # 3. 兼容旧变量 IKEA_TOKEN（若填入的是 30 天 refreshToken 也会自动识别）
    token_str = _env("IKEA_TOKEN") or _env("IKEA_ACCESS_TOKEN") or _env("IEKA_TOKEN")
    if token_str:
        return _parse_account_lines(token_str, default_is_refresh=False)
    return []


def load_config(config_path: Optional[str] = None) -> AppConfig:
    yaml_data: dict[str, Any] = {}
    target = Path(config_path).expanduser().resolve() if config_path else SCRIPT_DIR / "config.yaml"
    if not target.is_file():
        target = SCRIPT_DIR / "config.yml"

    if target.is_file():
        try:
            import yaml  # type: ignore
            with target.open("r", encoding="utf-8") as f:
                yaml_data = yaml.safe_load(f) or {}
            ui_debug(f"已加载配置文件: {target}")
        except Exception as e:
            ui_debug(f"读取 YAML 配置异常: {e}")

    accounts = parse_accounts_from_env()

    if not accounts and yaml_data.get("accounts"):
        for i, item in enumerate(yaml_data["accounts"]):
            if isinstance(item, dict):
                token = clean_jwt(str(item.get("token") or item.get("accessToken") or item.get("idToken") or ""))
                rt = clean_jwt(str(item.get("refresh_token") or item.get("refreshToken") or ""))
                name = str(item.get("name") or f"账号_{i + 1}")
                p_uid = str(item.get("party_uid") or item.get("partyUid") or item.get("partyUId") or "")
                # 兜底：若用户把 30 天 refreshToken 误填到了 token 字段
                if token and not rt and jwt_ttl_days(token) >= 14.0:
                    rt, token = token, ""
                if token or rt:
                    accounts.append(Account(name=name, token=token, refresh_token=rt, party_uid=p_uid))

    return AppConfig(
        accounts=accounts,
        run_at=_env("RUN_AT") or str(yaml_data.get("run_at") or DEFAULT_RUN_AT),
        random_delay=_env_int("RANDOM_DELAY", int(yaml_data.get("random_delay", DEFAULT_RANDOM_DELAY))),
        retry_times=_env_int("RETRY_TIMES", int(yaml_data.get("retry_times", DEFAULT_RETRY_TIMES))),
        retry_delay=_env_int("RETRY_DELAY", int(yaml_data.get("retry_delay", DEFAULT_RETRY_DELAY))),
        timeout=_env_int("TIMEOUT", int(yaml_data.get("timeout", DEFAULT_TIMEOUT))),
        inter_account_delay=_env_int("INTER_ACCOUNT_DELAY", int(yaml_data.get("inter_account_delay", DEFAULT_INTER_ACCOUNT_DELAY))),
        refresh_ahead_hours=_env_int(
            "IKEA_REFRESH_AHEAD_HOURS",
            int(yaml_data.get("refresh_ahead_hours", DEFAULT_REFRESH_AHEAD_HOURS)),
        ),
        notify_on=_env("NOTIFY_ON", str(yaml_data.get("notify_on", "all"))).lower(),
        bark=load_bark_config(yaml_data.get("bark")),
        pushplus=load_pushplus_config(yaml_data.get("pushplus")),
    )


# ============================================================
# 推送通知
# ============================================================

def send_push_notifications(cfg: AppConfig, results: list[dict[str, Any]], only_check: bool) -> None:
    all_ok = all(r["ok"] for r in results)
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    action = "状态查询" if only_check else "每日签到"

    status_tag = "全部成功 🎉" if all_ok else "有异常需关注 ⚠️"
    title = f"🛋️ 宜家{action} · {status_tag}"

    lines = [
        f"⏰ 执行时间: {now_str}",
        "────────────────────────",
    ]

    for r in results:
        lines.append(f"👤 【{r['name']}】")
        lines.append(f"   ✨ 状态: {r['status_desc']}")
        if r.get("point") is not None:
            lines.append(f"   💰 积分: {r['point']}")
        if r.get("days") is not None:
            lines.append(f"   📅 连签: {r['days']} 天")
        if r.get("hint"):
            lines.append(f"   💡 提示: {r['hint']}")
        lines.append("────────────────────────")

    if all_ok:
        lines.append("🎉 宜家今日签到已全部完成！")
    else:
        lines.append("⚠️ 部分账号执行存在异常，请留意排查。")

    content = "\n".join(lines)

    # 1. 优先青龙面板统一通知
    if _ql_notify:
        try:
            ui_print("📣 通知状态: 正在调用青龙面板统一通知发送推送 🚀")
            _ql_notify(title, content)
            return
        except Exception:
            pass

    # 2. Bark 通知
    if cfg.bark.enabled():
        endpoint = cfg.bark.url.rstrip("/") if cfg.bark.url else f"{cfg.bark.server.rstrip('/')}/{cfg.bark.key.strip()}"
        payload: dict[str, Any] = {
            "title": title,
            "body": content,
            "group": cfg.bark.group or DEFAULT_BARK_GROUP,
        }
        for opt in ("sound", "icon", "level"):
            val = getattr(cfg.bark, opt)
            if val:
                payload[opt] = val
        try:
            r = requests.post(endpoint, json=payload, timeout=15)
            if r.status_code >= 400:
                requests.get(f"{endpoint}/{quote(title, safe='')}/{quote(content, safe='')}", timeout=15)
            ui_print("📣 通知状态: 已发送至 iOS Bark 推送 📱")
        except Exception as e:
            ui_debug(f"Bark 发送失败: {e}")

    # 3. PushPlus 通知
    if cfg.pushplus.enabled():
        try:
            requests.post(
                "https://www.pushplus.plus/send",
                json={
                    "token": cfg.pushplus.token,
                    "title": title,
                    "content": content.replace("\n", "<br>"),
                    "template": "html",
                    "topic": cfg.pushplus.topic or "",
                },
                timeout=15,
            )
            ui_print("📣 通知状态: 已发送至 PushPlus 微信推送 💬")
        except Exception as e:
            ui_debug(f"PushPlus 发送失败: {e}")


# ============================================================
# 宜家业务 Client
# ============================================================

class TokenExpiredError(Exception):
    pass


class IkeaClient:
    def __init__(self, account: Account, config: AppConfig):
        self.account = account
        self.config = config
        self.token = account.clean_token()
        self.refresh_token = account.clean_refresh_token()
        self.party_uid = account.get_party_uid()
        self._refreshed_this_run = False

        # 合并本地/青龙持久化缓存：始终优先保留签发时间(iat)更新的轮换令牌
        self._merge_cached_tokens()

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": DEFAULT_UA,
            "Accept": "application/json, text/plain, */*",
            "Origin": DEFAULT_ORIGIN,
            "Referer": DEFAULT_REFERER,
        })
        self._sync_auth_header()

    def _sync_auth_header(self) -> None:
        if self.token:
            self.session.headers["Authorization"] = f"Bearer {self.token}"
        elif "Authorization" in self.session.headers:
            del self.session.headers["Authorization"]

    def _merge_cached_tokens(self) -> None:
        cache = load_token_cache()
        ckey = self.account.cache_key()
        entry = cache.get(ckey) or cache.get(f"name:{self.account.name}")
        if not isinstance(entry, dict):
            return

        c_tok = clean_jwt(str(entry.get("token") or ""))
        c_rt = clean_jwt(str(entry.get("refresh_token") or ""))

        if c_rt:
            cur_iat, _ = jwt_times(self.refresh_token)
            c_iat, _ = jwt_times(c_rt)
            if not self.refresh_token or c_iat > cur_iat:
                ui_debug(f"使用缓存中更新的 refreshToken (iat={int(c_iat)} > {int(cur_iat)})")
                self.refresh_token = c_rt

        if c_tok:
            _, cur_exp = jwt_times(self.token)
            _, c_exp = jwt_times(c_tok)
            # 防止缓存里的 Web 端 Token 覆盖配置里尚有效的 App 端 Token
            cur_is_valid_app = (jwt_kid(self.token) == APP_TOKEN_KID and cur_exp > time.time())
            c_is_web = (jwt_kid(c_tok) == WEB_TOKEN_KID)
            if (not self.token or c_exp > cur_exp) and not (cur_is_valid_app and c_is_web):
                ui_debug(f"使用缓存中更新的 idToken (exp={int(c_exp)} > {int(cur_exp)})")
                self.token = c_tok

        if not self.party_uid or self.party_uid == "default-key":
            self.party_uid = extract_party_uid(self.token) or extract_party_uid(self.refresh_token) or self.party_uid

    def _persist_tokens(self) -> None:
        cache = load_token_cache()
        ckey = self.account.cache_key()
        if self.party_uid and self.party_uid != "default-key":
            ckey = f"uid:{self.party_uid}"
        cache[ckey] = {
            "name": self.account.name,
            "party_uid": self.party_uid,
            "token": self.token,
            "refresh_token": self.refresh_token,
            "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        save_token_cache(cache)

    def refresh_access_token(self, reason: str = "") -> bool:
        """调用宜家官方无验证码 refresh-token 接口轮换 7 天 idToken + 30 天 refreshToken。"""
        if not self.refresh_token:
            return False
        rt_rem = jwt_remaining_seconds(self.refresh_token)
        if rt_rem is not None and rt_rem <= 0:
            ui_print("  ❌ refreshToken 已过期，需要重新抓取")
            return False

        ui_print(f"  🔄 正在自动续期 Token（{reason or '刷新'}）...")
        is_app_rt = (jwt_kid(self.refresh_token) == APP_TOKEN_KID)
        refresh_headers = (
            {
                "Source": "SHOPPABLE_APP",
                "X-Client-Platform": "iOS",
                "X-Client-Version": "5.20.0",
                "Origin": DEFAULT_ORIGIN,
                "Referer": DEFAULT_REFERER,
                "User-Agent": DEFAULT_UA,
                "Accept": "application/json, text/plain, */*",
            }
            if is_app_rt
            else {
                "Source": "NEW_WEB",
                "X-Client-Platform": "PcWeb",
                "X-Client-Channel": "WEB",
                "Origin": "https://www.ikea.cn",
                "Referer": "https://www.ikea.cn/",
                "User-Agent": DEFAULT_UA,
                "Accept": "application/json, text/plain, */*",
            }
        )
        try:
            resp = requests.post(
                REFRESH_ENDPOINT,
                json={"refreshToken": self.refresh_token},
                headers=refresh_headers,
                timeout=self.config.timeout,
            )
        except Exception as e:
            ui_print(f"  ❌ Token 续期网络异常: {e}")
            return False

        if resp.status_code != 200:
            ui_print(f"  ❌ Token 续期失败 (HTTP {resp.status_code})，refreshToken 可能已失效")
            return False

        try:
            js = resp.json()
        except Exception:
            ui_print("  ❌ Token 续期返回非 JSON")
            return False

        code = str(js.get("code", ""))
        data = js.get("data") or {}
        new_id = clean_jwt(str(data.get("idToken") or data.get("accessToken") or ""))
        new_rt = clean_jwt(str(data.get("refreshToken") or ""))

        if code not in ("0", "200") or not new_id:
            ui_print(f"  ❌ Token 续期失败 (code={code}): {js.get('message')}")
            return False

        self.token = new_id
        if new_rt:
            self.refresh_token = new_rt
        uid = extract_party_uid(self.token) or extract_party_uid(self.refresh_token)
        if uid:
            self.party_uid = uid
        self._sync_auth_header()
        self._refreshed_this_run = True
        self._persist_tokens()

        id_rem = jwt_remaining_seconds(self.token)
        rt_rem2 = jwt_remaining_seconds(self.refresh_token)
        id_txt = f"{id_rem / 86400:.1f}天" if id_rem is not None else "未知"
        rt_txt = f"{rt_rem2 / 86400:.1f}天" if rt_rem2 is not None else "未知"
        ui_print(f"  ✅ 自动续期成功（新 idToken 剩 {id_txt} / 新 refreshToken 剩 {rt_txt}，已写入缓存）")
        return True

    def ensure_valid_token(self) -> bool:
        """执行前检查 idToken 剩余寿命；缺失/已过期/临期（默认 <48h）自动续期。"""
        ahead_sec = max(0, self.config.refresh_ahead_hours) * 3600
        rem = jwt_remaining_seconds(self.token) if self.token else None

        if not self.token:
            return self.refresh_access_token("未配置 idToken，由 refreshToken 换取")

        if rem is not None and rem <= 0:
            if self.refresh_token:
                return self.refresh_access_token("idToken 已过期")
            ui_print(f"  ❌ idToken 已过期 {-rem / 86400:.1f} 天，且未配置 refreshToken")
            return False

        if rem is not None and rem < ahead_sec and self.refresh_token:
            ok = self.refresh_access_token(f"idToken 仅剩 {rem / 3600:.1f} 小时，提前续期")
            if ok:
                return True
            # 若提前续期失败但当前 idToken 尚未过期，继续尝试使用当前 idToken
            ui_print("  ⚠️ 提前续期未成功，继续使用尚未过期的当前 idToken")
            return True

        return True

    def _request(self, method: str, url: str, allow_refresh: bool = True, **kwargs: Any) -> requests.Response:
        retries = self.config.retry_times
        base_delay = self.config.retry_delay
        timeout = self.config.timeout

        for attempt in range(retries + 1):
            try:
                resp = self.session.request(method, url, timeout=timeout, **kwargs)
                if resp.status_code == 401:
                    if allow_refresh and not self._refreshed_this_run and self.refresh_token:
                        if self.refresh_access_token("接口返回 401"):
                            return self._request(method, url, allow_refresh=False, **kwargs)
                    raise TokenExpiredError("凭据已失效 (HTTP 401)")
                if resp.status_code not in RETRY_STATUS_CODES:
                    return resp
                if attempt < retries:
                    wait_sec = base_delay * (attempt + 1)
                    ui_print(f"  ⚠️ 遇 HTTP {resp.status_code} 异常，等待 {wait_sec} 秒后重试 ({attempt + 1}/{retries})...")
                    time.sleep(wait_sec)
                    continue
                return resp
            except TokenExpiredError:
                raise
            except Exception as e:
                if attempt < retries:
                    wait_sec = base_delay * (attempt + 1)
                    ui_print(f"  ⚠️ 网络请求异常: {e}，等待 {wait_sec} 秒后重试 ({attempt + 1}/{retries})...")
                    time.sleep(wait_sec)
                    continue
                raise
        raise RuntimeError(f"请求失败，已重试 {retries} 次")

    def get_activity_info(self) -> tuple[Optional[int], Optional[int]]:
        """获取签到活动 ID 及每日签到玩法 ID"""
        url = f"{BFF_BASE}/customer-bff/v3.0/activity"
        params = {"name": ACTIVITY_NAME, "zipCode": DEFAULT_ZIP_CODE}
        resp = self._request("GET", url, params=params)
        data = resp.json().get("data") or {}
        act_id = data.get("id")
        gameplay_id = None
        for g in data.get("gameplayList", []):
            if g.get("gameplayType") == "DAILY_SIGN_IN":
                gameplay_id = g.get("id")
                break
        return act_id, gameplay_id

    def check_signed_today(self, activity_id: int) -> tuple[bool, Optional[int]]:
        """检查今日是否已签到，并返回连签天数"""
        url = f"{BFF_BASE}/customer-bff/v3.0/activity/participants"
        params = {"activityId": activity_id, "zipCode": DEFAULT_ZIP_CODE}
        resp = self._request("GET", url, params=params)
        props = (resp.json().get("data") or {}).get("properties") or {}
        last_date = props.get("lastSignInDate") or ""
        consecutive_days = props.get("consecutiveDays")
        today_str = datetime.datetime.now().strftime("%Y-%m-%d")
        is_signed = (last_date == today_str)
        return is_signed, consecutive_days

    def do_sign_in(self, activity_id: int, gameplay_id: int) -> tuple[bool, str]:
        """触发每日签到事件"""
        url = f"{BFF_BASE}/customer-bff/v3.0/activity/events"
        payload = {
            "activityId": activity_id,
            "eventType": "DAILY_SIGN_IN",
            "gameplayId": gameplay_id,
        }
        enc_data = ikea_encrypt(payload, self.party_uid)
        resp = self._request("POST", url, json={"encryptData": enc_data})
        res_json = resp.json()
        code = str(res_json.get("code", ""))
        msg = res_json.get("message") or ""

        if code == "0" or (resp.status_code == 200 and code == "200"):
            return True, "签到成功 🎉"
        if code == "5147" or "已经签到" in msg:
            return True, "今日已签到 👌"
        if code in ("401", "10001") or "token" in msg.lower():
            if not self._refreshed_this_run and self.refresh_token:
                if self.refresh_access_token(f"签到返回 code={code}"):
                    return self.do_sign_in(activity_id, gameplay_id)
            return False, "凭据已失效 (Token Expired) ❌"
        if code == "5001" and jwt_kid(self.token) == WEB_TOKEN_KID:
            return False, "签到失败 (code=5001): 当前为 Web 端 Token，签到接口需使用 App 端 Token"
        return False, f"签到失败 (code={code}): {msg}"

    def get_points(self) -> Optional[int]:
        """获取当前会员可用积分"""
        url = f"{BFF_BASE}/customer-bff/point/benefit/summary"
        try:
            resp = self._request("GET", url)
            data = resp.json().get("data") or {}
            return data.get("availablePoints")
        except Exception as e:
            ui_debug(f"获取积分失败: {e}")
            return None

    def execute(self, only_check: bool = False) -> dict[str, Any]:
        if not self.token and not self.refresh_token:
            msg = f"❌ 【{self.account.name}】未配置 Token 或 RefreshToken"
            ui_print(msg)
            return {
                "name": self.account.name,
                "ok": False,
                "status_desc": "凭据缺失 ❌",
                "hint": "请配置 IKEA_REFRESH_TOKEN 或 IKEA_TOKEN",
            }

        ui_print(f"👤 正在执行账号: 【{self.account.name}】")

        # 0. 检查并按需自动续期 Token
        if not self.ensure_valid_token():
            ui_print()
            return {
                "name": self.account.name,
                "ok": False,
                "status_desc": "凭据已失效 ❌",
                "hint": "请更新 IKEA_REFRESH_TOKEN（或用 pull_token.py 重新提取）",
            }

        id_rem = jwt_remaining_seconds(self.token)
        rt_rem = jwt_remaining_seconds(self.refresh_token) if self.refresh_token else None
        id_desc = f"{jwt_channel_label(self.token)}, 剩 {id_rem / 86400:.1f} 天" if id_rem is not None else "未知"
        rt_desc = (
            f"已配({jwt_channel_label(self.refresh_token)}, 剩 {rt_rem / 86400:.1f} 天)"
            if rt_rem is not None
            else ("已配" if self.refresh_token else "未配")
        )
        ui_print(f"  🔑 凭据校验: idToken {mask_token(self.token)}（{id_desc}）| refreshToken {rt_desc} | UID {mask_uid(self.party_uid)}")
        if jwt_kid(self.token) == WEB_TOKEN_KID:
            ui_print("  ⚠️ 提示: 当前 idToken 为官网 Web 端签发，签到打卡接口可能返回 5001（需 App 端令牌）")

        # 1. 查询活动与今日签到状态
        ui_print("  📡 正在获取宜家会员活动状态...")
        try:
            act_id, gameplay_id = self.get_activity_info()
            if not act_id or not gameplay_id:
                act_id, gameplay_id = 10003, 15  # 官方默认活动 ID 与玩法 ID
            ui_debug(f"Activity ID: {act_id}, Gameplay ID: {gameplay_id}")

            signed_today, days = self.check_signed_today(act_id)
        except TokenExpiredError as e:
            ui_print(f"  ❌ {e}\n")
            return {
                "name": self.account.name,
                "ok": False,
                "status_desc": "凭据已失效 ❌",
                "hint": "请重新获取 refreshToken 或 Token",
            }
        except Exception as e:
            ui_print(f"  ❌ 连接宜家会员服务异常: {e}\n")
            return {
                "name": self.account.name,
                "ok": False,
                "status_desc": f"连接失败: {e}",
                "hint": "请检查网络或凭据是否过期",
            }

        # 2. 仅查询状态
        if only_check:
            pts = self.get_points()
            if pts is not None:
                ui_print(f"  💰 会员总积分: {format_point(pts)}")
            if days is not None:
                ui_print(f"  📅 连续签到: {days} 天")
            status_text = "今日已完成签到 👌" if signed_today else "今日尚未签到 ⏳"
            ui_print(f"  {status_text}\n")
            return {
                "name": self.account.name,
                "ok": True,
                "status_desc": status_text,
                "point": format_point(pts) if pts is not None else None,
                "days": days,
            }

        # 3. 执行每日签到
        is_ok = False
        status_desc = ""
        hint = ""

        if signed_today:
            is_ok = True
            status_desc = "今日已签到 👌"
            ui_print("  👌 今日已签到，无需重复打卡。")
        else:
            ui_print("  🚀 正在提交每日签到打卡请求...")
            try:
                is_ok, status_desc = self.do_sign_in(act_id, gameplay_id)
                ui_print(f"  {status_desc}")
                if "失效" in status_desc:
                    hint = "凭据已过期，请更新 refreshToken 或重新提取"
                elif is_ok:
                    days = (days or 0) + 1
            except TokenExpiredError as e:
                is_ok = False
                status_desc = "凭据已失效 ❌"
                hint = str(e)
                ui_print(f"  ❌ {e}")
            except Exception as e:
                is_ok = False
                status_desc = f"打卡异常: {e}"
                ui_print(f"  ❌ {status_desc}")

        # 4. 获取最新积分
        pts = self.get_points()
        if pts is not None:
            ui_print(f"  💰 会员总积分: {format_point(pts)}")
        if days is not None:
            ui_print(f"  📅 连续签到: {days} 天")
        ui_print()

        return {
            "name": self.account.name,
            "ok": is_ok,
            "status_desc": status_desc,
            "point": format_point(pts) if pts is not None else None,
            "days": days,
            "hint": hint,
        }


# ============================================================
# 执行调度器
# ============================================================

def run_once(config: AppConfig, only_check: bool = False) -> int:
    action_name = "账号状态查询" if only_check else "每日自动签到"
    ui_banner(action_name)

    if not config.accounts:
        ui_print("❌ 未检测到宜家账号配置或环境变量！")
        ui_print("💡 提示: 请在青龙面板添加 IKEA_REFRESH_TOKEN（推荐）或 IKEA_TOKEN，或配置 config.yaml。")
        ui_print("📱 如果手机连着电脑，也可直接运行: python3 ikea/pull_token.py --write-config")
        ui_print("=" * 60)
        ui_print()
        return 2

    # 青龙错峰延迟
    if config.random_delay > 0 and (os.environ.get("QL_DIR") or os.environ.get("HOSTNAME")):
        delay = random.randint(0, config.random_delay)
        ui_print(f"⏳ 检测到定时任务环境，随机错峰等待 {delay} 秒 (约 {delay / 60.0:.1f} 分钟)...")
        ui_print()
        time.sleep(delay)

    results: list[dict[str, Any]] = []

    for i, acc in enumerate(config.accounts):
        if i > 0 and config.inter_account_delay > 0:
            time.sleep(config.inter_account_delay)

        client = IkeaClient(acc, config)
        res = client.execute(only_check=only_check)
        results.append(res)

    all_ok = all(r["ok"] for r in results)

    ui_print("=" * 60)
    ui_print("📋 签到结果汇总")
    ui_print("-" * 60)
    for r in results:
        status_icon = "✅" if r["ok"] else "❌"
        extra = []
        if r.get("point") is not None:
            extra.append(f"积分: {r['point']}")
        if r.get("days") is not None:
            extra.append(f"连签: {r['days']}天")
        extra_str = f" [{' | '.join(extra)}]" if extra else ""
        ui_print(f"  {status_icon} 【{r['name']}】{r['status_desc']}{extra_str}")
    ui_print("=" * 60)
    ui_print()

    if not only_check:
        send_push_notifications(config, results, only_check=only_check)
    ui_print("✨ 宜家任务全部完成！\n")
    return 0 if all_ok else 1


def run_loop(config: AppConfig) -> None:
    target_time = config.run_at.strip()
    ui_banner("后台常驻模式")
    ui_print(f"🕒 常驻服务已启动：每天 {target_time} 准时执行签到（错峰上限: {config.random_delay} 秒）\n")
    last_run_date: Optional[datetime.date] = None

    while True:
        now = datetime.datetime.now()
        current_hm = now.strftime("%H:%M")

        if current_hm == target_time and last_run_date != now.date():
            last_run_date = now.date()
            delay = random.randint(0, config.random_delay) if config.random_delay > 0 else 0
            if delay > 0:
                ui_print(f"⏳ 随机错峰等待 {delay} 秒 (约 {delay / 60.0:.1f} 分钟)...")
                time.sleep(delay)

            ui_print("⏰ 到达定时时间，开始执行签到...")
            try:
                run_once(config)
            except Exception as e:
                ui_print(f"❌ 运行发生未捕获异常: {e}")

        time.sleep(20)


# ============================================================
# 入口函数
# ============================================================

def main() -> None:
    parser = argparse.ArgumentParser(description="宜家 (IKEA) 每日自动签到脚本（支持 refreshToken 自动续期）")
    parser.add_argument("--check", "--dry-run", dest="check", action="store_true", help="仅查询积分与状态，不签到")
    parser.add_argument("--check-config", action="store_true", help="仅校验配置与令牌有效期，不联网")
    parser.add_argument("--loop", action="store_true", help="常驻后台每天定时运行")
    parser.add_argument("--config", type=str, default="", help="指定配置文件路径")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")

    args = parser.parse_args()

    debug = args.debug or _env("DEBUG") in ("1", "true", "yes")
    set_debug(debug)

    config = load_config(config_path=args.config)

    if args.check_config:
        if not config.accounts:
            ui_print("❌ 未检测到账号配置")
            sys.exit(2)
        ui_print(f"✅ 配置有效：{len(config.accounts)} 个账号（提前续期阈值：{config.refresh_ahead_hours}h，缓存：{token_cache_path()}）")
        for acc in config.accounts:
            client = IkeaClient(acc, config)
            id_rem = jwt_remaining_seconds(client.token)
            rt_rem = jwt_remaining_seconds(client.refresh_token)
            id_txt = f"{id_rem / 86400:.1f}天" if id_rem is not None else "无"
            rt_txt = f"{rt_rem / 86400:.1f}天" if rt_rem is not None else "无"
            ui_print(
                f"   【{acc.name}】UID={mask_uid(client.party_uid)}  "
                f"idToken={mask_token(client.token)}({jwt_channel_label(client.token)}, {id_txt})  "
                f"refreshToken={mask_token(client.refresh_token)}({jwt_channel_label(client.refresh_token) if client.refresh_token else '-'}, {rt_txt})"
            )
        sys.exit(0)

    # 默认直接执行单次签到（青龙面板无需添加任何参数）
    if args.loop:
        run_loop(config)
    else:
        sys.exit(run_once(config, only_check=args.check))


if __name__ == "__main__":
    main()
