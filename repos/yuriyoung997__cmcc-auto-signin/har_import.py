"""
har_import.py —— 从 HAR 里提取 qwhdhub app_token、BASS Bearer token 与全球通 access_token，写回配置

设计要点：
  · qwhdhub 的 token 来自 appTokenLogin 请求体（JSESSIONID=..; UID=..; ticketID=..），
    手机号从 userCheckId（十六进制）反解，反解失败时在请求体里正则兜底。
  · BASS 的 token 来自任意 wap.fj.10086.cn / app.fmcc.com.cn 请求的 Authorization 头，
    形如 Bearer <36位UUID>。
  · 全球通（qqt.cmicrwx.cn）的 token 来自 qqt 请求 Cookie 里的 access_token，
    手机号只取 leadeonLogin.action 响应 data.phone。真实服务端通常只回
    脱敏格式（如 138****4167），此时先用同一 HAR 里全国登录确认的完整手机号
    核对可见位；没有全国号码证据时，再用可见前 3 位与后 4 位在
    account_type=global 的已有账号里做唯一匹配。匹配不到 / 多个候选 /
    多个 token 无法一一对应时一律不写，不按标签强行归属未知账号。
  · 全国票据以新票实测登录，福建按候选逐一验证并核对归属，再写配置；
    全球通只写已存在且 account_type=global 的账号，不凭 HAR 新建账号。
  · 只写 token 相关字段，其余配置原样保留；报告不输出任何凭据值。
"""

import base64
import json
import os
import re
import stat
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

from common import (_swallow, account_configs, atomic_write_json, app_base, find_har_files, notify,
                    seed_platform_stats, stats_key, update_json)
import region
from cmcc_session import (decrypt_req_body, device_profile_from_dict,
                          xk_from_token)

FJ_LUCK_INDEX = "https://wap.fj.10086.cn/bass-preferentialAreaServer/luck/index"
BASS_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 26_5 like Mac OS X) AppleWebKit/605.1.15 "
           "(KHTML, like Gecko) Mobile/15E148/wkwebview")

BASE = app_base()

QWH_MARK = "appTokenLogin"
BASS_HOSTS = ("wap.fj.10086.cn", "app.fmcc.com.cn")
# 全球通 H5 活动域名（qqt.cmicrwx.cn 是接口，qqt-res 是活动页）
QQT_HOSTS = ("qqt.cmicrwx.cn", "qqt-res.cmicrwx.cn")
QQT_TOKEN_RE = re.compile(r"[0-9A-Za-z]{16,128}")
# 领券中心（touch.10086.cn）封包密钥，固定写在 App 的 appsso2 JS 里
VOUCHER_KEY = b"043AOQGK6ykklyZA"
VOUCHER_HOST = "touch.10086.cn"
UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
PHONE_RE = re.compile(r"1[3-9]\d{9}")
# 脱敏号码，如 138****4167
MASKED_RE = re.compile(r"1[3-9]\d\*\*\*\*\d{4}")
# 没写进任何凭证时对源 HAR 的统一说明
KEPT_HINT = "保留文件以便重试"


def _headers(req):
    out = {}
    for h in (req.get("headers") or []):
        name = str(h.get("name") or "").lower()
        if name:
            out[name] = str(h.get("value") or "")
    return out


def _cookie_value(cookie: str, name: str) -> str:
    m = re.search(rf"(?:^|;\s*){re.escape(name)}=([^;]+)", cookie or "")
    return m.group(1).strip() if m else ""


def _voucher_decode(value, *, double=True):
    """解领券中心封包：base64（可双层）→ AES-CBC(key=iv) → Pkcs7。"""
    raw = base64.b64decode("".join(str(value).split()))
    if double:
        raw = base64.b64decode(b"".join(raw.split()))
    cipher = AES.new(VOUCHER_KEY, AES.MODE_CBC, VOUCHER_KEY)
    return unpad(cipher.decrypt(raw), 16).decode("utf-8")


def _voucher_sample(req, path):
    """从一次 touch.10086.cn 请求里取 (UID, 手机号)；取不到返回 (None, None)。"""
    raw = (req.get("postData") or {}).get("text") or ""
    try:
        body = json.loads(raw)
    except (ValueError, TypeError):
        return None, None
    uid, phone = None, None
    try:
        if path.endswith("/cust/initMessage"):
            # data 是单层 base64 封包
            payload = json.loads(_voucher_decode(body["data"], double=False))
            uid = payload.get("UID") or None
        elif "/cust/couponQry/" in path:
            payload = json.loads(_voucher_decode(body["inParam"]))
            phone = payload.get("loginNo") or None
    except (KeyError, ValueError, TypeError, IndexError) as exc:
        _swallow("har_import.identity", exc)
    return uid, phone


def _match_existing_phone(placeholder):
    """138XXXX4167 → 在 configs/ 里找前3位和后4位都对得上的完整号码。"""
    t = str(placeholder or "")
    if "XXXX" not in t:
        return ""
    pre, tail = t.split("XXXX", 1)
    for f in account_configs(BASE / "configs"):
        ph = str(_read_json(f).get("phone") or "")
        if PHONE_RE.fullmatch(ph) and ph.startswith(pre) and ph.endswith(tail):
            return ph
    return ""


def _unmask_to_phone(masked):
    """138****4167 → 138XXXX4167（中间四位用 X 占位）。

    服务端只给脱敏号码，没法还原完整手机号；这里保留尾号用于匹配已有配置，
    完整号码靠 app_token 实测登录后由接口回显。
    """
    t = str(masked or "")
    if not t:
        return ""
    digits = re.sub(r"\D", "", t)
    if len(digits) < 7:
        return ""
    return digits[:3] + "XXXX" + digits[-4:]


