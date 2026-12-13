#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
即融 / 智选宝 小程序「福利中心」每日签到（YYB 版）

cron: 5 9 * * *
new Env('智选宝签到');

不抓包、不存 token：每次运行通过 YYB Go 代取 wx.login code + 手机号授权码，
现场登录拿 token，签完即弃，不存在 2 小时过期问题。

流程：yyb getCode → yyb getPhoneNumber → /auth/wxmini/login
      → /welfare/home（查签到状态/余额）→ 未签则 /welfare/check-in

青龙环境变量（账号）：
  YYB_GO  必填。多账号换行，一个微信号 = 一个智选宝账号
            http://192.168.3.177:8100@你的OpenID#备注
          也兼容不带协议的旧写法：104.223.57.15:18000@openid（自动补 http://）

可选：
  ZXB_APPID        小程序 appid，默认 wx06e7f75695cf12b1（即融AI）
  ZXB_BASE         接口域名，默认 https://jirong.zhixuanbao.cn
  ZXB_DEVICE_ID    请求头 X-Device-Id，默认内置抓包值
  ZXB_APP_VERSION  请求头 X-App-Version，默认 1.3.1
  ZXB_TIMEOUT      单请求超时秒，默认 20
  ZXB_INTERVAL     账号间隔秒，默认 5
  ZXB_QUIET        1=日志只显示备注，不打印昵称/手机号
  ZXB_PRINT_TASKS  1=签到前额外打印福利任务列表（只读，不领取）

通知（与仓库其它脚本共用）：
  BARK_URL / BARK_KEY / BARK_SERVER / BARK_GROUP / BARK_SOUND / BARK_ICON / BARK_LEVEL
  SERVERCHAN_KEY / WEBHOOK_URL

依赖：requests（本地用 config.yaml 时再加 PyYAML）

说明：
  - 签到每天 +1500 融豆，10000 融豆 = 1 元；兑好礼换余额后在钱包提现微信。
  - 首次提现需在 App 内实名认证（姓名 + 身份证），提现会要求下载「即融AI」App。
  - 任务列表（/welfare/tasks）多为「首次体验 XX 功能」，需真实使用产品，本脚本只签到。
  - YYB Go 部署见仓库外 `yyb-go/fnOS部署与拓扑.md`。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import requests

SCRIPT_DIR = Path(__file__).resolve().parent

# ============================================================
# 常量定义
# ============================================================

DEFAULT_BASE = "https://jirong.zhixuanbao.cn"
DEFAULT_APPID = "wx06e7f75695cf12b1"          # 即融AI 小程序（取自 Referer）
DEFAULT_DEVICE = "66b22125614b4abc90513357651fd35fa"
DEFAULT_VERSION = "1.3.1"
DEFAULT_BARK_SERVER = "https://api.day.app"
DEFAULT_BARK_GROUP = "智选宝签到"

DEFAULT_UA = (
    "Mozilla/5.0 (Linux; Android 10; M2007J17C Build/QKQ1.200628.002; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/126.0 Mobile Safari/537.36 "
    "MicroMessenger/8.0.50"
)

PAGE_PATH = "package-user/pages/welfare-center/welfare-center"

_log = logging.getLogger("zxb")


# ============================================================
# 配置
# ============================================================


@dataclass
class Account:
    """一个 YYB 账号 = 一个微信号 = 一个智选宝账号"""

    name: str
    yyb_base: str
    ref: str

    def tag(self) -> str:
        return self.name or self.ref[:12]

    def normalize(self) -> None:
        self.yyb_base = self.yyb_base.strip().rstrip("/")
        if self.yyb_base and not self.yyb_base.startswith("http"):
            self.yyb_base = "http://" + self.yyb_base
        self.ref = self.ref.strip()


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


