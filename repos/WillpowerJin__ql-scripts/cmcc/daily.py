#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国移动 App 每日签到

cron: 5 8 * * *
new Env('移动签到');

流程（抓包还原，接口随时可能随 App 版本变更）：
  SSO 登录 → appTokenLogin 换会话 → 活动页取 SESSION_TOKEN
  → markstatus 查状态 → domark 签到 → taskAward 领累计/连签奖励

凭证只需抓一次：App → 我的 → 签到领流量，复制
POST wx.10086.cn/qwhdsso/appTokenLogin 请求体里的 token，
连同 provinceCode / cityCode 一起填进环境变量或 config.yaml。
脚本会把换到的 jwt 缓存 30 天，之后不用反复抓包。

青龙环境变量：
  CMCC_ACCOUNTS      手机号#app_token[#备注]
  兼容 CMCC_APP_TOKEN + CMCC_PHONE（单账号）

可选：
  CMCC_PROVINCE_CODE / CMCC_CITY_CODE   省/市编码，默认北京 100 / 010
  CMCC_CARRIER_OPERATOR / CMCC_APP_VERSION_CODE
  CMCC_ACTIVITY_ID / CMCC_CHANNEL_ID
  CMCC_MODE=run|dry-run                  dry-run 只查状态不签到
  CMCC_CLAIM=0                           只签到不领奖
  CMCC_DELAY                             启动前随机延迟秒数上限
  CMCC_STATE_DIR                         凭证缓存目录

通知：青龙自动走 notify.py；本地可用 BARK_URL / PUSHPLUS_TOKEN。
依赖：requests（本地 yaml 再装 PyYAML）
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
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

try:
    import requests
    from requests.adapters import HTTPAdapter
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


APP_NAME = "移动签到"
VERSION = "1.0.0"
CST = timezone(timedelta(hours=8), name="UTC+8")

BASE = "https://wx.10086.cn"
SSO_LOGIN = f"{BASE}/qwhdsso/login"
API_MARK = f"{BASE}/qwhdhub/api/mark"

USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview "
    "leadeon/12.5.4/CMCCIT"
)

# 默认北京；其它省份按抓包值覆盖（辽宁 240 / 0429，湖南 731 / 0731）
# 注意：provinceCode 不是区号，北京是 100（抓包实测），cityCode 才是区号 010
DEFAULT_PROVINCE_CODE = "100"
DEFAULT_CITY_CODE = "010"
DEFAULT_CARRIER_OPERATOR = "002"
DEFAULT_APP_VERSION_CODE = "12.5.4"
DEFAULT_ACTIVITY_ID = "1021122301"
DEFAULT_CHANNEL_ID = "P00000109876"

JWT_CACHE_DAYS = 30
REQUEST_TIMEOUT = 30
INTER_ACCOUNT_DELAY = (2, 5)
CLAIM_DELAY = (1, 2)

log = logging.getLogger("cmcc")


# ============================================================
# UI 打印辅助
# ============================================================

def ui_print(msg: str = "") -> None:
    print(msg, flush=True)


def mask_phone(phone: str) -> str:
    if len(phone) >= 11:
        return f"{phone[:3]}****{phone[-4:]}"
    if len(phone) > 4:
        return f"{phone[:2]}***{phone[-2:]}"
    return "***"


def mask_token(token: str) -> str:
    if not token:
        return "(空)"
    if len(token) <= 12:
        return f"{token[:3]}***"
    return f"{token[:6]}...{token[-4:]}（{len(token)} 位）"


# ============================================================
# TLS：wx.10086.cn 只接受老式套件
# ============================================================

class LegacyTLSAdapter(HTTPAdapter):
    """Python 默认套件会被 wx.10086.cn 拒绝，需降到 SECLEVEL=1。"""

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> Any:
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


# ============================================================
# 配置
# ============================================================

@dataclass
class Account:
    phone: str
    app_token: str
    name: str = ""

    @property
    def label(self) -> str:
        return self.name or mask_phone(self.phone)


