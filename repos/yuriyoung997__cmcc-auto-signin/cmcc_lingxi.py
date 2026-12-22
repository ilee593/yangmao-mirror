#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations  # Python 3.9 兼容：PEP604 注解

"""
灵犀福利官每日打卡（cmcc_sign.py 的可选扩展）
================================================

链路（2026-12-13 抓包实证）：

  1. 复用 cmcc_sign.exchange_session() 的 QWHD 会话；
  2. POST /api/nguac/model/sso/jsession
     body {jsessionid, uid, comment, path, ticketId}
     → bean.authCode（灵犀聊天用的 authtoken）
  3. POST h.app.coc.10086.cn/lingxi/api/v1/chat
     header authtoken: authCode；body msg="灵犀福利官"
     → SSE 里 <card>{...}</card>，cardslots[0].rtnText 带当天的 lingxi_sign_token
  4. POST /qwhdhub/api/diyLxWelfareOfficer/diyFinishClockIn
     body {lxParam: lingxi_sign_token, channelName}

token 每天变，不能写进配置；channelName 也随当天活动变（2026-12-13 是
SUNDAY_ACTIVITY）。内置只登记了已知的映射，新的活动日可以在策略包的
lingxi.channels 里补（卡片 topText → channelName），不用重新发 exe。

拿不到卡片、拿不到 token、channel 不认识都只记一行，不影响主签到。
"""

import argparse
import hashlib
import json
import logging
import re
import secrets
import shutil
import string
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests

import region
from cmcc_session import jsessionid_of
from cmcc_sign import (BASE, USER_AGENT, Config, LegacyTLSAdapter,
                       exchange_session)
from common import app_base, atomic_write_json, setup_utf8

log = logging.getLogger("cmcc_sign")

JSESSION_PATH = "/api/nguac/model/sso/jsession"
CHAT_URL = "https://h.app.coc.10086.cn/lingxi/api/v1/chat"
CLOCK_PATH = "/qwhdhub/api/diyLxWelfareOfficer/diyFinishClockIn"
CHAT_ORIGIN = "https://h.app.coc.10086.cn"

# 已知活动日的频道名。新活动日优先看策略包 lingxi.channels，其次看这里。
# 2026-12-22 实测：频道名按当天星期命名（周二 = TUESDAY_ACTIVITY），
# 卡片 topText 会随当天活动变（周日是「追剧视频日」，周二「签到有礼」），
# 认不出时按北京时间当天星期兜底。
CHANNELS = {
    "追剧视频日": "SUNDAY_ACTIVITY",
}
PAGE_CHANNELS = {
    "1126082530": "SUNDAY_ACTIVITY",
}
_WEEKDAY_ACTIVITY = (
    "MONDAY_ACTIVITY", "TUESDAY_ACTIVITY", "WEDNESDAY_ACTIVITY",
    "THURSDAY_ACTIVITY", "FRIDAY_ACTIVITY", "SATURDAY_ACTIVITY",
    "SUNDAY_ACTIVITY",
)


def _weekday_channel(day=None) -> str:
    """当天星期对应的 channelName（北京时间）。"""
    if day is None:
        try:
            import strategy
            day = strategy.today_cn()
        except Exception:       # noqa: BLE001
            day = datetime.now().date()
    return _WEEKDAY_ACTIVITY[day.weekday()]


def _uid_from_cookie(cookie: str) -> str:
    """从 app_token（一整串 Cookie）里取 UID。"""
    m = re.search(r"(?:^|;\s*)UID=([^;]+)", cookie or "")
    return m.group(1).strip() if m else ""


def _pack_channels() -> dict:
    """策略包里登记的卡片频道映射；没配包 / 包坏了都返回空。"""
    try:
        import strategy
        value = strategy.param("lingxi", "channels", {})
    except Exception:       # noqa: BLE001  策略包问题不能拖垮打卡
        return {}
    return value if isinstance(value, dict) else {}


def _channel_for(card: dict, override: str = "") -> str:
    """按 显式覆盖 → 策略包 → 内置 的顺序找 channelName；找不到返回空串。"""
    if override:
        return override
    pack = _pack_channels()
    top = str(card.get("top") or "")
    page = str(card.get("page_id") or "")
    return (str(pack.get(top) or "") or str(pack.get(page) or "")
            or CHANNELS.get(top, "") or PAGE_CHANNELS.get(page, "")
            or _weekday_channel())


