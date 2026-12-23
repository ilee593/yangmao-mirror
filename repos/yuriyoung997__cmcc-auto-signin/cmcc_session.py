"""App 原生会话续期：自产签名头，绕开 libnet.so 自定义 cipher。

实测依据见 docs/reverse/SIGNATURE_CHAIN_FINDINGS.md 第 8 节：
  · x-token = AES-CBC(requestKey, IV, "<xk>_<path>_<x-time>_<x-nonce>")
  · x-sign  = MD5(x-token + "_" + x-time + "_" + x-nonce + "_" + JSESSIONID)
  · xs      = MD5(fullURL + "_" + 明文body + "_Leadeon/SecurityOrganization")
  · refreshSession 可用 x-qen=2 的标准 AES body，网关接受（HTTP 200 + retDesc SUCCESS）。

账号配置需有 `xk`（从 HAR 的 x-token 反解，har_import.py 一键导入写入）。
xk 与账号无关，是设备/安装级凭证；切号后仍可共用，但每个账号的
app_token(JSESSIONID) 必须自身仍然有效——本模块只能续期，不能复活过期会话；
过期后请用 `cmcc_sms_login.py` 走 App 原生短信验证码登录重新取得（真登录，会生成新会话），
或重新导入 HAR。

body 里的设备指纹（sn/imei/cid/ctid/ak/t…）服务端会校验，留空会 403 或断连，
所以必须与抓包设备一致：从 HAR 的 x-qen=2 明文 body 提取后存 `configs/_device.json`。
设备指纹同样是设备级、跨账号共用。
"""
from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import ssl
import time
from typing import Any, Mapping

import requests
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7
from requests.adapters import HTTPAdapter

from cmcc_platform.paths import data_dir

REFRESH_URL = "https://client.app.coc.10086.cn/biz-orange/DN/refreshSession"
REFRESH_PATH = "/biz-orange/DN/refreshSession"

REQUEST_KEY = b"bAIgvwAuA4tbDr9d"
REQUEST_IV = b"9791027341711819"
RESPONSE_KEY = b"GS7VelkJl5IT1uwQ"
RESPONSE_IV = b"1234567890123456"
XS_SALT = "Leadeon/SecurityOrganization"

XK_RE = re.compile(r"^[0-9a-f]{72}$")
# 与 har_import 写入的位置一致：走数据目录（CMCC_DATA_DIR / macOS / Linux 与代码目录不同）
DEVICE_FILE = data_dir() / "configs" / "_device.json"
# refreshSession body 里的设备指纹字段（实测：清空 imei/cid/ctid/ak 会被网关拒绝）
DEVICE_KEYS = ("sn", "imei", "cid", "ctid", "ak", "t", "sp", "sb", "sv", "nt", "en", "xc")
DEVICE_REQUIRED = ("sn", "imei", "cid", "ctid", "ak", "t")
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; V2425A Build/UP1A.231005.007; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/130.0.6723.103 "
    "Mobile Safari/537.36 leadeon/12.5.9/CMCCIT"
)


class LegacyTLSAdapter(HTTPAdapter):
    """网关仍接受 legacy renegotiation，沿用项目其它模块的 TLS 兼容策略。"""

    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        if hasattr(ssl, "OP_LEGACY_SERVER_CONNECT"):
            ctx.options |= ssl.OP_LEGACY_SERVER_CONNECT
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


