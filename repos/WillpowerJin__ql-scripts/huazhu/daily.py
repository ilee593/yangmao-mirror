#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
华住会 App / 小程序每日签到 (风控适配版)

cron: 15 8 * * *
new Env('华住会签到');

2026-12 华住给签到接口加了风控，签到链路变成四步（均来自官方 H5 `hzapp-signinfe` 的实现）：

  1) GET  /game/sign_in?date=<epoch>&deviceToken=<同盾 TDID>      (Cookie: userToken)
     → businessCode 1000 成功 / 5004 今日已签 / 9002 设备指纹被拦 / 9000 需要极验
       (9000 时 content.riskResult.requestId 是后续风控会话号)
  2) POST /risk/verify/api/riskAuth/init
     body {supplierType:"geetest", scene:"risk_member_clock_in", requestId, appId:"common-risk"}
     → content.geetestInitDto.{gt, challenge}
  3) 极验 v3 (product=bind) —— 人工完成：脚本起一个本地辅助页，你在浏览器里点一下
  4) GET  /game/sign_in 再带 challengeType=GEETEST&supplierType=geetest3&requestId&deviceToken
     &geetestResult.geetestChallenge / geetestValidate / geetestSeccode

脚本不破解验证码、不伪造设备指纹：
  - deviceToken 由华住官方 TDID SDK (`res-pub.huazhu.com/jssdk/TDID-2.1.4-private.js`)
    在你自己的浏览器里生成（和官方 H5 页面完全一样的调用）；
  - 极验由你本人完成，脚本只负责取参数、拼请求、提交结果。
能否做到完全无人值守，取决于华住风控在一次成功验证后是否信任该 deviceToken。

青龙面板使用说明：
  无需附加任何命令行参数，直接运行：
    task huazhu/daily.py
  环境变量配置：
    HZ_TOKEN = 你的 userToken（多账号用 & 或换行分隔）
    HZ_DEVICE_TOKEN = 可选，同盾 deviceToken（不填则首次运行时用辅助页获取并持久化）
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import re
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, quote, urlparse

import requests

SCRIPT_DIR = Path(__file__).resolve().parent

# ============================================================
# 常量定义
# ============================================================

DEFAULT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Huazhu/iOS"
)
DEFAULT_REFERER = "https://cdn.huazhu.com/hzapp-signinfe/"
DEFAULT_ORIGIN = "https://cdn.huazhu.com"

APPGW_BASE = "https://appgw.huazhu.com"
RISK_INIT_PATH = "/risk/verify/api/riskAuth/init"
RISK_APP_ID = "common-risk"
RISK_SCENE = "risk_member_clock_in"
GEETEST_SUPPLIER = "geetest3"
GEETEST_CHALLENGE_TYPE = "GEETEST"

# 官方 H5 页面加载同盾 TDID SDK 的方式（与 hzapp-signinfe 一致）
TDID_SDK_JS = "https://res-pub.huazhu.com/jssdk/TDID-2.1.4-private.js"
TDID_INIT = {
    "channel": "105962",
    "apiUrl": "https://turing.huazhu.com",
    "clientInfo": {"appid": "bdfdcb60806149a547"},
}
GEETEST_SDK_JS = "https://static.geetest.com/static/tools/gt.js"

# 华住业务码（2026-12 实测，响应里同时有 code 与 businessCode，以后者为准）
BIZ_OK = "1000"          # 成功
BIZ_ALREADY = "5004"     # 今日已签到
BIZ_UNAUTHORIZED = ("401", "1003", "1018", "1019")
BIZ_CAPTCHA = "9000"     # 需要极验 (Geetest v3) 图形验证码
BIZ_DEVICE_RISK = "9002"  # 设备指纹 (TDID) 校验不通过，直接拦截

DEFAULT_BARK_SERVER = "https://api.day.app"
DEFAULT_BARK_GROUP = "华住会签到"
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)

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


# ============================================================
# UI 打印辅助
# ============================================================

def ui_print(msg: str = "") -> None:
    print(msg, flush=True)


def ui_debug(msg: str) -> None:
    if IS_DEBUG:
        print(f"  🔍 [DEBUG] {msg}", flush=True)


def ui_banner(title: str = "每日自动签到") -> None:
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ui_print("=" * 60)
    ui_print(f"🏨 华住会 (Huazhu Club) {title}")
    ui_print(f"⏰ 执行时间: {now_str}")
    ui_print("=" * 60)
    ui_print()


# ============================================================
# 工具函数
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


def state_dir() -> Path:
    """凭证缓存目录：青龙 /ql/data/huazhu，本地 huazhu/state"""
    ql = os.getenv("QL_DIR")
    return Path(ql) / "data" / "huazhu" if ql else SCRIPT_DIR / "state"