def _phone_from_user_check(uc):
    try:
        p = str(int(str(uc), 16))
    except Exception:
        return ""
    return p if PHONE_RE.fullmatch(p) else ""


def parse_har_text(text):
    """解析 HAR 文本，返回 {qwhd:{phone:{token,body,ts}}, bass:{token,url,ts}}"""
    data = json.loads(text)
    entries = ((data.get("log") or {}).get("entries")) or []

    qwhd = {}
    bass_candidates = {}
    voucher = {}
    voucher_uid = ""
    voucher_uid_ts = ""
    voucher_phones = {}
    mobiles = set()
    # 全球通：token 是 32 位 Cookie，手机号只能来自 leadeonLogin 响应的 data.phone
    qqt_events = []
    qqt_phones = {}
    # 脱敏号码（如 138****4167）：真实服务端多数只回这个，单独收集
    qqt_masked_phones = set()
    qqt_sspid, qqt_sspid_ts = "", ""
    qqt_referer, qqt_referer_ts = "", ""
    qqt_jsid, qqt_jsid_ts = "", ""
    # x-token 兜底：APP 已登录时不再发 appTokenLogin，但每个 wx.10086.cn 请求
    # 都带 x-token 头，里面就是同一张 App 票据（JSESSIONID=..; UID=..; ticketID=..）
    xtoken_fallback = {}
    # App 原生会话 xk：任意带 x-token 的请求都能反解，设备级、跨账号共用
    xk, xk_ts = "", ""
    # App 设备指纹：refreshSession body 必填，且 UA 必须与指纹同源
    device = {}
    # 脱敏号码线索：/qwhdhub/api/mark/user/info 的 nickName 形如 138****4167
    masked_hint = ""
    # 号码归属地区：App 自己发的 refreshSession（tel/prov/city）、appTokenLogin
    # （provinceCode/cityCode）请求体里都有，按号码记最新一条
    regions = {}

    def note_region(phone, prov, city, ts):
        p, c = region.normalize(prov, city)
        if p and PHONE_RE.fullmatch(phone or "") and ts >= regions.get(phone, {}).get("ts", ""):
            regions[phone] = {"province_code": p, "city_code": c, "ts": ts}

    for e in entries:
        req = e.get("request") or {}
        url = str(req.get("url") or "")
        ts = str(e.get("startedDateTime") or "")
        hdr = _headers(req)
        origin = urlsplit(url)
        national = origin.scheme == "https" and origin.hostname == "wx.10086.cn"

        # ---- App 原生会话 xk（refreshSession 自产签名用）----
        entry_xk = xk_from_token(hdr.get("x-token", ""))
        if entry_xk and ts >= xk_ts:
            xk, xk_ts = entry_xk, ts

        # ---- App 设备指纹（x-qen=2 的明文 body + 该请求 UA）----
        if str(hdr.get("x-qen") or "") == "2":
            post = req.get("postData") or {}
            plain = decrypt_req_body(str(post.get("text") or ""))
            if not device:
                prof = device_profile_from_dict(plain, str(hdr.get("user-agent") or ""))
                if prof:
                    device = prof
            note_region(str(plain.get("tel") or ""), plain.get("prov"), plain.get("city"), ts)

        # ---- 领券中心：initMessage 给 UID，couponQry 给手机号 ----
        if origin.scheme == "https" and origin.hostname == VOUCHER_HOST:
            uid, phone = _voucher_sample(req, origin.path)
            if uid and ts >= voucher_uid_ts:
                voucher_uid, voucher_uid_ts = uid, ts
            if phone and PHONE_RE.fullmatch(phone) and ts >= voucher_phones.get(phone, ""):
                voucher_phones[phone] = ts

        # ---- 全球通（qqt.cmicrwx.cn） ----
        if origin.scheme == "https" and origin.hostname in QQT_HOSTS:
            m_ssp = re.search(r"[?&]sspId=(\d{5})", url)
            entry_sspid = m_ssp.group(1) if m_ssp else ""
            if entry_sspid and ts >= qqt_sspid_ts:
                qqt_sspid, qqt_sspid_ts = entry_sspid, ts
            entry_referer = hdr.get("referer") or ""
            if ts >= qqt_referer_ts and entry_referer:
                qqt_referer, qqt_referer_ts = entry_referer, ts

            cookie = hdr.get("cookie", "")
            token = _cookie_value(cookie, "access_token")
            if token and not QQT_TOKEN_RE.fullmatch(token):
                token = ""
            jsid = _cookie_value(cookie, "JSESSIONID")
            entry_jsid = jsid
            if jsid and ts >= qqt_jsid_ts:
                qqt_jsid, qqt_jsid_ts = jsid, ts

            entry_phone = ""
            entry_masked = ""
            token_src = "cookie" if token else ""
            if origin.hostname == "qqt.cmicrwx.cn" and "leadeonlogin.action" in origin.path.lower():
                raw = (req.get("postData") or {}).get("text") or ""
                if raw.strip().startswith("{"):
                    try:
                        body = json.loads(raw)
                    except (ValueError, TypeError):
                        body = {}
                    ssp = str((body or {}).get("sspId") or "")
                    if re.fullmatch(r"\d{5}", ssp):
                        entry_sspid = ssp
                        if ts >= qqt_sspid_ts:
                            qqt_sspid, qqt_sspid_ts = ssp, ts
                # 只信响应里的 data.phone：可能是完整 11 位，也可能是脱敏
                # 138****4167。其它位置（URL、请求体）出现的号码不猜。
                rtxt = str(((e.get("response") or {}).get("content") or {}).get("text") or "")
                if rtxt:
                    try:
                        obj = json.loads(rtxt)
                    except (ValueError, TypeError):
                        obj = {}
                    data = obj.get("data") if isinstance(obj, dict) else None
                    phone = str((data or {}).get("phone") or "") if isinstance(data, dict) else ""
                    if PHONE_RE.fullmatch(phone):
                        entry_phone = phone
                        mobiles.add(phone)
                        if ts >= qqt_phones.get(phone, ""):
                            qqt_phones[phone] = ts
                    elif MASKED_RE.fullmatch(phone):
                        entry_masked = phone
                        qqt_masked_phones.add(phone)

            # Set-Cookie 里下发的新 access_token 比请求 Cookie 更新
            for h in (e.get("response") or {}).get("headers") or []:
                if str(h.get("name") or "").lower() == "set-cookie":
                    tok = _cookie_value(str(h.get("value") or ""), "access_token")
                    if tok and QQT_TOKEN_RE.fullmatch(tok):
                        token = tok
                        token_src = "set-cookie"
            if token:
                qqt_events.append({
                    "token": token, "phone": entry_phone, "masked": entry_masked,
                    "token_src": token_src, "ts": ts,
                    "sspid": entry_sspid or qqt_sspid,
                    "referer": entry_referer or qqt_referer,
                    "jsessionid": entry_jsid or qqt_jsid,
                })

        for m in PHONE_RE.finditer(url):
            mobiles.add(m.group(0))

        # ---- qwhdhub ----
        if national and QWH_MARK in origin.path:
            raw = (req.get("postData") or {}).get("text") or ""
            body = {}
            if raw.strip().startswith("{"):
                try:
                    body = json.loads(raw)
                except Exception:
                    body = {}
            tk = str(body.get("token") or "")
            if "JSESSIONID" in tk.upper():
                phone = _phone_from_user_check(body.get("userCheckId"))
                if not phone:
                    m = PHONE_RE.search(json.dumps(body, ensure_ascii=False))
                    if m:
                        phone = m.group(0)
                if phone and (phone not in qwhd or ts >= qwhd[phone]["ts"]):
                    qwhd[phone] = {"token": tk, "body": body, "ts": ts}
                note_region(phone, body.get("provinceCode"), body.get("cityCode"), ts)
                if phone:
                    mobiles.add(phone)

        # ---- qwhd 响应里的脱敏号码（归属判定用） ----
        if national and "qwhdhub" in origin.path:
            rtxt = str(((e.get("response") or {}).get("content") or {}).get("text") or "")
            if rtxt:
                m = MASKED_RE.search(rtxt)
                if m and (not masked_hint or origin.path.endswith("/mark/user/info")):
                    masked_hint = m.group(0)

        # ---- x-token 兜底 ----
        xt = hdr.get("x-token") or ""
        if "JSESSIONID" in xt.upper() and national:
            if xtoken_fallback.get("token") is None or ts >= xtoken_fallback["ts"]:
                xtoken_fallback = {"token": xt, "url": url, "ts": ts}

        # ---- 响应里的 ticketID 时刻 = 票据签发时间 ----

        # ---- BASS ----
        auth = hdr.get("authorization", "")
        if (origin.scheme == "https" and origin.hostname in BASS_HOSTS
                and auth.lower().startswith("bearer ")):
            tok = auth[7:].strip()
            if UUID_RE.fullmatch(tok):
                if ts >= bass_candidates.get(tok, {}).get("ts", ""):
                    bass_candidates[tok] = {"token": tok, "url": url, "ts": ts}

    # appTokenLogin 没抓到时，用 x-token 兜底。归属靠脱敏号码，
    # 脱敏号码也读不到就先归到一个占位号，让调用方用接口反查。
    if not qwhd and xtoken_fallback.get("token"):
        phone = _unmask_to_phone(masked_hint)
        qwhd[phone or "?"] = {"token": xtoken_fallback["token"],
                              "body": {}, "ts": xtoken_fallback["ts"],
                              "masked": masked_hint,
                              "from_xtoken": True}
        if phone:
            mobiles.add(phone)

    # 一次抓包里 UID 与手机号通常分别出现在 initMessage / couponQry，
    # 用最新 UID 跟所有出现的手机号配对，交给 _import_voucher 按配置归属落盘。
    if voucher_uid:
        for phone in voucher_phones:
            voucher[phone] = {"uid": voucher_uid, "ts": voucher_phones[phone]}

    candidates = sorted(reversed(list(bass_candidates.values())), key=lambda row: row["ts"], reverse=True)

    # 全球通归属：
    # · 完整手机号 → 直接按号码（少数旧抓包）；
    # · 脱敏号码 138****4167 → 先记下可见前后缀，由 _import_qqt 在已标记为
    #   全球通的账号里唯一匹配；匹配不到、多个候选都不写。
    # 多号码 / 多 token 时只认「同一条 leadeonLogin 响应同时下发 Set-Cookie」
    # 的 token；拿不到一一对应关系的 token 一律丢弃。
    qqt = {}
    by_phone = {}
    by_masked = {}
    tokens_all = {e["token"] for e in qqt_events}
    for ev in qqt_events:
        if ev["phone"]:
            cur = by_phone.get(ev["phone"])
            if cur is None or str(ev["ts"]) >= str(cur["ts"]):
                by_phone[ev["phone"]] = ev
        # 登录请求本身可能带着上一个账号的旧 Cookie，只有响应 Set-Cookie
        # 下发的新 token 才能和同一响应里的脱敏号码绑定。
        if ev.get("masked") and ev.get("token_src") == "set-cookie":
            cur = by_masked.get(ev["masked"])
            if cur is None or str(ev["ts"]) >= str(cur["ts"]):
                by_masked[ev["masked"]] = ev
    if len(qqt_phones) == 1:
        phone = next(iter(qqt_phones))
        ev = by_phone.get(phone)
        if ev is None and len(tokens_all) == 1:
            # 没有同条目号码证据时，仅当整份 HAR 只出现一个 token 才归属。
            ev = max(qqt_events, key=lambda x: str(x["ts"]))
        if ev:
            qqt[phone] = {"token": ev["token"], "ts": ev["ts"],
                          "sspid": ev.get("sspid") or qqt_sspid,
                          "referer": ev.get("referer") or qqt_referer,
                          "jsessionid": ev.get("jsessionid") or qqt_jsid,
                          "masked": "", "phone": phone}
    elif len(qqt_phones) > 1:
        for phone, ev in by_phone.items():
            qqt[phone] = {"token": ev["token"], "ts": ev["ts"],
                          "sspid": ev.get("sspid") or qqt_sspid,
                          "referer": ev.get("referer") or qqt_referer,
                          "jsessionid": ev.get("jsessionid") or qqt_jsid,
                          "masked": "", "phone": phone}

    # 脱敏号码没有同条目 Set-Cookie 时，只有在「整份 HAR 一个号码、一个 token」
    # 的极简场景下才能安全关联；其余情况丢掉，绝不跨条目猜。
    if not by_masked and len(qqt_masked_phones) == 1 and len(tokens_all) == 1:
        masked = next(iter(qqt_masked_phones))
        by_masked[masked] = max(qqt_events, key=lambda x: str(x["ts"]))
    for masked, ev in by_masked.items():
        key = masked[:3] + "XXXX" + masked[-4:]
        qqt[key] = {"token": ev["token"], "ts": ev["ts"],
                    "sspid": ev.get("sspid") or qqt_sspid,
                    "referer": ev.get("referer") or qqt_referer,
                    "jsessionid": ev.get("jsessionid") or qqt_jsid,
                    "masked": masked, "phone": ""}

    return {"qwhd": qwhd, "bass": next(iter(candidates), None),
            "bass_candidates": candidates, "mobiles": sorted(mobiles),
            "voucher": voucher, "masked": masked_hint, "qqt": qqt,
            "qqt_seen": bool(qqt_events), "qqt_phones": sorted(qqt_phones),
            "qqt_masked_seen": bool(qqt_masked_phones), "xk": xk,
            "device": device, "regions": regions}


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, obj, indent=2)
    # 写完立刻复读校验：曾出现过「报告说导入成功、实际写到 exe 临时解包目录」的情况，
    # 那个目录随进程退出消失，用户看到的却是"导入完成"。这里把问题挡在写入这一刻。
    if not _read_json(path):
        raise RuntimeError(f"写入后复读失败：{path}")