def md5_hex(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def aes_cbc_b64(text: str, *, key: bytes = REQUEST_KEY, iv: bytes = REQUEST_IV) -> str:
    padder = PKCS7(128).padder()
    padded = padder.update(text.encode()) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode()


def xk_from_token(token: str) -> str:
    """从任意带 x-token 的 HAR 请求里反解 xk；不是 72 位 hex 就返回空串。"""
    if not token:
        return ""
    try:
        raw = base64.b64decode(token + "=" * ((-len(token)) % 4))
        if not raw or len(raw) % 16:
            return ""
        dec = Cipher(algorithms.AES(REQUEST_KEY), modes.CBC(REQUEST_IV)).decryptor()
        plain = (dec.update(raw) + dec.finalize()).decode("utf-8", "replace")
        xk = plain.split("_", 1)[0]
        return xk if XK_RE.fullmatch(xk) else ""
    except (ValueError, UnicodeError):
        return ""


def jsessionid_of(cookie: str) -> str:
    m = re.search(r"(?:^|;\s*)JSESSIONID=([^;]+)", cookie or "")
    return m.group(1).strip() if m else ""


def decrypt_req_body(text: str) -> dict:
    """解 HAR 里 x-qen=2 的明文请求体（标准 AES-CBC + PKCS7）。"""
    if not text:
        return {}
    try:
        raw = base64.b64decode(text + "=" * ((-len(text)) % 4))
        dec = Cipher(algorithms.AES(REQUEST_KEY), modes.CBC(REQUEST_IV)).decryptor()
        plain = dec.update(raw) + dec.finalize()
        plain = plain[:-plain[-1]] if plain and 1 <= plain[-1] <= 16 else plain
        obj = json.loads(plain.decode("utf-8", "replace"))
    except (ValueError, TypeError, UnicodeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def device_profile_from_dict(obj: Mapping[str, Any] | None, ua: str = "") -> dict:
    """从请求体（+ 该请求的 UA）挑出设备指纹；必填项不全就返回空。

    UA 必须与设备指纹同源：实测 iPhone 指纹配 Android UA 会被网关直接断连。
    """
    if not isinstance(obj, Mapping):
        return {}
    prof = {k: str(obj[k]) for k in DEVICE_KEYS if obj.get(k) not in (None, "")}
    if not all(prof.get(k) for k in DEVICE_REQUIRED):
        return {}
    # ua 既可能来自 HAR 请求头，也可能来自已落盘的 _device.json
    ua_val = ua or str(obj.get("ua") or "")
    if ua_val:
        prof["ua"] = ua_val
    return prof


def load_device_profile(cfg: Mapping[str, Any] | None = None) -> dict:
    """账号级 device 优先，其次共享的 configs/_device.json（同设备多账号共用）。"""
    cfg = cfg or {}
    prof = device_profile_from_dict(cfg.get("device"), str((cfg.get("device") or {}).get("ua") or ""))
    if prof:
        return prof
    try:
        return device_profile_from_dict(json.loads(DEVICE_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


def build_refresh_body(cfg: Mapping[str, Any], device: Mapping[str, Any] | None = None) -> dict:
    """构造 refreshSession 明文 body；设备字段必须来自真实抓包设备。"""
    phone = str(cfg.get("phone") or "")
    d = device if device is not None else load_device_profile(cfg)
    return {
        "tel": phone,
        "sv": str(d.get("sv") or ""),
        "nt": str(d.get("nt") or "3"),
        "sn": str(d.get("sn") or ""),
        "prov": str(cfg.get("province_code") or ""),
        "t": str(d.get("t") or ""),
        "imei": str(d.get("imei") or ""),
        "city": str(cfg.get("city_code") or ""),
        "ctid": str(d.get("ctid") or ""),
        "en": str(d.get("en") or "0"),
        "sp": str(d.get("sp") or ""),
        "reqBody": {"cellNum": phone},
        "cid": str(d.get("cid") or ""),
        "xk": str(cfg.get("xk") or ""),
        "xc": str(d.get("xc") or cfg.get("channel_id") or ""),
        "ak": str(d.get("ak") or ""),
        "cv": str(cfg.get("app_version_code") or d.get("cv") or "12.5.9"),
        "sb": str(d.get("sb") or "android"),
        "st": 2,
    }


def _decode_response(text: str) -> str:
    """响应首块可能带未知前缀，后续块用固定 response key/IV 可读。"""
    try:
        raw = base64.b64decode(text + "=" * ((-len(text)) % 4))
        dec = Cipher(algorithms.AES(RESPONSE_KEY), modes.CBC(RESPONSE_IV)).decryptor()
        out = dec.update(raw) + dec.finalize()
        return out.decode("utf-8", "replace")
    except (ValueError, TypeError):
        return ""


def refresh_app_session(cfg: Mapping[str, Any], *, timeout: int = 20) -> dict:
    """续期 App 原生会话（滑动续期）。返回 {"ok": bool, "msg": str, "status": int}。

    实测（2026-12-09 三次观测）：这是**滑动续期**，每次成功调用都会把服务端的空闲
    计时清零。空闲窗口 < 30 分钟（最可能 28~30，与 App 侧 28 分钟节奏吻合）：
    22:09 的票每 2 分钟续一次，连续 76 分钟 39 次全 SUCCESS；反之 21:24 成功后
    停足 30 分钟，21:54 即判失效。所以定时任务要 ≤ 15 分钟一次，30 分钟会踩线。

    只做签名与请求，不修改配置；失败原因不回显任何凭据。
    """
    xk = str(cfg.get("xk") or "")
    cookie = str(cfg.get("app_token") or "")
    if not XK_RE.fullmatch(xk):
        return {"ok": False, "msg": "配置缺少有效 xk（请重新导入 HAR）", "status": 0}
    js = jsessionid_of(cookie)
    if not js:
        return {"ok": False, "msg": "config.app_token 缺少 JSESSIONID", "status": 0}

    device = load_device_profile(cfg)
    missing = [k for k in DEVICE_REQUIRED if not device.get(k)]
    if missing:
        return {"ok": False,
                "msg": f"缺少设备指纹 {','.join(missing)}（请重新导入 HAR 生成 configs/_device.json）",
                "status": 0}

    plain = json.dumps(build_refresh_body(cfg, device), ensure_ascii=False,
                       separators=(",", ":"))
    ts = str(int(time.time() * 1000))
    nonce = str(random.randint(10000000, 99999999))
    token = aes_cbc_b64(f"{xk}_{REFRESH_PATH}_{ts}_{nonce}")
    headers = {
        "user-agent": str(device.get("ua") or USER_AGENT),
        "accept": "*/*",
        "content-type": "application/Json",
        "origin": "https://client.app.coc.10086.cn",
        "referer": "https://client.app.coc.10086.cn/",
        "x-qen": "2",
        "x-time": ts,
        "x-nonce": nonce,
        "x-token": token,
        "x-sign": md5_hex(f"{token}_{ts}_{nonce}_{js}"),
        "xs": md5_hex(f"{REFRESH_URL}_{plain}_{XS_SALT}"),
        "cookie": cookie,
    }

    s = requests.Session()
    s.trust_env = False
    s.mount("https://", LegacyTLSAdapter())
    try:
        r = s.post(REFRESH_URL, data=aes_cbc_b64(plain), headers=headers,
                   timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        detail = str(exc).split(":")[0][:120] or type(exc).__name__
        return {"ok": False, "msg": f"refreshSession 网络异常: {type(exc).__name__}: {detail}",
                "status": 0}

    decoded = _decode_response(r.text)
    m = re.search(r'"retDesc"\s*:\s*"([^"]*)"', decoded)
    desc = m.group(1) if m else ""
    ok = r.status_code == 200 and desc == "SUCCESS"
    if not ok and not desc:
        desc = f"HTTP {r.status_code}"
    return {"ok": ok, "msg": desc, "status": r.status_code}


def main() -> int:
    import argparse
    from pathlib import Path

    ap = argparse.ArgumentParser(description="App 原生会话续期（refreshSession）")
    ap.add_argument("--config", required=True, help="账号配置 JSON 路径")
    ap.add_argument("--timeout", type=int, default=20)
    args = ap.parse_args()
    path = Path(args.config)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    res = refresh_app_session(cfg, timeout=args.timeout)
    print(f"{path.stem}: ok={res['ok']} status={res['status']} msg={res['msg']}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