@dataclass
class AppConfig:
    accounts: List[Account]
    appid: str = DEFAULT_APPID
    base: str = DEFAULT_BASE
    device_id: str = DEFAULT_DEVICE
    app_version: str = DEFAULT_VERSION
    timeout: int = 20
    inter_account_delay: float = 5.0
    quiet: bool = False
    print_tasks: bool = False
    notify: NotifyConfig = None  # type: ignore[assignment]


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def parse_yyb_line(line: str) -> Optional[Account]:
    """`http://host:port@openid[#备注]` → Account；不合规则返回 None"""
    left, _, remark = line.partition("#")
    left, remark = left.strip(), remark.strip()
    if "@" not in left:
        return None
    base, _, ref = left.partition("@")
    base, ref = base.strip(), ref.strip()
    if not base or not ref:
        return None
    return Account(name=remark, yyb_base=base, ref=ref)


def load_accounts_from_env() -> List[Account]:
    raw = os.getenv("YYB_GO") or ""
    accounts: List[Account] = []
    for line in raw.replace("\r", "").split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        acc = parse_yyb_line(line)
        if acc is None:
            _log.warning("⚠️ 跳过格式错误的账号行（缺少 @OpenID）：%s", line[:40])
            continue
        acc.normalize()
        accounts.append(acc)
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
        serverchan_key=_env("SERVERCHAN_KEY") or _env("PUSH_KEY"),
        webhook_url=_env("WEBHOOK_URL"),
    )


def load_config_from_env() -> Optional[AppConfig]:
    accounts = load_accounts_from_env()
    if not accounts:
        return None
    try:
        timeout = int(_env("ZXB_TIMEOUT", "20"))
    except ValueError:
        timeout = 20
    try:
        interval = float(_env("ZXB_INTERVAL", "5"))
    except ValueError:
        interval = 5.0
    return AppConfig(
        accounts=accounts,
        appid=_env("ZXB_APPID", DEFAULT_APPID),
        base=_env("ZXB_BASE", DEFAULT_BASE).rstrip("/"),
        device_id=_env("ZXB_DEVICE_ID", DEFAULT_DEVICE),
        app_version=_env("ZXB_APP_VERSION", DEFAULT_VERSION),
        timeout=max(5, timeout),
        inter_account_delay=max(0.0, interval),
        quiet=_env_bool("ZXB_QUIET"),
        print_tasks=_env_bool("ZXB_PRINT_TASKS"),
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
            yyb_base=str(item.get("yyb") or item.get("yyb_base") or ""),
            ref=str(item.get("ref") or ""),
        )
        acc.normalize()
        if not acc.yyb_base:
            raise ValueError(f"账号 [{acc.name}] 未配置 yyb 地址")
        if not acc.ref:
            raise ValueError(f"账号 [{acc.name}] 未配置 ref（OpenID）")
        accounts.append(acc)
    if not accounts:
        raise ValueError("配置中 accounts 为空")

    n = raw.get("notify") or {}
    env_notify = load_notify_from_env()
    notify = NotifyConfig(
        bark_url=env_notify.bark_url or str(n.get("bark_url") or ""),
        bark_key=env_notify.bark_key or str(n.get("bark_key") or ""),
        bark_server=str(n.get("bark_server") or env_notify.bark_server or DEFAULT_BARK_SERVER).rstrip("/"),
        bark_group=env_notify.bark_group if _env("BARK_GROUP") else str(n.get("bark_group") or DEFAULT_BARK_GROUP),
        bark_sound=env_notify.bark_sound or str(n.get("bark_sound") or ""),
        bark_icon=env_notify.bark_icon or str(n.get("bark_icon") or ""),
        bark_level=env_notify.bark_level or str(n.get("bark_level") or ""),
        serverchan_key=env_notify.serverchan_key or str(n.get("serverchan_key") or ""),
        webhook_url=env_notify.webhook_url or str(n.get("webhook_url") or ""),
    )

    return AppConfig(
        accounts=accounts,
        appid=str(raw.get("appid") or "") or _env("ZXB_APPID", DEFAULT_APPID),
        base=(str(raw.get("base") or "") or _env("ZXB_BASE", DEFAULT_BASE)).rstrip("/"),
        device_id=str(raw.get("device_id") or "") or _env("ZXB_DEVICE_ID", DEFAULT_DEVICE),
        app_version=str(raw.get("app_version") or "") or _env("ZXB_APP_VERSION", DEFAULT_VERSION),
        timeout=int(_env("ZXB_TIMEOUT") or raw.get("timeout") or 20),
        inter_account_delay=float(_env("ZXB_INTERVAL") or raw.get("inter_account_delay") or 5),
        quiet=_env_bool("ZXB_QUIET") or bool(raw.get("quiet", False)),
        print_tasks=_env_bool("ZXB_PRINT_TASKS") or bool(raw.get("print_tasks", False)),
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
        "  青龙：环境变量 YYB_GO=http://yyb地址@OpenID[#备注]（多账号换行）\n"
        "  本地：cp config.example.yaml config.yaml 并填写"
    )