def _assert_writable():
    """确认配置目录落在项目目录里，而不是 exe 的临时解包目录。

    冻结成 onefile exe 后模块的 __file__ 指向 PyInstaller 的 _MEIxxxx 临时目录，
    写在那里的配置在 exe 关闭后就消失了。冻结时必须用 exe 所在目录。
    """
    if not getattr(sys, "frozen", False):
        return
    from cmcc_platform.paths import data_dir
    want = data_dir().resolve()
    got = BASE.resolve()
    if got != want:
        raise RuntimeError(
            f"配置目录指向错误：当前 {got}，应为 exe 所在目录 {want}"
            "（onefile exe 解包到临时目录，配置会随进程退出丢失）"
        )


def _fj_targets():
    """{phone: Path} —— configs_fj 下各配置的号码映射"""
    out = {}
    d = BASE / "configs_fj"
    if not d.exists():
        return out
    for f in account_configs(d):
        c = _read_json(f)
        ph = str(c.get("phone") or "")
        if PHONE_RE.fullmatch(ph):
            out[ph] = f
    return out


def _masked_phone_of_bearer(tok, timeout=12):
    """用 BASS bearer 调一次只读接口，拿回脱敏号码（如 138****3239）。

    这是判断「这个 Bearer 到底属于哪个号」唯一可靠的依据：
    HAR 里的 Bearer 是 36 位 UUID，本身不含任何号码信息。
    token 失效时接口不报错，只是 userPhone 返回 null，所以拿到空串就当失败。
    """
    try:
        import requests
        s = requests.Session()
        s.trust_env = False
        r = s.get(FJ_LUCK_INDEX,
                  params={"appId": 26, "timestamp": int(time.time() * 1000)},
                  headers={"Authorization": "Bearer " + tok, "User-Agent": BASS_UA},
                  timeout=timeout, allow_redirects=False)
        d = (r.json() or {}).get("data") or {}
        return str(d.get("userPhone") or "")
    except Exception:
        return ""