@dataclass
class AppConfig:
    accounts: list[Account] = field(default_factory=list)
    province_code: str = DEFAULT_PROVINCE_CODE
    city_code: str = DEFAULT_CITY_CODE
    carrier_operator: str = DEFAULT_CARRIER_OPERATOR
    app_version_code: str = DEFAULT_APP_VERSION_CODE
    activity_id: str = DEFAULT_ACTIVITY_ID
    channel_id: str = DEFAULT_CHANNEL_ID
    mode: str = "run"
    claim: bool = True
    delay: int = 0
    state_dir: str = ""
    bark_url: str = ""
    pushplus_token: str = ""

    @property
    def act_url(self) -> str:
        return f"{BASE}/qwhdhub/qwhdmark/{self.activity_id}?channelId={self.channel_id}"

    @property
    def resolved_state_dir(self) -> Path:
        if self.state_dir:
            return Path(self.state_dir).expanduser()
        if Path("/ql/data").is_dir():
            return Path("/ql/data/cmcc")
        return SCRIPT_DIR / "state"


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def parse_accounts(raw: str) -> list[Account]:
    """解析 手机号#app_token[#备注]，多账号用 & 或换行分隔。"""
    accounts: list[Account] = []
    for chunk in re.split(r"[&\n]", raw):
        line = chunk.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("#")]
        if len(parts) < 2:
            continue
        phone, token = parts[0], parts[1]
        if not re.fullmatch(r"1\d{10}", phone):
            log.warning("跳过手机号格式不正确的账号：%s", mask_phone(phone))
            continue
        if not token:
            log.warning("跳过缺少 app_token 的账号：%s", mask_phone(phone))
            continue
        accounts.append(Account(phone=phone, app_token=token, name=parts[2] if len(parts) > 2 else ""))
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
        token = str(item.get("app_token", "")).strip()
        if not re.fullmatch(r"1\d{10}", phone) or not token:
            log.warning("跳过 yaml 中不完整的账号：%s", mask_phone(phone))
            continue
        cfg.accounts.append(Account(phone=phone, app_token=token, name=str(item.get("name", "")).strip()))
    region = raw.get("region") or {}
    cfg.province_code = str(region.get("province_code", cfg.province_code))
    cfg.city_code = str(region.get("city_code", cfg.city_code))
    cfg.carrier_operator = str(region.get("carrier_operator", cfg.carrier_operator))
    cfg.app_version_code = str(region.get("app_version_code", cfg.app_version_code))
    activity = raw.get("activity") or {}
    cfg.activity_id = str(activity.get("id", cfg.activity_id))
    cfg.channel_id = str(activity.get("channel_id", cfg.channel_id))
    run_cfg = raw.get("run") or {}
    cfg.mode = str(run_cfg.get("mode", cfg.mode))
    cfg.claim = bool(run_cfg.get("claim", cfg.claim))
    cfg.delay = int(run_cfg.get("delay", cfg.delay) or 0)
    cfg.state_dir = str(run_cfg.get("state_dir", cfg.state_dir))
    notify_cfg = raw.get("notify") or {}
    cfg.bark_url = str(notify_cfg.get("bark_url", cfg.bark_url))
    cfg.pushplus_token = str(notify_cfg.get("pushplus_token", cfg.pushplus_token))
    return cfg


def resolve_config(config_path: Optional[str] = None) -> AppConfig:
    yaml_path = Path(config_path).expanduser() if config_path else SCRIPT_DIR / "config.yaml"
    cfg = load_config_yaml(yaml_path)
    if cfg is None:
        cfg = AppConfig()

    env_accounts = parse_accounts(_env("CMCC_ACCOUNTS"))
    if not env_accounts:
        phone, token = _env("CMCC_PHONE"), _env("CMCC_APP_TOKEN")
        if phone and token:
            env_accounts = parse_accounts(f"{phone}#{token}")
    if env_accounts:
        known = {a.phone for a in env_accounts}
        cfg.accounts = env_accounts + [a for a in cfg.accounts if a.phone not in known]

    cfg.province_code = _env("CMCC_PROVINCE_CODE", cfg.province_code)
    cfg.city_code = _env("CMCC_CITY_CODE", cfg.city_code)
    cfg.carrier_operator = _env("CMCC_CARRIER_OPERATOR", cfg.carrier_operator)
    cfg.app_version_code = _env("CMCC_APP_VERSION_CODE", cfg.app_version_code)
    cfg.activity_id = _env("CMCC_ACTIVITY_ID", cfg.activity_id)
    cfg.channel_id = _env("CMCC_CHANNEL_ID", cfg.channel_id)
    cfg.mode = _env("CMCC_MODE", cfg.mode).lower()
    if _env("CMCC_CLAIM"):
        cfg.claim = _env("CMCC_CLAIM").lower() not in {"0", "false", "no", "off"}
    if _env("CMCC_DELAY"):
        try:
            cfg.delay = max(0, int(_env("CMCC_DELAY")))
        except ValueError:
            log.warning("CMCC_DELAY 不是整数，已忽略：%s", _env("CMCC_DELAY"))
    cfg.state_dir = _env("CMCC_STATE_DIR", cfg.state_dir)
    cfg.bark_url = _env("BARK_URL", cfg.bark_url)
    cfg.pushplus_token = _env("PUSHPLUS_TOKEN", cfg.pushplus_token)
    return cfg