# ============================================================
# YYB Go 客户端
# ============================================================


class YybError(RuntimeError):
    pass


class YybClient:
    """YYB Go：代取小程序一次性凭据（wx.login code / 手机号授权码）"""

    def __init__(self, base: str, ref: str, timeout: int = 20):
        self.base = base.rstrip("/")
        self.ref = ref
        self.timeout = timeout
        self.session = requests.Session()

    def _call(self, path: str, appid: str) -> Dict[str, Any]:
        url = f"{self.base}{path}"
        try:
            resp = self.session.post(url, json={"ref": self.ref, "app_id": appid}, timeout=self.timeout)
        except requests.RequestException as e:
            raise YybError(f"请求 {url} 失败：{e}") from e
        try:
            body = resp.json()
        except ValueError:
            raise YybError(f"YYB 返回非 JSON（HTTP {resp.status_code}）：{resp.text[:120]}") from None
        if body.get("code") != 0:
            raise YybError(f"YYB 业务错误：{body.get('msg')}")
        return ((body.get("data") or {}).get("result")) or {}

    def get_code(self, appid: str) -> str:
        code = self._call("/wxapp/getCode", appid).get("code")
        if not code:
            raise YybError("getCode 未返回 code（账号可能已掉线）")
        return str(code)

    def get_phone(self, appid: str) -> Tuple[str, str]:
        result = self._call("/wxapp/getPhoneNumber", appid)
        phone_code = result.get("code")
        if not phone_code:
            raise YybError("getPhoneNumber 未返回 code（该微信号可能未绑定手机号）")
        mobile = ""
        payload = result.get("data")
        if isinstance(payload, str):
            try:
                mobile = str(json.loads(payload).get("mobile") or "")
            except ValueError:
                mobile = ""
        elif isinstance(payload, dict):
            mobile = str(payload.get("mobile") or "")
        return str(phone_code), mobile


# ============================================================
# 智选宝客户端
# ============================================================


class ZxbError(RuntimeError):
    pass