def _verify_national(candidate):
    import cmcc_sign as CS

    cfg = CS.Config(None)
    for field in ("phone", "app_token", "province_code", "city_code", "carrier_operator",
                  "app_version_code", "activity_id", "channel_id"):
        setattr(cfg, field, candidate[field])
    session, referer = CS.exchange_session(cfg, use_jwt_cache=False)
    with session:
        CS.query_markstatus(session, referer)


def _verify_bass(cfg):
    import cmcc_fj as FJ

    with FJ.new_session(cfg) as session:
        # 用只读的 index_info 验票，不用 sign_info：后者依赖签到前置任务，
        # 新号/当天未开签到会回 1600「前置任务未完成」，把有效票误判成失效。
        # index_info 只要 bearer 合法就成功；失效票回 401（见 api_get/_norm）。
        if not FJ.call(session, cfg, "index_info", retries=0).get("ok"):
            raise RuntimeError("BASS 验票失败")


def _write_verified(path, cfg, field, patch):
    """保留其它字段，避免等待验票时覆盖另一进程新写入的凭证。"""
    def merge(current):
        if current.get(field) != cfg.get(field) or current.get("phone") != cfg.get("phone"):
            raise RuntimeError("配置已变化，请重试")
        current.update(patch)
    update_json(path, merge, indent=2)