def validate(cfg: AppConfig) -> Optional[str]:
    if not cfg.accounts:
        return (
            "未找到账号配置。\n"
            "青龙：设置 CMCC_ACCOUNTS=手机号#app_token[#备注]（多账号用 & 或换行）\n"
            "      或 CMCC_PHONE + CMCC_APP_TOKEN\n"
            "本地：cp config.example.yaml config.yaml 并填写"
        )
    for acc in cfg.accounts:
        if "xxx" in acc.app_token.lower():
            return f"账号 {acc.label} 的 app_token 仍是示例值，请填抓包得到的真实 token"
    return None


# ============================================================
# 凭证缓存（jwt 明文落盘，等同账号凭证，勿提交）
# ============================================================

def jwt_cache_file(cfg: AppConfig, phone: str) -> Path:
    return cfg.resolved_state_dir / f"jwt_{phone[-4:]}.json"


def load_jwt_cache(cfg: AppConfig, phone: str) -> Optional[tuple[str, float]]:
    try:
        data = json.loads(jwt_cache_file(cfg, phone).read_text(encoding="utf-8"))
        if data.get("phone") != phone:
            return None
        if time.time() - float(data.get("saved_at", 0)) < JWT_CACHE_DAYS * 86400:
            if data.get("jwt"):
                return str(data["jwt"]), float(data.get("first_seen") or data.get("saved_at") or time.time())
    except Exception:
        pass
    return None


def save_jwt_cache(cfg: AppConfig, phone: str, jwt_token: str) -> None:
    if not jwt_token:
        return
    path = jwt_cache_file(cfg, phone)
    try:
        first_seen = time.time()
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if old.get("phone") == phone and old.get("first_seen"):
                first_seen = float(old["first_seen"])
        except Exception:
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"jwt": jwt_token, "phone": phone, "first_seen": first_seen, "saved_at": time.time()},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        try:
            path.chmod(0o600)
        except Exception:
            pass
    except Exception as exc:
        log.warning("写入凭证缓存失败（不影响本次运行）：%s", exc)


# ============================================================
# 会话与接口
# ============================================================

def api_headers(referer: str) -> dict[str, str]:
    return {
        "accept": "*/*",
        "content-type": "application/json;charset=UTF-8",
        "origin": BASE,
        "referer": referer,
        "login-check": "1",
        "x-requested-with": "XMLHttpRequest",
    }


