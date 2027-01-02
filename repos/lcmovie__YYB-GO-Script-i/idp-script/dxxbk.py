#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# cron: 0 8,10,12,14,16,18,20,22,23 * * *
# name: 电信星播客抽奖
"""
电信星播客抽奖
活动地址：https://xbk.189.cn/
北京时间 08:00 至 22:00 每两小时执行一次，23:00 汇总当日结果。

环境变量：
TELEFEN_AUTH：备注#手机号#服务密码#clientType#androidId
获取地址：https://dx.lcmovie.qzz.io/
可直接复用其他电信脚本的账号配置，多账号用换行或 & 分隔。

功能：扫描直播间大转盘活动，按账号查询次数并抽奖，全天结果合并推送。
XBK_ACTIVE_HOURS 默认 8-24，23:00 至 23:59 只发日报，不登录、不抽奖。
日报使用青龙 PushPlus 配置，按北京时间保留最近 7 天统计，已受理的日报不重发。
可选：XBK_AUTO_LOTTERY=0 仅扫描，XBK_PUSH=0 关闭推送。
依赖：requests、pycryptodome。
"""

import argparse
import base64
import hashlib
import hmac
from xml.sax.saxutils import escape
import json
import os
import random
import re
import string
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from collections import Counter
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

try:
    import requests
except ImportError:
    print("缺少依赖 requests，请在青龙「依赖管理」安装 requests", flush=True)
    sys.exit(2)
try:
    from Crypto.Cipher import DES3, PKCS1_v1_5
    from Crypto.PublicKey import RSA
    from Crypto.Util.Padding import pad, unpad
except ImportError:
    print("缺少依赖 pycryptodome，请在青龙「依赖管理」安装 pycryptodome", flush=True)
    sys.exit(2)

# ---------------------------------------------------------------- 常量
BASE_DIR = Path(__file__).resolve().parent
CACHE_FILE = BASE_DIR / "xbk_login_cache.json"
# 电信营业厅脚本每天 8:00 刷新的登录态缓存。星播客优先复用这里的 token+userId，
# 避免自己走密码登录撞 122001 滑块门槛（账号级风控，密码登录分支必撞）。
TELECOM_CACHE_FILE = BASE_DIR / "chinaTelecom_cache.json"
LIVE_FILE = BASE_DIR / "xbk_live_list.json"
DONE_FILE = BASE_DIR / "xbk_lottery_done.json"
ALERT_FILE = BASE_DIR / "xbk_alert_state.json"
DEBUG_FILE = BASE_DIR / "xbk_activity_debug.json"
RECIPE_FILE = BASE_DIR / "xbk_captcha_recipe.json"   # 已验证的取验证码配方（自动攻关成功后落盘）
SOLVE_FILE = BASE_DIR / "xbk_captcha_solve.json"     # 攻关状态 / 累积学到的参数名
# 2026-11-27 自 xbk.js 移植的三个优化状态文件
STATS_FILE = BASE_DIR / "xbk_lottery_stats.json"      # 抽奖流水（含未中奖），便于复盘
CHANCE_FILE = BASE_DIR / "xbk_chance_cache.json"      # 「无抽奖次数」15 分钟冷却（跨轮持久化）
NOTSTARTED_FILE = BASE_DIR / "xbk_not_started.json"   # 「活动未开始」15 分钟冷却（跨轮持久化）
OCR_DIR = BASE_DIR / "_ocr_model"
OCR_ONNX = OCR_DIR / "xbk189.onnx"
OCR_CHARSETS = OCR_DIR / "charsets.json"
_OCR_ENGINE = None

LOGIN_HOST = "https://appgologin.189.cn:9031"
XBK_HOST = "https://xbk.189.cn/xbkapi"

UA = ("Mozilla/5.0 (Linux; U; Android 12; zh-cn; ONEPLUS A9000 Build/QKQ1.190716.003) "
      "AppleWebKit/533.1 (KHTML, like Gecko) Version/5.0 Mobile Safari/533.1")

# 登录用 RSA 公钥（SPKI DER 的 base64）。原脚本用 JSEncrypt.setPrivateKey 传入它，
# 实际执行的是公钥 PKCS1_v1_5 加密。
RSA_LOGIN_PUB = ("MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDBkLT15ThVgz6/NOl6s8GNPofdWzWbCkWnkaAm7O2LjkM1H7dMvzkiqdxU02jamGRHLX/ZNMCXHnPcW/sDhiFCBN18qFvy8g6VYb9QtroI09e176s+ZCtiv7hbin2cCTj99iUpnEloZm19lwHyo69u5UMiPMpq0/XKBO8lYhN/gwIDAQAB")
# 星播客接口用 RSA 公钥，Authorization: Bearer base64(rsa(xbkToken))
RSA_API_PUB = ("MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDBkLT15ThVgz6/NOl6s8GNPofdWzWbCkWnkaAm7O2LjkM1H7dMvzkiqdxU02jamGRHLX/ZNMCXHnPcW/sDhiFCBN18qFvy8g6VYb9QtroI09e176s+ZCtiv7hbin2cCTj99iUpnEloZm19lwHyo69u5UMiPMpq0/XKBO8lYhN/gwIDAQAB")

# CryptoJS 的 TripleDES 传 32 字节 key 时只取前 24 字节（3DES-EDE）。
# 已用 crypto-js 实测对齐：key[:24] 的 CBC/PKCS7 输出与原脚本逐字节一致。
# [K1] 真实 3DES 密钥：电信客户端协议公开常量（appgologin.189.cn:9031/map/clientXML，
#      与 yyf051/AM 等开源营业厅实现的常量逐字一致），原脚本此处被脱敏成占位符。
DES3_KEY = b"1234567`90koiuyhgtfrdews"
DES3_IV = b"\x00" * 8

ANDROID_MODEL = "iPhone 14 15.4."
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA})

# 星播客 2026 新版风控：/xbkapi 请求必须带 X-Device-Id，且要与换取 token 时完全一致。
# 用账号派生稳定 ID，避免每次随机被判成「换设备」。
DEVICE_ID = ""
# 默认设备指纹：取自浏览器 localStorage 的 x_device_id，服务端认此值
DEFAULT_DEVICE_ID = "d_mwvvnid6_ppgg5kwrni"


def set_device(phone):
    """设备标识决定 Authorization 能否被服务端认领。
    优先 XBK_DEVICE_ID（真实会话里的指纹），其次缓存里该号记录的 device_id，
    最后才回落 md5 推导 —— md5 推出来的值未必被服务端认，仅作兜底。
    """
    global DEVICE_ID
    forced = env("XBK_DEVICE_ID")
    if forced:
        DEVICE_ID = forced
        return DEVICE_ID
    try:
        cache = load_json(CACHE_FILE, {})
        if isinstance(cache, dict):
            rec = cache.get(str(phone))
            if isinstance(rec, dict) and rec.get("device_id"):
                DEVICE_ID = rec["device_id"]
                return DEVICE_ID
    except Exception:
        pass
    # 从 session.json 继承真实设备指纹（浏览器 localStorage 里那一份）
    try:
        sess = load_json(BASE_DIR / "session.json", {})
        if isinstance(sess, dict) and sess.get("device_id"):
            DEVICE_ID = sess["device_id"]
            return DEVICE_ID
    except Exception:
        pass
    # 内置已验证的设备指纹（瑞数生成的固定值，同一设备恒定）。
    # md5 推导值服务端不认，只会导致「授权已失效」，因此不再使用。
    DEVICE_ID = DEFAULT_DEVICE_ID
    return DEVICE_ID


def env(name, default=""):
    return os.environ.get(name, default).strip()


def env_bool(name, default=False):
    return env(name, "1" if default else "0").lower() in ("1", "true", "yes", "on")


def env_int(name, default):
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def log(*args):
    print("[%s] %s" % (beijing_now().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S"),
                       " ".join(str(a) for a in args)), flush=True)


def mask(phone):
    p = str(phone or "")
    return p[:3] + "****" + p[-4:] if len(p) >= 7 else "***"


# ---------------------------------------------------------------- 加解密
def rsa_encrypt_b64(pub_b64, text):
    key = RSA.import_key(base64.b64decode(pub_b64))
    raw = PKCS1_v1_5.new(key).encrypt(text.encode("utf-8"))
    return base64.b64encode(raw).decode()


def rsa_encrypt_long_b64(pub_b64, text):
    """新版 codeToken 下发的 token 约 960 字节，RSA-1024 单块最多 117 字节。

    按 100 字节分块分别加密后拼接再整体 base64 —— 实测服务端接受，
    直播间列表返回 code:0。短文本时结果与单块加密完全一致。
    """
    cipher = PKCS1_v1_5.new(RSA.import_key(base64.b64decode(pub_b64)))
    raw = text.encode("utf-8")
    out = b"".join(cipher.encrypt(raw[i:i + 100]) for i in range(0, len(raw), 100))
    return base64.b64encode(out).decode()


def des3_encrypt_hex(text):
    c = DES3.new(DES3_KEY, DES3.MODE_CBC, iv=DES3_IV)
    return c.encrypt(pad(text.encode("utf-8"), 8)).hex()


def des3_decrypt_hex(cipher_hex):
    c = DES3.new(DES3_KEY, DES3.MODE_CBC, iv=DES3_IV)
    return unpad(c.decrypt(bytes.fromhex(cipher_hex)), 8).decode("utf-8")


def encoded_phone(phone):
    """每位数字 +2；8 -> ':'，9 -> ';'（原脚本规则）"""
    out = []
    for ch in phone:
        if ch.isdigit():
            n = int(ch)
            out.append(str(n + 2) if n <= 7 else (":" if n == 8 else ";"))
        else:
            out.append(ch)
    return "".join(out)


def compact_ts():
    return beijing_now().replace(tzinfo=None).strftime("%Y%m%d%H%M%S")


def random_str(n):
    alphabet = string.ascii_letters + string.digits
    return "".join(random.choice(alphabet) for _ in range(n))


def xbk_headers(token, device_id=None):
    """Authorization 必须来自 xbk_auth（t_decrypt + 117 字节分块 + 双时间戳头）。"""
    import time as _t
    h = auth_headers(token, device_id=device_id or DEVICE_ID)
    h.setdefault("User-Agent", UA)
    return h


# ---------------------------------------------------------------- 通用 IO
def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log("写缓存失败", path.name, e)


def request(method, url, *, retries=3, **kwargs):
    """统一重试；返回 requests.Response，失败抛最后一次异常"""
    last = None
    # [P3] retries 传 0 时原实现会 raise None -> TypeError("exceptions must derive
    # from BaseException")，把调用方的原始错误盖掉。这里至少跑一次并给可读异常。
    for i in range(max(1, retries)):
        try:
            r = SESSION.request(method, url, timeout=20, **kwargs)
            return r
        except Exception as e:
            last = e
            if i + 1 < retries:
                time.sleep(1.5 * (i + 1))
    if last is None:
        raise RuntimeError("请求未执行: %s %s" % (method, url))
    raise last


def jbody(r):
    try:
        return r.json()
    except Exception:
        return {}


# ---------------------------------------------------------------- 通知
# ---------------------------------------------------------------- 北京时间、日报和通知
BEIJING = timezone(timedelta(hours=8))
SUMMARY_FILE = BASE_DIR / ".dxxbk_summary.json"


def beijing_now():
    return datetime.now(BEIJING)


def phase(now):
    hour = now.astimezone(BEIJING).hour
    if hour == 23:
        return "summary"
    hours = env("XBK_ACTIVE_HOURS", "8-24") or "0-24"
    try:
        start, end = map(int, hours.split("-"))
        if not 0 <= start <= end <= 24:
            raise ValueError
    except ValueError:
        raise ValueError("XBK_ACTIVE_HOURS 格式错误，应为 8-24") from None
    return "normal" if start <= hour <= end else "skip"


@contextmanager
def daily_lock():
    # QL2 上串行化任务和手动运行，避免两个进程同时发送或覆盖统计。
    with SUMMARY_FILE.with_suffix(".lock").open("a+b") as lock:
        if os.name == "posix":
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read_days(today):
    if not SUMMARY_FILE.exists():
        return {}
    # 损坏时停止，避免把已有记录覆盖成空数据。
    days = json.loads(SUMMARY_FILE.read_text("utf-8"))
    cutoff = (today - timedelta(days=6)).isoformat()
    return {k: v for k, v in days.items() if k >= cutoff}


def write_days(days):
    tmp = SUMMARY_FILE.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
                   "w", encoding="utf-8") as out:
        json.dump(days, out, ensure_ascii=False, separators=(",", ":"))
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, SUMMARY_FILE)


def send_report(title, body):
    """复用青龙配置。PushPlus 的受理流水号用于确认提交，不能据此断言微信已读。"""
    if not env_bool("XBK_PUSH", True):
        log("XBK_PUSH=0，已关闭通知")
        return None
    if title in os.getenv("SKIP_PUSH_TITLE", "").splitlines():
        log("按青龙配置跳过通知")
        return None
    try:
        from notify import push_config
    except ImportError:
        push_config = os.environ
    if push_config.get("PUSH_PLUS_TOKEN"):
        # 青龙 notify.send 不返回受理状态，直接按其 PushPlus 配置请求并核对业务回执。
        fields = {"token": "TOKEN", "topic": "USER", "template": "TEMPLATE",
                  "channel": "CHANNEL", "webhook": "WEBHOOK", "callbackUrl": "CALLBACKURL", "to": "TO"}
        payload = {k: push_config.get("PUSH_PLUS_" + v) for k, v in fields.items()}
        if payload["template"] == "html":
            body = escape(body).replace("\n", "<br/>")
        payload.update(title=title, content=body)
        res = requests.post("https://www.pushplus.plus/send", json=payload,
                            timeout=(5, 20), allow_redirects=False)
        result = res.json()
        if res.status_code != 200 or result.get("code") != 200 or not result.get("data"):
            raise RuntimeError("PushPlus 未确认受理")
        return "PushPlus", str(result["data"])
    # 兼容旧版独立配置的 WxPusher。
    token = env("WXPUSHER_APP_TOKEN")
    uids = env("WXPUSHER_UID") or env("WXPUSHER_UIDS")
    if token and uids:
        res = requests.post("https://wxpusher.zjiecode.com/api/send/message",
                            json={"appToken": token, "summary": title, "contentType": 1,
                                  "content": title + "\n" + body,
                                  "uids": [x.strip() for x in re.split(r"[,，;]", uids) if x.strip()]},
                            timeout=(5, 20), allow_redirects=False)
        result = res.json()
        if res.ok and result.get("code") == 1000 and result.get("data") and all(
                item.get("code") == 1000 for item in result["data"]):
            return "WxPusher", str(result["data"][0].get("messageId", ""))
    raise RuntimeError("通知渠道未配置或未确认受理")