def _mark_verified(key, field, report):
    stamp = datetime.now().strftime("%m-%d %H:%M")
    plat = "qwhdhub" if field == "token_qwhd" else "BASS"
    skey = stats_key(plat, key)
    try:
        def merge(stats):
            seed_platform_stats(stats, skey).update({field: "ok", field + "_at": stamp})
        update_json(BASE / "gui_data" / "stats.json", merge)
    except (OSError, ValueError, TypeError, AttributeError):
        report.append(f"✗ {key}：新票已保存，状态标记更新失败")


def _save_device_profile(device, report):
    """把抓包设备指纹落到 configs/_device.json，供 refreshSession 校验用。

    设备级、跨账号共用；同时按 cid 归档一份，便于多设备时回溯。
    """
    if not device:
        return
    path = BASE / "configs" / "_device.json"
    old = _read_json(path)
    if old and old.get("cid") and old.get("cid") != device.get("cid"):
        report.append("设备指纹从另一台设备更新；多设备场景请把 device 写进对应账号配置")
    try:
        _write_json(path, device)
        cid = str(device.get("cid") or "unknown")[:8]
        _write_json(BASE / "configs" / f"_device_{cid}.json", device)
    except (OSError, RuntimeError, ValueError):
        report.append("✗ 设备指纹写入失败，App 会话续期将无法通过校验")
        return
    report.append("已保存设备指纹（App 会话续期用）")


def _same_phone(phone, observed):
    if PHONE_RE.fullmatch(observed):
        return phone == observed
    return bool(MASKED_RE.fullmatch(observed)
                and phone[:3] == observed[:3] and phone[-4:] == observed[-4:])


def _region_for(parsed, phone, body, old):
    """该号的地区：appTokenLogin 请求体 > 同一份抓包里的 refreshSession > 原配置。"""
    found = region.normalize(body.get("provinceCode"), body.get("cityCode"))
    if found[0]:
        return found
    hit = (parsed.get("regions") or {}).get(phone) or {}
    found = region.normalize(hit.get("province_code"), hit.get("city_code"))
    if found[0]:
        return found
    return region.of_config(old)


def _import_regions(parsed, report):
    """抓包里认出了地区、但这次没更新票据的号：只补地区两个字段（不碰凭证）。"""
    for phone, hit in sorted((parsed.get("regions") or {}).items()):
        path = BASE / "configs" / f"{phone[-4:]}.json"
        if not path.exists():
            continue
        old = _read_json(path)
        if old.get("phone") != phone:
            continue
        new = (hit["province_code"], hit["city_code"])
        if region.of_config(old) == new:
            continue

        def merge(current, new=new):
            current["province_code"], current["city_code"] = new
        try:
            update_json(path, merge, indent=2)
        except (OSError, ValueError, TypeError):
            # 地区只是附加信息：不用 ✓/✗ 开头，免得影响「导入成败、是否删抓包」的判定
            report.append(f"· {path.stem}：地区保存失败")
            continue
        report.append(f"· {path.stem}：识别到地区 {region.label(*new)}")


def _import_national(parsed, report):
    """导入全国签到票据，返回实测登录成功并已写入的账号数。"""
    verified = 0
    for phone, entry in sorted(parsed["qwhd"].items()):
        if "XXXX" in phone:
            phone = _match_existing_phone(phone)
        if not PHONE_RE.fullmatch(phone):
            report.append("✗ 全国签到：无法确认账号，请抓取包含账号信息的活动页")
            continue
        path = BASE / "configs" / f"{phone[-4:]}.json"
        old = _read_json(path)
        if old.get("phone") and old["phone"] != phone:
            report.append(f"✗ 全国 {path.stem}：尾号对应多份配置，未更新")
            continue
        prov, city = _region_for(parsed, phone, entry.get("body") or {}, old)
        body = entry.get("body") or {}
        candidate = {
            "app_token": entry["token"], "phone": phone,
            # 地区只认抓包里 App 自己发的值或原配置；都没有就留空（不再默认漳州）
            "province_code": prov,
            "city_code": city,
            "carrier_operator": str(body.get("carrierOperator") or old.get("carrier_operator") or "002"),
            "app_version_code": str(body.get("appVersionCode") or old.get("app_version_code") or "12.5.7"),
            "activity_id": old.get("activity_id") or "1021122301",
            "channel_id": old.get("channel_id") or "P00000109876",
            "xk": parsed.get("xk") or old.get("xk", ""),
        }
        # 设备指纹随账号绑定：多设备、多账号互不覆盖（共享 _device.json 仅作兜底）
        if parsed.get("device"):
            candidate["device"] = parsed["device"]
        try:
            _verify_national(candidate)
            _write_verified(path, old, "app_token", candidate)
        except Exception as e:
            reason = "App 票据已过期" if "过期" in str(e) else type(e).__name__
            report.append(f"✗ 全国 {path.stem}：实测登录或保存失败（{reason}），保留原配置")
            continue
        report.append(f"✓ 全国 {path.stem}：实测登录成功，已更新配置（地区：{region.label(prov, city)}）")
        _mark_verified(path.stem, "token_qwhd", report)
        verified += 1
    return verified


def _import_voucher(parsed, report):
    """把领券中心 UID 写进对应手机号配置，供 cmcc_voucher.py 使用。

    这类 HAR 常常没有 appTokenLogin，无法更新 app_token；但 initMessage 里的
    UID 就是领券中心换会话要用的凭据，单独记一个字段即可。
    """
    for phone, entry in sorted(parsed.get("voucher", {}).items()):
        path = BASE / "configs" / f"{phone[-4:]}.json"
        old = _read_json(path)
        if old.get("phone") and old["phone"] != phone:
            report.append(f"✗ 领券中心 {path.stem}：尾号对应多份配置，未更新")
            continue
        if old.get("voucher_uid") == entry["uid"]:
            continue
        patch = {"voucher_uid": entry["uid"], "phone": phone}
        try:
            update_json(path, lambda current: current.update(patch), indent=2)
        except (OSError, ValueError, TypeError):
            report.append(f"✗ 领券中心 {path.stem}：保存失败")
            continue
        report.append(f"✓ 领券中心 {path.stem}：已记录 UID，可运行 cmcc_voucher.py")