def exchange_session(cfg: AppConfig, acc: Account) -> tuple[requests.Session, str]:
    """换取活动会话，返回 (session, referer)。优先缓存 jwt，失效回落 app_token。"""
    s = requests.Session()
    s.trust_env = False
    s.mount("https://", LegacyTLSAdapter())
    s.headers.update({"user-agent": USER_AGENT, "accept-language": "zh-CN,zh-Hans;q=0.9"})

    r = s.get(SSO_LOGIN, params={"dlwmh": "true", "actUrl": cfg.act_url}, timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    m = re.search(r"loginPath\s*=\s*'([^']+)'", r.text)
    if not m:
        raise RuntimeError("登录页未返回 sid，SSO 入口可能已变更")
    login_url = f"{BASE}/qwhdsso{m.group(1)}"

    base_body = {
        "provinceCode": cfg.province_code,
        "cityCode": cfg.city_code,
        "userCheckId": format(int(acc.phone), "x"),
        "carrierOperator": cfg.carrier_operator,
        "appVersionCode": cfg.app_version_code,
        "took": random.randint(120, 900),
    }

    resp: Optional[dict[str, Any]] = None
    cached = load_jwt_cache(cfg, acc.phone)
    if cached:
        jwt_str, first_seen = cached
        # 实测：jwt 续期必须同时带上 app_token，只传 jwt（token 留空）会被判
        # 「APP登录状态已过期」。token 有效时 jwt 能稳定续期并下发新值。
        r = s.post(
            login_url,
            json={**base_body, "jwtToken": jwt_str, "token": acc.app_token},
            timeout=REQUEST_TIMEOUT,
        )
        try:
            cand = r.json()
        except ValueError:
            cand = {}
        if cand.get("code") == "SUCCESS":
            resp = cand
            log.info("jwt 续期成功，凭证链已 %.1f 天", (time.time() - first_seen) / 86400)
        else:
            log.info("jwt 续期失败（%s），回落 app_token 引导", cand.get("msg"))

    if resp is None:
        r = s.post(
            login_url,
            json={**base_body, "jwtToken": None, "token": acc.app_token},
            timeout=REQUEST_TIMEOUT,
        )
        resp = r.json()
        if resp.get("code") != "SUCCESS":
            raise RuntimeError(
                f"appTokenLogin 失败：{resp.get('code')} {resp.get('msg')} —— "
                "通常是 app_token 过期或地区码不符，请重新抓包更新凭证"
            )

    data = resp.get("data") or {}
    save_jwt_cache(cfg, acc.phone, data.get("jwt"))

    url = data.get("url") or ""
    split = urlsplit(url)
    if split.scheme != "https" or split.hostname != "wx.10086.cn":
        raise ValueError(f"活动页 URL 不在白名单：{url!r}")
    r = s.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=False)
    r.raise_for_status()
    if not any(name.endswith("SESSION_TOKEN") for name in s.cookies.keys()):
        raise RuntimeError("未取得活动会话令牌，会话兑换失败")
    return s, url