def _auth_code(s: requests.Session, uid: str, jsessionid: str,
               ticket: str = "SuZhou") -> str:
    """用 QWHD 会话换灵犀聊天的 authCode；ticketId 跟 App 会话的 ticketID 走。"""
    body = {"jsessionid": jsessionid, "uid": uid, "comment": "SessionServer-unity",
            "path": "/", "ticketId": ticket or "SuZhou"}
    try:
        r = s.post(BASE + JSESSION_PATH, data=json.dumps(body), timeout=30, headers={
            "accept": "*/*",
            "content-type": "text/plain",
            "origin": CHAT_ORIGIN,
            "referer": CHAT_ORIGIN + "/",
            "user-agent": USER_AGENT,
        })
        data = r.json()
    except (ValueError, requests.RequestException) as e:
        log.warning("[灵犀] jsession 失败: %s", e)
        return ""
    if str(data.get("rtnCode") or "") != "0":
        log.warning("[灵犀] jsession 返回 %s %s", data.get("rtnCode"), data.get("rtnMsg"))
        return ""
    return str((data.get("bean") or {}).get("authCode") or "")


_ALNUM = string.ascii_letters + string.digits


def _rand_id(n: int) -> str:
    return "".join(secrets.choice(_ALNUM) for _ in range(n))


def _chat_body(jsessionid: str, msg: str = "灵犀福利官") -> dict:
    """灵犀聊天请求体；字段按 2026-12-13 HAR 还原。"""
    page = "https://wx.10086.cn/website/largemodel/h5new/assistant/index.html"
    return {
        "sessionId": _rand_id(32),
        "msg": msg,
        "type": "2",
        "requestId": _rand_id(16),
        "tokenId": jsessionid,
        "extInfo": {
            "callId": "lingxi" + _rand_id(28),
            "device": {"netType": "", "osType": "ios",
                       "appVersion": "12.5.9", "phoneBrand": "apple"},
            "scene": {
                "brand": "iPhone",
                "initPageUrl": page,
                "latestPageUrl": page,
                "pageTitle": "灵犀",
                "pageType": "1",
                "ext": {"entranceType": "前置触点-tab", "messageType": "floattab"},
            },
            "productExplain": [], "orderExplain": [], "location": {},
            "uiState": "FullScreen", "evaluateStatus": "", "evaluateLastTime": "",
        },
        "videoEnabled": False,
        "inputType": "CardTouch",
    }


def _chat(auth: str, jsessionid: str, msg: str = "灵犀福利官",
          body: dict | None = None) -> str:
    """调灵犀聊天，返回 SSE 原文；失败返回空串。"""
    if not auth:
        return ""
    cs = requests.Session()
    cs.trust_env = False
    cs.mount("https://", LegacyTLSAdapter())
    try:
        r = cs.post(CHAT_URL, json=body or _chat_body(jsessionid, msg), timeout=(10, 20),
                    stream=True, headers={
                        "accept": "text/event-stream",
                        "authtoken": auth,
                        "sdkappkey": "zgydAppSDK",
                        "origin": BASE,
                        "referer": BASE + "/",
                        "content-type": "application/json",
                        "user-agent": USER_AGENT,
                    })
        if r.status_code != 200:
            log.warning("[灵犀] 聊天返回 HTTP %s: %s", r.status_code, r.text[:200])
            return r.text
        # 聊天是 SSE，服务端可能一直不关连接；读到卡片或足够多行就主动断开。
        lines: list[str] = []
        try:
            for raw in r.iter_lines():
                if raw is None:
                    continue
                lines.append(raw.decode("utf-8", "replace"))
                if "</card>" in lines[-1] or len(lines) >= 200:
                    break
        finally:
            r.close()
        return "\n".join(lines)
    except requests.RequestException as e:
        log.warning("[灵犀] 聊天请求失败: %s", e)
        return ""


def _sse_objects(text: str):
    """逐行解析 SSE/NDJSON；兼容 data: 前缀。"""
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("data:"):
            line = line[5:].strip()
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            yield obj


def _page_id(url: str) -> str:
    path = urlsplit(url).path or ""
    return path.rstrip("/").rsplit("/", 1)[-1]