def _known_phones():
    """所有已知完整号码：福建配置 + 全国配置 + HAR 里的全国票据。

    BASS bearer 回查只给脱敏号（如 178****9243），必须拿完整号去匹配归属。
    新号往往只有全国 configs/ 有完整号、configs_fj/ 还没建，所以全国配置
    也必须纳入，否则认不出账号，无法自动新建福建配置。
    """
    out = set(_fj_targets())
    for directory in ("configs", "configs_fj"):
        for f in account_configs(BASE / directory):
            phone = str(_read_json(f).get("phone") or "")
            if PHONE_RE.fullmatch(phone):
                out.add(phone)
    return out


def _import_bass(parsed, key, report):
    targets = _fj_targets()
    known = _known_phones()
    known.update(phone for phone in parsed["qwhd"] if PHONE_RE.fullmatch(phone))
    if key and re.fullmatch(r"[\w-]+", str(key)):
        for directory in ("configs", "configs_fj"):
            phone = str(_read_json(BASE / directory / f"{key}.json").get("phone") or "")
            if PHONE_RE.fullmatch(phone):
                known.add(phone)
    if len(parsed["mobiles"]) == 1:
        known.add(parsed["mobiles"][0])

    imported = set()
    failed = set()
    unknown = 0
    for entry in parsed["bass_candidates"]:
        token = entry["token"]
        observed = _masked_phone_of_bearer(token)
        owners = {phone for phone in known if _same_phone(phone, observed)}
        if not owners and PHONE_RE.fullmatch(observed):
            owners.add(observed)
        if len(owners) != 1:
            unknown += 1
            continue
        phone = owners.pop()
        if phone in imported:
            continue
        path = targets.get(phone) or BASE / "configs_fj" / f"{phone[-4:]}.json"
        old = _read_json(path)
        if old.get("phone") and old["phone"] != phone:
            failed.add(phone)
            continue
        patch = {"bearer_token": token, "phone": phone}
        if not old:
            patch.update(app_id="0", prize_prefer="flow",
                         referer="https://wap.fj.10086.cn/bass-cultivateGameServer/")
        try:
            _verify_bass({**old, **patch})
            _write_verified(path, old, "bearer_token", patch)
        except Exception:
            failed.add(phone)
            continue
        imported.add(phone)
        action = "已更新" if old else "已新建"
        report.append(f"✓ BASS {path.stem}：实测可用，{action}配置")
        _mark_verified(path.stem, "token_bass", report)

    for phone in sorted(failed - imported):
        report.append(f"✗ 福建尾号 {phone[-4:]}：验证或保存失败，保留原配置")
    if unknown and not imported:
        report.append("✗ BASS：凭证失效或无法核实账号。首次导入时请先新建账号或同时抓全国签到页")
    elif unknown:
        report.append(f"BASS 已跳过 {unknown} 份未能核实的候选凭证")


def _global_qqt_configs():
    """[(path, cfg)] —— configs/ 下手机号完整的配置，供全球通归属使用。"""
    out = []
    for f in account_configs(BASE / "configs"):
        cfg = _read_json(f)
        if PHONE_RE.fullmatch(str(cfg.get("phone") or "")):
            out.append((f, cfg))
    return out


def _qqt_target(key, entry, configs, national_phones=()):
    """把一条全球通候选映射到已有配置。

    key 是完整手机号，或脱敏号码的占位形式（如 138XXXX3239）。
    返回 (path, cfg, None) 或 (None, None, 报告行)。

    脱敏号码的归属顺序：
      1. 同一 HAR 的全国登录已经确认了完整号码，且可见位与全球通脱敏号一致
         → 只认这个号码对应的账号（多账号 HAR 也不会凭同文件乱配）；
      2. 没有全国号码证据 → 在 account_type=global 的账号里按可见前后缀
         唯一匹配；
    普通账号、多个候选、无候选都不写。
    """
    masked = str((entry or {}).get("masked") or "")
    if PHONE_RE.fullmatch(key):
        same = [(f, c) for f, c in configs if str(c.get("phone") or "") == key]
        if not same:
            return None, None, (f"✗ 全球通尾号 {key[-4:]}：没有对应账号，"
                                "请先在「凭证与账号」新建并选全球通，再重新导入")
        if len(same) > 1:
            return None, None, (f"✗ 全球通尾号 {key[-4:]}：有多份配置使用同一手机号，"
                                "无法确定写入哪一份，未更新")
        path, old = same[0]
        if str(old.get("account_type") or "") != "global":
            return None, None, (f"✗ 全球通 {path.stem}：账号类型不是全球通，未写入"
                                "（可在「凭证与账号」改为全球通后重新导入）")
        return path, old, None

    if "XXXX" in key and masked:
        pre, tail = masked[:3], masked[-4:]

        def matches(phone):
            p = str(phone or "")
            return p.startswith(pre) and p.endswith(tail)

        national_hits = sorted({p for p in national_phones if matches(p)})
        if len(national_hits) > 1:
            return None, None, (f"✗ 全球通 {masked}：同一 HAR 里有 "
                                f"{len(national_hits)} 个全国登录号码都符合可见位，"
                                "无法确定，未写入")
        if len(national_hits) == 1:
            confirmed = national_hits[0]
            same = [(f, c) for f, c in configs
                    if str(c.get("phone") or "") == confirmed]
            if not same:
                return None, None, (f"✗ 全球通 {masked}：全国登录已确认号码"
                                    f"（尾号 {confirmed[-4:]}），但没有对应账号，未写入"
                                    "（请先在「凭证与账号」新建并选全球通）")
            if len(same) > 1:
                return None, None, (f"✗ 全球通 {masked}：全国登录确认的号码对应多份配置，"
                                    "无法确定写入哪一份，未更新")
            path, old = same[0]
            if str(old.get("account_type") or "") != "global":
                return None, None, (f"✗ 全球通 {path.stem}：全国登录确认的账号不是全球通，"
                                    "未写入（可在「凭证与账号」改为全球通后重新导入）")
            return path, old, None

        hits = [(f, c) for f, c in configs if matches(c.get("phone"))]
        globals_ = [(f, c) for f, c in hits
                    if str(c.get("account_type") or "") == "global"]
        if len(globals_) == 1:
            return globals_[0][0], globals_[0][1], None
        if len(globals_) > 1:
            names = "、".join(f.stem for f, _c in globals_[:3])
            more = f" 等 {len(globals_)} 个" if len(globals_) > 3 else ""
            return None, None, (f"✗ 全球通 {masked}：有多个全球通账号可见位相同"
                                f"（{names}{more}），无法确定，未写入")
        if hits:
            return None, None, (f"✗ 全球通 {masked}：匹配到的账号都不是全球通，未写入"
                                "（请在「凭证与账号」把目标账号改为全球通后重新导入）")
        return None, None, (f"✗ 全球通 {masked}：没有可见位匹配的已有账号，未写入"
                            "（请先新建账号并选全球通，再重新导入）")
    return None, None, "✗ 全球通：号码证据不完整，未写入"