def query_markstatus(s: requests.Session, referer: str) -> dict[str, Any]:
    r = s.post(f"{API_MARK}/mark31/markstatus", json={}, headers=api_headers(referer), timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    resp = r.json()
    if resp.get("code") != "SUCCESS":
        raise PermissionError(f"markstatus 失败：{resp.get('code')} {resp.get('msg')}")
    return resp.get("data") or {}


def do_mark(s: requests.Session, referer: str, date: str) -> dict[str, Any]:
    r = s.post(
        f"{API_MARK}/mark31/domark",
        json={"date": date},
        headers=api_headers(referer),
        timeout=REQUEST_TIMEOUT,
    )
    r.raise_for_status()
    return r.json()


def claim_awards(s: requests.Session, referer: str, status_data: dict[str, Any]) -> list[str]:
    results: list[str] = []
    for task in status_data.get("taskAwardChance") or []:
        tid = task.get("id")
        if not tid:
            continue
        r = s.post(
            f"{API_MARK}/mark31/taskAward/{tid}",
            json={},
            headers=api_headers(referer),
            timeout=REQUEST_TIMEOUT,
        )
        resp = r.json()
        data = resp.get("data") or {}
        if isinstance(data, dict) and data.get("prizeName"):
            results.append(f"任务{tid} 领到：{data['prizeName']}")
        else:
            results.append(f"任务{tid}：{resp.get('status') or resp.get('code')} {resp.get('msg')}")
        time.sleep(random.uniform(*CLAIM_DELAY))
    return results


# ============================================================
# 通知
# ============================================================

def notify(cfg: AppConfig, title: str, detail: str) -> None:
    if _ql_notify:
        try:
            _ql_notify(title, detail)
            return
        except Exception as exc:
            log.warning("青龙通知发送失败：%s", exc)
    s = requests.Session()
    s.trust_env = False
    try:
        if cfg.bark_url:
            s.post(cfg.bark_url, json={"title": title, "body": detail[:3800]}, timeout=15)
        if cfg.pushplus_token:
            s.post(
                "https://www.pushplus.plus/send",
                json={"token": cfg.pushplus_token, "title": title, "content": detail},
                timeout=15,
            )
    except Exception as exc:
        log.warning("通知发送失败：%s", exc)


# ============================================================
# 单账号流程
# ============================================================

def run_account(cfg: AppConfig, acc: Account) -> tuple[bool, list[str]]:
    today = datetime.now(CST).strftime("%Y%m%d")
    s, referer = exchange_session(cfg, acc)
    status_data = query_markstatus(s, referer)

    userinfo = status_data.get("userinfo") or {}
    acc_days = userinfo.get("accumulateTimes", "?")
    signed_today = any(
        d.get("date") == today and d.get("status") == "1"
        for d in status_data.get("markstatus") or []
    )
    log.info("当前累计签到 %s 天，今日%s", acc_days, "已签" if signed_today else "未签")

    lines: list[str] = []
    dry_run = cfg.mode == "dry-run"

    if signed_today:
        lines.append(f"今日已签到（累计 {acc_days} 天），无需操作")
    elif dry_run:
        lines.append(f"[dry-run] 今日未签，累计 {acc_days} 天")
    else:
        result = do_mark(s, referer, today)
        code = result.get("code")
        msg = result.get("msg", "")
        status = result.get("status", "")
        if code == "SUCCESS" or "已签" in msg or status == "HAVE_MARKED":
            prize = (result.get("data") or {}).get("markPrize") or {}
            try:
                acc_days = (query_markstatus(s, referer).get("userinfo") or {}).get(
                    "accumulateTimes", acc_days
                )
            except Exception:
                pass
            lines.append(
                f"今日已签到过，累计 {acc_days} 天"
                if status == "HAVE_MARKED"
                else f"签到成功！累计 {acc_days} 天"
            )
            if prize.get("name"):
                lines.append(f"获得奖品：{prize.get('name')} {prize.get('prizeValue') or ''}".rstrip())
        else:
            detail = f"签到失败：{code} / {status} / {msg}"
            log.error(detail)
            return False, [detail]

    if cfg.claim:
        try:
            latest = query_markstatus(s, referer)
            chances = latest.get("taskAwardChance") or []
            if dry_run:
                for task in chances:
                    lines.append(
                        f"[领奖] [dry-run] 可领未领：任务{task.get('id')}（累计{task.get('num')}签）"
                    )
                if not chances:
                    lines.append("[领奖] 当前无可领取的累计/连签奖励")
            elif chances:
                for line in claim_awards(s, referer, latest):
                    lines.append(f"[领奖] {line}")
            else:
                lines.append("[领奖] 当前无可领取的累计/连签奖励")
        except Exception as exc:
            lines.append(f"[领奖] 尝试失败：{exc}")

    return True, lines


def run(cfg: AppConfig) -> int:
    summary: list[str] = []
    failures = 0
    for index, acc in enumerate(cfg.accounts):
        if index:
            time.sleep(random.uniform(*INTER_ACCOUNT_DELAY))
        ui_print(f"\n========== {acc.label} ==========")
        try:
            ok, lines = run_account(cfg, acc)
        except Exception as exc:
            log.error("执行失败：%s", exc)
            summary.append(f"· {acc.label} 异常：{exc}")
            failures += 1
            continue
        for line in lines:
            ui_print(line)
        summary.append(f"· {acc.label} " + "；".join(lines))
        if not ok:
            failures += 1

    ui_print("\n════════════════════════════")
    for line in summary:
        ui_print(line)
    ui_print("════════════════════════════")

    if summary and (failures or cfg.mode != "dry-run"):
        notify(cfg, f"{APP_NAME} {'失败' + str(failures) if failures else '完成'}", "\n".join(summary))
    return 1 if failures else 0


# ============================================================
# 入口
# ============================================================

def main() -> int:
    parser = argparse.ArgumentParser(description="中国移动 App 每日签到")
    parser.add_argument("-c", "--config", help="本地 yaml 配置路径")
    parser.add_argument("--dry-run", action="store_true", help="只查状态，不签到不领奖")
    parser.add_argument("--no-claim", dest="claim", action="store_false", help="只签到，不领奖")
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
    except ImportError as exc:
        ui_print(f"❌ {exc}")
        return 1

    if args.dry_run:
        cfg.mode = "dry-run"
    if args.claim is False:
        cfg.claim = False
    if args.delay is not None:
        cfg.delay = max(0, args.delay)

    if args.check_config:
        err = validate(cfg)
        if err:
            ui_print(f"❌ {err}")
            return 1
        ui_print(f"✅ 配置有效：{len(cfg.accounts)} 个账号")
        for acc in cfg.accounts:
            ui_print(f"   {acc.label}  token={mask_token(acc.app_token)}")
        ui_print(f"   地区码：province={cfg.province_code} city={cfg.city_code}")
        ui_print(f"   模式：{cfg.mode}  领奖：{'开' if cfg.claim else '关'}")
        ui_print(f"   凭证缓存：{cfg.resolved_state_dir}")
        return 0

    err = validate(cfg)
    if err:
        ui_print(f"❌ {err}")
        return 1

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
    sys.exit(main())