def extract_cards(text: str) -> list[dict]:
    """从灵犀 SSE 里提取活动卡片；每张卡片带 token 和活动页 id。"""
    out: list[dict] = []
    seen: set[str] = set()
    for obj in _sse_objects(text):
        data = obj.get("data") or {}
        if not isinstance(data, dict) or data.get("type") != "Txt":
            continue
        content = str(data.get("content") or "")
        m = re.search(r"<card>(\{.*?\})</card>", content, re.S)
        if not m:
            continue
        try:
            card = json.loads(m.group(1))
        except ValueError:
            continue
        for slot in ((card.get("data") or {}).get("cardslots") or []):
            rtn = str(slot.get("rtnText") or "")
            token = (parse_qs(urlsplit(rtn).query).get("lingxi_sign_token") or [""])[0]
            if not rtn or not token or token in seen:
                continue
            seen.add(token)
            out.append({
                "name": str(slot.get("cardName") or ""),
                "top": str(slot.get("topText") or ""),
                "desc": str(slot.get("descriptionText") or ""),
                "url": rtn,
                "token": token,
                "page_id": _page_id(rtn),
            })
    return out


def _clock_in(s: requests.Session, card: dict, channel: str) -> dict:
    """打卡；返回接口 JSON（失败也按结构返回）。"""
    try:
        r = s.post(BASE + CLOCK_PATH,
                   json={"lxParam": card["token"], "channelName": channel},
                   timeout=30, headers={
                       "accept": "*/*",
                       "content-type": "application/json;charset=UTF-8",
                       "origin": BASE,
                       "referer": card["url"],
                       "login-check": "1",
                       "x-requested-with": "XMLHttpRequest",
                   })
        return r.json()
    except ValueError:
        return {"code": f"HTTP_{getattr(r, 'status_code', 0)}", "msg": "响应非 JSON"}
    except requests.RequestException as e:
        return {"code": "NETWORK_ERROR", "msg": str(e)}