def _import_qqt(parsed, report):
    """把全球通 access_token 写进已存在且明确标记为全球通的账号。

    · 完整手机号按号码匹配；脱敏号码按可见前后缀在 global 账号里唯一匹配；
    · 普通账号（含旧配置没有 account_type 字段）一律不写；
    · 多条候选映射到同一配置时只写最新的一条；
    · 不凭 HAR 新建账号，也不把「只有一个 global 标签」当成归属证据；
    · 报告只写配置名/脱敏号码，不输出 token 或 Cookie。
    """
    entries = parsed.get("qqt") or {}
    if not entries:
        return
    configs = _global_qqt_configs()
    # 全国登录（appTokenLogin）确认过的完整号码，可用来缩小脱敏号码的候选。
    national_phones = sorted(p for p in (parsed.get("qwhd") or {})
                             if PHONE_RE.fullmatch(str(p)))
    resolved = {}
    for key, entry in sorted(entries.items()):
        entry = entry or {}
        token = str(entry.get("token") or "")
        label = str(entry.get("masked") or key)
        if not QQT_TOKEN_RE.fullmatch(token):
            report.append(f"✗ 全球通 {label}：凭证格式不对，未写入")
            continue
        path, old, err = _qqt_target(key, entry, configs, national_phones)
        if err:
            report.append(err)
            continue
        ts = str(entry.get("ts") or "")
        cur = resolved.get(path)
        if cur is None or ts >= cur[0]:
            resolved[path] = (ts, old, entry, label)

    for path, (_ts, old, entry, _label) in sorted(resolved.items(),
                                                   key=lambda kv: kv[1][0]):
        patch = {"qqt_access_token": str(entry["token"]),
                 "phone": str(old.get("phone") or "")}
        if entry.get("sspid"):
            patch["qqt_sspid"] = str(entry["sspid"])
        if entry.get("jsessionid"):
            patch["qqt_jsessionid"] = str(entry["jsessionid"])
        if entry.get("referer"):
            patch["qqt_referer"] = str(entry["referer"])
        try:
            _write_verified(path, old, "qqt_access_token", patch)
        except Exception:
            report.append(f"✗ 全球通 {path.stem}：保存失败或配置已变化，请重试")
            continue
        report.append(f"✓ 全球通 {path.stem}：已更新签到凭证（未联网校验）")


def report_outcome(report):
    """返回（有导入成功项，有失败项）。缺少另一平台的可选凭证不算失败。"""
    return (any(line.startswith("✓ ") for line in report),
            any(line.startswith("✗ ") for line in report))


def notify_import_problem(report):
    """每次导入汇总推送，避免把 HAR 内容、路径或票据放进通知。"""
    ok, failed = report_outcome(report)
    if ok and not failed:
        return False
    title = "HAR 部分导入失败" if ok else "HAR 导入失败"
    safe_lines = [line for line in report if line.startswith("✗ ")]
    return notify(title, "\n".join(safe_lines) or "没有找到可导入的凭证。")


def _unlink_even_readonly(path):
    """删除文件；微信接收目录里的 HAR 带只读属性，Windows 上要先去掉只读再删。"""
    try:
        path.unlink()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        path.unlink()


def _finish_with_source(report, source_path, success):
    """导入结束后处理源 HAR：写进了凭证、或里面一个凭证都没有，就删；
    找到了凭证却没写进去（验证失败 / 写配置失败）、解析失败，才保留以便重试。

    success 只认「至少一份凭证真正写进 configs/ 或 configs_fj/」——
    由 report_outcome() 的 ✓ 行判定；状态标记失败等 ✗ 不影响这个结论。
    删除失败只写报告、不抛异常：不加 ✗ 前缀，避免把已成功的导入误报成失败。
    """
    if not source_path:
        return report
    if not success:
        report.append(KEPT_HINT)
        return report
    source = Path(source_path)
    try:
        _unlink_even_readonly(source)
    except OSError:
        report.append(f"抓包文件 {source.name} 删除失败（可能被占用），请手动删除")
    else:
        report.append(f"已删除抓包文件 {source.name}")
    return report