class ZxbClient:
    def __init__(self, cfg: AppConfig):
        self.base = cfg.base.rstrip("/")
        self.appid = cfg.appid
        self.device_id = cfg.device_id
        self.app_version = cfg.app_version
        self.timeout = cfg.timeout
        self.session = requests.Session()

    def _headers(self, token: str = "", page: bool = False) -> Dict[str, str]:
        # 注意：/token/ 前缀有 nginx WAF，UA/Referer/设备头缺一不可，否则 403 HTML
        headers = {
            "Accept": "application/json",
            "User-Agent": DEFAULT_UA,
            "Referer": f"https://servicewechat.com/{self.appid}/23/page-frame.html",
            "X-App-Version": self.app_version,
            "X-Client-Type": "WECHAT_MP",
            "X-Device-Id": self.device_id,
            "env": "prod",
            "content-type": "application/json",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if page:
            headers["X-Page-Path"] = PAGE_PATH
        return headers

    def _request(self, method: str, path: str, token: str = "",
                 body: Optional[Dict[str, Any]] = None, page: bool = False) -> Dict[str, Any]:
        url = f"{self.base}{path}"
        try:
            resp = self.session.request(
                method, url,
                headers=self._headers(token, page),
                data=json.dumps(body) if body is not None else None,
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise ZxbError(f"请求 {path} 失败：{e}") from e
        try:
            payload = resp.json()
        except ValueError:
            raise ZxbError(f"{path} 返回非 JSON（HTTP {resp.status_code}）：{resp.text[:120]}") from None
        if payload.get("code") != 200:
            raise ZxbError(f"{path} 失败（HTTP {resp.status_code}）：{payload.get('message')}")
        return payload

    def login(self, code: str, phone_code: str) -> Dict[str, Any]:
        """免鉴权登录。token / refreshToken 在响应顶层，不在 data 里"""
        query = urlencode({"code": code, "phoneCode": phone_code})
        payload = self._request("POST", f"/auth/wxmini/login?{query}", body={})
        token = payload.get("token") or (payload.get("data") or {}).get("token")
        if not token:
            raise ZxbError(f"登录未返回 token：{str(payload)[:160]}")
        payload["token"] = token
        return payload

    def home(self, token: str) -> Dict[str, Any]:
        return self._request("GET", "/welfare/home", token=token, page=True).get("data") or {}

    def check_in(self, token: str) -> Dict[str, Any]:
        return self._request("POST", "/welfare/check-in", token=token, body={}, page=True).get("data") or {}

    def tasks(self, token: str) -> List[Dict[str, Any]]:
        data = self._request("GET", "/welfare/tasks", token=token, page=True).get("data")
        return data if isinstance(data, list) else []

    def refresh(self, refresh_token: str) -> Dict[str, Any]:
        """可选：用 refreshToken 续期（本脚本每次现场登录，用不到）"""
        headers = self._headers()
        headers["X-Refresh-Token"] = refresh_token
        resp = self.session.post(f"{self.base}/token/refresh", headers=headers, data="{}", timeout=self.timeout)
        payload = resp.json()
        if payload.get("code") != 200:
            raise ZxbError(f"/token/refresh 失败：{payload.get('message')}")
        return payload.get("data") or {}


# ============================================================
# 业务
# ============================================================


def mask_mobile(mobile: str) -> str:
    if len(mobile) == 11:
        return mobile[:3] + "****" + mobile[7:]
    return mobile


def print_tasks(zxb: ZxbClient, token: str, tag: str) -> None:
    try:
        tasks = zxb.tasks(token)
    except ZxbError as e:
        _log.warning("[%s] 任务列表获取失败：%s", tag, e)
        return
    if not tasks:
        _log.info("[%s] 暂无任务", tag)
        return
    _log.info("[%s] 任务列表（只读，不领取）：", tag)
    for t in tasks:
        _log.info("   %-3s %-20s %-9s %6s  %s",
                  t.get("taskId"), t.get("taskCode"), t.get("status"),
                  t.get("rewardPoints"), t.get("taskName"))


def run_account(acc: Account, cfg: AppConfig, zxb: ZxbClient) -> Dict[str, Any]:
    tag = acc.tag()
    yyb = YybClient(acc.yyb_base, acc.ref, timeout=cfg.timeout)

    _log.info("[%s] 取 wx.login code…", tag)
    code = yyb.get_code(cfg.appid)
    _log.info("[%s] 取手机号授权码…", tag)
    phone_code, mobile = yyb.get_phone(cfg.appid)

    _log.info("[%s] 登录…", tag)
    login = zxb.login(code, phone_code)
    token = login["token"]
    user = login.get("user") or {}
    nickname = user.get("nickName") or ""

    if cfg.quiet:
        who = tag
    elif nickname or mobile:
        who = f"{nickname or user.get('id')}（{mask_mobile(mobile)}）"
    else:
        who = tag
    _log.info("[%s] 登录成功：%s", tag, who)

    if cfg.print_tasks:
        print_tasks(zxb, token, tag)

    home = zxb.home(token)
    balance = home.get("balance")
    value = home.get("approxValue")
    check_in = home.get("checkIn") or {}

    if check_in.get("checkedToday"):
        _log.info("[%s] 今日已签到，跳过。融豆 %s（≈%s 元）", tag, balance, value)
        return {"ok": True, "skipped": True, "tag": tag, "who": who,
                "balance": balance, "value": value}

    data = zxb.check_in(token)
    if data.get("duplicated"):
        _log.info("[%s] 服务端判定今日已签到（duplicated）。融豆 %s", tag, data.get("points") or balance)
        return {"ok": True, "skipped": True, "tag": tag, "who": who,
                "balance": data.get("points") or balance, "value": value}

    points = data.get("points")
    after = data.get("balanceAfter")
    approx = round(after / 10000, 4) if isinstance(after, (int, float)) else None
    _log.info("[%s] 签到成功 +%s 融豆，余额 %s，流水号 %s",
              tag, points, after, data.get("recordNo") or "-")
    return {"ok": True, "points": points, "balance": after, "approx": approx,
            "recordNo": data.get("recordNo"), "tag": tag, "who": who}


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
    from urllib.parse import quote

    endpoint = _bark_endpoint(cfg)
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
        if resp.status_code >= 400:
            resp = requests.get(
                f"{endpoint}/{quote(title[:100], safe='')}/{quote(body[:500], safe='')}",
                timeout=15,
            )
        _log.info("📣 Bark %s（HTTP %s）", "已推送" if resp.status_code < 400 else "失败", resp.status_code)
    except Exception as e:  # noqa: BLE001 - 通知失败不影响签到结果
        _log.warning("📣 Bark 推送失败: %s", e)


def send_serverchan(key: str, title: str, content: str) -> None:
    try:
        resp = requests.post(
            f"https://sctapi.ftqq.com/{key}.send",
            data={"title": title, "desp": content}, timeout=15,
        )
        _log.info("📣 Server酱 %s（HTTP %s）", "已推送" if resp.status_code < 400 else "失败", resp.status_code)
    except Exception as e:  # noqa: BLE001
        _log.warning("📣 Server酱 推送失败: %s", e)


def send_notify(cfg: NotifyConfig, title: str, content: str) -> None:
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
            _log.info("📣 Webhook 已推送（HTTP %s）", resp.status_code)
            sent = True
        except Exception as e:  # noqa: BLE001
            _log.warning("📣 Webhook 推送失败: %s", e)
    if not sent:
        _log.info("📣 未配置 Bark/Server酱/Webhook，跳过推送")


# ============================================================
# 入口
# ============================================================


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="智选宝（即融AI）福利中心签到（YYB 版）")
    parser.add_argument("-c", "--config", help="本地 yaml 配置路径")
    parser.add_argument("--print-tasks", action="store_true", help="同时打印福利任务列表（只读）")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    cfg = resolve_config(args)
    if args.print_tasks:
        cfg.print_tasks = True

    _log.info("共 %d 个账号，app_id=%s，yyb=%s",
              len(cfg.accounts), cfg.appid,
              cfg.accounts[0].yyb_base if cfg.accounts else "-")

    zxb = ZxbClient(cfg)
    results: List[Dict[str, Any]] = []
    for i, acc in enumerate(cfg.accounts):
        try:
            results.append(run_account(acc, cfg, zxb))
        except Exception as e:  # noqa: BLE001 - 单账号失败不影响其它账号
            _log.error("[%s] 失败：%s", acc.tag(), e)
            results.append({"ok": False, "error": str(e), "tag": acc.tag()})
        if i + 1 < len(cfg.accounts) and cfg.inter_account_delay > 0:
            time.sleep(cfg.inter_account_delay)

    ok = [r for r in results if r.get("ok")]
    fail = [r for r in results if not r.get("ok")]
    signed = [r for r in ok if not r.get("skipped")]
    skipped = [r for r in ok if r.get("skipped")]
    _log.info("执行完成：成功 %d（新签到 %d / 已签 %d），失败 %d",
              len(ok), len(signed), len(skipped), len(fail))

    lines: List[str] = []
    for r in results:
        if not r.get("ok"):
            lines.append(f"- {r['tag']} 失败：{r.get('error')}")
        elif r.get("skipped"):
            lines.append(f"- {r['tag']} 已签 | 融豆 {r.get('balance')}（≈{r.get('value')} 元）")
        else:
            val = r.get("approx")
            lines.append(f"- {r['tag']} 签到 +{r.get('points')} | 融豆 {r.get('balance')}"
                         + (f"（≈{val} 元）" if val is not None else ""))

    title = "智选宝签到" if not fail else f"智选宝签到（{len(fail)} 个失败）"
    send_notify(cfg.notify, title, "\n".join(lines) if lines else "无账号")
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(main())