def format_summary(day, record):
    runs = record["runs"]
    title = f"电信星播客抽奖｜{day} 日报"
    if not runs:
        return title, "今日没有正常任务记录，请检查青龙执行日志。"
    rooms, acts = set(), set()
    accounts, issues = {}, Counter()
    completed = tests = 0
    for run in runs:
        completed += run["status"] == "ok"
        tests += bool(run.get("test"))
        rooms.update(run["rooms"])
        acts.update(run["activities"])
        issues.update(run["errors"])
        if run["status"] == "running":
            issues["任务中断"] += 1
        for key, item in run["accounts"].items():
            total = accounts.setdefault(key, {"name": item["name"], "logins": 0, "seen": 0,
                                              "draws": 0, "prizes": Counter()})
            total["seen"] += 1
            total["logins"] += int(item["login"])
            total["draws"] += item["draws"]
            total["prizes"].update(item["prizes"])
    draws = sum(a["draws"] for a in accounts.values())
    prizes = Counter()
    for a in accounts.values():
        prizes.update(a["prizes"])
    credit = Decimal("0")
    for prize, count in prizes.items():
        if "话费" in prize and not re.search("券|抵扣|满减|优惠|折扣", prize):
            m = re.search(r"(\d+(?:\.\d+)?)\s*元", prize)
            if m:
                credit += Decimal(m[1]) * count
    good = sum(a["logins"] > 0 for a in accounts.values())
    note = f"（含测试 {tests} 轮）" if tests else ""
    lines = [f"运行 {len(runs)} 轮，正常 {completed} 轮{note}",
             f"登录成功 {good}/{len(accounts)} 个账号",
             f"去重后共 {len(rooms)} 个直播间，{len(acts)} 个活动",
             f"确认抽奖 {draws} 次，中奖 {sum(prizes.values())} 次"]
    if credit:
        lines.append(f"话费奖品面值合计 {credit:.2f} 元（不含券）")
    if not acts:
        lines.append("已完成的扫描未发现大转盘活动。" if rooms else "今日没有有效的直播间扫描记录。")
    if record.get("partial"):
        lines.append("首日仅统计启用日报后的记录。")
    if not record.get("partial"):
        slots = set(range(8, 23, 2)) - {int(r["time"][:2]) for r in runs if not r.get("test")}
        if slots:
            lines.append("无运行记录的时段 " + "、".join(f"{h:02d}:00" for h in sorted(slots)))
    if accounts:
        lines += ["", "账号明细"]
    for a in accounts.values():
        wins = sum(a["prizes"].values())
        lines.append(f'{a["name"]}  登录 {a["logins"]}/{a["seen"]}  抽奖 {a["draws"]}  中奖 {wins}')
        if wins:
            lines.append("  " + "、".join(f"{p} × {n}" for p, n in a["prizes"].items()))
    if issues:
        lines += ["", "异常记录", *[f"{k} × {v}" for k, v in issues.items()]]
    return title, "\n".join(lines)


def deliver(days, day):
    record = days[day]
    if record.get("sent_at"):
        log(day, "日报已受理，跳过重复推送")
        return 0
    title, body = format_summary(day, record)
    log(title + "\n" + body)
    write_days(days)
    try:
        receipt = send_report(title, body)
    except Exception as exc:
        log("日报发送失败，保留待发送状态，可在 23 点时段重试", type(exc).__name__)
        return 1
    if not receipt:
        return 0
    provider, serial = receipt
    record.update(sent_at=beijing_now().isoformat(timespec="seconds"), provider=provider,
                  receipt=hashlib.sha256(serial.encode()).hexdigest()[:12])
    write_days(days)
    log(provider, "已受理日报，回执摘要", record["receipt"])
    return 0


def account_key(phone):
    return hashlib.sha256(phone.encode()).hexdigest()[:16]


def add_outcome(item, prize):
    title, won, _ = _parse_lottery_outcome({"data": {"title": prize}})
    item["draws"] += 1
    if won:
        item["prizes"].append(re.sub(r"1[3-9]\d{9}", lambda m: mask(m[0]), title)[:80])
    return won



# ---------------------------------------------------------------- 账号
TELEFEN_SEPARATOR = re.compile(r"\s*&\s*(?=\S)")
TELEFEN_RECORD = re.compile(
    r"(?P<remark>[^#\r\n]+)#(?P<phone>1[3-9]\d{9})#(?P<password>[^#\r\n]+)#"
    r"(?P<clientType>#[^#\r\n]+#[^#\r\n]+#[^#\r\n]+#)#"
    r"(?P<encoded_id>[2-9:;c-h]{16})"
)


def parse_telefen(raw):
    """不能按 # 或 & 直接拆分，clientType 自带 #，密码也可能含 & 或 @。"""
    accounts, seen = [], set()
    for number, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        pos = 0
        while pos < len(line):
            match = TELEFEN_RECORD.match(line, pos)
            if not match:
                raise ValueError(f"TELEFEN_AUTH 第 {number} 行格式或设备 ID 错误")
            acc = match.groupdict()
            if acc["phone"] in seen:
                raise ValueError(f"TELEFEN_AUTH 第 {number} 行有重复手机号")
            seen.add(acc["phone"])
            # 设备原值参与登录报文构造，上传字段仍使用导出值。
            acc["androidId"] = "".join(chr(ord(c) - 2) for c in acc["encoded_id"])
            acc.update(token="", uid="")
            accounts.append(acc)
            pos = match.end()
            if pos < len(line):
                sep = TELEFEN_SEPARATOR.match(line, pos)
                if not sep:
                    raise ValueError(f"TELEFEN_AUTH 第 {number} 行分隔符错误")
                pos = sep.end()
    return accounts


def shared_app_login(acc):
    """仅读取与当前账号及设备配置完全匹配的 APP 登录态，不复制其他业务字段。"""
    raw = "\0".join(acc[k] for k in ("phone", "password", "clientType", "encoded_id"))
    roots = {BASE_DIR, Path("/ql/data/scripts/lcmovie_YYB-GO-Script-i_main/idp-script")}
    best, newest = None, -1
    for root in roots:
        for pattern in (".dx_xxhyr*_state", ".telefen_iage_*"):
            for folder in root.glob(pattern):
                try:
                    salt = (folder / ".salt").read_bytes()
                    if len(salt) != 32:
                        continue
                    key = hmac.new(salt, acc["phone"].encode(), hashlib.sha256).hexdigest()
                    path = folder / (key + ".auth.json")
                    when = path.stat().st_mtime
                    if when <= newest:
                        continue
                    entry = load_json(path, {})
                    fp = hmac.new(salt, raw.encode(), hashlib.sha256).hexdigest()
                    if not hmac.compare_digest(fp, entry.get("fingerprint", "")):
                        continue
                    obj = entry.get("app_login") or {}
                    if obj.get("token") and obj.get("userId"):
                        best = {"token": obj["token"], "userId": str(obj["userId"])}
                        newest = when
                except (OSError, AttributeError, TypeError, ValueError):
                    continue
    return best


def android_id_for(phone):
    """电信新版登录要求已绑定设备的 AndroidID。

    来源优先级：账号变量第三段 > 同目录 chinaTelecom.py 登录成功后落下的缓存。
    这样用户不必为了本脚本再改一次环境变量。
    """
    node = load_json(BASE_DIR / "chinaTelecom_cache.json", {})
    item = node.get(phone) if isinstance(node, dict) else None
    return str(item.get("rawAndroidId") or "") if isinstance(item, dict) else ""


def parse_accounts():
    raw = env("TELEFEN_AUTH")
    if raw:
        return parse_telefen(raw)
    raw = env("chinaTelecomAccount")
    if not raw:
        # 只给手机号（短信登录场景，如 run_sms.sh 的 XBK_PHONE）也要能组出账号，
        # 否则 ensure_accounts_login 被整段跳过，缓存 token 校验形同虚设。
        only_phone = env("XBK_PHONE") or env("XBK_SMS_PHONE")
        if only_phone:
            ph = only_phone.strip()
            return [{"phone": ph, "password": "",
                     "androidId": android_id_for(ph), "token": "", "uid": ""}]
        return []
    result = []
    for part in re.split(r"[&@\n\r]+", raw):
        part = part.strip()
        if not part or "#" not in part:
            continue
        bits = part.split("#")
        phone = bits[0].strip()
        pwd = bits[1].strip() if len(bits) > 1 else ""
        aid = bits[2].strip() if len(bits) > 2 else ""
        if not aid:
            aid = android_id_for(phone)
        # 短信登录无需密码：XBK_SMS_MODE=1 或无密码时也纳入账号列表
        if phone and (pwd or env_bool("XBK_SMS_MODE", False)):
            result.append({"phone": phone, "password": pwd,
                           "androidId": aid, "token": "", "uid": ""})
    return result


# ---------------------------------------------------------------- 电信登录
def plus2(s):
    """电信的字段混淆：每个字符 ASCII +2（与 chinaTelecom.py 的 encode 一致）"""
    return "".join(chr(ord(c) + 2) for c in s)


def user_login_normal(acc):
    """登录电信账号。

    原 JS 用 10.5.0 老协议 + 随机 deviceUid，实测已被服务端拒绝（resultCode 3001
    「手机号或密码有误」）。这里改成本机已验证成功的新版登录报文：使用账号绑定的
    AndroidID 参与签名，字段与 chinaTelecom.py 保持一致。
    """
    ts = compact_ts()
    aid = acc.get("androidId") or ""
    if not aid:
        log("缺少 AndroidID，无法登录:", mask(acc["phone"]),
            "请在 chinaTelecomAccount 里写成 手机号#密码#AndroidID，或先跑一次 chinaTelecom.py 生成缓存")
        return None
    plain = ANDROID_MODEL + aid[:12] + acc["phone"] + ts + acc["password"] + "0$$$0."
    enc_phone = encoded_phone(acc["phone"])
    body = {
        "headerInfos": {
            "code": "userLoginNormal",
            "timestamp": ts,
            "broadAccount": "",
            "broadToken": "",
            "clientType": acc.get("clientType") or "#13.1.0#channel38#Xiaomi 22021211RC#",
            "provinceCode": "",
            "shopId": "20002",
            "source": "110003",
            "sourcePassword": "Sid98s",
            "token": "",
            "userLoginName": enc_phone,
        },
        "content": {
            "attach": "test",
            "fieldData": {
                "signSignatureString": "",
                "loginType": "4",
                "accountType": "",
                "loginAuthCipherAsymmertric": rsa_encrypt_b64(RSA_LOGIN_PUB, plain),
                "deviceUid": "",
                "phoneNum": enc_phone,
                "isChinatelecom": "",
                "systemVersion": "12",
                "androidId": acc.get("encoded_id") or plus2(aid),
                "loginAuthCipher": "",
                "authentication": plus2(acc["password"]),
            },
        },
    }
    r = request("POST", LOGIN_HOST + "/login/client/userLoginNormal", json=body, retries=1, allow_redirects=False,
                headers={"Content-Type": "application/json;charset=utf-8",
                         "User-Agent": "P216010901"})
    res = jbody(r)
    data = (res.get("responseData") or {}).get("data") or {}
    obj = data.get("loginSuccessResult")
    if not obj or not obj.get("token") or not obj.get("userId"):
        log("登录未返回有效数据:", mask(acc["phone"]), str((res.get("responseData") or {}).get("resultCode", "未知")))
        return None
    return obj


def token_alive(tok, device_id=None, phone=None):
    """用 getUserInfo 探测 token 是否还有效（code==0 才算真活着）。"""
    try:
        r = request("POST", XBK_HOST + "/api/auth/userinfo/getUserInfo",
                    data=json.dumps({}), headers=auth_headers(tok, device_id or DEVICE_ID),
                    retries=1)
        obj = jbody(r)
        if obj.get("code") != 0:
            return False
        if phone is None:
            return True
        # 星播客通常只返回脱敏手机号，确认与当前账号一致后再参与活动。
        mobile = str((obj.get("data") or {}).get("mobile") or "")
        return mobile in (phone, mask(phone))
    except Exception as e:
        log("用户信息验证异常:", type(e).__name__)
        return False


def request_ticket(login_obj, phone, client_type=None):
    """map/clientXML 换取 ticket -> 3DES 解密得到 uid；返回 (状态, uid)"""
    xml = (
        "<Request><HeaderInfos><Code>getSingle</Code>"
        "<Timestamp>%s</Timestamp><BroadAccount></BroadAccount><BroadToken></BroadToken>"
        "<ClientType>%s</ClientType>"
        "<ShopId>20002</ShopId><Source>110003</Source><SourcePassword>Sid98s</SourcePassword>"
        "<Token>%s</Token><UserLoginName>%s</UserLoginName></HeaderInfos>"
        "<Content><Attach>test</Attach><FieldData><TargetId>%s</TargetId>"
        "<Url>4a6862274835b451</Url></FieldData></Content></Request>"
    ) % (compact_ts(), escape(client_type or "#9.6.1#channel50#iPhone 14 Pro Max#"),
         escape(login_obj["token"]), encoded_phone(phone) if client_type else phone,
         des3_encrypt_hex(str(login_obj["userId"])))
    r = request("POST", LOGIN_HOST + "/map/clientXML", data=xml.encode("utf-8"),
                headers={"Content-Type": "application/xml;charset=utf-8"})
    text = r.text
    if "过期" in text or "校验错误" in text:
        return "expired", ""
    m = re.search(r"<Ticket>(.*?)</Ticket>", text, re.S)
    if not m:
        log("clientXML 未返回 Ticket:", mask(phone), "HTTP", r.status_code)
        return "error", ""
    try:
        return "ok", des3_decrypt_hex(m.group(1).strip())
    except Exception as e:
        log("Ticket 解密失败:", mask(phone), e)
        return "error", ""


def telecom_fresh_from_daily(phone):
    """从电信营业厅每日刷新的缓存取 fresh 登录态（token+userId）。

    这是绕过 122001 滑块的关键：营业厅脚本每天 8:00 用已绑定设备拿到的
    token+userId 落盘，星播客直接复用，不再自己走密码登录分支。
    """
    node = load_json(TELECOM_CACHE_FILE, {})
    item = node.get(phone) if isinstance(node, dict) else None
    if isinstance(item, dict) and item.get("token") and item.get("userId"):
        return item
    return None