def _write_secret(path: Path, value: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        return True
    except Exception as e:
        ui_debug(f"写入 {path} 失败: {e}")
        return False


def _lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def build_query(params: dict[str, Any]) -> str:
    """与官方 H5 的 `toSearch` 保持一致：key 原样，value 走 encodeURIComponent。"""
    parts = []
    for k, v in params.items():
        if not isinstance(v, str):
            try:
                v = json.dumps(v, ensure_ascii=False)
            except Exception:
                v = str(v)
        enc = quote(v, safe="!'()*-._~")
        parts.append(f"{k}={enc}")
    return "?" + "&".join(parts) if parts else ""


def extract_user_token(raw: str) -> str:
    """智能提取华住会 userToken"""
    if not raw:
        return ""
    text = raw.strip()
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        text = text[1:-1].strip()

    # 正则匹配 userToken=xxx 或 user-token=xxx
    m = re.search(r"(?:userToken|user-token)\s*[:=]\s*([A-Za-z0-9_\-\.]+)", text, re.IGNORECASE)
    if m:
        return m.group(1).strip()

    # URL 参数匹配
    if "://" in text or "?" in text:
        try:
            qs = parse_qs(urlparse(text).query)
            for k in ("userToken", "user-token", "token", "auth_token"):
                if k in qs and qs[k]:
                    return qs[k][0].strip()
        except Exception:
            pass

    # Bearer 前缀
    if text.lower().startswith("bearer "):
        text = text[7:].strip()

    # Cookie 分号分隔
    if ";" in text:
        for part in text.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                if "token" in k.lower():
                    return v.strip()

    return text


def format_point(val: Any) -> str:
    """格式化积分，带千分位逗号"""
    try:
        return f"{int(val):,}"
    except (ValueError, TypeError):
        return str(val or "0")


# ============================================================
# 配置读取
# ============================================================

def load_config(config_path: Optional[str] = None) -> dict[str, Any]:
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

    # 解析账号（优先环境变量，其次 YAML）
    accounts: list[dict[str, str]] = []
    env_json = _env("HUAZHU_ACCOUNTS")
    if env_json:
        try:
            arr = json.loads(env_json)
            if isinstance(arr, list):
                for i, it in enumerate(arr):
                    tk = str(it.get("token") or it.get("userToken") or "")
                    nm = str(it.get("name") or f"账号_{i + 1}")
                    if tk:
                        accounts.append({"name": nm, "token": tk})
        except Exception:
            pass

    if not accounts:
        env_tokens = ""
        for k in ("HZ_TOKEN", "HUAZHU_TOKEN", "HZH_TOKEN", "huazhu_cookies", "HZH_URL"):
            val = _env(k)
            if val:
                env_tokens = val
                break
        if env_tokens:
            for i, part in enumerate(re.split(r"[&\n\r]+", env_tokens)):
                part = part.strip()
                if not part:
                    continue
                name, token = f"账号_{i + 1}", part
                if "#" in part:
                    p1, p2 = part.split("#", 1)
                    name = p1.strip() or name
                    token = p2.strip()
                accounts.append({"name": name, "token": token})

    if not accounts and yaml_data.get("accounts"):
        for i, it in enumerate(yaml_data["accounts"]):
            if isinstance(it, dict):
                tk = str(it.get("token") or it.get("userToken") or "")
                nm = str(it.get("name") or f"账号_{i + 1}")
                if tk:
                    accounts.append({"name": nm, "token": tk})

    # 同盾 deviceToken：环境变量 > config.yaml > 持久化文件
    device_token = _env("HZ_DEVICE_TOKEN") or str(yaml_data.get("device_token") or "")
    device_token_file = (
        _env("HZ_DEVICE_TOKEN_FILE")
        or str(yaml_data.get("device_token_file") or "")
        or str(state_dir() / "device_token.txt")
    )
    if not device_token:
        try:
            p = Path(device_token_file).expanduser()
            if p.is_file():
                device_token = p.read_text(encoding="utf-8").strip()
        except Exception as e:
            ui_debug(f"读取 deviceToken 文件失败: {e}")

    # 本地辅助页（取 deviceToken / 人工过极验）
    raw_helper = yaml_data.get("helper") or {}
    helper = {
        "host": _env("HZ_SERVE_HOST") or str(raw_helper.get("host") or "0.0.0.0"),
        "port": _env_int("HZ_SERVE_PORT", int(raw_helper.get("port", 8765))),
        "wait_seconds": _env_int("HZ_GEETEST_WAIT", int(raw_helper.get("wait_seconds", 300))),
    }

    # 读取 Bark
    raw_bark = yaml_data.get("bark") or {}
    bark_url = _env("BARK_URL") or _env("BARK_PUSH") or str(raw_bark.get("url") or "")
    bark_key = _env("BARK_KEY") or _env("BARK_DEVICE_KEY") or str(raw_bark.get("key") or "")
    if bark_url and not bark_url.startswith("http"):
        bark_key = bark_key or bark_url
        bark_url = ""

    # 读取 PushPlus
    raw_pp = yaml_data.get("pushplus") or {}
    pp_token = _env("PUSHPLUS_TOKEN") or str(raw_pp.get("token") or "")
    pp_topic = _env("PUSHPLUS_TOPIC") or str(raw_pp.get("topic") or "")

    return {
        "accounts": accounts,
        "run_at": _env("RUN_AT") or str(yaml_data.get("run_at") or "08:30"),
        "random_delay": _env_int("RANDOM_DELAY", int(yaml_data.get("random_delay", 0))),
        "retry_times": _env_int("RETRY_TIMES", int(yaml_data.get("retry_times", 3))),
        "retry_delay": _env_int("RETRY_DELAY", int(yaml_data.get("retry_delay", 30))),
        "timeout": _env_int("TIMEOUT", int(yaml_data.get("timeout", 20))),
        "inter_account_delay": _env_int("INTER_ACCOUNT_DELAY", int(yaml_data.get("inter_account_delay", 3))),
        "token_file": _env("HZ_TOKEN_FILE") or _env("HUAZHU_TOKEN_FILE") or str(yaml_data.get("token_file") or ""),
        "device_token": device_token,
        "device_token_file": device_token_file,
        "helper": helper,
        "bark": {
            "url": bark_url.strip(),
            "key": bark_key.strip(),
            "server": (_env("BARK_SERVER") or str(raw_bark.get("server") or "") or DEFAULT_BARK_SERVER).rstrip("/"),
            "group": _env("BARK_GROUP") or str(raw_bark.get("group") or "") or DEFAULT_BARK_GROUP,
            "sound": _env("BARK_SOUND") or str(raw_bark.get("sound") or ""),
            "icon": _env("BARK_ICON") or str(raw_bark.get("icon") or ""),
            "level": _env("BARK_LEVEL") or str(raw_bark.get("level") or ""),
        },
        "pushplus": {
            "token": pp_token.strip(),
            "topic": pp_topic.strip(),
        },
    }


# ============================================================
# 本地辅助页：取 deviceToken / 人工过极验
# ============================================================

TDID_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>华住会 · 获取 deviceToken</title>
<style>body{font-family:-apple-system,Helvetica,Arial,sans-serif;padding:24px;line-height:1.7}
code{word-break:break-all;background:#f4f4f4;padding:2px 4px;border-radius:4px}</style></head>
<body><h3>华住会签到 · 获取 deviceToken（同盾 TDID）</h3>
<p id="msg">正在加载华住官方 TDID SDK…</p>
<p><code id="token"></code></p>
<script src="__TDID_SDK__"></script>
<script>
var KEY = __KEY_JSON__;
function show(t){ document.getElementById('msg').textContent = t; }
function post(path, data){
  return fetch(path + '?k=' + encodeURIComponent(KEY), {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)
  });
}
if (!window._TDID) {
  show('❌ TDID SDK 加载失败，请检查网络后刷新本页');
} else {
  window._TDID.init(__TDID_INIT_JSON__, function (r) {
    if (r.ret !== 0) { show('❌ TDID init 失败：' + JSON.stringify(r)); return; }
    window._TDID.getDeviceTokenV2(function (t) {
      if (t.ret !== 0) { show('❌ getDeviceTokenV2 失败：' + JSON.stringify(t)); return; }
      window.deviceToken = t.deviceToken;
      document.getElementById('token').textContent = t.deviceToken;
      post('/api/tdid', {deviceToken: t.deviceToken})
        .then(function () { show('✅ 已回传给脚本，可以关闭本页'); })
        .catch(function (e) { show('⚠️ 回传失败：' + e + '（请手动复制上面的 token）'); });
    });
  });
}
</script></body></html>
"""

SOLVE_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>华住会 · 极验验证</title>
<style>body{font-family:-apple-system,Helvetica,Arial,sans-serif;padding:24px;line-height:1.7}</style></head>
<body><h3>华住会签到 · 极验验证</h3>
<p id="msg">请完成下方验证，完成后会自动回传给脚本。</p>
<div id="captcha"></div>
<script src="__GEETEST_SDK__"></script>
<script>
var KEY = __KEY_JSON__;
var GT = __GT_JSON__;
var CHALLENGE = __CHALLENGE_JSON__;
var NEW_CAPTCHA = __NEW_CAPTCHA_JSON__;
function show(t){ document.getElementById('msg').textContent = t; }
function post(path, data){
  return fetch(path + '?k=' + encodeURIComponent(KEY), {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)
  });
}
if (!window.initGeetest) {
  show('❌ 极验 SDK 加载失败，请检查网络后刷新本页');
} else {
  initGeetest({
    gt: GT, challenge: CHALLENGE, offline: false, new_captcha: NEW_CAPTCHA,
    product: 'bind', width: '300px', https: true
  }, function (o) {
    o.onReady(function () { o.verify(); })
     .onSuccess(function () {
        var v = o.getValidate();
        show('验证通过，正在回传…');
        post('/api/geetest', v)
          .then(function () { show('✅ 已回传给脚本，可以关闭本页'); })
          .catch(function (e) { show('⚠️ 回传失败：' + e); });
     })
     .onError(function (e) { show('❌ 极验出错：' + JSON.stringify(e)); })
     .onClose(function () { show('⚠️ 验证已关闭，请刷新本页重试'); });
  });
}
</script></body></html>
"""


class HelperServer:
    """本地辅助页服务：`/tdid` 取同盾 deviceToken，`/solve` 人工过极验。"""

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.key = secrets.token_hex(8)
        self._lock = threading.Lock()
        self._tdid: Optional[str] = None
        self._geetest: Optional[dict[str, str]] = None
        self._tdid_evt = threading.Event()
        self._geetest_evt = threading.Event()
        self._httpd: Optional[ThreadingHTTPServer] = None

    # ---------- 生命周期 ----------

    def start(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # 静音访问日志
                pass

            def _send(self, code: int, body: str, ctype: str = "text/html; charset=utf-8") -> None:
                data = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _auth_ok(self, qs: dict[str, list[str]]) -> bool:
                return qs.get("k", [""])[0] == outer.key

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if not self._auth_ok(qs):
                    self._send(403, "forbidden", "text/plain; charset=utf-8")
                    return
                if parsed.path == "/tdid":
                    html = (TDID_PAGE
                            .replace("__TDID_SDK__", TDID_SDK_JS)
                            .replace("__TDID_INIT_JSON__", json.dumps(TDID_INIT))
                            .replace("__KEY_JSON__", json.dumps(outer.key)))
                    self._send(200, html)
                elif parsed.path == "/solve":
                    html = (SOLVE_PAGE
                            .replace("__GEETEST_SDK__", GEETEST_SDK_JS)
                            .replace("__KEY_JSON__", json.dumps(outer.key))
                            .replace("__GT_JSON__", json.dumps(qs.get("gt", [""])[0]))
                            .replace("__CHALLENGE_JSON__", json.dumps(qs.get("challenge", [""])[0]))
                            .replace("__NEW_CAPTCHA_JSON__", json.dumps(qs.get("new_captcha", ["true"])[0] == "true")))
                    self._send(200, html)
                else:
                    self._send(404, "not found", "text/plain; charset=utf-8")

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if not self._auth_ok(qs):
                    self._send(403, "forbidden", "text/plain; charset=utf-8")
                    return
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", "replace") if length else "{}"
                try:
                    data = json.loads(raw)
                except Exception:
                    data = {}
                if parsed.path == "/api/tdid":
                    token = str(data.get("deviceToken") or "")
                    if token:
                        with outer._lock:
                            outer._tdid = token
                        outer._tdid_evt.set()
                    self._send(200, json.dumps({"ok": bool(token)}), "application/json; charset=utf-8")
                elif parsed.path == "/api/geetest":
                    res = {k: str(data.get(k) or "") for k in
                           ("geetest_challenge", "geetest_validate", "geetest_seccode")}
                    if res["geetest_validate"]:
                        with outer._lock:
                            outer._geetest = res
                        outer._geetest_evt.set()
                    self._send(200, json.dumps({"ok": bool(res["geetest_validate"])}),
                               "application/json; charset=utf-8")
                else:
                    self._send(404, "not found", "text/plain; charset=utf-8")

        last_err: Optional[Exception] = None
        for port in range(self.port, self.port + 10):
            try:
                self._httpd = ThreadingHTTPServer((self.host, port), Handler)
                self.port = port
                break
            except OSError as e:
                last_err = e
                continue
        if self._httpd is None:
            raise RuntimeError(f"本地辅助服务端口被占用 ({self.port}-{self.port + 9}): {last_err}")
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None

    # ---------- 对外 ----------

    def _urls(self, path: str) -> list[str]:
        hosts = ["127.0.0.1"]
        if self.host not in ("127.0.0.1", "localhost"):
            lan = _lan_ip()
            if lan not in hosts:
                hosts.append(lan)
        return [f"http://{h}:{self.port}{path}" for h in hosts]

    def tdid_urls(self) -> list[str]:
        return self._urls(f"/tdid?k={self.key}")

    def solve_urls(self, gt: str, challenge: str, new_captcha: bool) -> list[str]:
        path = f"/solve?k={self.key}&gt={quote(gt)}&challenge={quote(challenge)}&new_captcha={'true' if new_captcha else 'false'}"
        return self._urls(path)

    def wait_tdid(self, timeout: int) -> Optional[str]:
        if self._tdid_evt.wait(timeout):
            with self._lock:
                return self._tdid
        return None

    def wait_geetest(self, timeout: int) -> Optional[dict[str, str]]:
        if self._geetest_evt.wait(timeout):
            with self._lock:
                return self._geetest
        return None


# ============================================================
# 华住会业务请求
# ============================================================

class HuazhuClient:
    def __init__(self, name: str, raw_token: str, cfg: dict[str, Any]):
        self.name = name
        self.cfg = cfg
        self.token = extract_user_token(raw_token)
        self.device_token = str(cfg.get("device_token") or "")
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": DEFAULT_UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        })

    def _request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        retries = self.cfg["retry_times"]
        base_delay = self.cfg["retry_delay"]
        timeout = self.cfg["timeout"]

        for attempt in range(retries + 1):
            try:
                resp = self.session.request(method, url, timeout=timeout, **kwargs)
                # 检查服务端滑动续期下发的新 Token
                for sc in resp.headers.get("Set-Cookie", "").split(","):
                    m = re.search(r"userToken=([A-Za-z0-9_\-\.]+)", sc)
                    if m and m.group(1) and m.group(1) != self.token:
                        self.token = m.group(1)
                        tf = self.cfg.get("token_file")
                        if tf:
                            try:
                                Path(tf).expanduser().resolve().write_text(self.token, encoding="utf-8")
                                ui_print(f"  ✨ 服务端续发新凭证，已保存至: {tf}")
                            except Exception:
                                pass

                if resp.status_code not in RETRY_STATUS_CODES:
                    return resp

                if attempt < retries:
                    ra = resp.headers.get("Retry-After", "").strip()
                    wait_sec = int(ra) if ra.isdigit() else base_delay * (attempt + 1)
                    ui_print(f"  ⚠️ 遇 HTTP {resp.status_code} 限流/波动，等待 {wait_sec} 秒后重试 ({attempt + 1}/{retries})...")
                    time.sleep(wait_sec)
                    continue
                return resp
            except Exception as e:
                if attempt < retries:
                    wait_sec = base_delay * (attempt + 1)
                    ui_print(f"  ⚠️ 网络请求异常: {e}，等待 {wait_sec} 秒后重试 ({attempt + 1}/{retries})...")
                    time.sleep(wait_sec)
                    continue
                raise

        raise RuntimeError(f"请求失败，已重试 {retries} 次")

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Cookie": f"userToken={self.token}",
            "Referer": DEFAULT_REFERER,
            "Origin": DEFAULT_ORIGIN,
        }

    def _get_json(self, url: str, **kwargs: Any) -> tuple[Optional[dict[str, Any]], int]:
        """GET 并解析 JSON；响应不是 JSON 对象时返回 (None, http_status)"""
        resp = self._request("GET", url, **kwargs)
        try:
            data = resp.json()
            if isinstance(data, dict):
                return data, resp.status_code
        except Exception:
            pass
        ui_debug(f"响应非 JSON (HTTP {resp.status_code}): {resp.text[:300]}")
        return None, resp.status_code

    @staticmethod
    def _biz(data: dict[str, Any], fallback: Any = "") -> str:
        """业务码：优先 businessCode，其次 code"""
        for k in ("businessCode", "code"):
            v = data.get(k)
            if v not in (None, ""):
                return str(v)
        return str(fallback)

    # ---------- 签到 ----------

    def sign_in(self, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """主通道签到，返回 {'biz','message','content','http_status'}"""
        params: dict[str, Any] = {"date": int(time.time())}
        if self.device_token:
            params["deviceToken"] = self.device_token
        if extra:
            params.update(extra)

        url = f"{APPGW_BASE}/game/sign_in{build_query(params)}"
        data, status = self._get_json(url, headers=self._auth_headers())
        if data is None:
            return {"biz": "", "message": f"响应非 JSON (HTTP {status})", "content": {}, "http_status": status}
        ui_debug(f"sign_in 响应: {json.dumps(data, ensure_ascii=False)[:2000]}")
        return {
            "biz": self._biz(data, status),
            "message": data.get("message") or "",
            "content": data.get("content") or {},
            "http_status": status,
        }

    def risk_auth_init(self, request_id: str) -> dict[str, Any]:
        """极验初始化：拿 gt / challenge（与官方 H5 的 riskAuth/init 一致）"""
        payload = {
            "supplierType": "geetest",
            "scene": RISK_SCENE,
            "requestId": request_id,
            "appId": RISK_APP_ID,
        }
        resp = self._request(
            "POST",
            f"{APPGW_BASE}{RISK_INIT_PATH}",
            json=payload,
            headers={**self._auth_headers(), "Content-Type": "application/json;charset=UTF-8"},
        )
        try:
            data = resp.json()
        except Exception:
            ui_debug(f"riskAuth/init 响应非 JSON: {resp.text[:300]}")
            return {}
        ui_debug(f"riskAuth/init 响应: {json.dumps(data, ensure_ascii=False)[:600]}")
        dto = (data.get("content") or {}).get("geetestInitDto") or {}
        return {
            "biz": self._biz(data, resp.status_code),
            "gt": str(dto.get("gt") or ""),
            "challenge": str(dto.get("challenge") or ""),
            "success": dto.get("success"),
            "new_captcha": dto.get("newCaptcha"),
        }

    def query_status(self) -> dict[str, Any]:
        """查询签到头部信息，返回 {'biz','message','point','days','content'}"""
        url = f"{APPGW_BASE}/game/sign_header"
        try:
            data, status = self._get_json(url, headers=self._auth_headers())
        except Exception as e:
            ui_debug(f"查询签到状态异常: {e}")
            return {"biz": "", "message": str(e), "point": None, "days": None, "content": {}}
        if data is None:
            return {"biz": "", "message": f"响应非 JSON (HTTP {status})", "point": None, "days": None, "content": {}}

        content = data.get("content") or {}
        ui_debug(f"sign_header content: {json.dumps(content, ensure_ascii=False)[:600]}")
        return {
            "biz": self._biz(data, status),
            "message": data.get("message") or "",
            "point": content.get("memberPoint"),
            "days": content.get("yearSignInCount"),
            "content": content,
        }

    # ---------- 人工环节 ----------

    def _persist_device_token(self, token: str) -> None:
        self.device_token = token
        path = Path(self.cfg["device_token_file"]).expanduser()
        if _write_secret(path, token):
            ui_print(f"  💾 deviceToken 已保存: {path}")

    def _obtain_device_token(self, push: Optional[Callable[[str, str], None]]) -> Optional[str]:
        helper_cfg = self.cfg["helper"]
        server = HelperServer(helper_cfg["host"], helper_cfg["port"])
        try:
            server.start()
        except Exception as e:
            ui_print(f"  ❌ 本地辅助服务启动失败: {e}")
            return None
        try:
            urls = server.tdid_urls()
            ui_print("  🔑 缺少 deviceToken（同盾设备指纹），请在浏览器打开以下地址获取：")
            for u in urls:
                ui_print(f"     {u}")
            if push:
                push("🏨 华住会签到 · 需要 deviceToken",
                     f"请在浏览器打开获取设备指纹（{helper_cfg['wait_seconds']} 秒内有效）：\n{urls[-1]}")
            token = server.wait_tdid(helper_cfg["wait_seconds"])
            if not token:
                ui_print("  ⏰ 等待 deviceToken 超时")
            return token
        finally:
            server.stop()

    def _obtain_geetest(self, gt: str, challenge: str, new_captcha: bool,
                        push: Optional[Callable[[str, str], None]]) -> Optional[dict[str, str]]:
        helper_cfg = self.cfg["helper"]
        server = HelperServer(helper_cfg["host"], helper_cfg["port"])
        try:
            server.start()
        except Exception as e:
            ui_print(f"  ❌ 本地辅助服务启动失败: {e}")
            return None
        try:
            urls = server.solve_urls(gt, challenge, new_captcha)
            ui_print("  🧩 需要人工完成极验验证码，请在浏览器打开以下地址：")
            for u in urls:
                ui_print(f"     {u}")
            if push:
                push("🏨 华住会签到 · 需要过验证码",
                     f"请在浏览器打开完成极验验证（{helper_cfg['wait_seconds']} 秒内有效）：\n{urls[-1]}")
            res = server.wait_geetest(helper_cfg["wait_seconds"])
            if not res:
                ui_print("  ⏰ 等待极验结果超时")
            return res
        finally:
            server.stop()

    # ---------- 结果判定 ----------

    def _classify(self, res: dict[str, Any]) -> tuple[bool, bool, str, str]:
        """返回 (是否成功, 是否需要人工, 状态描述, 提示)"""
        biz = str(res.get("biz") or "")
        msg = res.get("message") or ""
        low = msg.lower()

        if biz == BIZ_OK:
            return True, False, "签到成功 🎉", ""
        if biz == BIZ_ALREADY or "已签到" in msg:
            return True, False, "今日已签到 👌", ""
        if biz in BIZ_UNAUTHORIZED or "unauthorized" in low:
            return False, False, "凭据已失效 (Token Expired) ❌", "Token 已过期，请重新抓包更新 HZ_TOKEN"
        if biz == BIZ_DEVICE_RISK:
            hint = ("缺少 deviceToken（同盾设备指纹），脚本会尝试用辅助页获取"
                    if not self.device_token else
                    "当前 deviceToken 被风控拒绝，请删除后重新获取，或该设备已被限制")
            return False, True, "被设备指纹风控拦截 (9002) ❌", hint
        if biz == BIZ_CAPTCHA:
            return False, True, "需要图形验证码 (9000) ❌", "华住要求极验 (Geetest v3) 图形验证"
        if biz == "429" or res.get("http_status") == 429:
            return False, False, "请求被限流 (HTTP 429) ⚠️", "华住服务繁忙，建议设置 RANDOM_DELAY 错峰后重试"
        return False, False, f"签到失败 (code={biz or '未知'}) ❌", msg or "未知错误"

    def run(self, only_check: bool = False,
            push: Optional[Callable[[str, str], None]] = None) -> dict[str, Any]:
        """执行账号签到或查分流程"""
        if not self.token:
            ui_print(f"❌ 【{self.name}】未配置 userToken，请先配置凭证！")
            ui_print()
            return {"name": self.name, "ok": False, "status_desc": "凭证缺失 ❌", "hint": "请配置 HZ_TOKEN"}

        mask = f"{self.token[:4]}***{self.token[-4:]}" if len(self.token) >= 8 else "***"
        ui_print(f"👤 正在执行账号: 【{self.name}】")
        ui_print(f"  🔑 凭据校验: 有效 (Token: {mask})")

        if only_check:
            st = self.query_status()
            if st["point"] is None and st["days"] is None:
                ui_print(f"  ❌ 状态查询失败: code={st['biz']} {st['message']}")
                ui_print()
                return {
                    "name": self.name,
                    "ok": False,
                    "status_desc": "状态查询失败 ❌",
                    "hint": f"code={st['biz']} {st['message']}".strip(),
                    "point": None,
                    "days": None,
                }
            if st["point"] is not None:
                ui_print(f"  💰 会员总积分: {format_point(st['point'])}")
            if st["days"] is not None:
                ui_print(f"  📅 今年累计签到: {st['days']} 天")
            ui_print("  ✅ 账号状态正常！\n")
            return {
                "name": self.name,
                "ok": True,
                "status_desc": "账号正常 ✅",
                "point": format_point(st["point"]) if st["point"] is not None else None,
                "days": st["days"],
            }

        ui_print("  📡 正在请求官方签到通道 (appgw)...")
        if self.device_token:
            ui_print(f"  🧬 设备指纹: 已携带 deviceToken ({self.device_token[:8]}***)")
        else:
            ui_print("  🧬 设备指纹: 未配置 deviceToken（被 9002 拦截时会自动起辅助页获取）")

        try:
            res = self.sign_in()
        except Exception as e:
            ui_print(f"  ❌ 签到请求异常: {e}\n")
            return {"name": self.name, "ok": False, "status_desc": "请求异常 ❌", "hint": str(e)}

        is_ok, need_manual, status_desc, hint = self._classify(res)
        ui_print(f"  ↩️ 首次请求: {status_desc}")

        # 9002 且没有 deviceToken：起辅助页拿一次，再重试
        if str(res.get("biz")) == BIZ_DEVICE_RISK and not self.device_token:
            token = self._obtain_device_token(push)
            if token:
                self._persist_device_token(token)
                ui_print("  🔁 携带 deviceToken 重新签到...")
                try:
                    res = self.sign_in()
                    is_ok, need_manual, status_desc, hint = self._classify(res)
                    ui_print(f"  ↩️ 重试结果: {status_desc}")
                except Exception as e:
                    ui_print(f"  ❌ 重试请求异常: {e}\n")
                    return {"name": self.name, "ok": False, "status_desc": "请求异常 ❌", "hint": str(e)}

        # 9000：极验流程
        if str(res.get("biz")) == BIZ_CAPTCHA:
            risk = (res.get("content") or {}).get("riskResult") or {}
            request_id = str(risk.get("requestId") or "")
            if not request_id:
                ui_print("  ❌ 9000 响应里没有 riskResult.requestId，无法继续\n")
                status_desc = "需要图形验证码但缺少 requestId ❌"
                hint = "华住风控返回异常，请稍后重试"
            else:
                ui_print(f"  🛡️ 风控会话 requestId={request_id[:12]}***，正在初始化极验...")
                init = self.risk_auth_init(request_id)
                gt, challenge = init.get("gt") or "", init.get("challenge") or ""
                if not gt or not challenge:
                    ui_print(f"  ❌ 极验初始化失败: code={init.get('biz')} {init.get('message') or ''}\n")
                    status_desc = "极验初始化失败 ❌"
                    hint = f"riskAuth/init code={init.get('biz')}"
                else:
                    gt_res = self._obtain_geetest(gt, challenge, bool(init.get("new_captcha", True)), push)
                    if not gt_res:
                        status_desc = "等待人工过验证码超时 ⚠️"
                        hint = "本次未完成极验验证，签到未提交"
                        need_manual = True
                    else:
                        ui_print("  ✅ 已拿到极验结果，正在提交签到...")
                        extra = {
                            "challengeType": GEETEST_CHALLENGE_TYPE,
                            "supplierType": GEETEST_SUPPLIER,
                            "requestId": request_id,
                            "deviceToken": self.device_token,
                            "geetestResult.geetestChallenge": gt_res["geetest_challenge"],
                            "geetestResult.geetestValidate": gt_res["geetest_validate"],
                            "geetestResult.geetestSeccode": gt_res["geetest_seccode"],
                        }
                        try:
                            res = self.sign_in(extra=extra)
                            is_ok, need_manual, status_desc, hint = self._classify(res)
                            ui_print(f"  ↩️ 提交结果: {status_desc}")
                        except Exception as e:
                            ui_print(f"  ❌ 提交签到异常: {e}\n")
                            return {"name": self.name, "ok": False, "status_desc": "请求异常 ❌", "hint": str(e)}

        if is_ok:
            ui_print(f"  {'🎉 签到成功！' if status_desc.startswith('签到成功') else '👌 今日已签到，无需重复签到。'}")
        else:
            ui_print(f"  ❌ {status_desc}")
            if hint:
                ui_print(f"  💡 {hint}")

        # 连签盲盒：实际获得的奖励在 awardMap.award；awardMap["3"]/["7"] 只是奖池展示（"最高可得"）
        award_map = (res.get("content") or {}).get("awardMap") or {}
        got_award = award_map.get("award") or []
        if isinstance(got_award, list) and got_award:
            names = "、".join(str(a.get("awardName") or "") for a in got_award if isinstance(a, dict))
            ui_print(f"  🎁 连签奖励: {names or '已发放'}")
        ui_debug(f"awardMap: {json.dumps(award_map, ensure_ascii=False)[:600]}")

        # 顺带查询最新积分与天数（凭据失效时跳过，避免无意义请求）
        point = days = None
        if str(res.get("biz")) not in BIZ_UNAUTHORIZED:
            st = self.query_status()
            point, days = st["point"], st["days"]
            if point is not None:
                ui_print(f"  💰 会员总积分: {format_point(point)}")
            if days is not None:
                ui_print(f"  📅 今年累计签到: {days} 天")
        ui_print()

        return {
            "name": self.name,
            "ok": is_ok,
            "status_desc": status_desc,
            "point": format_point(point) if point is not None else None,
            "days": days,
            "hint": hint,
            "manual": need_manual,
        }


# ============================================================
# 推送通知模块 (青龙 / Bark / PushPlus)
# ============================================================

def push_message(cfg: dict[str, Any], title: str, content: str) -> None:
    """发送一条通知：优先青龙统一通知，其次 Bark / PushPlus"""
    # 1. 优先青龙面板统一通知
    if _ql_notify:
        try:
            ui_print("📣 通知状态: 正在调用青龙面板统一通知发送推送 🚀")
            _ql_notify(title, content)
            return
        except Exception:
            pass

    # 2. Bark 通知
    bark = cfg.get("bark") or {}
    if bark.get("url") or bark.get("key"):
        endpoint = bark["url"].rstrip("/") if bark.get("url") else f"{bark['server']}/{bark['key']}"
        payload: dict[str, Any] = {
            "title": title,
            "body": content,
            "group": bark.get("group") or DEFAULT_BARK_GROUP,
        }
        for opt in ("sound", "icon", "level"):
            if bark.get(opt):
                payload[opt] = bark[opt]
        try:
            r = requests.post(endpoint, json=payload, timeout=15)
            if r.status_code >= 400:
                requests.get(f"{endpoint}/{quote(title, safe='')}/{quote(content, safe='')}", timeout=15)
            ui_print("📣 通知状态: 已发送至 iOS Bark 推送 📱")
        except Exception as e:
            ui_debug(f"Bark 发送失败: {e}")

    # 3. PushPlus 微信通知
    pp = cfg.get("pushplus") or {}
    if pp.get("token"):
        try:
            requests.post(
                "https://www.pushplus.plus/send",
                json={
                    "token": pp["token"],
                    "title": title,
                    "content": content.replace("\n", "<br>"),
                    "template": "html",
                    "topic": pp.get("topic") or "",
                },
                timeout=15,
            )
            ui_print("📣 通知状态: 已发送至 PushPlus 微信推送 💬")
        except Exception as e:
            ui_debug(f"PushPlus 发送失败: {e}")


def send_push_notifications(cfg: dict[str, Any], results: list[dict[str, Any]], only_check: bool) -> None:
    all_ok = all(r["ok"] for r in results)
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    action = "状态查询" if only_check else "每日签到"

    # 构建标题
    if all_ok:
        status_tag = "全部成功 🎉"
    elif any(r.get("manual") for r in results):
        status_tag = "需人工处理 ⚠️"
    else:
        status_tag = "有异常需关注 ⚠️"
    title = f"🏨 华住会{action} · {status_tag}"

    # 构建优美的 Bark 卡片内容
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
        if r.get("manual"):
            lines.append("   📌 需人工: 请打开华住会 App 完成今日签到")
        lines.append("────────────────────────")

    if all_ok:
        lines.append("🎉 华住会今日签到已全部完成！")
    elif any(r.get("manual") for r in results):
        lines.append("📌 自动签到未完成，请手动处理。")
    else:
        lines.append("⚠️ 部分账号执行存在异常，请留意排查。")

    push_message(cfg, title, "\n".join(lines))


# ============================================================
# 执行流程
# ============================================================

def run_once(cfg: dict[str, Any], only_check: bool = False) -> int:
    ui_banner("账号状态查询" if only_check else "每日自动签到")

    accounts = cfg.get("accounts") or []
    if not accounts:
        ui_print("❌ 未检测到华住会账号配置或 HZ_TOKEN 环境变量！")
        ui_print("💡 提示: 请在青龙面板「环境变量」添加 HZ_TOKEN，或配置 config.yaml。")
        ui_print("📖 抓包指引: 详见 huazhu/README.md。")
        ui_print("=" * 60)
        ui_print()
        return 2

    # 青龙面板错峰延迟
    delay_max = cfg.get("random_delay", 0)
    if delay_max > 0 and (os.environ.get("QL_DIR") or os.environ.get("HOSTNAME")):
        d = random.randint(0, delay_max)
        ui_print(f"⏳ 检测到定时任务环境，随机错峰等待 {d} 秒 (约 {d / 60.0:.1f} 分钟)...")
        ui_print()
        time.sleep(d)

    results: list[dict[str, Any]] = []
    inter_delay = cfg.get("inter_account_delay", 3)

    def push(title: str, content: str) -> None:
        push_message(cfg, title, content)

    for i, acc in enumerate(accounts):
        if i > 0 and inter_delay > 0:
            time.sleep(inter_delay)
        client = HuazhuClient(acc["name"], acc["token"], cfg)
        res = client.run(only_check=only_check, push=push)
        results.append(res)
        # 多账号共用同一个 deviceToken 文件时，后面的账号沿用前面拿到的
        if client.device_token and not cfg.get("device_token"):
            cfg["device_token"] = client.device_token

    all_ok = all(r["ok"] for r in results)

    # 终端汇总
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

    # 发送推送通知
    send_push_notifications(cfg, results, only_check=only_check)
    ui_print("✨ 华住会任务全部完成！\n")
    return 0 if all_ok else 1


def run_loop(cfg: dict[str, Any]) -> None:
    target_time = cfg.get("run_at", "08:30").strip()
    delay_max = cfg.get("random_delay", 0)
    ui_banner("后台常驻模式")
    ui_print(f"🕒 常驻服务已启动：每天 {target_time} 准时执行签到（错峰上限: {delay_max} 秒）\n")
    last_date: Optional[datetime.date] = None

    while True:
        now = datetime.datetime.now()
        if now.strftime("%H:%M") == target_time and last_date != now.date():
            last_date = now.date()
            if delay_max > 0:
                d = random.randint(0, delay_max)
                ui_print(f"⏳ 随机错峰等待 {d} 秒 (约 {d / 60.0:.1f} 分钟)...")
                time.sleep(d)
            ui_print("⏰ 到达定时时间，开始签到...")
            try:
                run_once(cfg)
            except Exception as e:
                ui_print(f"❌ 执行异常: {e}")
        time.sleep(20)


def run_get_device_token(cfg: dict[str, Any]) -> int:
    """只起辅助页取 deviceToken 并持久化，不签到。"""
    ui_banner("获取 deviceToken")
    helper_cfg = cfg["helper"]
    server = HelperServer(helper_cfg["host"], helper_cfg["port"])
    try:
        server.start()
    except Exception as e:
        ui_print(f"❌ 本地辅助服务启动失败: {e}")
        return 2

    try:
        urls = server.tdid_urls()
        ui_print("🔑 请在浏览器打开以下地址（同盾 TDID SDK 在你的浏览器里生成设备指纹）：")
        for u in urls:
            ui_print(f"   {u}")
        ui_print(f"⏳ 等待中（{helper_cfg['wait_seconds']} 秒）...\n")
        token = server.wait_tdid(helper_cfg["wait_seconds"])
        if not token:
            ui_print("⏰ 超时，未收到 deviceToken")
            return 1
        path = Path(cfg["device_token_file"]).expanduser()
        if _write_secret(path, token):
            ui_print(f"✅ deviceToken 已保存: {path}")
        else:
            ui_print(f"⚠️ 写入失败，请手动保存: {token}")
        ui_print(f"🧬 deviceToken: {token[:12]}***{token[-6:]}")
        return 0
    finally:
        server.stop()


def run_selftest(cfg: dict[str, Any]) -> int:
    """零成本自检：验证 deviceToken 辅助页 + riskAuth/init + 极验辅助页。
    用假 requestId 取真 gt/challenge，不提交任何签到，不改变账号状态。"""
    ui_banner("辅助页自检（不签到）")

    accounts = cfg.get("accounts") or []
    if not accounts:
        ui_print("❌ 需要先配置 HZ_TOKEN（自检要用它调 riskAuth/init）")
        return 2

    client = HuazhuClient(accounts[0]["name"], accounts[0]["token"], cfg)

    # ① deviceToken 辅助页
    if client.device_token:
        ui_print(f"① deviceToken 已存在 ({client.device_token[:8]}***)，跳过获取")
    else:
        ui_print("① deviceToken 辅助页（浏览器打开后自动回传）")
        token = client._obtain_device_token(push=None)
        if token:
            client._persist_device_token(token)
            ui_print("  ✅ deviceToken 获取成功")
        else:
            ui_print("  ⚠️ 未拿到 deviceToken，继续后面的检查")

    # ② riskAuth/init 探针
    ui_print("\n② riskAuth/init 探针（假 requestId，不产生签到）")
    init = client.risk_auth_init(f"selftest-{int(time.time())}")
    if not init.get("gt") or not init.get("challenge"):
        ui_print(f"  ❌ 失败: code={init.get('biz')}")
        return 1
    ui_print(f"  ✅ gt={init['gt']}  challenge={init['challenge'][:12]}***")

    # ③ 极验辅助页
    ui_print("\n③ 极验辅助页（请在浏览器里人工完成）")
    res = client._obtain_geetest(init["gt"], init["challenge"], bool(init.get("new_captcha", True)), push=None)
    if not res:
        ui_print("  ❌ 未收到极验结果")
        return 1
    ui_print(f"  ✅ 收到极验结果: challenge={res['geetest_challenge'][:12]}*** "
             f"validate={res['geetest_validate'][:12]}*** seccode={res['geetest_seccode'][:12]}***")

    ui_print("\n🎉 自检通过：deviceToken / 极验辅助页链路正常。")
    ui_print("ℹ️ 剩下的「9000 → 提交签到」只能在未签到状态下验证（等明天，或用补签接口测）。")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="华住会每日签到脚本 (风控适配版)")
    parser.add_argument("--check", action="store_true", help="仅查询积分与状态，不签到")
    parser.add_argument("--loop", action="store_true", help="常驻后台每天定时运行")
    parser.add_argument("--get-device-token", action="store_true", help="只起辅助页获取并保存 deviceToken")
    parser.add_argument("--selftest", action="store_true", help="零成本自检：辅助页 + 极验链路，不签到")
    parser.add_argument("--config", type=str, default="", help="指定配置文件路径")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")

    args = parser.parse_args()

    global IS_DEBUG
    IS_DEBUG = args.debug or _env("DEBUG") in ("1", "true", "yes")

    cfg = load_config(config_path=args.config)

    # 默认直接执行单次签到（青龙面板无需添加任何参数）
    if args.selftest:
        sys.exit(run_selftest(cfg))
    if args.get_device_token:
        sys.exit(run_get_device_token(cfg))
    if args.loop:
        run_loop(cfg)
    else:
        sys.exit(run_once(cfg, only_check=args.check))


if __name__ == "__main__":
    main()