def _fix_text(text: str) -> str:
    """HAR 里的请求体/响应体常按 Latin-1 存了 UTF-8 字节，这里还原。"""
    try:
        return str(text).encode("latin1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return str(text)


def _header_value(req: dict, name: str) -> str:
    for h in req.get("headers") or []:
        if str(h.get("name") or "").lower() == name.lower():
            return str(h.get("value") or "")
    return ""


def _cookie_value(cookie: str, name: str) -> str:
    m = re.search(rf"(?:^|;\s*){re.escape(name)}=([^;]+)", cookie or "")
    return m.group(1).strip() if m else ""


def _entry_body(entry: dict) -> dict:
    raw = str(((entry.get("request") or {}).get("postData") or {}).get("text") or "")
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _entry_text(entry: dict) -> str:
    return _fix_text(str(((entry.get("response") or {}).get("content") or {}).get("text") or ""))


def extract_har(path: str) -> dict:
    """从一份 HAR 里把灵犀打卡需要的参数一次取全。

    返回 app_token / QWHD_SESSION_TOKEN / jsession 的 uid+jsessionid /
    chat 的 authtoken / 卡片 token / channelName / 手机尾号。
    不联网，不打印凭据。
    """
    with open(path, encoding="utf-8") as f:
        har = json.load(f)
    entries = ((har.get("log") or {}).get("entries") or [])
    out = {
        "app_token": "", "app_session": "", "qwqd_session": "", "app_jsid": "", "uid": "",
        "ticket": "", "auth": "", "token_id": "", "session_id": "",
        "lx_param": "", "channel": "", "referer": "", "card": None,
        "phone_tail": "",
    }
    for e in entries:
        req = e.get("request") or {}
        path_ = urlsplit(str(req.get("url") or "")).path or ""
        cookie = _header_value(req, "cookie")
        body = _entry_body(e)
        text = _entry_text(e)

        if path_.endswith("/qwhdsso/appTokenLogin"):
            out["app_token"] = str(body.get("token") or "") or out["app_token"]
        elif path_.endswith("/diyFinishClockIn"):
            out["lx_param"] = str(body.get("lxParam") or "") or out["lx_param"]
            out["channel"] = str(body.get("channelName") or "") or out["channel"]
            out["referer"] = _header_value(req, "referer") or out["referer"]
            out["qwqd_session"] = (_cookie_value(cookie, "QWHD_SESSION_TOKEN")
                                   or out["qwqd_session"])
        elif path_.endswith("/lingxi/api/v1/chat"):
            if _fix_text(str(body.get("msg") or "")) == "灵犀福利官":
                out["token_id"] = str(body.get("tokenId") or "") or out["token_id"]
                out["session_id"] = str(body.get("sessionId") or "") or out["session_id"]
                out["auth"] = _header_value(req, "authtoken") or out["auth"]
                out["chat_body"] = body
                cards = extract_cards(text)
                if cards and not out["card"]:
                    out["card"] = cards[0]
        elif path_.endswith("/jsession"):
            out["jsessionid"] = str(body.get("jsessionid") or "") or out.get("jsessionid", "")
            out["uid"] = str(body.get("uid") or "") or out["uid"]
            try:
                d = json.loads(text)
            except ValueError:
                d = {}
            auth = str((d.get("bean") or {}).get("authCode") or "")
            out["auth"] = auth or out["auth"]
        elif path_.endswith("/checkIsValid"):
            out["app_jsid"] = _cookie_value(cookie, "JSESSIONID") or out["app_jsid"]
            out["uid"] = _cookie_value(cookie, "UID") or out["uid"]
            out["ticket"] = _cookie_value(cookie, "ticketID") or out["ticket"]
            if "JSESSIONID=" in cookie and "UID=" in cookie:
                out["app_session"] = cookie or out["app_session"]
        elif path_.endswith("/mark/user/info") or path_.endswith("/qwhdhub/user/info"):
            try:
                d = json.loads(text).get("data") or {}
            except ValueError:
                d = {}
            m = re.search(r"(\d{4})$", str(d.get("nickName") or ""))
            if m:
                out["phone_tail"] = m.group(1)

        if not out["qwqd_session"]:
            out["qwqd_session"] = _cookie_value(cookie, "QWHD_SESSION_TOKEN")
    return out


def _session_from_cookie(token: str) -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.mount("https://", LegacyTLSAdapter())
    s.cookies.set("QWHD_SESSION_TOKEN", token, domain="wx.10086.cn", path="/")
    s.cookies.set("qwhd_center_router", "ly", domain="wx.10086.cn", path="/")
    return s


def save_app_session(config_path: str, cookie: str) -> str:
    """把 HAR 里的 App 会话 Cookie 写进账号配置的 app_token（先备份）。

    注意：appTokenLogin 请求体里的 token 是一次性的；checkIsValid 的
    JSESSIONID/UID/ticketID Cookie 才是可复用的 App 会话，会话续期也用它。
    """
    if not cookie or "JSESSIONID=" not in cookie or "UID=" not in cookie:
        return "HAR 里没有 App 会话 Cookie（需要 SessionServer 的 checkIsValid 请求）"
    path = Path(config_path)
    if not path.exists():
        return f"配置文件不存在：{config_path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"读取配置失败：{e}"
    data["app_token"] = cookie
    backup = path.with_suffix(path.suffix + ".bak")
    try:
        shutil.copy(path, backup)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        return f"写入配置失败：{e}"
    return f"已把 App 会话写入 {config_path}（备份 {backup.name}）"


def run_from_har(path: str, dry_run: bool = False, channel: str = "",
                 config_path: str = "") -> list[str]:
    """一份 HAR 直接重放灵犀打卡：不需要 app_token / jsession / 聊天。

    HAR 里最好同时有 diyFinishClockIn（最稳）或灵犀 chat 的卡片。
    不传 config_path 时用 HAR 里的 QWHD 会话（约 30 分钟）；传了就用
    该账号配置重新 exchange_session（App 会话已续期时可随时跑）。
    """
    info = extract_har(path)
    card = info.get("card") or {}
    lx = info["lx_param"] or str(card.get("token") or "")
    ch = channel or info["channel"] or _channel_for(card, channel)
    if not lx:
        return ["灵犀福利官(HAR): 没找到 lingxi_sign_token / lxParam（HAR 里没有灵犀卡片或打卡请求）"]
    if not ch:
        return ["灵犀福利官(HAR): 没找到 channelName；请用 --channel 指定，或在策略包 lingxi.channels 里补"]

    if config_path:
        try:
            cfg = Config(config_path)
            s, _referer = exchange_session(cfg)
        except Exception as e:  # noqa: BLE001
            return [f"灵犀福利官(HAR): 会话建立失败 {e}"]
    else:
        if not info["qwqd_session"]:
            return ["灵犀福利官(HAR): 没找到 QWHD_SESSION_TOKEN（需要带 wx.10086.cn 请求的 HAR）"]
        s = _session_from_cookie(info["qwqd_session"])

    url = info["referer"] or str(card.get("url") or "")
    head = f"灵犀福利官(HAR): 卡片「{card.get('top') or card.get('name') or '?'}」"
    if dry_run:
        return [f"{head}，token {len(lx)} 字，channel {ch}（dry-run，不打卡）"]

    r = _clock_in(s, {"token": lx, "url": url}, ch)
    if str(r.get("code") or "") == "SUCCESS":
        return [f"{head}，打卡成功"]
    if "今日已打卡" in str(r.get("msg") or ""):
        return [f"{head}，今日已打卡"]
    return [f"{head}，打卡失败 {r.get('code')} {r.get('msg')}"]


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _account_identity(config_path: str, cfg: Config | None = None) -> str:
    """返回用于缓存隔离的账号标识，不把手机号明文放进文件名。"""
    phone = str(getattr(cfg, "phone", "") or "").strip() if cfg is not None else ""
    if re.fullmatch(r"1\d{10}", phone):
        return f"phone:{phone}"
    if config_path:
        try:
            return f"config:{Path(config_path).resolve()}"
        except (OSError, ValueError):
            return f"config:{config_path}"
    return ""


def _token_state_key(identity: str) -> str:
    """用完整账号标识生成稳定哈希，避免手机号后四位碰撞。"""
    return hashlib.sha256(f"cmcc-lingxi-token\0{identity}".encode("utf-8")).hexdigest()[:32]


def _token_state_file(identity: str) -> Path:
    return app_base() / "gui_data" / f"lingxi_token_{_token_state_key(identity)}.json"


def save_token_state(config_path: str, info: dict) -> str:
    """把 HAR 里当天的 token 缓存到 gui_data，供当天后续自动打卡使用。

    缓存按完整手机号（或配置文件绝对路径兜底）隔离，不再按手机号后四位隔离，
    避免两个账号尾号相同而互相使用 token。
    """
    try:
        cfg = Config(config_path)
        identity = _account_identity(config_path, cfg)
    except Exception:  # noqa: BLE001
        identity = _account_identity(config_path)
    card = info.get("card") or {}
    token = info.get("lx_param") or str(card.get("token") or "")
    channel = info.get("channel") or _channel_for(card)
    referer = info.get("referer") or str(card.get("url") or "")
    if not identity or not token or not channel:
        return "token 缓存未写入：缺少账号标识 / token / channel"
    path = _token_state_file(identity)
    account_key = _token_state_key(identity)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {"date": _today_str(), "account_key": account_key,
                                 "token": token, "channel": channel, "referer": referer,
                                 "saved_at": time.time()})
    except OSError as e:
        return f"token 缓存写入失败：{e}"
    return f"已保存今日 token（账号隔离缓存，channel {channel}）"