def telecom_login(acc, cache, force=False, depth=0, skip_daily=False):
    """登录 + 取 uid。TELEFEN_AUTH 优先复用匹配的青龙 APP 登录态。

    旧版账号的优先顺序：
      1. 电信营业厅每日缓存里的 fresh token（chinaTelecom_cache.json）
      2. 星播客自己的登录缓存（xbk_login_cache.json）
      3. 以上都拿不到，才走密码登录 user_login_normal —— 这一步才可能撞滑块
    只有当 ticket 明确报「过期/校验错误」时才推进到下一步，不再用 12 小时
    这种硬时间阈值强制重登（那会让每天 8 点前扫描必定走密码登录撞滑块）。
    """
    if depth > 2:
        log("登录重试次数过多:", mask(acc["phone"]))
        return None

    phone = acc["phone"]
    if acc.get("clientType"):
        # 不把其他脚本的登录态写入星播客缓存，失效时只允许一次正常密码登录。
        obj = shared_app_login(acc)
        if obj:
            status, uid = request_ticket(obj, phone, acc["clientType"])
            if status == "ok":
                log("复用电信登录态:", mask(phone))
                return uid
            if status != "expired":
                return None
        log("使用电信服务密码登录:", mask(phone))
        obj = user_login_normal(acc)
        if not obj:
            return None
        status, uid = request_ticket(obj, phone, acc["clientType"])
        return uid if status == "ok" else None

    # 旧版 chinaTelecomAccount 保留原登录流程。
    daily = None if skip_daily else telecom_fresh_from_daily(phone)
    if daily:
        cached = cache.get(phone) or {}
        # 营业厅 token 与本地不同（说明被刷新过）或本地没有 → 采用营业厅的
        if force or cached.get("token") != daily.get("token"):
            daily["_saved"] = time.time()
            cache[phone] = daily
            save_json(CACHE_FILE, cache)
        obj = daily
    else:
        # 第 2 优先：星播客自己的缓存（只要 token+userId 在就先用，过期由 ticket 判定）
        obj = cache.get(phone)
        # [P5] 短信登录写缓存用的是 "uid"，这里却只读 "userId"，导致刚登录成功
        # 的账号下一轮仍判「缓存不可用」→ 又去撞滑块密码登录。
        if force or not obj or not obj.get("token") or not (obj.get("userId") or obj.get("uid")):
            # 第 3 优先：密码登录兜底（可能撞滑块）
            log("本地与营业厅缓存均不可用，尝试密码登录:", mask(phone))
            obj = user_login_normal(acc)
            if not obj:
                log("密码登录失败（若为 122001 请到电信营业厅 App 做一次人工安全验证，",
                    "或先跑一次 chinaTelecom.py 刷新登录缓存）:", mask(phone))
                return None
            obj["_saved"] = time.time()
            cache[phone] = obj
            save_json(CACHE_FILE, cache)

    # [P6] 短信(codeToken)拿到的登录态既没有 userId 也没有密码，走不了 clientXML
    # 换票（那里要 3DES 加密 userId）。直接把 usercode 当 uid 用，只校验 token 存活。
    if obj.get("token") and not obj.get("userId") and obj.get("usercode"):
        if token_alive(obj["token"], obj.get("device_id")):
            # token 已可用，直接交给调用方，别再走 jump→codeToken（那里要数字 uid）
            acc["token"] = obj["token"]
            acc["_token_ready"] = True
            log("复用短信登录态:", mask(phone))
            return obj["usercode"]
        log("短信登录态已失效，清缓存后需重新登录:", mask(phone))
        cache.pop(phone, None)
        save_json(CACHE_FILE, cache)
        return None

    status, uid = request_ticket(obj, phone)
    if status == "expired":
        # 第 1 优先的营业厅 token 也可能过期：抹掉本地对应项，下一层深度重试
        log("登录态过期，尝试下一登录源:", mask(phone))
        cache.pop(phone, None)
        save_json(CACHE_FILE, cache)
        # 营业厅缓存已证伪且本地项已清除，递归时跳过营业厅 → 落到密码登录兜底
        return telecom_login(acc, cache, force=False, depth=depth + 1, skip_daily=True)
    if status != "ok":
        return None
    acc["uid"] = uid
    return uid


def request_usercode(uid):
    """jump 302 最终地址里取 usercode；不跟随重定向时也要能兼容"""
    r = request("GET", XBK_HOST + "/api/auth/jump", params={
        "userID": uid, "version": "10.5.0", "type": "room", "l": "renwu",
    }, headers={"User-Agent": UA}, allow_redirects=True)
    final_url = r.url or ""
    if not final_url and r.history:
        final_url = r.history[-1].headers.get("Location", "")
    q = parse_qs(urlparse(final_url).query)
    code = (q.get("usercode") or [""])[0]
    if not code:
        raise RuntimeError("jump 未返回 usercode，HTTP %d" % r.status_code)
    return code


def request_xbk_token(usercode):
    if not DEVICE_ID:
        set_device("default")
    r = request("POST", XBK_HOST + "/api/auth/userinfo/codeToken",
                json={"usercode": usercode},
                headers={"User-Agent": UA, "X-Device-Id": DEVICE_ID})
    token = (jbody(r).get("data") or {}).get("token")
    if not token:
        raise RuntimeError("codeToken 未返回 token，HTTP %d" % r.status_code)
    return token


# ================================================================ 鉴权内联（原 xbk_crypto.py + xbk_auth.py）
# 星播客前端 xbkEncry/xbkDecrypt 还原（自定义流密码）
# JS 语义：原地修改数组，prev 取的是写入后的值。
_KEY_BASE = [0x4c, 0x35, 0x62, 0x48, 0x59, 0x37, 0x55, 0x45,
             0x70, 0x58, 0x51, 0x44, 0x6c, 0x66, 0x56, 0x4a]  # "L5bHY7UEpXQDlfVJ"


def _crypto_derive(n):
    k = list(_KEY_BASE)
    crc = k[4] | (k[5] << 8) | (k[6] << 16) | (k[7] << 24)
    crc = (crc + n) & 0xFFFFFFFF
    k[4] = crc & 0xFF
    k[5] = (crc >> 8) & 0xFF
    k[6] = (crc >> 16) & 0xFF
    k[7] = (crc >> 24) & 0xFF
    return k


def xbk_decrypt(data):
    buf = bytearray(data)
    n = len(buf)
    k = _crypto_derive(n)
    prev = 0
    for i in range(n):
        v = buf[i] ^ k[i & 15] ^ prev
        buf[i] = v
        prev = v
    return bytes(buf)


def xbk_encrypt(data):
    buf = bytearray(data)
    n = len(buf)
    k = _crypto_derive(n)
    prev = 0
    for i in range(n):
        p = buf[i]
        buf[i] = p ^ k[i & 15] ^ prev
        prev = p
    return bytes(buf)


# ---- RSA 鉴权（对应前端 encrypt(tDecrypt(myt)) ）----
_RSA_CHUNK = 117      # RSA-1024 PKCS#1 v1.5 最大明文
_RSA_BLOCK = 128

# 内嵌公钥（DER/Base64），不依赖外部文件
PUB_DER_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDIPOHtjs6p4sTlpFvrx+ESsYkEvyT4JB/dcEbU6C8"
    "+yclpcmWEvwZFymqlKQq89laSH4IxUsPJHKIOiYAMzNibhED1swzecH5XLKEAJclopJqoO95o8W63Euq"
    "6K+AKMzyZt1SEqtZ0mXsN8UPnuN/5aoB3kbPLYpfEwBbhto6yrwIDAQAB"
)


@lru_cache(maxsize=1)
def _rsa_pubkey():
    """纯标准库解析 RSA SubjectPublicKeyInfo，返回 (n, e)。"""
    der = base64.b64decode(PUB_DER_B64)
    i = der.index(b"\x02\x81\x81")          # INTEGER, 0x81 -> 128 字节模数
    n = int.from_bytes(der[i + 3:i + 3 + 0x81], "big")
    return n, 65537


def _rsa_pkcs1(msg, n, e):
    if len(msg) > _RSA_CHUNK:
        raise ValueError("block too long: %d > %d" % (len(msg), _RSA_CHUNK))
    pad_len = _RSA_BLOCK - len(msg) - 3
    pad = bytes(random.randint(1, 255) for _ in range(pad_len))
    em = b"\x00\x02" + pad + b"\x00" + msg
    return pow(int.from_bytes(em, "big"), e, n).to_bytes(_RSA_BLOCK, "big")


def t_decrypt(myt):
    """前端 tDecrypt：base64 -> xbkDecrypt -> base64"""
    raw = base64.b64decode(myt)
    return base64.b64encode(xbk_decrypt(raw)).decode()


def xbk_encrypt_rsa(data):
    """前端 encrypt：117 字节切块 RSA 加密后整体 base64"""
    n, e = _rsa_pubkey()
    buf = data.encode()
    out = b"".join(_rsa_pkcs1(buf[i:i + _RSA_CHUNK], n, e)
                   for i in range(0, len(buf), _RSA_CHUNK))
    return base64.b64encode(out).decode()


def authorization_from_myt(myt):
    """[P4] codeToken 下发的 token 本身就是 myt，再 t_decrypt 一次会把它解坏。

    实测：Bearer rsa(tok) -> code 0；Bearer rsa(t_decrypt(tok)) -> -1「授权已失效」。
    这也是脚本把「所有接口 -1」误判成设备指纹问题的根因。
    老密码登录链路的 myt 才需要 t_decrypt，可用 XBK_TOKEN_MODE=tdec 切回。
    """
    if env("XBK_TOKEN_MODE", "raw").lower() == "tdec":
        return "Bearer " + xbk_encrypt_rsa(t_decrypt(myt))
    return "Bearer " + xbk_encrypt_rsa(myt)


def auth_headers(myt, device_id):
    """构造带鉴权的请求头：t_decrypt + 117 字节分块 RSA + 双时间戳头。"""
    now = beijing_now().replace(tzinfo=None)
    return {
        "Content-Type": "application/json",
        "Authorization": authorization_from_myt(myt),
        "X-Device-Id": device_id,
        "request-startTimes": now.strftime("%Y-%m-%d %H:%M:%S"),
        "request-startTime": str(int(now.timestamp() * 1000)),
    }


# ---------------------------------------------------------------- 短信验证码登录
def _sms_ua():
    return ("Mozilla/5.0 (Linux; Android 13; PELM00) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36")

def _aes_pt(pt, key):
    """AES-128-ECB + PKCS7，key 取前 16 字符（零填充会被判 -3001）。"""
    from Crypto.Cipher import AES
    k = key.encode()[:16]
    b = pt.encode()
    n = 16 - len(b) % 16
    b += bytes([n]) * n
    return base64.b64encode(AES.new(k, AES.MODE_ECB).encrypt(b)).decode()