def apply(text, key=None, source_path=None):
    """解析并验证候选票据，再更新对应配置。

    source_path 不为空时：至少一份凭证真正写入就删除该 HAR 源文件；
    解析失败 / 没抓到可用 token / 写配置失败则保留文件，并在报告里说明。
    """
    try:
        p = parse_har_text(text)
    except (ValueError, AttributeError, TypeError):
        return _finish_with_source(["✗ HAR 解析失败，请重新导出"], source_path, False)
    try:
        _assert_writable()
    except (RuntimeError, OSError):
        return _finish_with_source(["✗ 项目配置目录不可写"], source_path, False)

    report = []
    # 设备指纹只在全国 App 票据实测登录成功后才落盘：过期或别人的 HAR
    # 不能覆盖共享的 _device.json，否则会话续期会突然失败。
    if _import_national(p, report):
        _save_device_profile(p.get("device"), report)
    elif p.get("device"):
        report.append("设备指纹未更新：同一份 HAR 里没有实测成功的全国票据")
    _import_regions(p, report)
    _import_bass(p, key, report)
    _import_voucher(p, report)
    before_qqt = len(report)
    _import_qqt(p, report)
    if p.get("qqt_seen") and not p.get("qqt") and len(report) == before_qqt:
        if p.get("qqt_masked_seen"):
            report.append("✗ 全球通：抓到脱敏号码，但同一条响应没有可绑定的新 token，"
                          "无法安全确认归属，未写入（请重新抓包含 leadeonLogin 响应的包）")
        else:
            globals_ = [f.stem for f, c in _global_qqt_configs()
                        if str(c.get("account_type") or "") == "global"]
            if not globals_:
                report.append("✗ 全球通：HAR 里只有 token、没有手机号证据，且当前没有"
                              "标记为全球通的账号；请先在「凭证与账号」把目标账号设为"
                              "全球通，再重新导入")
            elif len(globals_) == 1:
                report.append(
                    f"✗ 全球通：HAR 里只有 token、没有手机号证据；虽然只有 1 个全球通"
                    f"账号（{globals_[0]}），但无法确认凭证归属，未写入。"
                    "不能只凭标签强行写入。可选：①重新抓包含 leadeonLogin 响应的包；"
                    "②确认无误时手工编辑该账号配置的 qqt_access_token"
                    "（或先用 cmcc_qqt.py --token 试跑）")
            else:
                report.append(f"✗ 全球通：HAR 没有手机号证据，且有 {len(globals_)} 个"
                              "全球通账号，无法确定归属，未写入"
                              "（请重新抓包含 leadeonLogin 响应的包）")
    if not p["qwhd"]:
        report.append("qwhdhub 无可用 token（未抓到 App 登录票据）")
    if not p["bass_candidates"]:
        report.append("BASS 无可用 token（未抓到福建 Bearer）")
    if not p.get("voucher"):
        report.append("领券中心无可用 UID（未抓到 initMessage/couponQry）")
    # 一个凭证都没有的 HAR 留着也没用，还带着手机号等隐私，直接删
    no_creds = (not p["qwhd"] and not p["bass_candidates"]
                and not p.get("voucher") and not p.get("qqt")
                and not p.get("qqt_seen"))
    return _finish_with_source(report, source_path,
                               report_outcome(report)[0] or no_creds)


def scan_dir(directory=None):
    """扫描目录下的 *.har，逐个解析并返回 (报告行, 命中文件数)。

    按修改时间**升序**处理（旧 → 新）：后写的覆盖先写的，所以必须让最新的
    HAR 最后落地。早先是倒序，目录里放两份 HAR 时旧 token 会覆盖新 token。

    directory 为 None 且没指定时，会自动去「项目目录 / 下载 / 微信接收目录」
    找候选 HAR —— 抓包文件从微信直接拖过来时也能用，不必再手动挪位置。
    """
    if directory:
        d = Path(directory)
        files = sorted([f for f in d.glob("*.har")], key=lambda p: p.stat().st_mtime)
        if not files:
            return [f"{d} 下没有 .har 文件，请把抓包文件放到该目录，或用「选择文件」导入。"], 0
    else:
        files = find_har_files()
        if not files:
            return ["没找到 HAR 文件（已查：项目目录 / 下载 / 微信接收目录），"
                    "请用「选择文件」导入。"], 0
        # 升序处理，最新的最后落地 → 覆盖旧 token
        files = list(reversed(files))

    return scan_files(files)


def scan_files(files):
    """按给定顺序导入若干个 HAR（命令行直接指文件时用，不再全目录扫）。"""
    lines = []
    used = 0
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
            p = parse_har_text(text)
        except Exception:
            lines.append("✗ HAR 解析失败，请重新导出")
            lines.append(KEPT_HINT)
            continue
        if not p["qwhd"] and not p["bass"] and not p.get("voucher") \
                and not p.get("qqt") and not p.get("qqt_seen"):
            lines.append(f"{f.name}：未含目标请求，跳过")
            _finish_with_source(lines, f, True)
            continue
        used += 1
        lines.append(f"—— {f.name} ——")
        lines.extend(apply(text, source_path=f))
    return lines, used


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    if arg:
        p = Path(arg)
        if p.is_file():
            # 用户明确点了某一份，就只导这一份 —— 早先这个参数被忽略，
            # 结果「拖进来一份新 HAR」实际把整个目录的旧 HAR 又跑了一遍。
            res, n = scan_files([p])
        elif p.is_dir():
            res, n = scan_dir(str(p))
        else:
            print(f"路径不存在：{arg}")
            sys.exit(2)
    else:
        res, n = scan_dir()
    print("\n".join(res))
    print(f"\n共处理 {n} 个 HAR")
    notify_import_problem(res)