def load_token_state(config_path: str) -> dict | None:
    """读当天且属于当前账号的缓存 token；不是今天或没有就返回 None。"""
    try:
        cfg = Config(config_path)
        identity = _account_identity(config_path, cfg)
    except Exception:  # noqa: BLE001
        identity = _account_identity(config_path)
    if not identity:
        return None
    account_key = _token_state_key(identity)
    try:
        data = json.loads(_token_state_file(identity).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict) or data.get("account_key") != account_key
            or data.get("date") != _today_str()):
        return None
    return data if data.get("token") else None


def run_lingxi(cfg: Config, dry_run: bool = False, channel: str = "",
               s: requests.Session | None = None, referer: str = "") -> list[str]:
    """跑一次灵犀福利官打卡；返回结果行（不抛业务异常）。"""
    why = region.offline("lingxi")
    if why:
        return [f"灵犀福利官: {why}"]

    if s is None:
        s, referer = exchange_session(cfg)

    cached = load_token_state(getattr(cfg, "config_path", "") or "")
    if cached:
        card = {"top": "今日缓存", "name": "", "page_id": "",
                "token": str(cached.get("token") or ""),
                "url": str(cached.get("referer") or "")}
        ch = channel or str(cached.get("channel") or "") or _channel_for(card)
        if ch:
            if dry_run:
                return [f"灵犀福利官: 今日 token 已缓存，token {len(card['token'])} 字，"
                        f"channel {ch}（dry-run，不打卡）"]
            r = _clock_in(s, card, ch)
            if str(r.get("code") or "") == "SUCCESS":
                return ["灵犀福利官: 打卡成功（今日缓存 token）"]
            if "今日已打卡" in str(r.get("msg") or ""):
                return ["灵犀福利官: 今日已打卡（今日缓存 token）"]
            return [f"灵犀福利官: 缓存 token 打卡失败 {r.get('code')} {r.get('msg')}"]

    uid = _uid_from_cookie(getattr(cfg, "app_token", "")) or getattr(cfg, "voucher_uid", "")
    if not uid:
        return ["灵犀福利官: 缺少 UID（app_token 里没有 UID，无法换灵犀会话）"]

    # jsessionid 优先用 app_token 里 App 的 JSESSIONID（HAR 里就是这个），
    # 配置没带或服务端不认时再用一个随机 UUID 兜底。
    jsids = []
    app_jsid = jsessionid_of(getattr(cfg, "app_token", ""))
    if app_jsid:
        jsids.append(app_jsid)
    jsids.append(str(uuid.uuid4()))
    m = re.search(r"(?:^|;\s*)ticketID=([^;]+)", getattr(cfg, "app_token", "") or "")
    ticket = m.group(1).strip() if m else ""

    auth = ""
    jsessionid = jsids[0]
    for jsid in jsids:
        auth = _auth_code(s, uid, jsid, ticket)
        if auth:
            jsessionid = jsid
            break
    if not auth:
        return ["灵犀福利官: jsession 未返回 authCode（QWHD 会话可能已过期）"]

    text = _chat(auth, jsessionid)
    cards = extract_cards(text)
    if not cards:
        # 今日已打卡时灵犀只回「您已完成今日**签到有礼**打卡」，不再发卡片
        if "已完成今日" in text and "打卡" in text:
            return ["灵犀福利官: 今日已打卡"]
        return ["灵犀福利官: 未拿到今日卡片（灵犀可能没返回活动入口）"]

    card = next((c for c in cards if _channel_for(c, channel)), cards[0])
    ch = _channel_for(card, channel)
    head = f"灵犀福利官: 卡片「{card['top'] or card['name']}」"
    if not ch:
        return [f"{head}，还没有对应的 channelName；请在策略包 lingxi.channels 里补上"]
    if dry_run:
        return [f"{head}，[dry-run] token {len(card['token'])} 字，channel {ch}"]

    r = _clock_in(s, card, ch)
    if str(r.get("code") or "") == "SUCCESS":
        return [f"{head}，打卡成功"]
    return [f"{head}，打卡失败 {r.get('code')} {r.get('msg')}"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="灵犀福利官每日打卡")
    ap.add_argument("--config", default=None, help="配置文件路径（默认 config.json）")
    ap.add_argument("--har", default="", help="从一份包含灵犀打卡的 HAR 里直接取参数并重放")
    ap.add_argument("--save-config", action="store_true",
                    help="配合 --har：把 HAR 里的 App 会话 Cookie 写入 --config 的 app_token")
    ap.add_argument("--dry-run", action="store_true", help="只取卡片，不打卡")
    ap.add_argument("--channel", default="", help="覆盖卡片频道名（一般不用）")
    ap.add_argument("--debug", action="store_true", help="失败时打印完整调用栈")
    args = ap.parse_args(argv)

    setup_utf8()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")

    if args.har:
        try:
            if args.save_config:
                if not args.config:
                    log.error("--save-config 需要同时指定 --config（要写入的账号配置）")
                    return 1
                info = extract_har(args.har)
                print(save_app_session(args.config, info.get("app_session", "")))
                print(save_token_state(args.config, info))
            lines = run_from_har(args.har, args.dry_run, channel=args.channel,
                                 config_path=args.config or "")
        except Exception as e:  # noqa: BLE001
            if args.debug:
                log.exception("HAR 解析失败: %s", e)
            else:
                log.error("HAR 解析失败: %s", e)
            return 1
        for line in lines:
            print(line)
        ok = any(("成功" in line or "已打卡" in line or "dry-run" in line) for line in lines)
        return 0 if ok else 1

    cfg = Config(args.config or "config.json")
    if err := cfg.validate():
        log.error("%s", err)
        return 1
    try:
        lines = run_lingxi(cfg, args.dry_run, channel=args.channel)
    except Exception as e:  # noqa: BLE001
        if args.debug:
            log.exception("灵犀打卡失败: %s", e)
        else:
            log.error("灵犀打卡失败: %s", e)
        return 1
    for line in lines:
        print(line)
    ok = any(("成功" in line or "已打卡" in line or "dry-run" in line) for line in lines)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