def _load_png_rgba(data):
    """纯标准库解码 PNG，返回 (w, h, [(r,g,b,a), ...])。只支持 8bit RGB/RGBA。"""
    import zlib, struct
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not png")
    pos, w, h, ctype, raw = 8, 0, 0, 0, []
    while pos < len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b"IHDR":
            w, h, bd, ctype = struct.unpack(">IIBB", body[:10])
            if bd != 8:
                raise ValueError("png bit depth %d unsupported" % bd)
        elif typ == b"IDAT":
            raw.append(body)
        elif typ == b"IEND":
            break
    buf = zlib.decompress(b"".join(raw))
    nch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    stride = w * nch
    out, prev = [], bytearray(stride)
    p = 0
    for _ in range(h):
        ft = buf[p]; p += 1
        line = bytearray(buf[p:p + stride]); p += stride
        if ft == 1:
            for i in range(nch, stride):
                line[i] = (line[i] + line[i - nch]) & 0xFF
        elif ft == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ft == 3:
            for i in range(stride):
                a = line[i - nch] if i >= nch else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ft == 4:
            for i in range(stride):
                a = line[i - nch] if i >= nch else 0
                b = prev[i]
                c = prev[i - nch] if i >= nch else 0
                pa, pb_, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb_ and pa <= pc) else (b if pb_ <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        elif ft != 0:
            raise ValueError("bad filter %d" % ft)
        prev = line
        if nch == 4:
            out.extend(tuple(line[i:i + 4]) for i in range(0, stride, 4))
        elif nch == 3:
            out.extend((line[i], line[i + 1], line[i + 2], 255) for i in range(0, stride, 3))
        elif nch == 2:
            out.extend((line[i], line[i], line[i], line[i + 1]) for i in range(0, stride, 2))
        else:
            out.extend((line[i], line[i], line[i], 255) for i in range(stride))
    return w, h, out

def _gray(rgba):
    return [(r * 299 + g * 587 + b * 114) // 1000 for r, g, b, a in rgba]

def _box_blur(g, w, h, r):
    """可分离盒式模糊，近似高斯。"""
    tmp = [0.0] * (w * h)
    win = 2 * r + 1
    for y in range(h):
        row = y * w
        acc = sum(g[row:row + r + 1])
        for x in range(w):
            tmp[row + x] = acc / win
            if x - r >= 0:
                acc -= g[row + x - r]
            if x + r + 1 < w:
                acc += g[row + x + r + 1]
    out = [0.0] * (w * h)
    for x in range(w):
        acc = sum(tmp[y * w + x] for y in range(0, r + 1))
        for y in range(h):
            out[y * w + x] = acc / win
            if y - r >= 0:
                acc -= tmp[(y - r) * w + x]
            if y + r + 1 < h:
                acc += tmp[(y + r + 1) * w + x]
    return out

def _solve_gap(bg_b64, fg_b64):
    """纯标准库找滑块缺口：背景强边缘 ∩ 缺口偏暗，取交集中点。
    不依赖 cv2 / numpy / PIL / locator。
    """
    Y0, HH, WW = 7, 45, 47
    bw, bh, brgba = _load_png_rgba(__import__("base64").b64decode(bg_b64))
    fw, fh, frgba = _load_png_rgba(__import__("base64").b64decode(fg_b64))

    bg = _gray(brgba)
    blur = _box_blur(bg, bw, bh, 1)
    # Sobel 梯度幅值
    def at(x, y):
        x = 0 if x < 0 else (bw - 1 if x >= bw else x)
        y = 0 if y < 0 else (bh - 1 if y >= bh else y)
        return blur[y * bw + x]
    edge = {}
    for y in range(Y0, min(Y0 + HH, bh)):
        for x in range(bw):
            gx = (at(x + 1, y - 1) + 2 * at(x + 1, y) + at(x + 1, y + 1)
                  - at(x - 1, y - 1) - 2 * at(x - 1, y) - at(x - 1, y + 1))
            gy = (at(x - 1, y + 1) + 2 * at(x, y + 1) + at(x + 1, y + 1)
                  - at(x - 1, y - 1) - 2 * at(x, y - 1) - at(x + 1, y - 1))
            edge[(y, x)] = (gx * gx + gy * gy) ** 0.5

    # 滑块 alpha 轮廓（腐蚀差分）
    alpha = [[1 if (x < fw and y < fh and frgba[y * fw + x][3] > 0) else 0
              for x in range(min(fw, bw))] for y in range(fh)]
    outline = {}
    osum = 0.0
    for y in range(Y0, min(Y0 + HH, fh)):
        for x in range(fw):
            if alpha[y][x]:
                inner = all(
                    0 <= y + dy < fh and 0 <= x + dx < fw and alpha[y + dy][x + dx]
                    for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                )
                if not inner:
                    outline[(y, x)] = 1.0
                    osum += 1.0
    if osum == 0:
        return None

    # 中值近似：大窗口盒式模糊
    med = _box_blur(bg, bw, bh, 15)
    W = min(WW, fw, bw)

    best_a, best_b = [], []
    for X in range(310 - W + 1):
        sa = sd = 0.0
        cnt = 0
        for y in range(Y0, min(Y0 + HH, fh, bh)):
            for x in range(min(W, bw - X)):
                fx = x
                if y < fh and fx < fw and alpha[y][fx]:
                    if (y, fx) in outline and (y, X + x) in edge:
                        sa += edge[(y, X + x)]
                    gy = y
                    if gy < bh:
                        sd += (med[gy * bw + X + x] - bg[gy * bw + X + x])
                    cnt += 1
        if cnt:
            best_a.append((sa / osum, X))
            best_b.append((sd / cnt, X))
    best_a.sort(reverse=True)
    best_b.sort(reverse=True)

    common = sorted({x for _, x in best_a[:10]} & {x for _, x in best_b[:10]})
    if not common:
        return None
    return common[len(common) // 2]


def _solve_gap_ncc(bg_b64, fg_b64):
    """自 xbk.js solveBlockPuzzle 移植：拼图块做模板，对背景做亮度无关的
    归一化互相关(NCC)全图搜索。边缘法在背景纹理复杂时会误判，NCC 稳得多。

    AJ-Captcha 的拼图块画在透明整图的真实 y 位置上，因此只需在 y 邻域内
    搜索 x（比 JS 版全 y 搜索快一个量级，纯标准库可在数秒内完成）。
    返回 (x, score)；score 是 NCC 置信度 [-1,1]，>0.5 即高可信。
    """
    import math
    bw, bh, brgba = _load_png_rgba(base64.b64decode(bg_b64))
    fw, fh, frgba = _load_png_rgba(base64.b64decode(fg_b64))
    bg = _gray(brgba)
    pts, tpl = [], []
    for y in range(0, fh, 2):
        for x in range(0, fw, 2):
            r, g, b, a = frgba[y * fw + x]
            if a > 200:
                pts.append((y, x))
                tpl.append((r * 299 + g * 587 + b * 114) // 1000)
    n = len(pts)
    if n < 20:
        return None, 0.0
    tm = sum(tpl) / n
    tz = [t - tm for t in tpl]
    tmag = math.sqrt(sum(v * v for v in tz))
    if tmag == 0:
        return None, 0.0
    ymin = min(p[0] for p in pts)
    th = max(p[0] for p in pts) - ymin + 1
    tw = max(p[1] for p in pts) + 1
    best, bx = -2.0, None
    y0, y1 = max(0, ymin - 4), min(bh - th, ymin + 4)
    for oy in range(y0, y1 + 1):
        for ox in range(0, bw - tw + 1):
            vals = [bg[(oy + py) * bw + ox + px] for py, px in pts]
            sm = sum(vals) / n
            num = dm = 0.0
            for i in range(n):
                d = vals[i] - sm
                num += d * tz[i]
                dm += d * d
            den = math.sqrt(dm) * tmag
            v = num / den if den else 0.0
            if v > best:
                best, bx = v, ox
    return bx, best


def _solve_gap_best(bg_b64, fg_b64):
    """NCC 模板匹配优先（带置信度），失败/低置信回落边缘法。返回 (x, score)。"""
    try:
        x, score = _solve_gap_ncc(bg_b64, fg_b64)
        if x is not None:
            if score >= 0.5:
                return x, score
            ex = _solve_gap(bg_b64, fg_b64)
            if ex is not None:
                return ex, -1.0
            return x, score
    except Exception as e:
        log("NCC 求解异常:", str(e)[:80])
    ex = _solve_gap(bg_b64, fg_b64)
    return (ex, -1.0) if ex is not None else (None, 0.0)

def sms_send_code(phone):
    """取滑块 → 本地求解 → 发短信。返回 True/False。"""
    import uuid
    ua = _sms_ua()
    hdr = {"User-Agent": ua, "X-Device-Id": DEVICE_ID, "Content-Type": "application/json",
           "Origin": "https://xbk.189.cn", "Referer": "https://xbk.189.cn/"}
    r = request("POST", XBK_HOST + "/api/auth/getCaptcha",
                json={"guid": uuid.uuid4().hex, "phone": phone}, headers=hdr)
    j = jbody(r)
    if j.get("code") != 0:
        log("取滑块失败:", j.get("code"), j.get("msg"))
        return False
    cap = j.get("data") or {}
    x = _solve_gap(cap.get("originalImageBase64", ""), cap.get("jigsawImageBase64", ""))
    if x is None:
        log("滑块求解失败：轮廓与暗块无交集")
        return False
    log("滑块缺口 x =", x)
    pt = _aes_pt(json.dumps({"x": x, "y": 5}, separators=(",", ":")), cap.get("secretKey", ""))
    r = request("POST", XBK_HOST + "/api/auth/sendCode",
                json={"phone": phone, "pointJson": pt, "token": cap.get("token", "")}, headers=hdr)
    j = jbody(r)
    log("sendCode:", j.get("code"), j.get("msg"))
    return j.get("code") == 0

def sms_check_code(phone, code):
    """提交验证码，返回 (usercode, jumpUrl)。失败返回 (None, None)。"""
    ua = _sms_ua()
    hdr = {"User-Agent": ua, "X-Device-Id": DEVICE_ID, "Content-Type": "application/json",
           "Origin": "https://xbk.189.cn", "Referer": "https://xbk.189.cn/"}
    body = {"phone": phone, "smsCode": code, "code": code,
            "version": "10.5.0", "androidId": DEVICE_ID}
    r = request("POST", XBK_HOST + "/api/auth/checkCode", json=body, headers=hdr)
    j = jbody(r)
    if j.get("code") != 0:
        log("checkCode 失败:", j.get("code"), j.get("msg"))
        return None, None
    jump = (j.get("data") or {}).get("jumpUrl", "")
    q = parse_qs(urlparse(jump).query)
    uc = (q.get("usercode") or [""])[0]
    log("checkCode 成功, usercode:", uc[:16] + "...")
    return uc or None, jump

def sms_login_code(phone, code):
    """完整短信登录：checkCode → usercode → codeToken → myt。返回 (token, usercode)。"""
    set_device(phone)
    uc, jump = sms_check_code(phone, code)
    if not uc:
        return None, None, jump
    try:
        token = request_xbk_token(uc)
        log("短信登录成功:", mask(phone))
        return token, uc, jump
    except Exception as e:
        log("codeToken 失败（需浏览器过瑞数）:", str(e)[:120])
        return None, uc, jump

def sms_login_now(phone):
    """交互式：发码 → 等输入 → 换 token。"""
    set_device(phone)
    if not sms_send_code(phone):
        return None
    code = input("请输入收到的 6 位短信验证码: ").strip()
    if not code:
        return None
    token, uc, jump = sms_login_code(phone, code)
    if token:
        cache = load_json(CACHE_FILE, {})
        if isinstance(cache, dict):
            cache[phone] = {"token": token, "usercode": uc, "device_id": DEVICE_ID, "uid": cache.get(phone, {}).get("uid", "") if isinstance(cache.get(phone), dict) else ""}
            save_json(CACHE_FILE, cache)
    return token

def ensure_accounts_login(accounts):
    cache = load_json(CACHE_FILE, {})
    if not isinstance(cache, dict):
        cache = {}
    ok = 0
    for acc in accounts:
        phone = acc["phone"]
        try:
            set_device(phone)
            # 1) 短信验证码登录（XBK_SMS_CODE 提供验证码，XBK_SMS_ONLY=1 时失败即中止）
            sms_code = env("XBK_SMS_CODE")
            if sms_code:
                token, uc, _jump = sms_login_code(phone, sms_code)
                if token:
                    acc["token"] = token
                    acc["uid"] = cache.get(phone, {}).get("uid") or ("sms:" + uc[:12])
                    # [P5] 这里必须写入非空 uid，否则下一轮缓存判定会把此条当无效，
                    # 又退回密码登录撞滑块。acc["uid"] 已在上面兜底成 "sms:"+usercode。
                    cache[phone] = {"token": token, "usercode": uc, "device_id": DEVICE_ID,
                                    "uid": acc.get("uid") or ("sms:" + uc[:12])}
                    save_json(CACHE_FILE, cache)
                    ok += 1
                    log("登录成功(短信):", mask(phone))
                    continue
                log("短信登录未拿到 token")
                if env_bool("XBK_SMS_ONLY", False):
                    continue
            # 2) 缓存里已有现成 token 直接复用（XBK_REUSE_TOKEN=1）
            cached = cache.get(phone) if isinstance(cache.get(phone), dict) else {}
            if env_bool("XBK_REUSE_TOKEN", False) and cached.get("token"):
                _tok = cached["token"]
                _good = False
                try:
                    _r = request("POST", XBK_HOST + "/api/auth/userinfo/getUserInfo",
                                 data=json.dumps({}), headers=auth_headers(_tok, DEVICE_ID))
                    _good = jbody(_r).get("code") == 0
                except Exception as e:
                    log("缓存 token 校验异常:", str(e)[:60])
                if not _good:
                    log("缓存 token 已失效（设备=%s），需重新登录" % DEVICE_ID)
                    print("\nCACHE_TOKEN_DEAD 该 token 已作废，请重新换取：")
                    print("  ./run_sms.sh send")
                    print("  ./run_sms.sh <收到的6位码>")
                    return -4
                acc["token"] = _tok
                acc["uid"] = cached.get("uid") or phone
                ok += 1
                log("复用缓存 token:", mask(phone))
                continue
            # 3) 回落：营业厅/密码链路（短信专用模式下禁止，避免误导性报错）
            if env_bool("XBK_SMS_ONLY", False):
                log("已开启 XBK_SMS_ONLY，但该号无可用 token。")
                log("请先执行 ./run_sms.sh send 收码，或 ./run_sms.sh <6位验证码> 登录。")
                continue
            uid = telecom_login(acc, cache)
            if not uid:
                log("登录失败:", mask(phone))
                continue
            # [P7] 短信型登录态已自带可用 token，跳过 jump→codeToken 两跳
            if acc.pop("_token_ready", False) and acc.get("token"):
                acc["uid"] = uid
                ok += 1
                log("登录成功(复用短信 token):", mask(phone))
                continue
            uc = request_usercode(uid)
            token = request_xbk_token(uc)
            if not token_alive(token, DEVICE_ID, phone if acc.get("clientType") else None):
                log("星播客用户信息验证失败:", mask(phone))
                continue
            acc["token"] = token
            acc["uid"] = uid
            ok += 1
            log("登录成功:", mask(phone))
        except Exception as e:
            log("账号处理失败:", mask(phone), type(e).__name__, str(e) if type(e) is RuntimeError else "")
    return ok


# ---------------------------------------------------------------- 直播间
def parse_live_time(s):
    s = str(s or "").strip().replace("/", "-")
    for fmt, width in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(s[:width].strip(), fmt)
        except Exception:
            continue
    return None


def load_live_rooms(token, province=1, max_pages=20, errors=None):
    """翻页拉直播间；原版在异常时无限递归，这里改成有上限的循环
    province<=0 时遍历全国省份（XBK_PROVINCE=0）。
    """
    if province is not None and int(province) <= 0:
        merged, seen = [], set()
        for p in range(1, 34):
            try:
                part = _load_live_rooms_one(token, p, max_pages, errors)
            except Exception as e:
                if errors is not None:
                    errors.append("省份列表查询失败")
                log("省份 %02d 拉取失败: %s" % (p, str(e)[:80]))
                continue
            for room in part:
                key = str(room.get("liveId") or id(room))
                if key not in seen:
                    seen.add(key)
                    merged.append(room)
        log("全国扫描: %d 个省份, 去重后 %d 个直播间" % (33, len(merged)))
        if not errors:
            save_json(LIVE_FILE, merged)
        return merged
    return _load_live_rooms_one(token, province, max_pages, errors)

def _load_live_rooms_one(token, province=1, max_pages=20, errors=None):
    rooms = []
    threshold = beijing_now().replace(tzinfo=None) - timedelta(days=7)
    for khd in (1, 2):
        for page in range(1, max_pages + 1):
            try:
                r = request("GET", XBK_HOST + "/api/room/index/floor", params={
                    "provinceCode": "%02d" % province,
                    "pageType": 1,
                    "page": page,
                    "khd": khd,
                }, headers=xbk_headers(token))
                obj = jbody(r)
                data = obj.get("data")
                if r.status_code != 200 or str(obj.get("code")) != "0" or not isinstance(data, list):
                    raise ValueError("直播间列表返回异常")
                added = 0
                for room in data:
                    if not isinstance(room, dict) or room.get("liveType") not in (0, 1, 2, 3):
                        continue
                    t = parse_live_time(room.get("liveStartTime"))
                    if t is None or t >= threshold:
                        rooms.append(room)
                        added += 1
                if added == 0:
                    break
            except Exception as e:
                if errors is not None:
                    errors.append("直播间列表查询失败")
                log("拉取直播间失败: khd=%s page=%s %s" % (khd, page, str(e)[:100]))
                break
        else:
            log("直播间翻页达到上限 %s 页" % max_pages)
    # 按 liveId 去重
    dedup, seen = [], set()
    for room in rooms:
        key = str(room.get("liveId") or id(room))
        if key not in seen:
            seen.add(key)
            dedup.append(room)
    # 与 JS 一致：先按开播时间升序，再按 liveType 降序（稳定排序）
    dedup.sort(key=lambda x: parse_live_time(x.get("liveStartTime")) or datetime.max)
    dedup.sort(key=lambda x: x.get("liveType") or 0, reverse=True)
    if province > 0 and not errors:
        save_json(LIVE_FILE, dedup)
    log("直播间加载完成:", len(dedup), "个")
    return dedup


def get_live_goods(room, token, max_pages=3):
    """取直播间商品，返回 (room, 商品列表)"""
    goods = []
    live_id = room.get("liveId")
    if not live_id:
        raise ValueError("缺少直播间 ID")
    for page in range(1, max_pages + 1):
        try:
            r = request("GET", XBK_HOST + "/lteration/room/getLiveGoodsList", params={
                "liveId": live_id, "list_type": "ordinary", "page": page,
            }, headers=xbk_headers(token), retries=2)
            obj = jbody(r)
            data = obj.get("data") or {}
            lst = data.get("list")
            if r.status_code != 200 or str(obj.get("code")) != "0" or not isinstance(lst, list):
                raise ValueError("直播间商品返回异常")
            goods.extend(x for x in lst if isinstance(x, dict))
            try:
                count = int(data.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            if not lst or (count > 0 and len(goods) >= count):
                break
        except Exception as exc:
            raise ValueError("直播间商品查询失败") from exc
    return room, goods


def scan_activities(rooms, token, workers=6, run=None):
    activities, seen = [], set()
    if not rooms:
        return activities
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(get_live_goods, room, token): room for room in rooms}
        for fut in as_completed(futures):
            try:
                room, goods = fut.result()
                if run is not None:
                    run["rooms"].append(str(room["liveId"]))
            except Exception:
                if run is not None:
                    run["errors"].append("直播间商品查询失败")
                continue
            for item in goods:
                code = str(item.get("activeCode") or "").strip()
                if not code:
                    continue
                key = "%s-%s" % (room.get("liveId"), code)
                if key in seen:
                    continue
                seen.add(key)
                # 保留原始商品/直播间字段：自动攻关时要靠里面的 H5 链接、活动参数反查
                # 验证码接口缺什么上下文。只留标量，避免诊断文件膨胀。
                raw = {}
                for src in (item, room):
                    for k, v in (src or {}).items():
                        if isinstance(v, (str, int, float, bool)) and 0 < len(str(v)) <= 300:
                            raw.setdefault(str(k), v)
                            if len(raw) >= 45:
                                break
                    if len(raw) >= 45:
                        break
                activities.append({
                    "liveId": room.get("liveId"),
                    "activeCode": code,
                    "liveName": item.get("liveName") or room.get("title") or "未知直播间",
                    "goodsName": item.get("title") or item.get("name") or "",
                    "_raw": raw,
                })
    log("扫描完成: %s 个直播间，%s 个大转盘活动" % (len(rooms), len(activities)))
    return activities


# ---------------------------------------------------------------- 抽奖（可选）
def parse_captcha_formula(raw):
    """把 OCR 返回的 '18+21=' / '9x3' / '30' 解析成数值"""
    s = str(raw or "").strip()
    # 有些服务返回 JSON 字符串
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            s = str(obj.get("data", obj))
        except Exception:
            pass
    s = re.sub(r"\s+", "", s).replace("?", "").replace("？", "").replace("=", "").replace("＝", "")
    s = s.replace("×", "*").replace("x", "*").replace("X", "*").replace("÷", "/")
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return float(s) if "." in s else int(s)
    m = re.search(r"(-?\d+(?:\.\d+)?)([+\-*/])(-?\d+(?:\.\d+)?)", s)
    if not m:
        raise ValueError("验证码表达式无法解析: %r" % raw)
    a, op, b = float(m.group(1)), m.group(2), float(m.group(3))
    val = {"+": a + b, "-": a - b, "*": a * b, "/": (a / b if b else 0)}[op]
    return int(val) if float(val).is_integer() else val


def ocr_available():
    """本地 OCR 是否可用：ddddocr + 星播客专用模型都在位"""
    try:
        import ddddocr  # noqa: F401
    except Exception:
        return False
    return OCR_ONNX.exists() and OCR_CHARSETS.exists()


def builtin_ocr(image_bytes):
    """用星播客算式验证码专用模型识别，返回 '48+6=' 这类文本"""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        import ddddocr
        if OCR_ONNX.exists() and OCR_CHARSETS.exists():
            _OCR_ENGINE = ddddocr.DdddOcr(
                det=False, ocr=False,
                import_onnx_path=str(OCR_ONNX),
                charsets_path=str(OCR_CHARSETS), show_ad=False)
            log("本地验证码模型已加载")
        else:
            _OCR_ENGINE = ddddocr.DdddOcr(show_ad=False)
            log("专用模型缺失，改用 ddddocr 通用模型")
    return _OCR_ENGINE.classification(image_bytes)


# ---------------------------------------------------------------- 验证码协议自动攻关
# 2026 年电信给 /api/auth/captcha 加了上下文校验：不带活动信息时固定返回
# {"code":-1100,"msg":"参数缺失"}。平时没有真实活动，无法反查缺什么参数。
# 因此实现「活动触发式自愈」：一旦扫到真实活动，自动收集真实上下文、抓活动页/
# 前端 JS 与公开源码里的参数线索、做差分参数探测，找到能返回图片的组合就把配方
# 落盘复用；找不到则留完整诊断 + 推告警，且全程不阻塞主流程。

CAPTCHA_PATH = "/api/auth/captcha"
CAPTCHA_PATHS = ["/api/auth/captcha", "/api/auth/getCaptcha",
                 "/api/auth/captchaV2", "/active/v2/lottery/captcha"]

# 历次实测 / 常见 H5 网关命名的参数名池；攻关时会自动累积新学到的名字
CAPTCHA_NAMES = [
    "active_code", "activeCode", "actCode", "activityCode", "activityId", "actId", "activeId",
    "liveId", "live_id", "roomId", "period", "scene", "sceneId", "biz", "bizType", "bizScene",
    "captchaType", "codeType", "codeScene", "verifyType", "authType", "type", "usage", "purpose",
    "phone", "mobile", "phoneNum", "userID", "userId", "uid", "usercode", "userCode",
    "deviceId", "device_id", "deviceUid", "guid", "uuid", "captchaId", "captchaGuid",
    "captcha_id", "captchaToken", "captchaKey", "challenge", "verifyId", "session", "sessionId",
    "token", "ticket", "sign", "nonce", "timestamp", "t", "appId", "appid", "appKey", "appType",
    "channel", "channelCode", "source", "sourceType", "provinceCode", "width", "height",
    "r", "_", "random", "rand", "v", "ver", "version", "clientType", "clientId", "os",
    "platform", "terminal", "imgId", "imageId", "requestId", "traceId", "signType",
    "tenantId", "shopId", "gameId", "drawId", "awardId", "prizeId", "goodsId", "skuId",
    "pageType", "jumpType", "lotteryId", "prizeCode", "activeType", "activityType",
    "module", "business", "businessType", "operator", "areaCode", "operatorType",
]

JS_STOPWORDS = set("""
function var let const return if else for while new this typeof null true false undefined
async await try catch throw class extends import export from default of in do switch case
break continue delete void yield static get set push length split join map filter reduce
string number object array boolean window document console log error data params headers
axios request response then catch json text url http https get post undefined null index
""".split())
NAME_HINT = re.compile(
    r"(code|id|type|key|token|uuid|guid|scene|biz|active|live|phone|user|device|verify|"
    r"captcha|sign|time|channel|version|app|goods|room|period|source|client|img|image|"
    r"draw|lottery|act|ticket|session|random|nonce|module|business)", re.I)

KNOWLEDGE_URLS = [
    "https://raw.githubusercontent.com/yongjiu8/189-xbk/master/main.py",
    "https://raw.githubusercontent.com/chmodxxoo/189-xbk/master/main.py",
]

_SOLVE_THIS_RUN = False
_NO_CAPTCHA_TRIED = set()


def _captcha_headers(token):
    h = dict(xbk_headers(token))
    h.update({
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": "https://xbk.189.cn/",
        "Origin": "https://xbk.189.cn",
    })
    return h


def _is_image_response(r):
    ctype = r.headers.get("Content-Type", "")
    head = r.content[:8]
    return ("image" in ctype or head.startswith(b"\x89PNG")
            or head.startswith(b"\xff\xd8") or head.startswith(b"GIF8")
            or head.startswith(b"RIFF") or head.startswith(b"<svg"))


def _render_tpl(tpl, ctx):
    out = {}
    for k, v in (tpl or {}).items():
        s = str(v)
        for key in sorted(ctx, key=lambda x: -len(str(ctx[x]))):
            s = s.replace("{%s}" % key, str(ctx[key]))
        out[k] = s
    return out


def _templatize(value, ctx):
    """把真实值反向换成 {占位符}，配方下次才能复用到新活动/新 guid"""
    s = str(value)
    for key in sorted(ctx, key=lambda x: -len(str(ctx[x]))):
        val = str(ctx[key])
        if val and len(val) >= 4 and val in s:
            s = s.replace(val, "{%s}" % key)
    return s


def load_recipe():
    r = load_json(RECIPE_FILE, {})
    return r if isinstance(r, dict) and r.get("params") else None


def save_recipe(recipe):
    save_json(RECIPE_FILE, recipe)
    log("已保存验证码配方，后续抽奖直接复用：%s" % json.dumps(
        recipe.get("params"), ensure_ascii=False)[:220])


def invalidate_recipe(reason=""):
    if RECIPE_FILE.exists():
        try:
            RECIPE_FILE.unlink()
            log("已废弃失效配方：%s" % reason[:100])
        except Exception:
            pass


def _note_recipe_ok():
    state = load_json(SOLVE_FILE, {})
    if isinstance(state, dict) and state.get("recipe_fails"):
        state["recipe_fails"] = 0
        save_json(SOLVE_FILE, state)


def _note_recipe_fail(reason=""):
    """服务端又改版时自动废弃旧配方并重新攻关，连续 3 次失败才丢弃"""
    state = load_json(SOLVE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    n = int(state.get("recipe_fails") or 0) + 1
    state["recipe_fails"] = n
    save_json(SOLVE_FILE, state)
    log("已存配方失效 %d/3: %s" % (n, reason[:100]))
    if n >= 3:
        invalidate_recipe(reason)
        state["recipe_fails"] = 0
        save_json(SOLVE_FILE, state)


def learn_names(text, state=None):
    """从服务端报错里学新参数名（例如「参数 xxx 缺失」「xxx不能为空」）"""
    found = set()
    for pat in (r"(?:参数|字段|缺少|缺失|required|missing)\s*[:：]?\s*([A-Za-z_][A-Za-z0-9_]{2,32})",
                r"([A-Za-z_][A-Za-z0-9_]{2,32})\s*(?:不能为空|is required|is missing|必填)"):
        for m in re.finditer(pat, text or "", re.I):
            found.add(m.group(1))
    if found and state is not None:
        learned = set(state.get("learned_names") or []) | found
        state["learned_names"] = sorted(learned)[:300]
    return found


def _captcha_snippets(text):
    out = []
    for m in re.finditer(r"captcha|验证码|verifyCode|imgCode|lottery/do", text, re.I):
        out.append(text[max(0, m.start() - 220):m.start() + 260])
        if len(out) >= 8:
            break
    return out


def _names_from_snippets(snips):
    out = set()
    for s in snips:
        for n in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]{2,32})\b", s):
            if n.lower() in JS_STOPWORDS or not NAME_HINT.search(n):
                continue
            out.add(n)
    return out


def collect_page_hints(activity):
    """抓活动原始字段里的 H5 链接 + 前端 JS，反查验证码接口的参数名线索"""
    urls, fallback_urls = [], []
    for k, v in (activity.get("_raw") or {}).items():
        if not (isinstance(v, str) and re.match(r"^https?://", v) and len(v) < 300):
            continue
        if re.search(r"url|link|jump|page|h5|web|href|path|activity|active", str(k), re.I):
            urls.append(v)
        else:
            fallback_urls.append(v)
    if not urls:
        urls = fallback_urls[:4]
    urls += KNOWLEDGE_URLS
    urls = list(dict.fromkeys(urls))[:10]
    snips, names = [], set()
    for u in urls:
        try:
            r = requests.get(u, headers={"User-Agent": UA}, timeout=8)
            text = r.text[:200000]
        except Exception:
            continue
        snips += _captcha_snippets(text)
        for src in re.findall(r"<script[^>]+src=[\"']([^\"']+)", text, re.I)[:8]:
            try:
                rr = requests.get(urljoin(u, src), headers={"User-Agent": UA}, timeout=8)
                if len(rr.content) > 1_500_000:
                    continue
                snips += _captcha_snippets(rr.text[:400000])
            except Exception:
                continue
    names |= _names_from_snippets(snips)
    return snips[:12], urls, sorted(names)


def solve_context(activity, phone):
    ctx = {
        "guid": str(uuid.uuid4()),
        "active_code": str(activity.get("activeCode") or ""),
        "liveId": str(activity.get("liveId") or ""),
        "phone": str(phone or ""),
        "device_id": DEVICE_ID or "",
        "ts": str(int(time.time() * 1000)),
        "version": "13.1.0",
        "clientType": "#13.1.0#channel38#Xiaomi 22021211RC#",
        "period": "1",
        "scene": "lottery",
    }
    for k, v in (activity.get("_raw") or {}).items():
        if isinstance(v, (str, int, float)) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,40}", str(k)):
            if 0 < len(str(v)) < 100:
                ctx.setdefault(str(k), str(v))
    return ctx


def _try_captcha(token, params, path=CAPTCHA_PATH, method="GET", extra_headers=None):
    """返回 (是否图片, guid, 内容)。异常时不抛出，交给攻关主循环记录"""
    headers = _captcha_headers(token)
    if extra_headers:
        headers.update(extra_headers)
    try:
        r = SESSION.request(method, XBK_HOST + path, params=params,
                            headers=headers, timeout=12)
    except Exception as e:
        return False, str(params.get("guid") or ""), "ERR " + str(e)[:100]
    guid = str(params.get("guid") or params.get("uuid") or "")
    if _is_image_response(r):
        return True, guid, r.content
    return False, guid, r.content[:180].decode("utf-8", "ignore").replace("\n", " ")


def _guess_value(n, ctx):
    """按参数名语义猜一个真实值，供超全组合与差分扫描使用"""
    low = n.lower()
    if n in ("guid", "uuid"):
        return ctx["guid"]
    if any(x in low for x in ("active", "act", "code", "ticket")) and not any(
            x in low for x in ("type", "scene", "scene")):
        return ctx["active_code"] or "1"
    if any(x in low for x in ("live", "room")):
        return ctx["liveId"] or "1"
    if any(x in low for x in ("phone", "mobile", "user", "uid")):
        return ctx["phone"] or "1"
    if any(x in low for x in ("time", "nonce", "random", "trace", "request")) and len(n) > 2:
        return ctx["ts"]
    if any(x in low for x in ("scene", "biz", "module", "business")):
        return "lottery"
    if any(x in low for x in ("device", "clienttype")):
        return ctx["device_id"] or ctx["clientType"]
    if "version" in low or n == "ver":
        return ctx["version"]
    return "1"


def _candidate_batches(ctx, names, budget=80):
    """按「命中概率 / 成本」排序；返回不超过 budget 组的 [(标签, params, path, method)]"""
    g, code, live, phone = ctx["guid"], ctx["active_code"], ctx["liveId"], ctx["phone"]
    ts = ctx["ts"]
    full = {
        "guid": g, "active_code": code, "activeCode": code, "actCode": code,
        "liveId": live, "live_id": live, "roomId": live, "period": "1",
        "phone": phone, "mobile": phone, "phoneNum": phone,
        "deviceId": ctx["device_id"], "device_id": ctx["device_id"],
        "type": "1", "scene": "lottery", "bizType": "1", "captchaType": "1", "codeType": "1",
        "version": ctx["version"], "clientType": ctx["clientType"],
        "appId": "xbk", "channel": "38", "provinceCode": "01",
        "t": ts, "timestamp": ts, "source": "110003",
    }
    batches = []
    valid_names = [n for n in names if n not in ("guid", "uuid")]
    # 0) 超全组合：把候选参数名一次性全带上（分组避免 URL 过长）。
    #    服务端若只是「缺某个字段就拒绝」，这几发命中概率最高、成本最低。
    for i in range(0, len(valid_names), 45):
        p = {"guid": g}
        for n in valid_names[i:i + 45]:
            p[n] = _guess_value(n, ctx)
        batches.append(("超全组合%d" % (i // 45 + 1), p, CAPTCHA_PATH, "GET"))
    # 1) 真实值最全的内置组合
    batches.append(("全参数GET主路径", full, CAPTCHA_PATH, "GET"))
    batches.append(("全参数GET备路径", full, CAPTCHA_PATHS[1], "GET"))

    # 2) 单参数差分：观察加了某参数后服务端响应是否偏离基线
    values = [code, live, "1", "lottery", phone, g, ts, ctx["clientType"]]
    single = [("差分:%s" % n, {"guid": g, n: _guess_value(n, ctx)},
               CAPTCHA_PATH, "GET") for n in valid_names]
    # 3) 对学到的新名字，用多个真实值再打一轮
    deep = []
    for n in valid_names[:25]:
        for v in values[:4]:
            if v:
                deep.append(("深挖:%s=%s" % (n, str(v)[:16]),
                             {"guid": g, n: v, "active_code": code, "liveId": live},
                             CAPTCHA_PATH, "GET"))
    rest = max(1, budget - len(batches))
    batches += single[:max(1, int(rest * 0.55))]
    batches += deep[:max(0, budget - len(batches))]
    return batches[:budget]


def write_solve_diagnostics(activity, phone, report):
    data = load_json(DEBUG_FILE, [])
    if not isinstance(data, list):
        data = []
    data.insert(0, {
        "time": beijing_now().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S"),
        "type": "autosolve",
        "phone": mask(phone),
        "activity": {k: v for k, v in activity.items() if k != "_raw"},
        "raw_goods": activity.get("_raw") or {},
        "report": report,
    })
    save_json(DEBUG_FILE, data[:20])
    log("已保存攻关诊断 xbk_activity_debug.json")


def solve_captcha_protocol(token, activity, phone, budget=None, dry=False):
    """有真实活动时自动攻关验证码协议；成功返回配方可复用，失败返回 None"""
    global _SOLVE_THIS_RUN
    recipe = None if dry else load_recipe()
    if recipe:
        return recipe
    if _SOLVE_THIS_RUN:
        return None
    _SOLVE_THIS_RUN = True
    budget = budget if budget is not None else env_int("XBK_SOLVE_BUDGET", 80)
    code = str(activity.get("activeCode") or "")
    state = load_json(SOLVE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    if not dry and state.get("last_code") == code and \
            time.time() - float(state.get("last_ts") or 0) < 21600:
        log("自动攻关：活动 %s 六小时内已攻关过，跳过" % code)
        return None

    ctx = solve_context(activity, phone)
    learned = [n for n in (state.get("learned_names") or []) if isinstance(n, str)]
    log("自动攻关启动：活动 %s，累计已学参数名 %d 个，预算 %d 次请求" % (
        code, len(learned), budget))
    snips, urls, page_names = collect_page_hints(activity)
    names = list(dict.fromkeys(CAPTCHA_NAMES + learned + page_names))
    log("自动攻关：抓到 %d 个页面、%d 段 JS 线索、候选参数名 %d 个" % (
        len(urls), len(snips), len(names)))

    ok0, _, base_text = _try_captcha(token, {"guid": ctx["guid"]})
    if ok0:
        rec = {"path": CAPTCHA_PATH, "method": "GET", "params": {"guid": "{guid}"},
               "found_at": beijing_now().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S"), "source": "baseline"}
        if not dry:
            save_recipe(rec)
        return rec
    baseline = (str(_resp_sig_text(base_text)))

    attempts, signals, new_names, waf_hits = [], [], set(), 0
    batches = _candidate_batches(ctx, names, budget)
    for label, params, path, method in batches:
        ok, guid, content = _try_captcha(token, params, path, method)
        if ok:
            recipe = {
                "path": path, "method": method,
                "params": {k: _templatize(v, ctx) for k, v in params.items()},
                "found_at": beijing_now().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S"),
                "source": "autosolve:" + label,
                "activity_example": code,
            }
            # 复验：换一个新 guid 再取一次，确认不是偶发
            ctx2 = dict(ctx, guid=str(uuid.uuid4()))
            ok2, _, _ = _try_captcha(token, _render_tpl(recipe["params"], ctx2),
                                     recipe["path"], recipe["method"])
            if not ok2:
                log("自动攻关：%s 首次成功但复验失败，继续搜索" % label)
                attempts.append([label, "复验失败"])
                continue
            log("自动攻关成功！命中：%s 参数=%s" % (label, json.dumps(params, ensure_ascii=False)[:220]))
            if not dry:
                save_recipe(recipe)
            return recipe
        text = str(content)
        attempts.append([label, text[:150]])
        learned_now = learn_names(text)
        if learned_now:
            new_names |= learned_now
        sig = _resp_sig_text(text)
        if sig == "WAF_HTML":
            # 风控挑战页不是参数线索，别污染信号池；同时主动降速避免被封
            waf_hits += 1
            time.sleep(random.uniform(0.8, 1.5))
        elif sig != baseline and baseline != "WAF_HTML":
            signals.append({"label": label, "params": params, "response": text[:160]})
            time.sleep(random.uniform(0.12, 0.35))
        else:
            time.sleep(random.uniform(0.12, 0.35))

    report = {
        "activity": code, "budget": budget, "attempts": len(attempts),
        "baseline": base_text[:200], "signals": signals[:20], "waf_pages": waf_hits,
        "attempts_tail": attempts[:60], "page_urls": urls,
        "js_snippets": [s[:400] for s in snips],
        "page_param_names": page_names[:80],
        "learned_from_errors": sorted(new_names),
        "context": {k: v for k, v in ctx.items() if k != "guid"},
    }
    if not dry:
        write_solve_diagnostics(activity, phone, report)
        state.update({
            "last_ts": time.time(), "last_code": code,
            "fail_count": int(state.get("fail_count") or 0) + 1,
            "learned_names": sorted(set(learned) | new_names | set(page_names))[:300],
            "last_signal_count": len(signals),
        })
        save_json(SOLVE_FILE, state)
        log("自动攻关未成功：尝试 %d 组，%d 个可疑响应，诊断已落盘" % (len(attempts), len(signals)))

    else:
        log("[演练] 自动攻关结束：尝试 %d 组，%d 个可疑响应（未写盘、未推送）" % (
            len(attempts), len(signals)))
        for s in signals[:8]:
            log("[演练] 可疑响应 %s -> %s" % (s["label"], s["response"][:140]))
    return None


def _resp_sig_text(text):
    """给纯文本响应算指纹；WAF 挑战页单独归类，不算参数线索"""
    s = str(text)
    if "<!DOCTYPE html" in s or "<html" in s.lower():
        return "WAF_HTML"
    s = re.sub(r"[A-Za-z0-9_\-]{20,}", "X", s)
    return re.sub(r"\d{6,}", "N", s)[:120]


def try_lottery_without_captcha(activity, token, phone):
    """攻关失败后的旁路：部分新版活动不再强制图形验证码，直接试一次抽奖"""
    key = "%s-%s" % (activity.get("liveId"), activity.get("activeCode"))
    if key in _NO_CAPTCHA_TRIED:
        return False, ""
    _NO_CAPTCHA_TRIED.add(key)
    try:
        r = request("POST", XBK_HOST + "/active/v2/lottery/do",
                    headers=xbk_headers(token), json={
                        "active_code": activity["activeCode"],
                        "liveId": activity["liveId"], "period": "1",
                    }, retries=1)
        obj = jbody(r)
        text = r.text[:300]
        log("免验证码探测:", text[:200])
        state = load_json(SOLVE_FILE, {})
        if not isinstance(state, dict):
            state = {}
        if learn_names(text, state):
            save_json(SOLVE_FILE, state)
        if str(obj.get("msg") or "") == "success":
            data = obj.get("data")
            prize = data.get("title", "未知奖品") if isinstance(data, dict) else "未知奖品"
            return True, str(prize)
    except Exception as e:
        log("免验证码探测异常:", str(e)[:100])
    return False, ""


def fetch_captcha(token, activity=None, phone=""):
    """取一张图形验证码，返回 (guid, 图片二进制)。

    2026 年服务端对 captcha 增加了上下文校验：不带活动信息时实测返回
    -1100「参数缺失」。这里按多套参数组合依次尝试，任一返回图片即采用，
    兼容旧版（只带 guid）和新版（绑定活动）两套协议。
    """
    # 必须和自动攻关用同一个上下文构造器：配方里可能引用活动原始字段
    # （goodsId / jumpUrl 等），否则渲染时占位符无法还原，配方会误判失效
    ctx = solve_context(activity or {}, phone)
    ctx["guid"] = str(uuid.uuid4())
    code, live = ctx["active_code"], ctx["liveId"]

    # 1) 已验证配方优先（自动攻关成功后落盘，长期复用）
    recipe = load_recipe()
    if recipe:
        params = _render_tpl(recipe.get("params") or {}, ctx)
        ok, guid, content = _try_captcha(
            token, params, recipe.get("path") or CAPTCHA_PATH,
            recipe.get("method") or "GET", recipe.get("extra_headers"))
        if ok:
            _note_recipe_ok()
            return guid or ctx["guid"], content
        _note_recipe_fail(str(content)[:120])

    # 2) 内置多套组合，兼容旧版（只带 guid）与绑定活动的几种命名风格
    combos = []
    if code:
        combos.append({"guid": ctx["guid"], "active_code": code, "liveId": live, "period": "1"})
        combos.append({"guid": ctx["guid"], "activeCode": code, "liveId": live})
        combos.append({"guid": ctx["guid"], "active_code": code, "phone": ctx["phone"]})
    combos.append({"guid": ctx["guid"], "type": "1"})
    combos.append({"guid": ctx["guid"]})  # 2025 年原版脚本的旧协议

    last = ""
    for params in combos:
        ok, guid, content = _try_captcha(token, params)
        if ok:
            return guid or ctx["guid"], content
        last = str(content)
        state = load_json(SOLVE_FILE, {})
        if isinstance(state, dict) and learn_names(last, state):
            save_json(SOLVE_FILE, state)

    # 3) 仍失败且手里有真实活动 -> 自动攻关（每轮最多一次）
    if code:
        rec = solve_captcha_protocol(token, activity or {}, phone)
        if rec:
            params = _render_tpl(rec.get("params") or {}, ctx)
            ok, guid, content = _try_captcha(
                token, params, rec.get("path") or CAPTCHA_PATH,
                rec.get("method") or "GET", rec.get("extra_headers"))
            if ok:
                return guid or ctx["guid"], content
            last = str(content)
    raise RuntimeError("验证码接口未返回图片 (%s)" % last[:160])


def ocr_captcha(token, activity=None, phone=""):
    guid, image_bytes = fetch_captcha(token, activity, phone)
    url = env("XBK_OCR_URL")
    if url:
        image = "data:image/png;base64," + base64.b64encode(image_bytes).decode()
        style = env("XBK_OCR_STYLE", "local").lower()
        if style == "legacy":
            payload = {"image": image, "userName": env("XBK_OCR_USER")}
        else:
            payload = {"img": image, "type": "189"}
        r = requests.post(url, data=payload, timeout=20)
        text = r.text.strip()
        if style == "legacy":
            obj = r.json()
            if obj.get("code") not in (200, "200") or not obj.get("data"):
                raise ValueError("OCR 返回异常: %s" % str(obj)[:120])
            text = str(obj["data"])
    else:
        text = builtin_ocr(image_bytes)
    value = parse_captcha_formula(text)
    log("验证码识别 %r -> %s" % (text, value))
    return guid, value


def get_lottery_chance(token, active_code):
    r = request("GET", XBK_HOST + "/active/v2/lottery/getLotteryChance",
                params={"active_code": active_code}, headers=xbk_headers(token), retries=2)
    obj = jbody(r)
    msg = str(obj.get("msg") or "")
    # 2026-11-27 区分「活动已结束」与「次数为0」：扫描层从商品页猜出的活动码
    # 可能已下架，服务端返回 9000「活动不存在」，不能当 0 次数去冷却+攻关
    if obj.get("code") == 9000 or "活动不存在" in msg or "活动已结束" in msg:
        return -1
    if r.status_code != 200 or str(obj.get("code")) != "0" or obj.get("data") is None:
        raise ValueError("抽奖机会查询未确认")
    return int(float(obj["data"]))


# 2026-11-27 自 xbk.js 移植：验证码字段组合多策略自愈。
# 服务端若再改字段名，报错含「验证码」时自动切换下一种组合，无需改代码。
LOTTERY_CAPTCHA_STRATEGIES = ("pointJson", "captcha", "verify")
_lottery_strategy_idx = 0


def _parse_lottery_outcome(obj):
    """自 xbk.js parseLotteryOutcome 移植：从响应判定中奖并提取金额。"""
    data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
    title = str(data.get("title") or data.get("prize_id") or "").strip()
    is_win = bool(title) and not re.search(r"谢谢参与|未中奖|无奖|很遗憾|再试一次", title)
    cash = 0.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*元", title)
    if m:
        try:
            cash = float(m.group(1))
        except ValueError:
            pass
    return title, is_win, cash


def _append_lottery_stats(entry):
    data = load_json(STATS_FILE, [])
    if not isinstance(data, list):
        data = []
    data.append(entry)
    save_json(STATS_FILE, data[-500:])


def _fallback_captcha(token, phone):
    """getCaptcha 失败时的回退：/api/auth/getCaptcha 统一验证码接口（2026-11 新增）。
    返回含 token/secretKey 的 data，或空 dict。"""
    try:
        r = request("POST", XBK_HOST + "/api/auth/getCaptcha",
                    json={"phone": phone}, headers=xbk_headers(token), retries=1)
        j = jbody(r)
        if isinstance(j.get("data"), dict) and j["data"].get("token"):
            log("回退端点 /api/auth/getCaptcha 可用")
            return j["data"]
    except Exception as e:
        log("回退取验证码失败:", str(e)[:100])
    return {}


def do_lottery(activity, token, phone, max_retry=6):
    """2026-11 新版协议（实测有效）:
    POST /active/v2/lottery/getCaptcha {"type":"captcha"} -> {originalImageBase64, jigsawImageBase64, secretKey, token}
    本地求解缺口 -> pointJson = AES({"x":x,"y":5}) (secretKey 前16位, ECB/PKCS7)
    POST /active/v2/lottery/do {pointJson, token, active_code, liveId, period}
    前端为 serverless 校验（无独立 check 端点），x 用原图 310 坐标系。
    2026-11-27 优化（自 xbk.js 移植）：
      - 缺口求解升级为 NCC 模板匹配（带置信度），边缘法兜底
      - 验证码字段多策略自愈（pointJson / captcha / captchaVerification）
      - -2006 频控识别、授权失效告警、中奖立即推送并记流水
      - 「活动未开始」「机会不足」语义化返回供上层冷却
    """
    global _lottery_strategy_idx
    for attempt in range(1, max_retry + 1):
        try:
            r = request("POST", XBK_HOST + "/active/v2/lottery/getCaptcha",
                        json={"type": "captcha"}, headers=xbk_headers(token), retries=1)
            j0 = jbody(r)
            cap = j0.get("data") if isinstance(j0.get("data"), dict) else {}
            if not cap.get("token") or not cap.get("secretKey"):
                if j0.get("code") == -2006:
                    log("验证码频控(-2006), 休息 30s %s/%s" % (attempt, max_retry))
                    time.sleep(30)
                    continue
                cap = _fallback_captcha(token, phone)
            if not cap.get("token") or not cap.get("secretKey"):
                log("getCaptcha 失败:", str(j0)[:120])
                time.sleep(4)
                continue
            gx, conf = _solve_gap_best(cap["originalImageBase64"], cap["jigsawImageBase64"])
            if gx is None:
                log("滑块缺口求解失败, 换一张重试 %s/%s" % (attempt, max_retry))
                time.sleep(2)
                continue
            log("滑块缺口 x =", gx,
                "置信度", ("%.3f" % conf) if conf >= 0 else "边缘法")
            pt = _aes_pt(json.dumps({"x": gx, "y": 5}, separators=(",", ":")), cap["secretKey"])
            strategy = LOTTERY_CAPTCHA_STRATEGIES[_lottery_strategy_idx % len(LOTTERY_CAPTCHA_STRATEGIES)]
            payload = {"active_code": activity["activeCode"],
                       "liveId": activity["liveId"], "period": "1"}
            if strategy == "pointJson":
                payload.update({"pointJson": pt, "token": cap["token"]})
            elif strategy == "captcha":
                payload.update({"captcha": pt, "token": cap["token"]})
            else:
                payload.update({"captchaVerification": _aes_pt(cap["token"] + "---" + pt, cap["secretKey"]),
                                "guid": cap["token"]})
            r = request("POST", XBK_HOST + "/active/v2/lottery/do",
                        json=payload, headers=xbk_headers(token), retries=1)
            obj = jbody(r)
            data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
            title = (data.get("title") if isinstance(data, dict) else "") or ""
            msg = str(obj.get("msg") or "")
            code = obj.get("code")
            if "频繁" in msg or code == -2016:
                log("操作过于频繁, 休息 20s 后重试 %s/%s" % (attempt, max_retry))
                time.sleep(20)
                continue
            if code == -1 or "授权已失效" in msg:
                return False, "授权已失效"
            if "活动未开始" in msg:
                return False, "活动未开始"
            if "机会不足" in msg:
                return False, "机会不足"
            if title and (r.status_code != 200 or str(code) != "0"):
                return False, "抽奖结果未确认"
            if title == "谢谢参与":
                log("抽奖完成:", mask(phone), "谢谢参与")
                _append_lottery_stats({
                    "ts": beijing_now().replace(tzinfo=None).isoformat(timespec="seconds"),
                    "phone": mask(phone), "activeCode": activity["activeCode"],
                    "liveId": activity["liveId"], "prize": "谢谢参与",
                    "cash": 0, "win": False})
                return True, "谢谢参与"
            if title:
                _, is_win, cash = _parse_lottery_outcome(obj)
                log("🎉 抽奖成功:", mask(phone), title)
                _append_lottery_stats({
                    "ts": beijing_now().replace(tzinfo=None).isoformat(timespec="seconds"),
                    "phone": mask(phone), "activeCode": activity["activeCode"],
                    "liveId": activity["liveId"], "prize": title,
                    "cash": cash, "win": is_win})
                return True, "success: " + title
            if "验证码" in msg or "captcha" in msg.lower() or "滑块" in msg:
                _lottery_strategy_idx += 1
                nxt = LOTTERY_CAPTCHA_STRATEGIES[_lottery_strategy_idx % len(LOTTERY_CAPTCHA_STRATEGIES)]
                log("验证码校验未通过(%s), 切换字段组合 -> %s %s/%s" % (msg[:40], nxt, attempt, max_retry))
                time.sleep(6)
                continue
            log("抽奖返回:", code, msg[:80], str(data)[:120])
            time.sleep(5)
        except RuntimeError as e:
            log("抽奖异常 %s/%s:" % (attempt, max_retry), str(e)[:140])
            time.sleep(5)
        except Exception as e:
            log("抽奖异常 %s/%s:" % (attempt, max_retry), str(e)[:140])
            time.sleep(5)
    return False, "重试耗尽"


def load_done():
    data = load_json(DONE_FILE, {})
    now = time.time()
    return {k: v for k, v in data.items() if isinstance(v, (int, float)) and now - v < 600}


# 2026-11-27 自 xbk.js 移植：跨轮持久化冷却。
# 每轮 cron 都是新进程，进程内变量无效 —— 「无次数」「未开始」必须落盘。
COOLDOWN_TTL = 15 * 60


def _cooldown_ok(path, key, ttl=COOLDOWN_TTL):
    data = load_json(path, {})
    ts = data.get(key) if isinstance(data, dict) else None
    return not (isinstance(ts, (int, float)) and time.time() - ts < ttl)


def _mark_cooldown(path, key):
    data = load_json(path, {})
    if not isinstance(data, dict):
        data = {}
    now = time.time()
    data[key] = now
    data = {k: v for k, v in data.items() if isinstance(v, (int, float)) and now - v < 86400}
    save_json(path, data)


def save_activity_debug(act, phone, token):
    """发现新活动时留存服务端原始响应，便于在接口改版后快速定位验证码参数"""
    try:
        r = request("GET", XBK_HOST + "/active/v2/lottery/getLotteryChance",
                    params={"active_code": act["activeCode"]},
                    headers=xbk_headers(token), retries=1)
        raw = r.text[:800]
    except Exception as e:
        raw = "ERR " + str(e)[:150]
    data = load_json(DEBUG_FILE, [])
    if not isinstance(data, list):
        data = []
    data.insert(0, {
        "time": beijing_now().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S"),
        "phone": mask(phone), "getLotteryChance": raw,
        "activity": {k: v for k, v in act.items() if k != "_raw"},
        "raw_goods": act.get("_raw") or {},
    })
    save_json(DEBUG_FILE, data[:20])
    log("已保存活动诊断数据 xbk_activity_debug.json")


def run_lottery(activities, accounts, limit=20, *, run, save):
    """逐账号执行，并将服务端确认的结果保存到当日记录。"""
    stats = {"wins": [], "draws": 0, "errors": run["errors"]}
    done = load_done()
    todo = [a for a in activities if "%s-%s" % (a["liveId"], a["activeCode"]) not in done]
    if not todo:
        log("自动抽奖跳过：本轮没有新活动")
        return stats
    for act in todo:
        # 「活动未开始」15 分钟冷却（跨轮持久化），避免对同一活动反复空撞
        if not _cooldown_ok(NOTSTARTED_FILE, act["activeCode"]):
            log("抽奖跳过: 活动 %s 服务端返回活动未开始，冷却期内约 %d 分钟后重试"
                % (act["activeCode"], COOLDOWN_TTL // 60))
            continue
        first = next((a for a in accounts if a.get("token")), None)
        if first:
            set_device(first["phone"])
            save_activity_debug(act, first["phone"], first["token"])
        for acc in accounts:
            if not acc.get("token"):
                continue
            # X-Device-Id 必须与本账号换取 token 时的设备一致，否则「授权已失效」
            set_device(acc["phone"])
            key = "%s-%s-%s" % (act["liveId"], act["activeCode"], acc["phone"])
            if key in done:
                continue
            # 「无抽奖次数」15 分钟冷却（跨轮持久化），坏消息不必每轮重查
            chance_key = "%s-%s" % (acc["phone"], act["activeCode"])
            if not _cooldown_ok(CHANCE_FILE, chance_key):
                log("抽奖跳过: %s，活动 %s，无抽奖次数（冷却缓存，约 %d 分钟后重查）"
                    % (mask(acc["phone"]), act["activeCode"], COOLDOWN_TTL // 60))
                continue
            try:
                chance = min(get_lottery_chance(acc["token"], act["activeCode"]), limit)
            except Exception as e:
                log("查询抽奖机会失败:", str(e)[:100])
                stats["errors"].append(mask(acc["phone"]) + " 查询机会失败")
                continue
            if chance < 0:
                # 服务端明确说「活动不存在/已结束」：扫描层从商品页猜出的死活动，
                # 直接冷却 15 分钟并跳出账号循环，绝不浪费 80 次攻关请求
                _mark_cooldown(NOTSTARTED_FILE, act["activeCode"])
                log("活动已结束/不存在: %s，本轮跳过，%d 分钟内不再探测"
                    % (act["activeCode"], COOLDOWN_TTL // 60))
                break
            if chance <= 0:
                _mark_cooldown(CHANCE_FILE, chance_key)
                log("抽奖跳过: %s，活动 %s，抽奖次数为0（服务端未发放，通常需先在对应直播间做观看/关注等互动任务）"
                    % (mask(acc["phone"]), act["activeCode"]))
                continue
            # 只在确认有次数后才攻关验证码协议（成功后配方落盘，后续复用）
            if not load_recipe():
                solve_captcha_protocol(acc["token"], act, acc["phone"])
            log("开始抽奖:", mask(acc["phone"]), act["activeCode"], "次数", chance)
            dead = 0
            for _ in range(chance):
                ok, msg = do_lottery(act, acc["token"], acc["phone"])
                if ok:
                    item = run["accounts"][account_key(acc["phone"])]
                    stats["draws"] += 1
                    if add_outcome(item, msg.removeprefix("success: ")):
                        stats["wins"].append(item["name"])
                    save()
                elif msg not in ("机会不足", "活动未开始"):
                    reason = msg if msg in ("重试耗尽", "授权已失效", "抽奖结果未确认", "验证码接口不可用") else "抽奖失败"
                    stats["errors"].append(mask(acc["phone"]) + " " + reason)
                    if reason in ("授权已失效", "抽奖结果未确认"):
                        break
                if msg == "机会不足":
                    break
                if msg == "活动未开始":
                    _mark_cooldown(NOTSTARTED_FILE, act["activeCode"])
                    log("活动未开始: %s，%d 分钟内不再重试（避免空转）"
                        % (act["activeCode"], COOLDOWN_TTL // 60))
                    break
                # 验证码接口整体不可用时快速止损，避免定时任务长时间空转
                dead = dead + 1 if "验证码接口不可用" in msg else 0
                if dead >= 2:
                    log("验证码接口连续不可用，跳过本活动剩余次数")
                    break
                time.sleep(random.uniform(1.5, 3.0))
            done[key] = time.time()
        done["%s-%s" % (act["liveId"], act["activeCode"])] = time.time()
        save_json(DONE_FILE, done)
    return stats


# ---------------------------------------------------------------- 主流程
def run_once():
    now = beijing_now()
    mode = phase(now)
    if mode == "skip":
        log("北京时间", now.strftime("%H:%M"), "不在运行时段，跳过")
        return 0
    return execute_phase(now, mode)


def execute_phase(now, mode, *, test=False):
    day = now.date().isoformat()
    with daily_lock():
        days = read_days(now.date())
        record = days.setdefault(day, {"runs": [], "partial": not days and now.hour > 8})
        # 汇总在解析账号、营业厅登录和直播间请求之前分流。
        if mode == "summary":
            log("北京时间", now.strftime("%H:%M"), "每日汇总模式")
            return deliver(days, day)
        if mode != "normal":
            raise ValueError("未知任务类型")
        if not test:
            yesterday = (now.date() - timedelta(days=1)).isoformat()
            previous = days.get(yesterday)
            if previous and not previous.get("sent_at") and not previous.get("retry_at"):
                previous["retry_at"] = now.isoformat(timespec="seconds")
                log("尝试补发昨日汇总")
                deliver(days, yesterday)
        log("北京时间", now.strftime("%H:%M"), "正常任务模式" + ("（测试）" if test else ""))
        run = {"time": now.strftime("%H:%M:%S"), "test": test, "status": "running",
               "accounts": {}, "rooms": [], "activities": [], "errors": []}
        record["runs"].append(run)
        save = lambda: write_days(days)
        save()
        try:
            run_normal(run, save)
        except Exception as exc:
            log("正常任务异常", type(exc).__name__)
            run["errors"].append("执行异常 " + type(exc).__name__)
        finally:
            run["status"] = "error" if run["errors"] else "ok"
            save()
        if run["errors"]:
            log("异常汇总", dict(Counter(run["errors"])))
            return 1
        log("本轮统计已保存，23 点统一推送")
        return 0


def run_normal(run, save):
    try:
        accounts = parse_accounts()
    except ValueError as exc:
        log("配置错误", exc)
        run["errors"].append("账号配置错误")
        return
    if not accounts:
        run["errors"].append("未找到可用账号")
        return
    log("账号来源:", "TELEFEN_AUTH" if env("TELEFEN_AUTH") else "旧版配置", "账号数:", len(accounts))
    for acc in accounts:
        run["accounts"][account_key(acc["phone"])] = {
            "name": mask(acc["phone"]), "login": False, "draws": 0, "prizes": []}
    ok = ensure_accounts_login(accounts)
    log("星播客登录验证通过: %d/%d" % (max(ok, 0), len(accounts)))
    for acc in accounts:
        item = run["accounts"][account_key(acc["phone"])]
        item["login"] = bool(acc.get("token"))
        if not item["login"]:
            run["errors"].append(item["name"] + " 登录未通过")
    save()
    if ok <= 0:
        if ok < 0:
            run["errors"].append("登录缓存失效")
        return
    first = next(a for a in accounts if a.get("token"))
    set_device(first["phone"])
    token = first["token"]
    refresh_hours = env_int("XBK_REFRESH_HOURS", 2)
    rooms = []
    if refresh_hours > 0 and LIVE_FILE.exists():
        age_h = (time.time() - LIVE_FILE.stat().st_mtime) / 3600
        if age_h <= refresh_hours:
            rooms = load_json(LIVE_FILE, [])
            log("使用直播间缓存: %s 个（%.1f 小时前）" % (len(rooms), age_h))
    if not rooms:
        rooms = load_live_rooms(token, env_int("XBK_PROVINCE", 1), env_int("XBK_MAX_PAGES", 20),
                                errors=run["errors"])
    activities = scan_activities(rooms, token, env_int("XBK_WORKERS", 6), run=run)
    run["activities"] = sorted({a["activeCode"] for a in activities})
    save()
    if not activities:
        log("本轮未发现大转盘活动" if not run["errors"] else "本轮未发现活动，存在异常，详见汇总")
        return
    if not env_bool("XBK_AUTO_LOTTERY", True):
        log("只扫描模式，未抽奖")
        return
    stats = run_lottery(activities, accounts, env_int("XBK_LOTTERY_LIMIT", 20), run=run, save=save)
    log("本轮确认抽奖 %d 次，中奖 %d 次" % (stats["draws"], len(stats["wins"])))



def check_endpoints():
    """无账号的连通性自检，不会使用任何凭据"""
    cases = [
        ("电信登录网关", "GET", LOGIN_HOST + "/", None),
        ("jump（无效ticket）", "GET", XBK_HOST + "/api/auth/jump",
         {"userID": "test", "version": "10.5.0", "type": "room", "l": "renwu"}),
        ("codeToken（无效code）", "POST", XBK_HOST + "/api/auth/userinfo/codeToken", None),
        ("直播间列表（无token）", "GET", XBK_HOST + "/api/room/index/floor",
         {"provinceCode": "01", "pageType": 1, "page": 1, "khd": 1}),
        ("抽奖机会（无token）", "GET", XBK_HOST + "/active/v2/lottery/getLotteryChance",
         {"active_code": "test"}),
        ("验证码图片（无token）", "GET", XBK_HOST + "/api/auth/captcha",
         {"guid": str(uuid.uuid4())}),
    ]
    log("=== 接口自检（无凭据）===")
    bad = 0
    for name, method, url, params in cases:
        try:
            kw = {"headers": {"User-Agent": UA}}
            if params:
                kw["params" if method == "GET" else "json"] = params
            r = SESSION.request(method, url, timeout=12, **kw)
            body = re.sub(r"\s+", " ", r.text[:100])
            log("%-22s HTTP %s  %-28s  %s" % (name, r.status_code,
                                              r.headers.get("Content-Type", "")[:28], body))
            if r.status_code >= 400:
                bad += 1
        except Exception as e:
            log("%-22s 连接失败: %s" % (name, e))
            bad += 1
    if env("XBK_OCR_URL"):
        log("%-22s 外部 OCR: %s" % ("验证码识别", env("XBK_OCR_URL")))
    else:
        log("%-22s 本地 ddddocr %s，专用模型 %s" % (
            "验证码识别", "OK" if ocr_available() else "缺失",
            OCR_ONNX.name if OCR_ONNX.exists() else "缺失"))
        if not ocr_available():
            bad += 1
    log("=== 自检结束，%d 项异常 ===" % bad)
    return 0 if bad == 0 else 1


def ocr_test():
    """登录后实测取一张验证码并本地识别，不执行抽奖，便于诊断接口变化"""
    accounts = parse_accounts()
    if not accounts:
        log("未找到账号，无法测试")
        return 1
    if not ensure_accounts_login(accounts):
        log("登录失败")
        return 1
    token = next((a["token"] for a in accounts if a.get("token")), "")
    try:
        guid, img = fetch_captcha(token)
    except Exception as e:
        log("取验证码失败:", e)
        return 1
    log("验证码图片获取成功: guid=%s, %d 字节" % (guid, len(img)))
    (BASE_DIR / "_captcha_last.png").write_bytes(img)
    if not ocr_available():
        log("本地 OCR 不可用，跳过识别")
        return 1
    text = builtin_ocr(img)
    log("本地识别结果: %r" % text)
    try:
        log("算式结果: %s" % parse_captcha_formula(text))
    except Exception as e:
        log("算式解析失败:", e)
        return 1
    return 0


def solve_test(budget):
    """带真实登录态演练自动攻关：只探测、不抽奖、不写配方、不推送"""
    accounts = parse_accounts()
    ensure_accounts_login(accounts)
    acc = next((a for a in accounts if a.get("token")), None)
    if not acc:
        log("登录失败，无法演练攻关")
        return 1
    act = {
        "liveId": "19528", "activeCode": "20210730UfzPdLm2hF6Xzmd9RC",
        "liveName": "攻关演练", "goodsName": "", "_raw": {},
    }
    rec = solve_captcha_protocol(acc["token"], act, acc["phone"], budget=budget, dry=True)
    if rec:
        log("演练命中配方：%s" % json.dumps(rec, ensure_ascii=False)[:400])
    else:
        log("演练结束：未命中（当前服务端仍返回参数缺失，符合预期）")
    return 0


def _fake_tok():
    """合法 base64 的假令牌：t_decrypt 只做 base64 + 异或，与长度无关。"""
    return base64.b64encode(b"x" * 48).decode()


def _offline_solver_drill():
    """离线演练自愈逻辑：假响应替换网络层，验证「命中配方」和「未命中」两条路径"""
    global _SOLVE_THIS_RUN
    orig = (SESSION.request, requests.get, time.sleep, _SOLVE_THIS_RUN)
    counter = {"n": 0, "hit_at": 2}

    class FakeResp:
        def __init__(self, content, ctype="application/json", status=200):
            self.content = content
            self.text = content.decode("utf-8", "ignore")
            self.status_code = status
            self.headers = {"Content-Type": ctype}

    json_err = '{"code":-1100,"msg":"参数缺失"}'.encode("utf-8")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 40

    def fake_request(method, url, **kw):
        counter["n"] += 1
        if counter["hit_at"] and counter["n"] >= counter["hit_at"]:
            return FakeResp(png, "image/png")
        return FakeResp(json_err)

    try:
        SESSION.request = fake_request
        requests.get = lambda *a, **k: FakeResp(b"", "text/html", 404)
        time.sleep = lambda *_a, **_k: None
        act = {"liveId": "L1", "activeCode": "AC_TEST_1234",
               "liveName": "演练", "goodsName": "", "_raw": {}}

        _SOLVE_THIS_RUN = False
        rec = solve_captcha_protocol(_fake_tok(), act, "13800138000", budget=10, dry=True)
        # 契约：配方参数被模板化、且能用新活动的上下文重新渲染出来
        rendered = _render_tpl((rec or {}).get("params") or {},
                               {"guid": "NEW-GUID", "active_code": "NEWCODE"}) if rec else {}
        hit_ok = (bool(rec) and len(rec.get("params") or {}) > 3
                  and rec["params"].get("guid") == "{guid}"
                  and rendered.get("guid") == "NEW-GUID"
                  and any("{active_code}" in str(v) for v in rec["params"].values()))

        counter["n"], counter["hit_at"] = 0, 0
        _SOLVE_THIS_RUN = False
        rec2 = solve_captcha_protocol(_fake_tok(), act, "13800138000", budget=10, dry=True)
        miss_ok = rec2 is None and counter["n"] >= 11
        return hit_ok, miss_ok, counter["n"]
    finally:
        SESSION.request, requests.get, time.sleep, _SOLVE_THIS_RUN = orig


def selftest():
    log("=== 离线自检 ===")
    ok = True

    def check(name, got, expect):
        nonlocal ok
        good = got == expect
        ok = ok and good
        log("%-28s %s  %s" % (name, "OK" if good else "FAIL", "" if good else "got=%r want=%r" % (got, expect)))

    check("3DES 加密对齐 crypto-js",
          des3_encrypt_hex("testUserId"), "a0ae5c5d3e13fa4672bee6e373b06841")
    check("3DES 加解密往返", des3_decrypt_hex(des3_encrypt_hex("hello世界")), "hello世界")
    check("手机号编码", encoded_phone("13801234589"), "35:234567:;")
    check("RSA 密文长度", len(base64.b64decode(rsa_encrypt_b64(RSA_API_PUB, "abc"))), 128)
    # PKCS1_v1_5 每次填充随机，只校验分块数量
    check("分块RSA 短文本单块", len(base64.b64decode(
        rsa_encrypt_long_b64(RSA_API_PUB, "abc"))), 128)
    check("分块RSA 960字节分10块", len(base64.b64decode(
        rsa_encrypt_long_b64(RSA_API_PUB, "a" * 960))), 1280)
    for raw, want in [("18+21=", 39), ("9x3", 27), ("50-8", 42), ("30", 30),
                      ("12 ÷ 4", 3), ("7*6＝", 42), ('{"code":200,"data":"8+9="}', 17)]:
        check("验证码解析 %r" % raw, parse_captcha_formula(raw), want)
    sample = "测试#13800138000#pwd&1@##13.1.0#channel38#Test A##" + plus2("0123456789abcdef")
    rows = parse_telefen(sample + "&" + sample.replace("13800138000", "13900139000"))
    check("青龙账号解析", [(a["phone"], a["password"]) for a in rows],
          [("13800138000", "pwd&1@"), ("13900139000", "pwd&1@")])
    check("青龙设备解析", (rows[0]["clientType"], rows[0]["androidId"]),
          ("#13.1.0#channel38#Test A#", "0123456789abcdef"))
    check("掩码", mask("13800138000"), "138****8000")
    try:
        hit_ok, miss_ok, drill_calls = _offline_solver_drill()
        check("自动攻关-命中并模板化", hit_ok, True)
        check("自动攻关-失败不误报", miss_ok, True)
        log("自动攻关离线演练请求数: %d" % drill_calls)
    except Exception as e:
        check("自动攻关离线演练", False, True)
        log("自动攻关演练异常:", str(e)[:160])
    check("本地OCR模型就绪", ocr_available(), True)
    if ocr_available():
        try:
            from PIL import Image, ImageDraw
            buf = __import__("io").BytesIO()
            im = Image.new("RGB", (130, 64), "white")
            ImageDraw.Draw(im).text((8, 20), "48+6=", fill="black")
            im.save(buf, format="PNG")
            out = builtin_ocr(buf.getvalue())
            check("本地OCR推理可用", isinstance(out, str) and len(out) > 0, True)
            log("本地OCR合成算式识别结果: %r（合成字体与官方不同，仅验证推理链路）" % out)
        except Exception as e:
            check("本地OCR推理可用", False, True)
            log("本地OCR推理异常:", str(e)[:120])
    log("=== 自检 %s ===" % ("通过" if ok else "有失败项"))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="电信星播客大转盘扫描（青龙 Python 版）")
    ap.add_argument("--check", action="store_true", help="只做无账号接口自检")
    ap.add_argument("--selftest", action="store_true", help="离线自检，不联网")
    ap.add_argument("--ocr-test", action="store_true", help="登录实测验证码获取与本地识别，不抽奖")
    ap.add_argument("--solve-test", action="store_true", help="演练自动攻关（只探测、不抽奖、不写盘）")
    ap.add_argument("--budget", type=int, default=20, help="演练/攻关的最大请求数，默认 20")
    ap.add_argument("--show-device", action="store_true", help="打印各账号派生的设备指纹与缓存状态")
    ap.add_argument("--loop", action="store_true", help="常驻循环，每 30 分钟一次")
    ap.add_argument("--sms", action="store_true", help="全程短信登录：发送验证码")
    ap.add_argument("--sms-code", metavar="CODE", help="提交短信验证码换取 token（配合 --sms 使用）")
    ap.add_argument("--sms-phone", metavar="PHONE", help="短信登录手机号（默认优先取 TELEFEN_AUTH）")
    args = ap.parse_args()

    if args.sms or args.sms_code:
        phone = args.sms_phone or (parse_accounts()[0]["phone"] if parse_accounts() else "")
        if not phone:
            log("缺少手机号：用 --sms-phone 指定")
            return 1
        set_device(phone)
        if args.sms:
            if not sms_send_code(phone):
                return 1
            print("\n下一步：python3 xbk_full.py --sms-code <6位验证码> --sms-phone %s" % phone)
            return 0
        token, uc, jump = sms_login_code(phone, args.sms_code)
        if token:
            # 立即验证 token 是否真的可用（device_id 不匹配会表现为「授权已失效」）
            ok = False
            try:
                r = request("POST", XBK_HOST + "/api/auth/userinfo/getUserInfo",
                            data=json.dumps({}), headers=auth_headers(token, DEVICE_ID))
                ok = jbody(r).get("code") == 0
            except Exception as e:
                print("验证请求异常: %s" % str(e)[:100])
            if not ok:
                print("\nTOKEN_BAD device_id=%s" % DEVICE_ID)
                print("新 token 立即验证失败（授权已失效）。")
                print("可能原因：设备指纹已变更，或该 token 被风控作废。")
                print("先确认设备标识：python3 xbk_full.py --show-device")
                return 3
            cache = load_json(CACHE_FILE, {})
            if not isinstance(cache, dict):
                cache = {}
            prev = cache.get(phone) if isinstance(cache.get(phone), dict) else {}
            cache[phone] = {"token": token, "usercode": uc, "device_id": DEVICE_ID,
                            "uid": prev.get("uid", "")}
            save_json(CACHE_FILE, cache)
            print("\nTOKEN_OK len=%d device_id=%s" % (len(token), DEVICE_ID))
            return 0
        print("\nNEED_BROWSER usercode=%s" % uc)
        if jump:
            print("JUMP_URL=%s" % jump)
        return 2

    if args.show_device:
        accs = parse_accounts()
        if not accs:
            print("未配置 TELEFEN_AUTH 或 chinaTelecomAccount")
        cache = load_json(CACHE_FILE, {})
        for a in accs:
            set_device(a["phone"])
            info = cache.get(a["phone"]) or {}
            print("%s  设备=%s  缓存token=%s  缓存设备=%s" % (
                mask(a["phone"]), DEVICE_ID,
                "有" if info.get("token") else "无", info.get("device_id") or "-"))
        return 0

    if args.selftest:
        return selftest()
    if args.check:
        return check_endpoints()
    if args.solve_test:
        return solve_test(args.budget)
    if args.ocr_test:
        return ocr_test()

    if not args.loop:
        try:
            return run_once()
        except Exception as e:
            log("运行异常", type(e).__name__)
            return 1

    log("常驻模式启动，每 30 分钟执行一次（Ctrl+C 退出）")
    while True:
        try:
            run_once()
        except Exception as e:
            log("本轮异常:", type(e).__name__)
        time.sleep(1800)


if __name__ == "__main__":
    sys.exit(main())
